"""SoundFont 2 (.sf2) を読み、プリセットごとのゾーンに展開する。

SF2 は「プリセットのゾーン → インストゥルメントのゾーン → サンプル」の 2 段で、値の合成の規則が段で違う。
ここではその合成を済ませ、1 ゾーン = 1 サンプルと合成済みのジェネレータの値、にして返す。
"""
import struct
from dataclasses import dataclass, field

import numpy as np

# ジェネレータの番号（SoundFont 2.04 の 8.1.2）
START_OFS, END_OFS, LOOPSTART_OFS, LOOPEND_OFS, START_COARSE = 0, 1, 2, 3, 4
MODLFO_PITCH, VIBLFO_PITCH, MODENV_PITCH, FILTER_FC, FILTER_Q = 5, 6, 7, 8, 9
END_COARSE, MODLFO_VOL, PAN = 12, 13, 17
FREQ_MODLFO, DELAY_VIBLFO, FREQ_VIBLFO = 22, 23, 24
DELAY_VOLENV, ATTACK_VOLENV, HOLD_VOLENV, DECAY_VOLENV, SUSTAIN_VOLENV, RELEASE_VOLENV = 33, 34, 35, 36, 37, 38
KEY_TO_HOLD, KEY_TO_DECAY = 39, 40
INSTRUMENT, KEY_RANGE, VEL_RANGE, LOOPSTART_COARSE, KEYNUM = 41, 43, 44, 45, 46
ATTENUATION, LOOPEND_COARSE, COARSE_TUNE, FINE_TUNE, SAMPLE_ID, SAMPLE_MODES = 48, 50, 51, 52, 53, 54
SCALE_TUNING, EXCLUSIVE, ROOT_KEY = 56, 57, 58

DEFAULTS = {
    FILTER_FC: 13500, FREQ_MODLFO: 0, FREQ_VIBLFO: 0, DELAY_VIBLFO: -12000,
    DELAY_VOLENV: -12000, ATTACK_VOLENV: -12000, HOLD_VOLENV: -12000, DECAY_VOLENV: -12000,
    SUSTAIN_VOLENV: 0, RELEASE_VOLENV: -12000, KEYNUM: -1, SCALE_TUNING: 100, ROOT_KEY: -1,
}
# プリセットの段に書いても無効なジェネレータ（同 8.5）
INSTRUMENT_ONLY = {START_OFS, END_OFS, LOOPSTART_OFS, LOOPEND_OFS, START_COARSE, END_COARSE,
                   LOOPSTART_COARSE, LOOPEND_COARSE, KEYNUM, 47, SAMPLE_MODES, EXCLUSIVE, ROOT_KEY}

SAMPLE_RIGHT, SAMPLE_LEFT, SAMPLE_ROM = 2, 4, 0x8000


class Sf2Error(Exception):
    pass


@dataclass
class Sample:
    index: int
    name: str
    start: int
    end: int
    loop_start: int
    loop_end: int
    rate: int
    root: int
    correction: int
    link: int
    type: int


@dataclass
class Zone:
    """1 つのサンプルを鳴らす範囲。gen はプリセットとインストゥルメントを合成した後の値"""
    key: tuple
    vel: tuple
    sample: Sample
    part: int               # プリセットの中で何番目のインストゥルメントから来たか
    gen: dict = field(repr=False)

    def g(self, op):
        return self.gen.get(op, DEFAULTS.get(op, 0))


@dataclass
class Preset:
    bank: int
    prog: int
    name: str
    zones: list


def _text(b):
    return b.split(b'\0', 1)[0].decode('latin-1').strip()


def _chunks(buf, pos, end):
    while pos + 8 <= end:
        cid, size = buf[pos:pos + 4], struct.unpack_from('<I', buf, pos + 4)[0]
        if pos + 8 + size > end:
            raise Sf2Error(f'チャンク {cid!r} がファイルの終わりを越えている')
        yield cid, pos + 8, size
        pos += 8 + size + (size & 1)


class SoundFont:
    def __init__(self, data):
        if data[:4] != b'RIFF' or data[8:12] != b'sfbk':
            raise Sf2Error('SoundFont 2 のファイルではない（RIFF/sfbk が無い）')
        self.info, self.pcm = {}, None
        pdta = {}
        for cid, pos, size in _chunks(data, 12, min(len(data), 8 + struct.unpack_from('<I', data, 4)[0])):
            if cid != b'LIST':
                continue
            kind = data[pos:pos + 4]
            for sub, p, n in _chunks(data, pos + 4, pos + size):
                if kind == b'INFO' and sub not in (b'ifil', b'iver'):
                    self.info[sub.decode('latin-1')] = _text(data[p:p + n])
                elif kind == b'sdta' and sub == b'smpl':
                    self.pcm = np.frombuffer(data, '<i2', n // 2, p)
                elif kind == b'pdta':
                    pdta[sub] = data[p:p + n]
        if self.pcm is None:
            raise Sf2Error('16bit の PCM（smpl）が無い。圧縮された SoundFont（SF3 等）には対応していない')
        missing = [k for k in (b'phdr', b'pbag', b'pgen', b'inst', b'ibag', b'igen', b'shdr') if k not in pdta]
        if missing:
            raise Sf2Error(f'必須のチャンクが無い: {missing}')

        self.samples = [Sample(i, _text(r[0]), *r[1:]) for i, r in
                        enumerate(struct.iter_unpack('<20sIIIIIBbHH', pdta[b'shdr']))][:-1]
        inst = list(struct.iter_unpack('<20sH', pdta[b'inst']))
        ibag = [b[0] for b in struct.iter_unpack('<HH', pdta[b'ibag'])]
        pbag = [b[0] for b in struct.iter_unpack('<HH', pdta[b'pbag'])]
        igen, pgen = pdta[b'igen'], pdta[b'pgen']

        self._inst = [(_text(a[0]), self._zones(igen, ibag, a[1], b[1], SAMPLE_ID)) for a, b in zip(inst, inst[1:])]
        phdr = list(struct.iter_unpack('<20sHHHIII', pdta[b'phdr']))
        self.presets = []
        for a, b in zip(phdr, phdr[1:]):
            zones = self._zones(pgen, pbag, a[3], b[3], INSTRUMENT)
            self.presets.append(Preset(a[2], a[1], _text(a[0]), self._flatten(zones)))
        self.presets.sort(key=lambda p: (p.bank, p.prog))

    @staticmethod
    def _zones(gens, bags, first, last, terminal):
        """終端のジェネレータ（サンプルかインストゥルメント）を持つゾーンの値を、共通ゾーンの値に重ねて返す"""
        common, out = {}, []
        for i in range(first, last):
            z = {}
            for op, raw in struct.iter_unpack('<HH', gens[bags[i] * 4: bags[i + 1] * 4]):
                if op in (KEY_RANGE, VEL_RANGE):
                    z[op] = (raw & 0xFF, raw >> 8)
                elif op in (INSTRUMENT, SAMPLE_ID):
                    z[op] = raw
                else:
                    z[op] = raw - 0x10000 if raw & 0x8000 else raw
            if terminal in z:
                out.append({**common, **z})
            elif i == first:
                common = z
        return out

    def _flatten(self, pzones):
        out = []
        for part, pz in enumerate(pzones):
            if pz[INSTRUMENT] >= len(self._inst):
                raise Sf2Error(f'存在しないインストゥルメント {pz[INSTRUMENT]} を参照している')
            for iz in self._inst[pz[INSTRUMENT]][1]:
                key, vel = ((max(a[0], b[0]), min(a[1], b[1])) for a, b in
                            ((pz.get(r, (0, 127)), iz.get(r, (0, 127))) for r in (KEY_RANGE, VEL_RANGE)))
                if key[0] > key[1] or vel[0] > vel[1]:
                    continue
                if iz[SAMPLE_ID] >= len(self.samples):
                    raise Sf2Error(f'存在しないサンプル {iz[SAMPLE_ID]} を参照している')
                gen = {k: v for k, v in iz.items() if k not in (KEY_RANGE, VEL_RANGE, SAMPLE_ID)}
                for op, v in pz.items():
                    if op not in INSTRUMENT_ONLY and op not in (KEY_RANGE, VEL_RANGE, INSTRUMENT):
                        gen[op] = gen.get(op, DEFAULTS.get(op, 0)) + v
                out.append(Zone(key, vel, self.samples[iz[SAMPLE_ID]], part, gen))
        return out
