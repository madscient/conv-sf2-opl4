"""波形の像（チップのヘッダ表 + 付随情報 + 波形データ）の書き出しと読み取り。書式は doc/format.md。"""
import struct
from dataclasses import dataclass

from . import awm

MAGIC = b'OPL4AWM\x1a'
VERSION = (1, 1)
BLOCK = struct.Struct('<8sBBHIIHHIHH')
ENTRY = struct.Struct('<4sIIHH')
PROG = struct.Struct('<HBBHHB3x20s')
ZONE = struct.Struct('<4BHhHBBbBBx')
WAVE = struct.Struct('<20sIBB6x')
FLAG_DRUM = 1
FLAG_ROM = 2
FLAG_LOOP = 1
DRUM_BANK = 128


class ImageError(Exception):
    pass


@dataclass(frozen=True)
class Layout:
    base: int               # 像の先頭が置かれるチップの番地
    first_wave: int         # ヘッダ表の先頭の波形番号
    waves: int
    capacity: int

    @property
    def block(self):
        return self.waves * awm.HEADER_SIZE


LAYOUTS = {
    'rom': Layout(0, 0, 512, 0x400000),
    # 波形 384 以降のヘッダ表は 512KiB 単位でしか動かせない。純正 ROM の直後の RAM の先頭に置く
    'ram': Layout(0x200000, 384, 128, 0x200000),
}


def _align(n):
    return (n + 3) & ~3


@dataclass(frozen=True)
class Overhead:
    """(像の音色の (バンク, 番号) の列, ゾーンの数, 波形の数) から、波形データが始まる位置を出す。

    計画の使い回しの鍵に入るので、値で比べられる形にしてある。
    """
    layout: Layout
    info: bytes
    rom: tuple = ()         # 一緒に入れる ROM の音色の (バンク, 番号, ゾーンの数)

    def __call__(self, programs, zones, waves):
        taken = set(programs)
        rom = [n for bank, prog, n in self.rom if (bank, prog) not in taken]
        return self.layout.block + BLOCK.size + 4 * ENTRY.size + PROG.size * (len(programs) + len(rom)) \
            + ZONE.size * (zones + sum(rom)) + WAVE.size * waves + _align(len(self.info))


def info_text(fields):
    """INFO の中身。1 行に「名前=値」を 1 つ、行の終わりは LF、全体の終わりは NUL"""
    clean = (f'{k}=' + ' '.join(str(v).split()) for k, v in fields if v)
    return ('\n'.join(clean)[:0xFFF0] + '\0').encode('latin-1', 'replace')


def _name(s):
    return s.encode('latin-1', 'replace')[:20]


def write(bank, layout, info, rom=()):
    """build.Bank を像のバイト列にする。rom は一緒に入れる ROM の音色（build.ProgramRecord）"""
    count = len(bank.waves)
    if count > layout.waves:
        raise ImageError(f'波形が {count} 個あり、枠の {layout.waves} を超えている')
    if any(z.wave >= layout.first_wave for p in rom for z in p.zones):
        raise ImageError('ROM の音色の波形が、像の波形と同じ番号になる（ROM の音色を入れられるのは ram の像だけ）')
    programs = sorted([*bank.programs, *rom], key=lambda p: (p.bank, p.prog))
    if len({(p.bank, p.prog) for p in programs}) != len(programs):
        raise ImageError('同じ番号の音色が 2 つある')

    zones, progs = [], []
    for p in programs:
        layers = 1 + max(z.layer for z in p.zones)
        flags = (FLAG_DRUM if p.bank == DRUM_BANK else 0) | (FLAG_ROM if p.rom else 0)
        progs.append(PROG.pack(p.bank, p.prog, flags, len(zones), len(p.zones), layers, _name(p.name)))
        first = 0 if p.rom else layout.first_wave
        for z in p.zones:
            zones.append(ZONE.pack(*z.key, *z.vel, first + z.wave, min(max(z.pitch_offset, -32768), 32767),
                                   z.key_scaling, z.tone_attenuate, z.volume_factor, z.pan, z.layer, z.exclusive))
    if len(zones) > 0xFFFF:
        raise ImageError(f'ゾーンが {len(zones)} 個あり、65535 を超えている')
    waves = [WAVE.pack(_name(w.source.name), round(bank.data[w.source].rate), w.source.root,
                       FLAG_LOOP if bank.data[w.source].looped else 0) for w in bank.waves]

    chunks = [(b'PROG', PROG.size, progs), (b'ZONE', ZONE.size, zones), (b'WAVE', WAVE.size, waves),
              (b'INFO', 1, [info])]
    pos = layout.block + BLOCK.size + ENTRY.size * len(chunks)
    entries, body = b'', b''
    for cid, stride, records in chunks:
        raw = b''.join(records)
        entries += ENTRY.pack(cid, pos + len(body), len(raw), len(raw) // stride, stride)
        body += raw.ljust(_align(len(raw)), b'\0')
    start = pos + len(body)

    data, offset = b'', {}
    parts = []
    size = start
    for source, d in bank.data.items():
        offset[source] = size
        parts.append(d.encoded)
        size += len(d.encoded)
    data = b''.join(parts)
    if size > layout.capacity:
        raise ImageError(f'像が {size} バイトになり、枠の {layout.capacity} を超えた')

    table = b''.join(awm.header(bank.bits, layout.base + offset[w.source], bank.data[w.source].loop,
                                bank.data[w.source].length, w.regs) for w in bank.waves)
    block = BLOCK.pack(MAGIC, *VERSION, BLOCK.size, start - layout.block, layout.base, layout.first_wave, count,
                       size, len(chunks), 0)
    return table.ljust(layout.block, b'\0') + block + entries + body + data


def _text(b):
    raw = b.split(b'\0', 1)[0]
    for codec in ('ascii', 'cp932'):
        try:
            return raw.decode(codec)
        except UnicodeDecodeError:
            pass
    return raw.decode('latin-1')


def display_name(name):
    """SF2 から latin-1 で読んだ名前を、表示用の文字列に直す"""
    return _text(name.encode('latin-1', 'replace'))


def find(image):
    """付随情報の位置を探し、(像の先頭の位置, 識別子の位置) を返す"""
    for head in (0, LAYOUTS['ram'].base):
        for layout in LAYOUTS.values():
            at = head + layout.block
            if image[at:at + len(MAGIC)] == MAGIC:
                return head, at
    raise ImageError('付随情報が見つからない（識別子が決まった位置に無い）')


def read(image):
    """像から付随情報と波形ヘッダを読み、辞書にして返す"""
    head, at = find(image)
    _, major, minor, header, size, base, first, count, total, chunks, _ = BLOCK.unpack_from(image, at)
    if major != VERSION[0]:
        raise ImageError(f'書式の版 {major}.{minor} には対応していない')
    table = {}
    for i in range(chunks):
        cid, offset, length, records, stride = ENTRY.unpack_from(image, at + header + i * ENTRY.size)
        table[cid] = [image[head + offset + k * stride: head + offset + (k + 1) * stride] for k in range(records)] \
            if stride > 1 else image[head + offset: head + offset + length]
    zones = []
    for r in table[b'ZONE']:
        k0, k1, v0, v1, wave, pitch, scale, att, vol, pan, layer, excl = ZONE.unpack_from(r)
        zones.append({'key': (k0, k1), 'vel': (v0, v1), 'wave': wave, 'pitch_offset': pitch, 'key_scaling': scale,
                      'tone_attenuate': att, 'volume_factor': vol, 'pan': pan, 'layer': layer, 'exclusive': excl})
    programs = []
    for r in table[b'PROG']:
        bank, prog, flags, z, n, layers, name = PROG.unpack_from(r)
        programs.append({'bank': bank, 'prog': prog, 'drum': bool(flags & FLAG_DRUM), 'rom': bool(flags & FLAG_ROM),
                         'layers': layers, 'name': _text(name), 'zones': zones[z:z + n]})
    waves = {}
    for i, r in enumerate(table[b'WAVE']):
        name, rate, root, flags = WAVE.unpack_from(r)
        h = awm.parse_header(image[head + i * awm.HEADER_SIZE: head + (i + 1) * awm.HEADER_SIZE])
        waves[first + i] = {'name': _text(name), 'rate': rate, 'root': root, 'looped': bool(flags & FLAG_LOOP), **h}
    return {'version': (major, minor), 'base': base, 'first_wave': first, 'wave_count': count, 'image_size': total,
            'block': at - head, 'block_size': size, 'programs': programs, 'waves': waves,
            'info': _text(table.get(b'INFO', b''))}
