"""純正の波形 ROM の音色表を、RAM に足す像の PROG・ZONE に入れる形にする。"""
from . import yrw801
from .build import ProgramRecord, ZoneRecord
from .image import DRUM_BANK

TABLES = {'yrw801': yrw801}
DRUM_NAME = 'GM Drum Kit'


def programs(name):
    """[ProgramRecord]。旋律は 0:0〜127、打楽器は 128:0。波形番号は ROM の番号のまま"""
    table = TABLES[name]
    out = [ProgramRecord(0, n, title, _zones(regions), rom=True) for n, (title, regions) in enumerate(table.MELODIC)]
    out.append(ProgramRecord(DRUM_BANK, 0, DRUM_NAME, _zones(table.DRUMS), rom=True))
    return out


def merge(taken, rom):
    """taken は像の音色の (バンク, 番号) の集まり。番号が同じ ROM の音色は像の音色に譲る。(入れるもの, 譲ったもの)"""
    return [p for p in rom if (p.bank, p.prog) not in taken], [p for p in rom if (p.bank, p.prog) in taken]


def numbers(programs):
    """「0:0-127、128:0」のように、番号の続く範囲をまとめた文字列"""
    runs = []
    for p in sorted(programs, key=lambda p: (p.bank, p.prog)):
        if runs and runs[-1][0] == p.bank and runs[-1][2] == p.prog - 1:
            runs[-1][2] = p.prog
        else:
            runs.append([p.bank, p.prog, p.prog])
    return '、'.join(f'{b}:{lo}' + (f'-{hi}' if hi > lo else '') for b, lo, hi in runs)


def _zones(regions):
    # 表の領域は 1 つのノートで重なることがある。ALSA は当てはまった順に 2 つまで、FITOM_X は最初の 1 つを鳴らす。
    # ZONE は段の中で重ならない決まりなので、ノートごとに当てはまった順を段にし、同じ段で同じ領域が続く範囲を 1 つにする
    at = {}
    for key in range(128):
        for layer, i in enumerate(i for i, r in enumerate(regions) if r[0] <= key <= r[1]):
            at[layer, key] = i
    out, run = [], None
    for layer, key in sorted(at):
        i = at[layer, key]
        if run and run[0] == layer and run[1] == i and run[3] == key - 1:
            run[3] = key
            continue
        run = [layer, i, key, key]
        out.append(run)
    zones = []
    for layer, i, lo, hi in out:
        _, _, wave, pitch, scale, pan, attenuate, volume = regions[i]
        zones.append(ZoneRecord(layer, (lo, hi), (0, 127), wave, pitch, scale, attenuate, volume, pan, 0))
    return zones
