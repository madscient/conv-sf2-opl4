"""正弦波だけの SF2 を変換し、エミュレータで描画して、音程・音量・定位・ループ・消音を期待値と比べる。

    py tools/check_render.py --bin DIR [--bin DIR ...]

期待値は、SF2 に書いた周波数と SF2 の規格から直接計算する。1 つでも外れれば終了コード 1。
"""
import argparse
import math
import sys
from pathlib import Path

import numpy as np

import render

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
import make_sf2
from test_convert import ATT, INST, KEYS, MODES, PAN, SAMPLE, sine, convert
from sf2opl4 import image

ON, REST = 500, 200


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    render.add_arguments(ap)
    a = ap.parse_args()

    samples = [
        ('a', sine(4410, 100), 44100, 60, 0, (410, 4410), 1, 0),           # 441Hz、ループあり
        ('b', sine(3200, 32), 32000, 69, 0, (0, 32), 1, 0),                # 1000Hz、1 周期の短いループ
        ('c', sine(12150, 45), 22050, 60, -50, (0, 0), 1, 0),              # 490Hz、補正 -50 セント。ノート 80 では 0.3 秒で終わる
        ('q', sine(4410, 100, 200), 44100, 60, 0, (410, 4410), 1, 0),      # 小さい音
    ]
    zones = [
        [(KEYS, (0, 40)), (MODES, 1), (PAN, -500), (SAMPLE, 0)],
        [(KEYS, (41, 60)), (MODES, 1), (SAMPLE, 0)],
        [(KEYS, (61, 72)), (MODES, 1), (ATT, 150), (SAMPLE, 1)],
        [(KEYS, (73, 84)), (56, 50), (51, 1), (SAMPLE, 2)],
        [(KEYS, (85, 100)), (MODES, 1), (PAN, 500), (SAMPLE, 3)],
    ]
    font = make_sf2.build(samples, [('i', zones)], [(0, 0, 'p', [[(INST, 0)]])])
    up = lambda hz, cents: hz * 2 ** (cents / 1200)
    # (ノート, 期待する周波数, 音量の基準との差 dB, 左右, 途中で終わるか)
    expect = [
        (60, 441.0, 0, 'LR', False),
        (36, up(441, -2400), 0, 'L', False),
        (69, 1000.0, -6.0, 'LR', False),                                    # 15dB × 0.4
        (72, up(1000, 300), -6.0, 'LR', False),
        (80, up(490, 20 * 50 + 100 - 50), 0, 'LR', True),                   # 1 半音で 50 セント、粗調 +1
        (90, up(441, 3000), 20 * math.log10(200 / 20000), 'R', False),
    ]
    bad = 0
    for layout in ('rom', 'ram'):
        for bits in (8, 12, 16):
            _, data = convert(font, layout, bits=bits)
            info = image.read(data)
            notes = [(render.voices(info['programs'][0], k, 100), k) for k, *_ in expect]
            base = None
            for x, (key, hz, level, side, ends) in zip(render.render(data, info, notes, a.bin, ON, REST), expect):
                seg = x[2205:2205 + 8192]
                both = seg.sum(1)
                sp = np.abs(np.fft.rfft(both * np.hanning(len(both)), 1 << 19))
                got = np.argmax(sp) * render.RATE / (1 << 19)
                cents = 1200 * math.log2(got / hz)
                parts = [render.db(seg[:, i]) for i in (0, 1)]
                loud = max(parts)
                base = loud if base is None else base
                heard = ''.join(s for s, p in zip('LR', parts) if p > loud - 30)
                tail = render.db(x[int(.40 * render.RATE):int(.48 * render.RATE)]) > loud - 40
                quiet = render.db(x[-2205:]) < loud - 40
                ok = abs(cents) < 3 and abs(loud - base - level) < 0.6 and heard == side and tail != ends and quiet
                bad += not ok
                print(f'{"ok" if ok else "NG"} {layout} {bits:2d}bit ノート{key} {got:8.2f}Hz ({cents:+.2f}c)'
                      f' 音量{loud - base:+6.2f}dB（期待 {level:+.2f}） {heard} 終わり{"あり" if not tail else "なし"}'
                      f' 消音{"○" if quiet else "×"}')
    print(f'{bad} 件の外れ')
    sys.exit(bool(bad))


if __name__ == '__main__':
    main()
