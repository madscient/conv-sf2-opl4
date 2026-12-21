"""ループの継ぎ目を保ったまま標本化周波数を下げる処理と、下げたときに失う帯域の見積もり。"""
from collections import namedtuple

import numpy as np

ZEROS = 12
BETA = 8.0
CHUNK = 1 << 15
_WINDOW = np.i0(BETA * np.sqrt(1 - np.linspace(0, 1, 8193) ** 2))


def _extended(pcm, loop, before, after):
    """始まりの前は無音、終わりの後ろはループの続き（ループが無ければ無音）を足した列"""
    if loop is None:
        tail = np.zeros(after)
    else:
        body = pcm[loop:]
        tail = np.tile(body, after // len(body) + 1)[:after]
    return np.concatenate([np.zeros(before), pcm, tail])


Geometry = namedtuple('Geometry', 'count loop ratio times')


def geometry(n, loop, ratio, min_loop):
    """resample() の結果の (サンプル数, ループの始まり, 実際の ratio, ループを繰り返す回数)。波形を作らずに求める"""
    if loop is None:
        return Geometry(n, None, 1.0, 1) if ratio >= 1 else Geometry(max(int(np.ceil(n * ratio)), 1), None, ratio, 1)
    length, times = n - loop, 1
    while round(length * times * min(ratio, 1)) < min_loop:
        times += 1
    length *= times
    if ratio >= 1:
        return Geometry(loop + length, loop, 1.0, times)
    new_length = round(length * ratio)
    ratio = new_length / length
    new_loop = int(np.ceil(loop * ratio - 1e-9))
    return Geometry(new_loop + new_length, new_loop, ratio, times)


def resample(pcm, loop, ratio, min_loop):
    """ratio 倍（1 以下）の標本化周波数に直す。

    ループの長さは整数のサンプルにしか出来ないので、長さが整数になるように ratio の方を動かす。
    ループの始まりも整数の位置に来るように、全体を 1 サンプル未満だけずらす。
    短いループは min_loop 以上になるまで繰り返して延ばす。
    返すのは (波形, ループの始まり, 実際の ratio)。ループが無ければ始まりは None。
    """
    pcm = np.asarray(pcm, float)
    count, new_loop, ratio, times = geometry(len(pcm), loop, ratio, min_loop)
    if times > 1:
        pcm = np.concatenate([pcm, np.tile(pcm[loop:], times - 1)])
    if ratio >= 1:
        return pcm, loop, 1.0
    origin = 0.0 if loop is None else loop - new_loop / ratio

    half = int(np.ceil(ZEROS / ratio))
    x = _extended(pcm, loop, half + 2, half + 2)
    cutoff = 0.94 * ratio
    offsets = np.arange(-half, half + 1)
    out = np.empty(count)
    for a in range(0, count, CHUNK):
        pos = origin + np.arange(a, min(a + CHUNK, count)) / ratio
        base = np.floor(pos).astype(int)
        t = offsets[None, :] - (pos - base)[:, None]
        k = np.sinc(t * cutoff) * _WINDOW[(np.abs(t) * (8192 / (half + 1))).astype(int)]
        k /= k.sum(1, keepdims=True)
        out[a:a + CHUNK] = (x[base[:, None] + offsets[None, :] + half + 2] * k).sum(1)
    return out, new_loop, ratio


def bark(hz):
    return 13 * np.arctan(0.00076 * hz) + 3.5 * np.arctan((hz / 7500) ** 2)


def loss_curve(pcm, rate, fractions):
    """標本化周波数を fractions 倍にしたとき、聞こえの大きさのうち失われる割合の列（0〜1）

    臨界帯域ごとの大きさ（パワーの 0.23 乗）の和で、16kHz までを測る。
    """
    n = 2048
    pcm = np.asarray(pcm, float)
    if len(pcm) < n:
        pcm = np.pad(pcm, (0, n - len(pcm)))
    starts = np.linspace(0, len(pcm) - n, min(len(pcm) // n + 1, 24)).astype(int)
    frames = pcm[starts[:, None] + np.arange(n)[None, :]] * np.hanning(n)
    power = (np.abs(np.fft.rfft(frames, axis=1)) ** 2).mean(0)
    hz = np.arange(len(power)) * rate / n
    band = np.minimum(bark(hz) * 2, 49).astype(int)
    energy = np.bincount(band, power, 50)
    # 最大の帯域から 60dB 下を聞こえの下限とする
    energy = np.where(energy > energy.max() * 1e-6, energy, 0)
    loud = energy ** 0.23
    audible = np.where(np.arange(50) <= bark(16000) * 2, loud, 0)
    total = audible.sum()
    if not total:
        return np.zeros(len(fractions))
    edges = np.array([bark(rate * f / 2 * 0.94) * 2 for f in fractions])
    return np.array([(audible * np.clip(np.arange(50) + 1 - e, 0, 1)).sum() / total for e in edges])
