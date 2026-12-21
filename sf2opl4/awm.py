"""YMF278B (OPL4) の AWM 部の数値の式と、波形ヘッダ・波形データの符号化。

レジスタの意味と LFO の表は ymfm（BSD 3-Clause、THIRD-PARTY-NOTICES.md）に従う。ただし、ymfm の AWM は
エンベロープが実チップの 2 倍の速さで進むので、速さはそちらに合わせてはならない（doc/STATUS.md）。
"""
import math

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
#
# 実効レートは 0〜63。4 増えるごとに速さが 2 倍になり、その間は 4 等分で変わる。4 未満は止まり、60 以上は同じ速さ。
# 基準の速さは、実効レート 48 で 1 サンプルに半段。マニュアルの DAMP の説明（12dB 下がるのに 256 サンプル）に当たる。

def _speed(rate):
    """1 サンプルあたりにエンベロープが進む段数の平均"""
    if rate < 4:
        return 0.0
    rate = min(rate, 60)
    return (4 + (rate & 3)) / 8 * 2.0 ** ((rate >> 2) - 12)


def decay_db_per_s(rate):
    return _speed(rate) * CHIP_RATE * ENV_DB


def attack_curve():
    """立ち上がりで 1 段進むごとの減衰の列（ENV_SILENT から 0 まで）。残りの 1/16 ずつ、端数は切り上げて減る"""
    env, out = ENV_SILENT, [ENV_SILENT]
    while env:
        env -= env // 16 + 1
        out.append(env)
    return out


_ATTACK_STEPS = sum(e > ATTACK_DB / ENV_DB for e in attack_curve())


def attack_time(rate):
    """キーオンから ATTACK_DB まで上がるのにかかる秒数"""
    if rate >= 63:
        return 0.0
    return _ATTACK_STEPS / _speed(rate) / CHIP_RATE if rate >= 4 else math.inf


def effective_rate(raw, rc, octave, fnum):
    """レジスタのレートとレート補正から実効レートを求める。補正の 15 は「音程で変えない」"""
    if raw == 0:
        return 0
    if raw == 15:
        return 63
    # 音程のぶんは Octave が 1 上がるごとに 2、F-number が上半分なら 1。実チップは Octave + 補正を 0〜15 に収める
    pitch = 0 if rc == 15 else 2 * min(max(octave + rc, 0), 15) + (fnum >= 512)
    return min(4 * raw + pitch, 63)


# LFO の速さ・AM・PM の深さは ymfm の表（ymfm_pcm.cpp の s_lfo_steps・s_am_depth・s_pm_depth）から
LFO_HZ = [CHIP_RATE * s / (1 << 18) for s in (1, 12, 19, 25, 31, 35, 37, 42)]
AM_STEPS = [0, 0x14, 0x20, 0x28, 0x30, 0x40, 0x50, 0x80]
AM_DB = [(127 * d >> 7) * ENV_DB for d in AM_STEPS]
VIB_STEPS = [0, 2, 3, 4, 6, 12, 24, 48]
VIB_CENTS = [1200 * math.log2(1 + d / 1024) for d in VIB_STEPS]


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
