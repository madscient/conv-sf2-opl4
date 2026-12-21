"""枠に収めるための間引き。重ね・ベロシティの切り替え・似たエンベロープ・鍵域ごとの波形を減らす。"""
from dataclasses import dataclass, replace

import numpy as np

from . import awm, envelope
from .zones import Source

SINGLE_VELOCITY = 100


@dataclass(eq=False)
class Wave:
    source: Source
    env: envelope.Envelope


def limit_layers(presets, n):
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


def single_velocity(presets):
    """全部のベロシティを、代表のベロシティ（無ければ最も近いもの）のゾーンにする"""
    near = sorted(range(128), key=lambda v: (abs(v - SINGLE_VELOCITY), -v))
    for p in presets:
        g = p.grid[:, :, near]
        first = (g >= 0).argmax(2)
        chosen = np.take_along_axis(g, first[:, :, None], 2)
        p.grid = np.broadcast_to(chosen, p.grid.shape).copy()


class Waves:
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

    def with_sources(self, swap):
        """音を swap（{Source: Source}）のとおりに差し替えた写しを作る。元のものは変えない"""
        out = Waves.__new__(Waves)
        table = {w: Wave(swap[w.source], w.env) for w in self.weight}
        out.presets, out.of = [], {}
        for p in self.presets:
            zones = []
            for z in p.zones:
                new = replace(z, source=swap[z.source])
                zones.append(new)
                if self.of.get(z) in table:
                    out.of[new] = table[self.of[z]]
            out.presets.append(replace(p, zones=zones))
        out.weight = {table[w]: x for w, x in self.weight.items()}
        return out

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


def drop_plan(source, users):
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


def reduce(waves, wave_limit, quality_ok, tick):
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
    # 手動で「必ず残す」とした音は、代用の候補にしない
    plan = lambda s: None if s.edit.keep else drop_plan(s, users[s])
    drops = {s: plan(s) for s in table}
    merges = {s: best_merge(ws) for s, ws in table.items()}
    dropped = merged = 0
    while True:
        tick()
        over = waves.count > wave_limit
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
        drops = {s: plan(s) if users[s] & touched else drops[s] for s in table}
        merges = {s: best_merge(table[s]) if users[s] & touched else merges[s] for s in table}
    return dropped, merged




def drop_by_hand(waves):
    """手動で「使わない」とした音を外す。隣の鍵域の音で代用し、代わりが無ければ鳴らさない。[(名前, 代用できたか)]"""
    out = []
    for source in [s for s in waves.by_source() if s.edit.drop]:
        users = [p for p in waves.presets if any(z.source is source for z in p.zones)]
        found = None if any(p.drum for p in users) else drop_plan(source, users)
        for p in users:
            mine = np.array([z.source is source for z in p.zones])
            p.grid = np.where((p.grid >= 0) & mine[p.grid], -1, p.grid) if found is None else p.grid.copy()
        for p, layer, mask, new in (found[1] if found else ()):
            p.grid[layer][mask] = new[mask]
        out.append((source.name, found is not None))
    waves.refresh()
    return out
