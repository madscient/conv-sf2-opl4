"""SF2 のプリセットを、AWM の波形・ゾーン・音色の並びに組み直す。

plan() が、どの音をどの標本化周波数で入れるかまでを決めて Plan を返す。波形はまだ作らないので、大きさや音色の
割り当てを見るだけなら速い。Plan.bank() が波形を作って符号化する。
"""
import math
from dataclasses import dataclass, field, replace

import numpy as np

from . import awm, envelope
from .edit import WaveEdit
from .rates import MIN_LOOP, Rates
from .reduce import SINGLE_VELOCITY, Waves, drop_by_hand, limit_layers, reduce, single_velocity
from .resample import geometry, resample
from .zones import Reader

# FITOM_X と ALSA は、補正の後の Total Level から常に 8 を引く。それを見込んで足しておく
VOLUME_BOOST = 8
# 聞こえの大きさのうち、標本化周波数を下げて失ってよい割合の平均。これを超えるなら波形の種類を減らす
FIT_LOSS = 0.12


class BuildError(Exception):
    pass


@dataclass
class Options:
    bits: int = 12
    wave_limit: int = 512
    capacity: int = 0           # 像の全体のバイト数
    # (音色の (バンク, 番号) の列, ゾーンの数, 波形の数) → 波形データ以外のバイト数。計画の使い回しの鍵に入るので、
    # 同じ計算には等しい値を渡す
    overhead: object = None
    max_rate: int = 0
    max_layers: int = 0
    single_velocity: bool = False
    fit: bool = False
    attenuation_scale: float = 0.4


@dataclass(eq=False)
class Data:
    """符号化を済ませた波形データ"""
    length: int             # サンプル数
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
    rom: bool = False       # 純正 ROM の音色。ゾーンの波形番号は ROM の番号


@dataclass(eq=False)
class WaveRecord:
    source: object
    regs: bytes


@dataclass
class Bank:
    programs: list
    waves: list
    data: dict
    bits: int
    report: list = field(default_factory=list)


class Plan:
    """どの音をどう入れるかの決定。data() と bank() を呼ぶまで、波形は作らない"""

    def __init__(self, options, grids, waves, sources, fractions, size, limit, loss, report, cache):
        self.options, self.grids, self.waves = options, grids, waves
        self.sources = sources          # {Source.id: Source}。間引かれた音も含む
        self.fractions = fractions      # 使う音だけの {Source: 標本化周波数の倍率}
        self.size, self.limit = size, limit     # 波形データのバイト数と、その枠（0 なら無制限）
        self.loss, self.report = loss, report
        self.order = sorted(waves.weight, key=lambda w: (w.source.name, w.source.root, -waves.weight[w]))
        self.number = {w: i for i, w in enumerate(self.order)}
        self._cache, self._regs, self._records = cache, {}, None

    @property
    def fits(self):
        return len(self.order) <= self.options.wave_limit and (not self.limit or self.size <= self.limit)

    def rate(self, source):
        g = geometry(len(source.pcm), source.loop, self.fractions[source], MIN_LOOP)
        return source.rate * g.ratio

    def offset(self, zone):
        """pitch_offset の値"""
        return round(awm.pitch_of_rate(self.rate(zone.source)) - 60 * 128 + zone.tune)

    def data(self, source):
        return encoded(source, self.fractions[source], self.options.bits, self._cache)

    def _layout(self):
        """[(PresetGrid, [(段, ノートの範囲, ベロシティの範囲, 鳴らし方)])]。鳴らし方は (波形, 音程, 追従, 減衰, 定位, 排他)"""
        if self._records is None:
            self._records = []
            offsets = {s: awm.pitch_of_rate(self.rate(s)) - 60 * 128 for s in self.fractions}
            for p in self.grids:
                values, index = {}, []
                for z in p.zones:
                    w = self.waves.of.get(z)
                    if w not in self.number:
                        index.append(-1)
                        continue
                    v = (self.number[w], round(offsets[z.source] + z.tune), z.scale, round(z.attenuation / awm.TL_DB),
                         z.pan, z.exclusive)
                    index.append(values.setdefault(v, len(values)))
                # 鳴らし方が同じゾーンは同じ番号にして、長方形をつなげる
                same, values = np.array(index + [-1]), list(values)
                self._records.append((p, [(layer, key, vel, values[i]) for layer, g in enumerate(p.grid)
                                          for key, vel, i in rectangles(same[g])]))
        return self._records

    def registers(self, number):
        """波形ヘッダに書く、エンベロープと LFO のレジスタの値"""
        if not self._regs:
            keys = [[] for _ in self.order]
            for _, records in self._layout():
                for _, key, _, (wave, offset, scale, *_) in records:
                    keys[wave] += [(k, offset, scale) for k in {key[0], (key[0] + key[1]) // 2, key[1]}]
            self._regs = dict(enumerate(keys))
        if not isinstance(self._regs[number], bytes):
            at = self._regs[number]
            # 鍵域が広いとノートごとの当てはめに時間がかかるので、代表の 9 点だけで合わせる
            at = [at[i] for i in np.unique(np.linspace(0, len(at) - 1, 9).astype(int))]
            pitch = {k: (k - 60) * 128 * s / 100 + 60 * 128 + o for k, o, s in at}
            self._regs[number] = envelope.registers(self.order[number].env, list(pitch), pitch.__getitem__)
        return self._regs[number]

    def zones(self, preset, key=None, velocity=None):
        """1 つの音色のゾーンの列。key と velocity を渡すと、そのとき鳴るものだけ。音量を決めるのに、返すゾーンの波形を作る"""
        wanted = key, velocity
        p, records = next(r for r in self._layout() if (r[0].bank, r[0].prog) == preset)
        out = []
        for layer, key, vel, (wave, offset, scale, level, pan, exclusive) in records:
            if any(x is not None and not a <= x <= b for x, (a, b) in zip(wanted, (key, vel))):
                continue
            level += self.data(self.order[wave].source).gain_steps + VOLUME_BOOST
            out.append(ZoneRecord(layer, key, vel, wave, offset, scale, level, 254, pan, exclusive))
        return sorted(out, key=lambda r: (r.layer, r.key, r.vel))

    def bank(self, tick=lambda: None):
        if not self.fits:
            raise BuildError(_over(self))
        data = {}
        for s in self.fractions:
            tick()
            data[s] = self.data(s)
        programs, clipped = [], 0
        for p in self.grids:
            zones = self.zones((p.bank, p.prog))
            for z in zones:
                clipped += z.tone_attenuate > 127
                z.tone_attenuate = min(max(z.tone_attenuate, 0), 127)
            programs.append(ProgramRecord(p.bank, p.prog, p.name, zones))
        report = list(self.report)
        if clipped:
            report.append(f'減衰が TL の幅を超えたので、127 で止めたゾーン: {clipped}')
        waves = [WaveRecord(w.source, self.registers(i)) for i, w in enumerate(self.order)]
        return Bank(programs, waves, data, self.options.bits, report)


def _state(waves, sources, size):
    return f'波形 {waves}、音 {sources}、{size / 1024:.0f} KiB'


def _over(plan):
    o = plan.options
    frame = f'枠は波形 {o.wave_limit}' + (f'、{plan.limit / 1024:.0f} KiB' if plan.limit else '')
    how = ('--fit で減らしても収まらない' if o.fit else '像に収まらない')
    advice = ('--presets で音色を減らす。' if o.fit else
              '--fit で自動的に減らすか、--presets・--max-layers・--single-velocity・--max-rate・--bits で減らす。')
    return f'{how}: {_state(len(plan.order), len(plan.fractions), plan.size)}。{frame}。\n{advice}'


def _weights(waves):
    out = {}
    for w, x in waves.weight.items():
        out[w.source] = out.get(w.source, 0) + x
    return out


@dataclass(eq=False)
class _Reduced:
    waves: Waves
    sources: dict
    limit: int              # 波形データに使えるバイト数。0 なら無制限
    report: list


def _reduce(font, presets, options, marks, tick, cache):
    """SF2 を読み、枠に収まるまで間引く。marks は {Source.id: WaveEdit} で、残す・外すの印だけを見る"""
    reader = Reader(font, options.attenuation_scale, marks)
    grids = []
    for p in presets:
        tick()
        grids.append(reader.preset(p))
    empty = [g for g in grids if (g.grid < 0).all()]
    grids = [g for g in grids if g not in empty]
    if not grids:
        raise BuildError('変換できる音色が無い')
    report = [f'鳴るゾーンが無いので飛ばした音色: {g.bank}:{g.prog} {g.name}' for g in empty]
    report += [f'{k}: {v}' for k, v in reader.counts.items()]

    if options.max_layers:
        limit_layers(grids, options.max_layers)
    if options.single_velocity:
        single_velocity(grids)
    waves, rates = Waves(grids), Rates(options.bits, options.max_rate, cache)
    waves.merge_same_registers()
    for name, replaced in drop_by_hand(waves):
        report.append(f'手動で外した音: {name}' + ('（隣の鍵域の音で代用）' if replaced else '（代わりが無いので鳴らない）'))
    if not waves.count:
        raise BuildError('手動で全部の音を外したので、入れるものが無い')
    for g in [g for g in grids if (g.grid < 0).all()]:
        grids.remove(g)         # waves.presets と同じ列
        report.append(f'鳴る音が無くなったので入れない音色: {g.bank}:{g.prog} {g.name}')

    def data_limit():
        if not options.capacity:
            return 0
        zones = sum(len(rectangles(layer)) for p in grids for layer in p.grid)
        programs = [(p.bank, p.prog) for p in grids]
        return max(options.capacity - options.overhead(programs, zones, min(waves.count, options.wave_limit)), 1)

    def natural():
        tick()
        return rates.allocate(_weights(waves), 0)[1]

    def state():
        return _state(waves.count, len(waves.by_source()), natural())

    limit = data_limit()
    if options.fit and (waves.count > options.wave_limit or limit and natural() > limit):
        report.append(f'そのままの大きさ: {state()}（枠は波形 {options.wave_limit}、{limit / 1024:.0f} KiB）')

        def quality_ok():
            got = rates.allocate(_weights(waves), limit)
            return got is not None and got[2] <= FIT_LOSS

        def fits():
            return waves.count <= options.wave_limit and quality_ok()
        for label, n in (('重ねを 2 段まで', 2), ('重ねを 1 段だけ', 1)):
            if not fits() and max(len(g.grid) for g in grids) > n:
                limit_layers(grids, n)
                waves.refresh()
                report.append(f'{label}にした → {state()}')
        if not fits():
            single_velocity(grids)
            waves.refresh()
            report.append(f'ベロシティによる切り替えをやめ、ベロシティ {SINGLE_VELOCITY} のゾーンに揃えた → {state()}')
        dropped, merged = reduce(waves, options.wave_limit, quality_ok, tick)
        if dropped or merged:
            report.append(f'{dropped} 種の音を隣の鍵域の音で代用し、同じ音で違うエンベロープを {merged} 組まとめた → {state()}')
        limit = data_limit()
    return _Reduced(waves, reader.sources, limit, report)


def plan(font, presets, options, edits=None, tick=lambda: None, cache=None):
    """presets の音色を入れる計画を立てる。枠に収まらなくても返すので、Plan.fits を見る

    edits は {Source.id: edit.WaveEdit}。tick は途中で何度も呼ばれる。例外を投げれば、そこで中止できる。
    cache に同じ辞書を渡し続けると、重い計算を計画の間で使い回す（font ごとに別の辞書を渡す）。

    間引きは、手動の指定のうち「残す」「外す」だけを見て決める。ループや周波数の指定で間引き方が変わると、
    1 つの波形を直すたびに、直していない音まで変わってしまう。
    """
    edits, cache = edits or {}, {} if cache is None else cache
    marks = {k: WaveEdit(keep=e.keep, drop=e.drop) for k, e in edits.items() if e.keep or e.drop}
    o = options
    key = ('reduced', tuple((p.bank, p.prog) for p in presets), frozenset(marks.items()), o.bits, o.wave_limit, o.capacity,
           o.overhead, o.max_rate, o.max_layers, o.single_velocity, o.fit, o.attenuation_scale)
    if key not in cache:
        cache[key] = _reduce(font, presets, options, marks, tick, cache)
    reduced = cache[key]
    tick()

    swap = {s: replace(s, edit=edits[s.id]) if edits.get(s.id, s.edit) != s.edit else s for s in reduced.sources.values()}
    waves, rates = reduced.waves.with_sources(swap), Rates(options.bits, options.max_rate, cache)
    weights, limit = _weights(waves), reduced.limit
    fractions, size, loss = rates.allocate(weights, limit if options.fit else 0) or rates.allocate(weights, 0)
    report, lowered = list(reduced.report), sum(f < 1 for f in fractions.values())
    if lowered:
        report.append(f'{len(fractions)} 種の音のうち {lowered} 種の標本化周波数を下げた'
                      f'（失う聞こえの割合の平均 {loss * 100:.1f}%）')
    return Plan(options, waves.presets, waves, {s.id: s for s in swap.values()}, fractions, size, limit, loss, report, cache)


def build(font, presets, options, edits=None):
    return plan(font, presets, options, edits).bank()


def encoded(source, fraction, bits, cache):
    """encode() の結果。同じものは cache から返す"""
    key = 'data', source.id, source.edit, fraction, bits
    if key not in cache:
        cache[key] = encode(source, fraction, bits)
    return cache[key]


def encode(source, fraction, bits):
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
    return Data(len(pcm), loop, source.rate * ratio, steps, looped, awm.encode(pcm, bits))


def rectangles(g):
    """[ノート][ベロシティ] の升目を、(ノートの範囲, ベロシティの範囲, 値) の長方形に分ける"""
    # 値の変わる行だけを見る。同じ行が続く範囲が、長方形のノートの範囲になる
    edges = np.flatnonzero((g[1:] != g[:-1]).any(1)) + 1
    out = []
    for first, last in zip([0, *edges.tolist()], [*edges.tolist(), len(g)]):
        row = g[first]
        cuts = (np.flatnonzero(row[1:] != row[:-1]) + 1).tolist()
        out += [((first, last - 1), (a, b - 1), int(row[a])) for a, b in zip([0, *cuts], [*cuts, len(row)]) if row[a] >= 0]
    return out
