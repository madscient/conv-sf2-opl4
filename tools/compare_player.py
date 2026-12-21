"""試聴用の再生（sf2opl4/player.py）を、同じ像を YMFMEngine で描画したものと比べる。音は出ない。

    py tools/compare_player.py IMAGE --bin DIR [--bin DIR ...] [--keys 48 60 72] [--velocity 100]

ymfm の AWM は、実チップといくつかの点で違う（as_ymfm() の中に並べた）。試聴用の再生は実チップに合わせてあるので、
そのままでは比べられない。違う点だけを ymfm に合わせて鳴らし、残りの作りが同じ結果になることを見る。
1 つでも音程が 5 セント、音量の移り変わりが 2dB を超えてずれたら終了コード 1。
（エンベロープの刻みはチップ全体で 1 つの時計で進むので、遅い音の立ち上がりは、鳴らした時刻で少し変わる）
"""
import argparse
import sys
from pathlib import Path

import numpy as np

import render
from compare_fluidsynth import cents
from sf2opl4 import awm, image, player

ON, REST = 800, 300
SPANS = ((0.0, 0.1), (0.1, 0.3), (0.5, 0.8), (0.82, 0.9))


def as_ymfm():
    def speed(rate):
        # エンベロープが 2 倍の速さ。レート 2〜7 の刻みも粗い
        if rate < 2:
            return 0.0
        step = {2: 4, 3: 4, 5: 4, 7: 6}.get(rate, 4 + (rate & 3))
        return 2 * step / 8 * 2.0 ** ((min(rate, 60) >> 2) - 12)

    def effective(raw, rc, octave, fnum):
        # Octave + 補正を 0〜15 に収めない
        if raw in (0, 15):
            return 63 if raw else 0
        return min(max(4 * raw + (0 if rc == 15 else 2 * (octave + rc) + (fnum >= 512)), 0), 63)

    # 立ち上がりが -96dB から始まり、-48dB より下を鳴らさない
    awm.ENV_SILENT = 0x3FF
    curve = awm.attack_curve()
    awm._speed, awm.effective_rate = speed, effective
    player._ATTACK = np.array(curve, float)
    awm.ENV_SILENT = 0x201
    # 読み出しで補間しない
    player._read = lambda pcm, loop, end, pos: pcm[np.minimum(pos.astype(int), end - 1)]
    # ビブラートの深さが、Octave で桁をずらさずに足される
    awm.VIB_STEPS = [0] * 8


def ours(data, info, zones, key):
    voices = []
    for z in zones:
        w = info['waves'][z['wave']]
        at = w['address'] - info['base']
        pcm = awm.decode(data[at:at + awm.data_size(w['bits'], w['length'])], w['bits'], w['length'])
        level = min(max(127 - (127 - z['tone_attenuate']) * z['volume_factor'] // 254 - 8, 0), 126)
        pitch = (key - 60) * 128 * z['key_scaling'] / 100 + 7680 + z['pitch_offset']
        voices.append(player.Voice(pcm.astype(float), w['loop'], pitch, w['regs'], level, z['pan']))
    return player.render(voices, ON / 1000, REST / 1000)


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('image')
    ap.add_argument('--keys', type=int, nargs='+', default=[48, 60, 72])
    ap.add_argument('--velocity', type=int, default=100)
    render.add_arguments(ap)
    a = ap.parse_args()
    data = Path(a.image).read_bytes()
    info = image.read(data)
    jobs = [(p, k, v) for p in info['programs'] for k in a.keys if (v := render.voices(p, k, a.velocity))]
    theirs = render.render(data, info, [(v, k) for _, k, v in jobs], a.bin, ON, REST)
    as_ymfm()
    cut = lambda x, s: x[int(s[0] * render.RATE):int(s[1] * render.RATE)]
    rows = []
    for (p, k, v), y in zip(jobs, theirs):
        x = ours(data, info, v, k)
        levels = np.array([[render.db(cut(x, s)), render.db(cut(y, s))] for s in SPANS])
        # 小さい音は、WAV の 16bit の刻みで値が決まらない
        d = np.where(levels.max(1) > -62, levels[:, 0] - levels[:, 1], np.nan)
        rows.append((p, k, cents(cut(y, (.1, .5)).sum(1), cut(x, (.1, .5)).sum(1)) if levels[1].max() > -62 else 0, d))
    every = np.array([r[3] for r in rows])
    base = np.nanmedian(every)
    bad = 0
    for p, k, c, d in rows:
        if abs(c) > 5 or (np.abs(d - base) > 2).any():
            bad += 1
            print(f'NG {p["bank"]}:{p["prog"]:<3d} {p["name"]:20.20s} ノート{k} 音程{c:+d}c 音量'
                  + ' '.join(f'{e:+6.1f}' for e in d - base))
    print(f'{len(rows)} 音中 {bad} 件の外れ。比べた区間 {np.isfinite(every).sum()}。音量の差（全体の差 {base:+.1f}dB を除く）の'
          f'標準偏差 {np.nanstd(every, axis=0).round(2)} dB')
    sys.exit(bool(bad))


if __name__ == '__main__':
    main()
