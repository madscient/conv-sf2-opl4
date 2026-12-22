"""SF2 を OPL4 (YMF278B) の波形の像に変換するコマンド。"""
import argparse
import re
import sys
from pathlib import Path

from . import build, image, rom_tones, sf2
from .project import SUFFIX, Project, ProjectError, Settings
from .zones import MAX_LAYERS


def _size(text):
    m = re.fullmatch(r'(\d+)([KM]?)', text.upper())
    if not m:
        raise argparse.ArgumentTypeError(f'大きさは 4M・512K・バイト数のどれかで書く: {text}')
    return int(m[1]) << {'': 0, 'K': 10, 'M': 20}[m[2]]


def _presets(text):
    """「バンク」か「バンク:番号」か「バンク:番号-番号」を、カンマで並べた指定"""
    out = []
    for part in text.split(','):
        m = re.fullmatch(r'\s*(\d+)(?::(\d+)(?:-(\d+))?)?\s*', part)
        if not m:
            raise argparse.ArgumentTypeError(f'音色の指定が読めない: {part}（例 0:0-127,128:0）')
        a = int(m[2]) if m[2] else 0
        b = int(m[3]) if m[3] else (a if m[2] else 127)
        out.append((int(m[1]), a, b))
    return out


def _from_arguments(a):
    p = Project(Path(a.input), Settings(
        layout=a.layout or 'rom', size=a.size or 0, bits=a.bits or 12, fit=a.fit, max_rate=a.max_rate or 0,
        max_layers=a.max_layers or 0, single_velocity=a.single_velocity,
        attenuation_scale=0.4 if a.attenuation_scale is None else a.attenuation_scale, rom_tones=a.rom_tones or ''))
    font = p.open_font()
    if a.presets:
        for bank, lo, hi in a.presets:
            if not any(q.bank == bank and lo <= q.prog <= hi for q in font.presets):
                raise build.BuildError(f'指定された音色が SF2 に無い: {bank}:{lo}-{hi}')
        p.presets = [(q.bank, q.prog) for q in font.presets
                     if any(q.bank == b and lo <= q.prog <= hi for b, lo, hi in a.presets)]
    return p


def convert(a):
    if Path(a.input).suffix.lower() == SUFFIX:
        given = [k for k in ('layout', 'size', 'presets', 'fit', 'bits', 'max_rate', 'max_layers', 'single_velocity',
                             'attenuation_scale', 'rom_tones') if getattr(a, k)]
        if given:
            raise ProjectError('プロジェクトを変換するときは、' + '・'.join('--' + k.replace('_', '-') for k in given)
                               + ' を付けられない（プロジェクトの指定を使う）')
        project, notes = Project.load(a.input)
        project.open_font()
        for n in notes:
            print(f'注意: {n}', file=sys.stderr)
    else:
        project = _from_arguments(a)
    bank, written = project.export(project.plan(), a.output, not a.no_json)
    first = project.settings.frame().first_wave
    print('\n'.join(bank.report))
    print(f'{written[0]}: {written[0].stat().st_size} バイト、音色 {len(bank.programs)}、波形 {len(bank.waves)}'
          f'（番号 {first}〜{first + len(bank.waves) - 1}）')
    for path in written[1:]:
        print(path)


def window(a):
    try:
        from .gui import main as run
    except ImportError as e:
        sys.exit(f'エラー: 画面に要る部品が入っていない（{e}）。setup を実行してください。')
    sys.exit(run(a.file))


def list_presets(a):
    for p in sf2.SoundFont(Path(a.input).read_bytes()).presets:
        print(f'{p.bank}:{p.prog}\t{image.display_name(p.name)}\tゾーン {len(p.zones)}')


def dump(a):
    d = image.read(Path(a.input).read_bytes())
    print(f'書式 {d["version"][0]}.{d["version"][1]}、番地 {d["base"]:06X}h から {d["image_size"]} バイト、'
          f'波形 {d["wave_count"]}（番号 {d["first_wave"]}〜）、付随情報 {d["block_size"]} バイト')
    print(d['info'][:400])
    for p in d['programs']:
        print(f'\n{p["bank"]}:{p["prog"]} {p["name"]}{" [ドラム]" if p["drum"] else ""}{" [純正 ROM]" if p["rom"] else ""}')
        for z in p['zones']:
            # 純正 ROM の音色の波形は像の外にあるので、説明もヘッダも無い
            w = d['waves'].get(z['wave'])
            wave = f'({w["name"]}, {w["rate"]}Hz, {w["bits"]}bit, {w["length"]}/{w["loop"]})' if w else '(純正 ROM)'
            print(f'  段{z["layer"]} ノート{z["key"][0]}-{z["key"][1]} ベロシティ{z["vel"][0]}-{z["vel"][1]}'
                  f' 波形{z["wave"]}{wave}'
                  f' 音程{z["pitch_offset"]}/{z["key_scaling"]}% 音量{z["tone_attenuate"]}/{z["volume_factor"]}'
                  f' 定位{z["pan"]:+d} 排他{z["exclusive"]}' + (f' EG {w["regs"].hex(" ")}' if w else ''))


def main():
    for s in (sys.stdout, sys.stderr):
        # コンソールの無い pythonw では None になる
        if s is not None:
            s.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(prog='sf2opl4', description='SF2 を OPL4 (YMF278B) の波形の像に変換する')
    sub = ap.add_subparsers(required=True, metavar='コマンド')

    c = sub.add_parser('convert', help='SF2 を像に変換する')
    c.add_argument('input', help='SF2 ファイル、または画面で作ったプロジェクト（*.sf2opl4）')
    c.add_argument('output', help='書き出す像のファイル')
    c.add_argument('--layout', choices=list(image.LAYOUTS),
                   help='rom: 純正 ROM と置き換える（0 番地から、512 波形、最大 4M）。'
                        'ram: 純正 ROM の後ろの RAM に足す（200000h から、波形 384〜511、最大 2M）。既定は rom')
    c.add_argument('--size', type=_size, help='像の大きさの上限（例 2M、640K）。省くと --layout の最大')
    c.add_argument('--presets', type=_presets, metavar='指定', help='変換する音色。例 0:0-127,128:0。省くと全部')
    c.add_argument('--fit', action='store_true', help='枠に収まらないとき、音色の作りを間引いて収める')
    c.add_argument('--bits', type=int, choices=(8, 12, 16), help='波形のビット数。既定は 12')
    c.add_argument('--max-rate', type=int, metavar='HZ', help='波形の標本化周波数の上限')
    c.add_argument('--max-layers', type=int, choices=range(1, MAX_LAYERS + 1), metavar='数',
                   help='同時に鳴らす波形の重ねの上限')
    c.add_argument('--single-velocity', action='store_true', help='ベロシティによる波形の切り替えをやめる')
    c.add_argument('--attenuation-scale', type=float, metavar='倍率',
                   help='SF2 の initialAttenuation に掛ける倍率。既定は 0.4（E-mu の音源と同じ扱い）。規格の文面どおりは 1')
    c.add_argument('--rom-tones', choices=list(rom_tones.TABLES),
                   help='純正 ROM の音色表も付随情報に入れる（--layout ram のときだけ）。yrw801: MoonSound などの YRW801 の GM の音色。'
                        'SF2 の音色と番号が同じものは入れない')
    c.add_argument('--no-json', action='store_true', help='FITOM_X 用の samplezonebank.json を書かない')
    c.set_defaults(run=convert)

    p = sub.add_parser('list', help='SF2 の音色の一覧を出す')
    p.add_argument('input')
    p.set_defaults(run=list_presets)

    p = sub.add_parser('dump', help='像の付随情報を読んで出す')
    p.add_argument('input')
    p.set_defaults(run=dump)

    p = sub.add_parser('gui', help='画面を開く')
    p.add_argument('file', nargs='?', help='SF2 かプロジェクト')
    p.set_defaults(run=window)

    a = ap.parse_args()
    try:
        a.run(a)
    except (build.BuildError, ProjectError, sf2.Sf2Error, image.ImageError, OSError) as e:
        sys.exit(f'エラー: {e}')


if __name__ == '__main__':
    main()
