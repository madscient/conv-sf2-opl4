"""YMF278B (OPL4) の AWM 部の数値の式と、波形ヘッダ・波形データの符号化。

エンベロープと LFO の式は openMSX の YMF278.cc（実チップの録音とマニュアルの値に合わせてある）に従う。
ymfm の AWM はエンベロープがこの 2 倍の速さで進むので、そちらに合わせてはならない（doc/STATUS.md）。
"""
import math
from functools import lru_cache

import numpy as np

CHIP_RATE = 44100
MAX_SAMPLES = 0xFFFF          # 終わりの位置は 65536 からの引き算で書くので、65536 は 0 になり表せない
ENV_DB = 0.09375              # エンベロープの 1 段
TL_DB = 0.375                 # Total Level の 1 段
ENV_SILENT = 0x280            # -60dB。実チップはここで消音する
# 立ち上がりの速さを合わせる点。AWM の立ち上がりは dB で指数的に 0 へ近づくので、振幅が直線で増える SF2 より
# 出だしが小さく、後が速い。振幅が 1/4 の点で合わせると、出だしの遅れと早く着きすぎる量が釣り合う
ATTACK_DB = 12
HEADER_SIZE = 12
FORMATS = {8: 0, 12: 1, 16: 2}

# 音程の単位（1/128 半音）で、波形を 44100Hz で読むとき（Octave=1, F-number=0）の値
PITCH_NATIVE = 9 * 0x600


def pitch_of_rate(rate):
    return PITCH_NATIVE + 0x600 * math.log2(rate / CHIP_RATE)


def octave_fnum(pitch):
    p = min(max(round(pitch), 0), 0x5FFF)
    return p // 0x600 - 8, min(round(1024 * (2 ** (p % 0x600 / 0x600) - 1)), 1023)


# ---- エンベロープ ----

_INC = [(0, 1, 0, 1, 0, 1, 0, 1), (0, 1, 0, 1, 1, 1, 0, 1), (0, 1, 1, 1, 0, 1, 1, 1), (0, 1, 1, 1, 1, 1, 1, 1)]


def _step(rate):
    """(更新の間隔のサンプル数, 8 回ぶんの増分)"""
    if rate < 4:
        return 1, (0,) * 8
    if rate >= 60:
        return 1, (4,) * 8
    if rate >= 52:
        # 1,1,1,2 のように、低いレートの 0/1 を 1 倍・2 倍に読み替えた並び
        mul = 1 if rate < 56 else 2
        return 1, tuple(mul * (1 + b) for b in ((0,) * 8, (0, 0, 0, 1) * 2, (0, 1) * 4, (0, 1, 1, 1) * 2)[rate & 3])
    return 1 << (12 - (rate >> 2)), _INC[rate & 3]


@lru_cache(None)
def decay_db_per_s(rate):
    period, inc = _step(rate)
    return sum(inc) / 8 / period * CHIP_RATE * ENV_DB


@lru_cache(None)
def attack_time(rate):
    """キーオンから ATTACK_DB まで上がるのにかかる秒数"""
    if rate >= 63:
        return 0.0
    period, inc = _step(rate)
    if not sum(inc):
        return math.inf
    env, n = ENV_SILENT, 0
    while env > ATTACK_DB / ENV_DB:
        env += (~env * inc[n & 7]) >> 4
        n += 1
    return n * period / CHIP_RATE


def effective_rate(raw, rc, octave, fnum):
    if raw == 0:
        return 0
    if raw == 15:
        return 63
    if rc == 15:
        return raw * 4
    return min(raw * 4 + 2 * min(max(octave + rc, 0), 15) + (fnum >> 9), 63)


LFO_HZ = [CHIP_RATE * s / (1 << 18) for s in (1, 12, 19, 25, 31, 35, 37, 42)]
VIB_CENTS = [0, 3.378, 5.065, 6.750, 10.114, 20.170, 40.106, 79.307]
AM_DB = [0, 1.781, 2.906, 3.656, 4.406, 5.906, 7.406, 11.910]


def nearest(table, x):
    return min(range(len(table)), key=lambda i: abs(table[i] - x))


# ---- 波形 ----

def data_size(bits, n):
    """n サンプルの占めるバイト数。12bit は 2 サンプルを 3 バイトに詰めるので、奇数は切り上げる"""
    return {8: n, 12: (n + 1) // 2 * 3, 16: n * 2}[bits]


def encode(pcm, bits):
    """-32768〜32767 の尺度の実数の列を、チップの並びのバイト列にする"""
    step = 1 << (16 - bits)
    v = np.clip(np.rint(np.asarray(pcm, float) / step), -(1 << (bits - 1)), (1 << (bits - 1)) - 1).astype(np.int32)
    if bits == 8:
        return v.astype(np.int8).tobytes()
    if bits == 16:
        return v.astype('>i2').tobytes()
    if len(v) & 1:
        v = np.append(v, 0)
    a, b = v[0::2] & 0xFFF, v[1::2] & 0xFFF
    return np.stack([a >> 4, (b & 0xF) << 4 | (a & 0xF), b >> 4], 1).astype(np.uint8).tobytes()


def decode(data, bits, n):
    d = np.frombuffer(data, np.uint8).astype(np.int32)
    if bits == 8:
        v = d[:n] << 8
    elif bits == 16:
        v = d[0:2 * n:2] << 8 | d[1:2 * n:2]
    else:
        t = d[:data_size(12, n)].reshape(-1, 3)
        v = np.stack([t[:, 0] << 8 | (t[:, 1] & 0xF) << 4, t[:, 2] << 8 | t[:, 1] & 0xF0], 1).ravel()[:n]
    return v - ((v & 0x8000) << 1)


def header(bits, address, loop, length, regs):
    """波形ヘッダ 12 バイト。address はチップの番地、regs はレジスタ 80h・98h・B0h・C8h・E0h に入る 5 バイト"""
    if not 0 < length <= MAX_SAMPLES or not 0 <= loop < length or not 0 <= address < 1 << 22:
        raise ValueError(f'ヘッダに書けない値: address={address:#x} loop={loop} length={length}')
    end = 0x10000 - length
    return bytes((FORMATS[bits] << 6 | address >> 16, address >> 8 & 0xFF, address & 0xFF,
                  loop >> 8, loop & 0xFF, end >> 8, end & 0xFF)) + bytes(regs)


def parse_header(h):
    bits = {v: k for k, v in FORMATS.items()}.get(h[0] >> 6)
    return {'bits': bits, 'address': (h[0] & 0x3F) << 16 | h[1] << 8 | h[2], 'loop': h[3] << 8 | h[4],
            'length': 0x10000 - (h[5] << 8 | h[6]), 'regs': bytes(h[7:12])}
