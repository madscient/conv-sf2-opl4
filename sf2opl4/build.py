"""SF2 のプリセットを、AWM の波形・ゾーン・音色の並び（Bank）に組み直す。

ゾーンの選び方は「重ねの段 × ノート × ベロシティ」の升目に書いてから扱う。SF2 のゾーンは自由に重なり合うが、
AWM を鳴らす側は 1 つの段から高々 1 つのゾーンを選ぶ。升目にすれば、段の割り当ても間引きも升の書き換えで済む。
"""
import math
from dataclasses import dataclass, field

import numpy as np

from . import awm, envelope, sf2
from .resample import loss_curve, resample

DRUM_BANK = 128
MAX_LAYERS = 8
# 短いループを飛び越す速さで読むと、波形の外を読む。読み出しの倍率は 64 倍（6 オクターブ上）まで保証する
MIN_LOOP = 64
RATE_FRACTIONS = [2 ** (-i / 4) for i in range(13)]
MIN_RATE = 6000
SINGLE_VELOCITY = 100
# FITOM_X と ALSA は、補正の後の Total Level から常に 8 を引く。それを見込んで足しておく
VOLUME_BOOST = 8


class BuildError(Exception):
    pass


@dataclass
class Options:
    bits: int = 12
    wave_limit: int = 512
    capacity: int = 0           # 像の全体のバイト数
    overhead: object = None     # (音色の数, ゾーンの数, 波形の数) → 波形データ以外のバイト数
    max_rate: int = 0
    max_layers: int = 0
    single_velocity: bool = False
    fit: bool = False
    attenuation_scale: float = 0.4


@dataclass(eq=False)
class Source:
    """波形データ 1 本ぶんの元になる音。(サンプル, 範囲, ループ) が同じゾーンの間で共有する"""
    name: str
    pcm: np.ndarray
    loop: int
    rate: float
    root: int
    db: float = 0.0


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

    @property
    def drum(self):
        return self.bank == DRUM_BANK


@dataclass(eq=False)
class Wave:
    source: Source
    env: envelope.Envelope
    regs: bytes = b''


@dataclass(eq=False)
class Data:
    """符号化を済ませた波形データ"""
    pcm: np.ndarray
    loop: int
    rate: float
    gain_steps: int         # 波形を大きくした量（TL の段数）
    looped: bool
    encoded: bytes = b''


@dataclass
class ZoneRecord:
    layer: int
    key: tuple
    vel: tuple
    wave: int
    pitch_offset: int
    key_scaling: int
    tone_attenuate: int
    volume_factor: int
    pan: int
    exclusive: int


@dataclass
class ProgramRecord:
    bank: int
    prog: int
    name: str
    zones: list


@dataclass
class Bank:
    programs: list
    waves: list
    data: dict
    bits: int
    report: list = field(default_factory=list)


# ---- SF2 のゾーンを読み替える ----

def _panpot(pan):
    """SF2 の定位（-500〜500）を、左右の音量差が最も近い AWM の定位（1 段 3dB、7 は片側だけ）にする"""
    side = min(abs(pan), 500) / 500
    if side > 0.99:
        return 7 if pan > 0 else -7
    steps = min(round(20 * math.log10(math.tan(math.pi / 4 * (1 + side))) / 3), 7)
    return steps if pan > 0 else -steps


class _Reader:
    def __init__(self, font, options):
        self.font, self.options = font, options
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
        spans = [self._span(z)] + ([self._span(partner)] if partner else [])
        key = tuple((s[0], s[1], s[2]) for s in spans)
        if key not in self.sources:
            pcm = [self.font.pcm[a:b].astype(float) for a, b, _ in spans]
            name = z.sample.name
            s = Source(name, sum(pcm) / len(pcm), spans[0][2], z.sample.rate or 44100, z.sample.root)
            head = s.pcm[:int(s.rate)]
            s.db = 10 * math.log10(max((head ** 2).mean(), 1e-3)) if len(head) else -60
            self.sources[key] = s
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
            attenuation=max(g(sf2.ATTENUATION), 0) / 10 * self.options.attenuation_scale,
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


# ---- 間引き ----

def _limit_layers(presets, n):
    """n 段より上の重ねを捨て、捨てたぶんの音量（パワーの和）を残る段に足す"""
    for p in presets:
        if len(p.grid) <= n:
            continue
        power = np.array([10 ** ((z.source.db - z.attenuation) / 10) for z in p.zones] + [0.0])[p.grid]
        kept = power[:n].sum(0)
        boost = 10 * np.log10(power.sum(0) / np.where(kept > 0, kept, 1) + 1e-9)
        p.grid = p.grid[:n]
        for i in np.unique(p.grid[p.grid >= 0]):
            p.zones[i].attenuation -= max(boost[(p.grid == i).any(0)].mean(), 0)


def _single_velocity(presets):
    """全部のベロシティを、代表のベロシティ（無ければ最も近いもの）のゾーンにする"""
    near = sorted(range(128), key=lambda v: (abs(v - SINGLE_VELOCITY), -v))
    for p in presets:
        g = p.grid[:, :, near]
        first = (g >= 0).argmax(2)
        chosen = np.take_along_axis(g, first[:, :, None], 2)
        p.grid = np.broadcast_to(chosen, p.grid.shape).copy()


class _Waves:
    """ゾーンと波形ヘッダ（音 × エンベロープ）の対応"""

    def __init__(self, presets):
        self.presets = presets
        self.of = {}            # ZoneInfo → Wave
        self.refresh()

    def refresh(self):
        """使われているゾーンを数え直す。使用量は鳴る升の数で、1 段目を重く見る"""
        table, self.weight = {}, {}
        for p in self.presets:
            for layer, g in enumerate(p.grid):
                index, cells = np.unique(g[g >= 0], return_counts=True)
                for i, c in zip(index, cells):
                    z = p.zones[i]
                    w = self.of.get(z)
                    if w is None:
                        w = table.get((z.source, z.env)) or Wave(z.source, z.env)
                        table[z.source, z.env] = self.of[z] = w
                    self.weight[w] = self.weight.get(w, 0) + c / 128 / (1 + layer)

    @property
    def count(self):
        return len(self.weight)

    def by_source(self):
        out = {}
        for w in self.weight:
            out.setdefault(w.source, []).append(w)
        return out

    def merge_same_registers(self):
        """レジスタの値にすると同じになるエンベロープをまとめる"""
        seen, swap = {}, {}
        for w in self.weight:
            key = w.source, _signature(w.env)
            swap[w] = seen.setdefault(key, w)
        self._apply(swap)

    def merge(self, a, b):
        self._apply({a: b})

    def _apply(self, swap):
        def last(w):
            while swap.get(w, w) is not w:
                w = swap[w]
            return w
        self.of = {z: last(w) for z, w in self.of.items()}
        self.refresh()


def _signature(e):
    return envelope.registers(e, [60], lambda k: awm.PITCH_NATIVE)


# エンベロープの違い 1（時間で 2 倍、または高さで 6dB の違い）を、音の代用で何半音ずれるのと同じに見るか
ENVELOPE_COST = 3


def _drop_plan(source, users):
    """音を 1 つ消し、同じ音色の隣の鍵域の音で代用する案。(値段, [(プリセット, 段, 升のマスク, 書き換え後の升)])

    値段は、読み出しの倍率が元の音からどれだけ離れるか（半音）× 鳴るノートの数。
    打楽器のセットでは隣のノートが別の楽器なので代用せず、None を返す。代わりの音が無いときも None。
    """
    cost, edits = 0.0, []
    key = np.arange(128)[:, None]
    for p in users:
        mine = np.array([z.source is source for z in p.zones])
        for layer, g in enumerate(p.grid):
            mask = (g >= 0) & mine[g]
            if not mask.any():
                continue
            if p.drum:
                return None
            keep = (g >= 0) & ~mask
            below = np.maximum.accumulate(np.where(keep, key, -1000), 0)
            above = np.minimum.accumulate(np.where(keep, key, 1000)[::-1], 0)[::-1]
            near = np.where(key - below <= above - key, below, above)
            if ((near[mask] < 0) | (near[mask] > 127)).any():
                return None
            new = np.take_along_axis(g, np.clip(near, 0, 127), 0)
            tune = np.array([z.tune / 128 for z in p.zones])
            scale = np.array([z.scale / 100 for z in p.zones])
            shift = [np.abs(tune[i] + (key - 60) * scale[i]) for i in (new, g)]
            cost += (np.clip(shift[0] - shift[1], 0, None) + 1)[mask].sum() / 128 / (1 + layer)
            edits.append((p, layer, mask, new))
    return cost, edits


def _reduce(waves, options, quality_ok):
    """波形の数と音質の両方が枠に入るまで、値段の安い順に、音の代用かエンベロープの統合を続ける"""
    users = {}
    for p in waves.presets:
        for z in p.zones:
            users.setdefault(z.source, set()).add(p)

    def best_merge(ws):
        return min(((envelope.distance(a.env, b.env) * waves.weight[a] * ENVELOPE_COST, i, j, a, b)
                    for i, a in enumerate(ws) for j, b in enumerate(ws)
                    if a is not b and waves.weight[a] <= waves.weight[b]), key=lambda x: x[:3], default=None)

    table = waves.by_source()
    drops = {s: _drop_plan(s, users[s]) for s in table}
    merges = {s: best_merge(ws) for s, ws in table.items()}
    dropped = merged = 0
    while True:
        over = waves.count > options.wave_limit
        if not over and quality_ok():
            break
        drop = min(((v[0], i, s) for i, (s, v) in enumerate(drops.items()) if v), default=None)
        merge = min(((v[0], i, s) for i, (s, v) in enumerate(merges.items()) if v), default=None) if over else None
        if drop is None and merge is None:
            break
        if merge and (drop is None or merge[0] <= drop[0]):
            s = merge[2]
            waves.merge(*merges[s][3:])
            merges[s] = best_merge(waves.by_source()[s])
            merged += 1
            continue
        source, touched = drop[2], set()
        for p, layer, mask, new in drops.pop(source)[1]:
            p.grid[layer][mask] = new[mask]
            touched.add(p)
        waves.refresh()
        dropped += 1
        table = waves.by_source()
        drops = {s: _drop_plan(s, users[s]) if users[s] & touched else drops[s] for s in table}
        merges = {s: best_merge(table[s]) if users[s] & touched else merges[s] for s in table}
    return dropped, merged


# ---- 標本化周波数の割り当て ----

class _Rates:
    """音ごとに、標本化周波数の候補と、そのときのバイト数と失う聞こえの割合"""

    def __init__(self, options):
        self.options = options
        self.cache = {}

    def _choices(self, s):
        """[(倍率, バイト数の上限, 損失)]。どの音も候補の数を揃え、使えない候補の損失は無限大にする"""
        o, slack = self.options, 2 * MIN_LOOP + 2
        n = len(s.pcm)
        loss = loss_curve(s.pcm, s.rate, RATE_FRACTIONS)
        rows = []
        for f, x in zip(RATE_FRACTIONS, loss):
            count = math.ceil(n * f) + slack
            usable = count <= awm.MAX_SAMPLES and (not o.max_rate or s.rate * f <= o.max_rate * 1.001)
            if s.rate * f < MIN_RATE and any(math.isfinite(r[2]) for r in rows):
                usable = False
            rows.append((f, awm.data_size(o.bits, count), float(x) if usable else math.inf))
        if not any(math.isfinite(r[2]) for r in rows):
            # 最も低い候補でも長すぎる音は、収まる周波数まで下げる
            f = min((awm.MAX_SAMPLES - slack) / n, o.max_rate / s.rate if o.max_rate else 1)
            rows[-1] = f, awm.data_size(o.bits, math.ceil(n * f) + slack), 1.0
        return rows

    def allocate(self, weight, limit):
        """weight は {音: 使用量}。合計が limit バイト（0 なら無制限）に収まる範囲で、重みつきの損失の和が
        最も小さくなる候補を選び、({音: 倍率}, バイト数, 損失の平均) を返す。収まらなければ None"""
        for s in weight:
            if s not in self.cache:
                self.cache[s] = self._choices(s)
        rows = np.array([self.cache[s] for s in weight])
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
        return dict(zip(weight, rows[line, best, 0])), int(size), float(loss)


# 聞こえの大きさのうち、標本化周波数を下げて失ってよい割合の平均。これを超えるなら波形の種類を減らす
FIT_LOSS = 0.12


def build(font, presets, options):
    reader = _Reader(font, options)
    grids = [reader.preset(p) for p in presets]
    empty = [g for g in grids if (g.grid < 0).all()]
    grids = [g for g in grids if g not in empty]
    if not grids:
        raise BuildError('変換できる音色が無い')
    report = [f'鳴るゾーンが無いので飛ばした音色: {g.bank}:{g.prog} {g.name}' for g in empty]
    report += [f'{k}: {v}' for k, v in reader.counts.items()]

    if options.max_layers:
        _limit_layers(grids, options.max_layers)
    if options.single_velocity:
        _single_velocity(grids)
    waves, rates = _Waves(grids), _Rates(options)
    waves.merge_same_registers()

    def data_limit():
        if not options.capacity:
            return 0
        zones = sum(len(_rectangles(layer)) for p in grids for layer in p.grid)
        return max(options.capacity - options.overhead(len(grids), zones, min(waves.count, options.wave_limit)), 1)

    def weights():
        out = {}
        for w, x in waves.weight.items():
            out[w.source] = out.get(w.source, 0) + x
        return out

    def natural():
        return rates.allocate(weights(), 0)[1]

    def state():
        return f'波形 {waves.count}、音 {len(waves.by_source())}、{natural() / 1024:.0f} KiB'

    limit = data_limit()
    frame = f'枠は波形 {options.wave_limit}' + (f'、{limit / 1024:.0f} KiB' if limit else '')
    if waves.count > options.wave_limit or limit and natural() > limit:
        report.append(f'そのままの大きさ: {state()}（{frame}）')
        if not options.fit:
            raise BuildError(
                f'像に収まらない: {state()}。{frame}。\n'
                '--fit で自動的に減らすか、--presets・--max-layers・--single-velocity・--max-rate・--bits で減らす。')

        def quality_ok():
            got = rates.allocate(weights(), limit)
            return got is not None and got[2] <= FIT_LOSS

        def fits():
            return waves.count <= options.wave_limit and quality_ok()
        for label, n in (('重ねを 2 段まで', 2), ('重ねを 1 段だけ', 1)):
            if not fits() and max(len(g.grid) for g in grids) > n:
                _limit_layers(grids, n)
                waves.refresh()
                report.append(f'{label}にした → {state()}')
        if not fits():
            _single_velocity(grids)
            waves.refresh()
            report.append(f'ベロシティによる切り替えをやめ、ベロシティ {SINGLE_VELOCITY} のゾーンに揃えた → {state()}')
        dropped, merged = _reduce(waves, options, quality_ok)
        if dropped or merged:
            report.append(f'{dropped} 種の音を隣の鍵域の音で代用し、同じ音で違うエンベロープを {merged} 組まとめた → {state()}')
        limit = data_limit()
        if waves.count > options.wave_limit or rates.allocate(weights(), limit) is None:
            raise BuildError(f'--fit で減らしても収まらない: {state()}。{frame}。--presets で音色を減らす。')

    fractions, _, loss = rates.allocate(weights(), limit)
    lowered = sum(f < 1 for f in fractions.values())
    if lowered:
        report.append(f'{len(fractions)} 種の音のうち {lowered} 種の標本化周波数を下げた'
                      f'（失う聞こえの割合の平均 {loss * 100:.1f}%）')
    data = {s: _data(s, f, options.bits) for s, f in fractions.items()}
    return _finish(grids, waves, data, options, report)


def _data(source, fraction, bits):
    looped = source.loop is not None
    pcm, loop, ratio = resample(source.pcm, source.loop, fraction, MIN_LOOP)
    if not looped:
        # チップは必ずループする。鳴り終わった後に回り続けるための無音を足す
        loop = len(pcm)
        pcm = np.concatenate([pcm, np.zeros(MIN_LOOP)])
    if len(pcm) > awm.MAX_SAMPLES:
        raise BuildError(f'波形 {source.name} が {len(pcm)} サンプルになり、上限を超えた')
    peak = np.abs(pcm).max()
    room = 32767 - (1 << (16 - bits)) / 2
    steps = math.floor(20 * math.log10(room / peak) / awm.TL_DB) if peak > 0 else 0
    # 静かすぎる波形を持ち上げすぎると、下げ戻す TL の幅が足りなくなる
    steps = min(steps, 64)
    pcm = pcm * 10 ** (steps * awm.TL_DB / 20)
    return Data(pcm, loop, source.rate * ratio, steps, looped, awm.encode(pcm, bits))


def _rectangles(g):
    """[ノート][ベロシティ] の升目を、(ノートの範囲, ベロシティの範囲, 値) の長方形に分ける"""
    out, open_, before = [], [], None
    for key in range(129):
        runs = None
        if key < 128:
            row = g[key]
            cuts = np.flatnonzero(np.diff(row)) + 1
            runs = [(int(a), int(b) - 1, int(row[a])) for a, b in zip([0, *cuts], [*cuts, 128]) if row[a] >= 0]
        if runs != before:
            out += [((first, key - 1), (a, b), i) for first, (a, b, i) in open_]
            open_ = [(key, r) for r in runs or []]
            before = runs
    return out


def _finish(grids, waves, data, options, report):
    order = sorted(waves.weight, key=lambda w: (w.source.name, w.source.root, -waves.weight[w]))
    number = {w: i for i, w in enumerate(order)}
    keys = {w: [] for w in order}
    programs, clipped = [], 0
    for p in grids:
        values, index = [], {}
        for z in p.zones:
            if z not in waves.of or waves.of[z] not in number:
                index[z] = -1
                continue
            d = data[z.source]
            level = round(z.attenuation / awm.TL_DB) + d.gain_steps + VOLUME_BOOST
            v = (number[waves.of[z]], round(awm.pitch_of_rate(d.rate) - 60 * 128 + z.tune), z.scale,
                 level, z.pan, z.exclusive)
            if v not in values:
                values.append(v)
            index[z] = values.index(v)
        # 鳴らし方が同じゾーンは同じ番号にして、長方形をつなげる
        same = np.array([index[z] for z in p.zones] + [-1])
        records = []
        for layer, g in enumerate(p.grid):
            for key, vel, i in _rectangles(same[g]):
                wave, offset, scale, level, pan, exclusive = values[i]
                clipped += level > 127
                records.append(ZoneRecord(layer, key, vel, wave, offset, scale, min(max(level, 0), 127), 254,
                                          pan, exclusive))
                keys[order[wave]] += [(k, offset, scale) for k in {key[0], (key[0] + key[1]) // 2, key[1]}]
        records.sort(key=lambda r: (r.layer, r.key, r.vel))
        programs.append(ProgramRecord(p.bank, p.prog, p.name, records))
    if clipped:
        report.append(f'減衰が TL の幅を超えたので、127 で止めたゾーン: {clipped}')
    for w in order:
        at = keys[w]
        # 鍵域が広いとノートごとの当てはめに時間がかかるので、代表の 9 点だけで合わせる
        at = [at[i] for i in np.unique(np.linspace(0, len(at) - 1, 9).astype(int))]
        pitch = {k: (k - 60) * 128 * s / 100 + 60 * 128 + o for k, o, s in at}
        w.regs = envelope.registers(w.env, list(pitch), pitch.__getitem__)
    return Bank(programs, order, data, options.bits, report)
