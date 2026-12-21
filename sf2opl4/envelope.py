"""SF2 の音量エンベロープと LFO を、AWM の波形ヘッダの 5 バイトに直す。"""
import math
from dataclasses import dataclass

import numpy as np

from . import awm, sf2

SILENT_DB = 60          # ここまで下がれば消えたとみなす減衰
MIN_HOLD = 0.02
MAX_LFO_DELAY = 0.1     # AWM の LFO は遅らせられない。これより遅れて掛かる LFO は写さない


def _seconds(timecents):
    return 2.0 ** (max(timecents, -12000) / 1200)


@dataclass(frozen=True)
class Envelope:
    attack: float           # 秒。振幅が直線で 0 から最大まで
    hold: float             # 秒（ノート 60）
    decay: float            # 100dB 下がる秒数（ノート 60）
    sustain: float          # 最大からの減衰 dB
    release: float          # 100dB 下がる秒数
    key_hold: int = 0       # 1 半音あたりのタイムセント
    key_decay: int = 0
    lfo: tuple = (0, 0, 0)  # LFO・VIB・AM のレジスタの値


def from_zone(z):
    g = z.g
    vib, am, hz = g(sf2.VIBLFO_PITCH), g(sf2.MODLFO_VOL) / 10, None
    lfo = (0, 0, 0)
    if vib and _seconds(g(sf2.DELAY_VIBLFO)) <= MAX_LFO_DELAY:
        hz = 8.176 * 2 ** (g(sf2.FREQ_VIBLFO) / 1200)
    elif g(sf2.MODLFO_PITCH) or am:
        vib = g(sf2.MODLFO_PITCH)
        if _seconds(z.gen.get(21, -12000)) <= MAX_LFO_DELAY:
            hz = 8.176 * 2 ** (g(sf2.FREQ_MODLFO) / 1200)
    if hz:
        v, a = awm.nearest(awm.VIB_CENTS, abs(vib)), awm.nearest(awm.AM_DB, 2 * abs(am))
        if v or a:
            lfo = (awm.nearest(awm.LFO_HZ, hz), v, a)
    return Envelope(
        attack=_seconds(g(sf2.ATTACK_VOLENV)), hold=_seconds(g(sf2.HOLD_VOLENV)),
        decay=_seconds(g(sf2.DECAY_VOLENV)), sustain=min(max(g(sf2.SUSTAIN_VOLENV), 0), 1000) / 10,
        release=_seconds(g(sf2.RELEASE_VOLENV)), key_hold=g(sf2.KEY_TO_HOLD), key_decay=g(sf2.KEY_TO_DECAY), lfo=lfo)


def ignored_lfo(z):
    """写せない（遅れて掛かる）LFO を持つゾーンか"""
    return bool(z.g(sf2.VIBLFO_PITCH) or z.g(sf2.MODLFO_PITCH) or z.g(sf2.MODLFO_VOL)) and from_zone(z).lfo == (0, 0, 0)


def targets(e, key):
    """このノートでの、減衰の第 1 段の傾き・届く減衰量・第 2 段の傾き（dB/s, dB, dB/s）"""
    hold = e.hold * 2 ** ((60 - key) * e.key_hold / 1200)
    decay = e.decay * 2 ** ((60 - key) * e.key_decay / 1200)
    slope = 100 / decay
    if e.sustain < 1.5:
        return 0, 0, 0
    if hold < MIN_HOLD:
        return slope, e.sustain, slope if e.sustain >= SILENT_DB else 0
    if e.sustain >= SILENT_DB:
        # AWM に保持の段は無い。最初の 3dB を保持の時間いっぱいかけて下ろし、そこから本来の傾きにする
        return 3 / hold, 3, slope
    return e.sustain / (hold + e.sustain / slope), e.sustain, 0


_LOG_DECAY = np.array([math.log2(awm.decay_db_per_s(r)) if r >= 4 else math.inf for r in range(64)])
_LOG_ATTACK = np.array([math.log2(awm.attack_time(r)) if 4 <= r < 63 else math.inf for r in range(64)])
_RC = [15, *range(15)]


def registers(e, keys, pitch):
    """keys は代表のノートの列、pitch(key) はそのノートの音程（1/128 半音）。レジスタの 5 バイトを返す"""
    at = [awm.octave_fnum(pitch(k)) for k in keys]
    want = np.array([targets(e, k) for k in keys])
    level = want[0][1]
    dl = 15 if level > 57 else min(round(level / 3), 14)
    # [RC][レジスタの値 1〜15][ノート] の実効レート
    rates = np.array([[[awm.effective_rate(raw, rc, *x) for x in at] for raw in range(1, 16)] for rc in _RC])

    total, regs = np.where(np.array(_RC) == 15, 0.0, 0.02), []
    for slope in (want[:, 0], want[:, 2], np.full(len(keys), 100 / e.release)):
        if slope[0] < 0.25:
            regs.append(np.zeros(len(_RC), int))
            continue
        err = np.log2(slope) - _LOG_DECAY[rates]
        cost = np.abs(err)
        # AWM の最も速い値よりさらに速い指定は、合っているとみなす
        cost[:, 14] = np.maximum(-err[:, 14], 0)
        cost = cost.mean(2)
        total = total + cost.min(1)
        regs.append(cost.argmin(1) + 1)
    if e.attack < 0.003:
        ar = np.full(len(_RC), 15)
    else:
        cost = np.abs(math.log2(e.attack * 10 ** (-awm.ATTACK_DB / 20)) - _LOG_ATTACK[rates[:, :14]]).mean(2)
        total = total + cost.min(1) / 2
        ar = cost.argmin(1) + 1
    i = int(total.argmin())
    d1r, d2r, rr = (int(r[i]) for r in regs)
    speed, vib, am = e.lfo
    return bytes((speed << 3 | vib, int(ar[i]) << 4 | d1r, dl << 4 | d2r, _RC[i] << 4 | rr, am))


def distance(a, b):
    """2 つのエンベロープの聞こえの違いの目安（オクターブ単位の時間の差と、6dB 単位の高さの差の和）"""
    def log(x, y, floor):
        return abs(math.log2(max(x, floor) / max(y, floor)))
    ta, tb = targets(a, 60), targets(b, 60)
    d = log(a.attack, b.attack, 0.005) + log(a.release, b.release, 0.05) + abs(min(ta[1], 60) - min(tb[1], 60)) / 6
    for i in (0, 2):
        d += min(log(ta[i], tb[i], 0.5), 6) / 2
    return d + (a.lfo != b.lfo) * 2
