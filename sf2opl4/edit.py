"""波形ごとの手動の指定と、ループの編集。位置はどれも、SF2 のサンプルの始まりから数えたサンプル数。"""
import math
from dataclasses import asdict, dataclass

import numpy as np


@dataclass(frozen=True)
class WaveEdit:
    rate: float = 0             # 変換後の標本化周波数（Hz）。0 なら自動
    loop: tuple = None          # (始まり, 終わり)。None なら SF2 のまま
    one_shot: bool = False      # ループさせない
    end: int = 0                # ループさせないときの終わり。0 なら SF2 のまま
    crossfade: int = 0          # ループの終わりを、ループの始まりの直前の音へ混ぜていく長さ
    keep: bool = False          # 間引きの対象にしない
    drop: bool = False          # 使わない（隣の鍵域の音で代用する）

    def to_json(self):
        """既定と違う項目だけの辞書"""
        return {k: list(v) if isinstance(v, tuple) else v for k, v in asdict(self).items() if v != getattr(NO_EDIT, k)}

    @classmethod
    def from_json(cls, d):
        known = {k: tuple(v) if k == 'loop' and v else v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)


NO_EDIT = WaveEdit()
MIN_LENGTH = 2


def shape(full, end, loop, edit):
    """手動の指定を反映した (波形, ループの始まりか None)"""
    if edit.one_shot:
        return full[:min(max(edit.end or end, MIN_LENGTH), len(full))], None
    if edit.loop:
        loop, end = edit.loop
        end = min(max(end, MIN_LENGTH), len(full))
        loop = min(max(loop, 0), end - 1)
    if loop is None:
        return full[:end], None
    return crossfade(full[:end], loop, edit.crossfade), loop


def crossfade(pcm, loop, length):
    """ループの終わりの length サンプルを、ループの始まりの直前の length サンプルへ、少しずつ入れ替える"""
    n = min(length, loop, len(pcm) - loop)
    if n < 2:
        return pcm
    a, b = pcm[-n:], pcm[loop - n:loop]
    w = np.arange(1, n + 1) / n
    # 2 つの音の似方で、混ぜたときの音量の落ち方が変わる。似ていなければパワーで、似ていれば振幅で釣り合わせる
    power = math.sqrt((a ** 2).sum() * (b ** 2).sum())
    alike = min(max((a * b).sum() / power, 0), 1) if power else 1
    mixed = (a * (1 - w) + b * w) / np.sqrt(w ** 2 + (1 - w) ** 2 + 2 * w * (1 - w) * alike)
    return np.concatenate([pcm[:-n], mixed])


def seam_error(pcm, loop, end, window):
    """継ぎ目の合わなさ（0 が完全に一致、1 が無関係）。ループの始まりと終わりの前後 window サンプルを比べる"""
    n = min(window, loop, len(pcm) - end)
    before = min(window, loop, end - loop)
    a = pcm[loop - before:loop + max(n, 0)]
    b = pcm[end - before:end + max(n, 0)]
    power = (a ** 2).sum() + (b ** 2).sum()
    return float(((a - b) ** 2).sum() / power) if power else 0.0


def find_loop(pcm, rate, loop, end, search=0.02, window=0.01, shortest=0):
    """終わりを動かさずに、始まりを ±search 秒の範囲でずらして、継ぎ目が最もよく合う位置を探す

    似た位置が並ぶ持続音では、差が僅かなら今の位置に近い方を選ぶ。返すのは (始まり, 継ぎ目の合わなさ)
    """
    w = max(int(window * rate), 16)
    reach = max(int(search * rate), 16)
    lo, hi = max(loop - reach, w), min(loop + reach, end - max(shortest, w))
    if hi <= lo:
        return loop, seam_error(pcm, loop, end, w)
    # 終わりの直前の w サンプルと、始まりの候補の直前の w サンプルを比べる
    b = pcm[end - w:end]
    x = pcm[lo - w:hi]
    cross = np.correlate(x, b, 'valid')
    energy = np.concatenate([[0], np.cumsum(x ** 2)])
    energy = energy[w:] - energy[:-w]
    cost = 1 - 2 * cross / np.maximum(energy + (b ** 2).sum(), 1e-9)
    at = np.arange(lo, lo + len(cost))
    best = int(np.argmin(cost + 0.002 * np.abs(at - loop) / reach))
    return int(at[best]), float(max(cost[best], 0))
