"""波形ごとの標本化周波数を、容量に収まる範囲で割り当てる。"""
import math

import numpy as np

from . import awm
from .resample import geometry, loss_curve

# 短いループを飛び越す速さで読むと、波形の外を読む。読み出しの倍率は 64 倍（6 オクターブ上）まで保証する
MIN_LOOP = 64
FRACTIONS = [2 ** (-i / 4) for i in range(13)]
MIN_RATE = 6000


def data_length(source, fraction):
    """チップに置く波形のサンプル数。ループさせない音には、鳴り終わった後に回り続けるための無音が付く"""
    count = geometry(len(source.pcm), source.loop, fraction, MIN_LOOP).count
    return count if source.loop is not None else count + MIN_LOOP


class Rates:
    """音ごとに、標本化周波数の候補と、そのときのバイト数と失う聞こえの割合"""

    def __init__(self, bits, max_rate, cache=None):
        """cache を渡すと、損失の計算を計画の間で使い回す"""
        self.bits, self.max_rate = bits, max_rate
        self.rows = {}
        self.cache = {} if cache is None else cache

    def _loss(self, s):
        key = s.id, s.edit.loop, s.edit.one_shot, s.edit.end, s.edit.crossfade
        if key not in self.cache:
            self.cache[key] = loss_curve(s.pcm, s.rate, FRACTIONS)
        return self.cache[key]

    def _row(self, s, fraction, loss):
        return fraction, awm.data_size(self.bits, data_length(s, fraction)), loss

    def _choices(self, s):
        """[(倍率, バイト数, 損失)]。どの音も候補の数を揃え、使えない候補の損失は無限大にする"""
        loss = self._loss(s)
        if s.edit.rate:
            f = min(s.edit.rate / s.rate, 1)
            if data_length(s, f) > awm.MAX_SAMPLES:
                f = self._longest(s)
            only = self._row(s, f, float(np.interp(-f, [-x for x in FRACTIONS], loss)))
            return [only] + [(*only[:2], math.inf)] * (len(FRACTIONS) - 1)
        rows = []
        for f, x in zip(FRACTIONS, loss):
            usable = data_length(s, f) <= awm.MAX_SAMPLES and (not self.max_rate or s.rate * f <= self.max_rate * 1.001)
            if s.rate * f < MIN_RATE and any(math.isfinite(r[2]) for r in rows):
                usable = False
            rows.append(self._row(s, f, float(x) if usable else math.inf))
        if not any(math.isfinite(r[2]) for r in rows):
            # 最も低い候補でも長すぎる音は、収まる周波数まで下げる
            rows[-1] = self._row(s, min(self._longest(s), self.max_rate / s.rate if self.max_rate else 1), 1.0)
        return rows

    @staticmethod
    def _longest(s):
        return min((awm.MAX_SAMPLES - 2 * MIN_LOOP - 2) / len(s.pcm), 1)

    def allocate(self, weight, limit):
        """weight は {音: 使用量}。合計が limit バイト（0 なら無制限）に収まる範囲で、重みつきの損失の和が
        最も小さくなる候補を選び、({音: 倍率}, バイト数, 損失の平均) を返す。収まらなければ None"""
        if not weight:
            return {}, 0, 0.0
        for s in weight:
            if s not in self.rows:
                self.rows[s] = self._choices(s)
        rows = np.array([self.rows[s] for s in weight])
        w = np.array(list(weight.values())) ** 0.5
        # 損失は 2 乗で数える。1 乗の和を小さくすると、長い音だけが極端に低い周波数を引き受ける
        cost, line = w[:, None] * rows[:, :, 2] ** 2, np.arange(len(rows))

        def pick(price):
            i = (cost + price * rows[:, :, 1]).argmin(1)
            return i, rows[line, i, 1].sum()
        # 値段が 0 なら、損失が同じ候補のうち最も高い周波数が選ばれる。枠に余裕があれば元の周波数のまま残る
        best, size = pick(0)
        if limit and size > limit:
            low, high = 1e-12, 1.0
            best, size = pick(high)
            if size > limit:
                return None
            while high / low > 1.001:
                mid = (low * high) ** 0.5
                got = pick(mid)
                if got[1] > limit:
                    low = mid
                else:
                    high, (best, size) = mid, got
        loss = (w * rows[line, best, 2]).sum() / w.sum()
        return dict(zip(weight, rows[line, best, 0].tolist())), int(size), float(loss)
