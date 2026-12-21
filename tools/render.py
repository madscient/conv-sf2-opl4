"""変換した像を、FMEngineTest → FitomEmuIF → YMFMEngine の経路でオフライン描画する。音は出ない。

実行物のあるディレクトリは --bin（複数可）か環境変数 SF2OPL4_BIN（os.pathsep 区切り）で渡す。
要るのは FMEngineTest.exe（同じ場所に rtaudio.dll）、FitomEmuIF.dll、YMFMEngine.dll。
"""
import json
import os
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
RATE = 44100
CLOCK = 33868800
RAM_BASE = 0x200000


def add_arguments(ap):
    ap.add_argument('--bin', action='append', default=[], metavar='DIR', help='実行物を探すディレクトリ（複数可）')


def find(dirs, name, symbol=b''):
    """symbol を渡すと、その名前を持たない DLL は飛ばす"""
    skipped = ''
    for d in [*dirs, *os.environ.get('SF2OPL4_BIN', '').split(os.pathsep)]:
        path = Path(d or '?') / name
        if path.is_file():
            if symbol in path.read_bytes():
                return path.resolve()
            skipped += f'\n{path} は {symbol.decode()} を持たない古い版なので使えない'
    sys.exit(f'{name} が見つからない。--bin か環境変数 SF2OPL4_BIN で場所を渡す{skipped}')


def _w(reg, val, port=2):
    return {'reg': f'0x{reg:02X}', 'val': f'0x{val & 0xFF:02X}', 'port': port}


def voices(program, key, velocity):
    """このノートで鳴らすゾーン（重ねのぶんだけ）"""
    return [z for z in program['zones'] if z['key'][0] <= key <= z['key'][1] and z['vel'][0] <= velocity <= z['vel'][1]]


def _note(info, zones, key, chip_speed):
    """doc/format.md の式から書き込みの列を作る。変換器の関数は使わない"""
    on, off = [], []
    for ch, z in enumerate(zones):
        pitch = (key - 60) * 128 * z['key_scaling'] / 100 + 7680 + z['pitch_offset']
        octave, rest = divmod(round(pitch), 1536)
        fn = min(round(1024 * (2 ** (rest / 1536) - 1)), 1023)
        tl = min(max(127 - (127 - z['tone_attenuate']) * z['volume_factor'] // 254 - 8, 0), 126)
        n, pan = z['wave'], z['pan'] & 15
        on += [_w(0x20 + ch, n >> 8), _w(0x08 + ch, n)]
        if chip_speed:
            g = info['waves'][n]['regs']
            on += [_w(0x98 + ch, _slower(g[1] >> 4) << 4 | _slower(g[1] & 15)),
                   _w(0xB0 + ch, g[2] & 0xF0 | _slower(g[2] & 15)), _w(0xC8 + ch, g[3] & 0xF0 | _slower(g[3] & 15))]
        on += [_w(0x50 + ch, tl << 1 | 1), _w(0x20 + ch, (fn & 0x7F) << 1 | n >> 8),
               _w(0x38 + ch, ((octave - 8) & 15) << 4 | fn >> 7), _w(0x68 + ch, 0xA0 | pan)]
        off.append(_w(0x68 + ch, pan))
    return on, off


def _slower(raw):
    return raw if raw in (0, 15) else raw - 1


def render(image, info, notes, dirs, on_ms, rest_ms, chip_speed=False):
    """notes は [(ゾーンの列, ノート)]。描画した波形を、ノートごとに [サンプル][左右] で返す

    chip_speed は、ymfm のエンベロープが実チップの 2 倍の速さで進むのを、レートを 1 つ下げて打ち消す。
    """
    exe, plugin = find(dirs, 'FMEngineTest.exe'), find(dirs, 'FitomEmuIF.dll')
    # 外部メモリの関数を持たないエンジンは、像を受け取らずに無音のまま正常に終わる
    engine = find(dirs, 'YMFMEngine.dll', b'FmEngine_GetMemoryCount')
    if info['base']:
        # FitomEmuIF は像を 0 番地にしか置けないので、前を空けて渡す
        image = bytes(info['base']) + image
    channels = []
    for zones, key in notes:
        on, off = _note(info, zones, key, chip_speed)
        channels.append({'ch': 0, 'port': 2, 'init': [], 'key_on': on, 'key_off': off})
    bank = 0x10 if info['base'] == RAM_BASE else 0
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)

        def put(name, value):
            (d / name).write_text(json.dumps(value), encoding='utf-8')
        (d / 'image.bin').write_bytes(image)
        put('catalog.json', {'images': {'OPL4AWM': 'image.bin'}})
        put('profile.json', {
            'sample_rate': RATE, 'buffer_frames': 512, 'audio_api': 'auto', 'audio_device': '',
            'pcm_catalog': 'catalog.json',
            'engines': [{'dll': str(engine), 'chips': [{'chip': 'OPL4', 'clock': CLOCK, 'pan': 0}]}]})
        put('patch.json', {
            'sample_rate': RATE, 'global': {'note_ms': on_ms, 'rest_ms': rest_ms},
            'chips': {'OPL4': {'clock': CLOCK, 'channels': channels, 'init': [
                _w(0x05, 0x03, 1), _w(0x02, bank), _w(0xF8, 0), _w(0xF9, 0)]}}})
        put('suite.json', {'test_suite': [{
            'plugin': str(plugin), 'profile': str(d / 'profile.json'), 'sample_rate': RATE,
            'open': {'OPL4': {'type': 'FMHWIF', 'engine': str(engine), 'chip': 'OPL4', 'index': 0}},
            'output_wav': str(d / 'out.wav'), 'patches': [str(d / 'patch.json')]}]})
        p = subprocess.run([str(exe), str(d / 'suite.json')], cwd=d, capture_output=True, text=True, encoding='utf-8',
                           errors='replace', timeout=300)
        if p.returncode or '0 failed, 0 skipped' not in p.stdout:
            sys.exit(f'描画に失敗した:\n{p.stdout[-800:]}{p.stderr[-800:]}')
        with wave.open(str(d / 'out.wav')) as f:
            x = np.frombuffer(f.readframes(f.getnframes()), '<i2').reshape(-1, 2) / 32768
    step = (on_ms + rest_ms) * RATE / 1000
    return [x[round(i * step):round((i + 1) * step)] for i in range(len(notes))]


def db(x):
    return 10 * np.log10((np.asarray(x) ** 2).mean() + 1e-12)
