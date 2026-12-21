"""SF2 のゾーンを読み替え、「重ねの段 × ノート × ベロシティ」の升目にする。

SF2 のゾーンは自由に重なり合うが、AWM を鳴らす側は 1 つの段から高々 1 つのゾーンを選ぶ。升目にすれば、
段の割り当ても間引きも升の書き換えで済む。
"""
import math
from dataclasses import dataclass

import numpy as np

from . import envelope, sf2
from .edit import NO_EDIT, shape

DRUM_BANK = 128
MAX_LAYERS = 8


@dataclass(eq=False)
class Source:
    """波形データ 1 本ぶんの元になる音。(サンプル, 範囲, ループ) が同じゾーンの間で共有する"""
    id: str                 # プロジェクトファイルで波形を指す名前。SF2 の中の位置から作る
    name: str
    full: np.ndarray        # サンプルの終わりまで。ループの終わりより後ろも含む
    original: tuple         # SF2 に書かれた (終わり, ループの始まりか None)
    rate: float
    root: int
    edit: object
    pcm: np.ndarray = None  # 手動の指定を反映した、終わり（ループの終わり）までの波形
    loop: int = None
    db: float = 0.0

    def __post_init__(self):
        self.pcm, self.loop = shape(self.full, *self.original, self.edit)
        # 重ねの順はこの値で決まる。手動の指定で順が入れ替わらないように、SF2 のままの範囲で測る
        head = self.full[:min(int(self.rate), self.original[0])]
        self.db = 10 * math.log10(max((head ** 2).mean(), 1e-3)) if len(head) else -60


@dataclass(eq=False)
class ZoneInfo:
    source: Source
    env: envelope.Envelope
    tune: float             # 1/128 半音。標本化周波数のぶんを除いた pitch_offset
    scale: int
    attenuation: float      # dB
    pan: int
    exclusive: int
    part: int


@dataclass(eq=False)
class PresetGrid:
    bank: int
    prog: int
    name: str
    zones: list
    grid: np.ndarray        # [段][ノート][ベロシティ] → zones の添字、無ければ -1
    original: np.ndarray = None     # 間引く前の grid

    def __post_init__(self):
        if self.original is None:
            self.original = self.grid

    @property
    def drum(self):
        return self.bank == DRUM_BANK


def _panpot(pan):
    """SF2 の定位（-500〜500）を、左右の音量差が最も近い AWM の定位（1 段 3dB、7 は片側だけ）にする"""
    side = min(abs(pan), 500) / 500
    if side > 0.99:
        return 7 if pan > 0 else -7
    steps = min(round(20 * math.log10(math.tan(math.pi / 4 * (1 + side))) / 3), 7)
    return steps if pan > 0 else -steps


class Reader:
    def __init__(self, font, attenuation_scale, edits):
        """edits は {Source.id: edit.WaveEdit}"""
        self.font, self.attenuation_scale, self.edits = font, attenuation_scale, edits
        self.sources = {}
        self.counts = {}

    def count(self, what):
        self.counts[what] = self.counts.get(what, 0) + 1

    def _span(self, z):
        s, g = z.sample, z.g
        looped = bool(g(sf2.SAMPLE_MODES) & 1)
        start = s.start + g(sf2.START_OFS) + 32768 * g(sf2.START_COARSE)
        end = s.end + g(sf2.END_OFS) + 32768 * g(sf2.END_COARSE)
        a = s.loop_start + g(sf2.LOOPSTART_OFS) + 32768 * g(sf2.LOOPSTART_COARSE)
        b = s.loop_end + g(sf2.LOOPEND_OFS) + 32768 * g(sf2.LOOPEND_COARSE)
        limit = len(self.font.pcm)
        start, end, b = max(start, 0), min(end, limit), min(b, limit)
        if looped and start <= a < b:
            return start, b, a - start
        if looped:
            self.count('ループの範囲が壊れているので、ループなしとして扱ったゾーン')
        return start, end, None

    def source(self, z, partner=None):
        spans = [(self._span(q), max(q.sample.end, self._span(q)[1])) for q in ([z, partner] if partner else [z])]
        key = '+'.join(f'{a}-{b}' + ('' if loop is None else f'-{loop}') for (a, b, loop), _ in spans)
        if key not in self.sources:
            (a, b, loop), _ = spans[0]
            size = min(last - first for (first, *_), last in spans)
            pcm = [self.font.pcm[first:first + size].astype(float) for (first, *_), _ in spans]
            self.sources[key] = Source(key, z.sample.name, sum(pcm) / len(pcm), (b - a, loop), z.sample.rate or 44100,
                                       z.sample.root, self.edits.get(key, NO_EDIT))
        return self.sources[key]

    def preset(self, p):
        zones, used, same = [], set(), {}
        for i, z in enumerate(p.zones):
            s = z.sample
            if i in used or s.type & sf2.SAMPLE_ROM:
                if s.type & sf2.SAMPLE_ROM:
                    self.count('ROM のサンプルを指すので飛ばしたゾーン')
                continue
            a, b, _ = self._span(z)
            if b - a < 2:
                self.count('空のサンプルを指すので飛ばしたゾーン')
                continue
            partner = self._partner(p.zones, i, used)
            if partner is not None:
                used.add(partner)
                self.count('左右の組を 1 つに混ぜたゾーン')
            info = self._info(z, self.source(z, None if partner is None else p.zones[partner]), partner is not None)
            key = (z.key, z.vel, info.source, info.env, info.tune, info.scale, info.pan, info.attenuation)
            if key in same:
                # 同じゾーンを重ねて音量を稼ぐ作り。波形が揃って足されるので、1 つにして振幅を個数倍にする
                same[key].append(info)
                same[key][0].attenuation = info.attenuation - 20 * math.log10(len(same[key]))
                self.count('まったく同じゾーンの重ねを 1 つにまとめたゾーン')
                continue
            same[key] = [info]
            zones.append((z, info))
        return self._grid(p, zones)

    def _partner(self, zones, i, used):
        """ステレオの片割れのゾーン。長さやループが揃わない組は混ぜるとループが壊れるので、組にしない"""
        z = zones[i]
        if z.sample.type & 0x7FFF not in (sf2.SAMPLE_LEFT, sf2.SAMPLE_RIGHT):
            return None
        for j in range(i + 1, len(zones)):
            o = zones[j]
            if (j not in used and o.sample.index == z.sample.link and o.sample.link == z.sample.index
                    and o.key == z.key and o.vel == z.vel and o.sample.rate == z.sample.rate):
                (a, b, la), (c, d, lc) = self._span(z), self._span(o)
                if b - a == d - c and la == lc:
                    return j
                self.count('左右で長さかループが違うので、混ぜずに重ねとして残した組')
        return None

    def _info(self, z, source, stereo):
        g = z.g
        root = g(sf2.ROOT_KEY)
        root = root if 0 <= root <= 127 else (z.sample.root if z.sample.root <= 127 else 60)
        scale = max(g(sf2.SCALE_TUNING), 0)
        # 音程のエンベロープは AWM に無い。鳴り続ける間に落ち着く先の音程だけを足す
        steady = z.gen.get(sf2.MODENV_PITCH, 0) * (1 - min(max(z.gen.get(29, 0), 0), 1000) / 1000)
        cents = g(sf2.FINE_TUNE) + z.sample.correction + steady + 100 * g(sf2.COARSE_TUNE)
        if envelope.ignored_lfo(z):
            self.count('遅れて掛かるか浅すぎるため、LFO を写さなかったゾーン')
        if g(sf2.FILTER_FC) < 13500 or z.gen.get(11, 0) or z.gen.get(10, 0):
            self.count('フィルタを無視したゾーン')
        if g(sf2.KEYNUM) >= 0:
            self.count('ノートの固定（keynum）を音程にだけ反映したゾーン')
            cents += (g(sf2.KEYNUM) - root) * scale
            scale, root = 0, 60
        return ZoneInfo(
            source=source, env=envelope.from_zone(z), scale=scale,
            tune=128 * ((60 - root) * scale + cents) / 100,
            attenuation=max(g(sf2.ATTENUATION), 0) / 10 * self.attenuation_scale,
            pan=0 if stereo else _panpot(g(sf2.PAN)),
            exclusive=g(sf2.EXCLUSIVE) & 0xFF, part=z.part)

    def _grid(self, p, zones):
        """同じ升に重なるゾーンを、大きく鳴る部品（プリセットのゾーン）から順に段へ割り当てる"""
        parts = {}
        for z, info in zones:
            parts.setdefault(info.part, []).append(info.source.db - info.attenuation)
        loud = {k: sum(v) / len(v) for k, v in parts.items()}
        order = sorted(range(len(zones)), key=lambda i: (-loud[zones[i][1].part], i))
        grid = np.full((MAX_LAYERS, 128, 128), -1, np.int32)
        depth = np.zeros((128, 128), np.int32)
        for i in order:
            z = zones[i][0]
            box = np.s_[z.key[0]:min(z.key[1], 127) + 1, z.vel[0]:min(z.vel[1], 127) + 1]
            d = depth[box]
            for layer in range(MAX_LAYERS):
                grid[layer][box][d == layer] = i
            depth[box] = d + 1
        if depth.max() > MAX_LAYERS:
            self.count(f'重ねが {MAX_LAYERS} 段を超えたので、超えたぶんを捨てたプリセット')
        return PresetGrid(p.bank, p.prog, p.name, [info for _, info in zones], grid)
