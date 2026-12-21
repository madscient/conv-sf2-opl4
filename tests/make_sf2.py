"""試験用の小さな SF2 を組み立てる。sf2opl4 の中身は使わない（読む側と書く側で同じ間違いをしないため）。"""
import struct


def _chunk(cid, body):
    return cid + struct.pack('<I', len(body)) + body + b'\0' * (len(body) & 1)


def _list(kind, *chunks):
    return _chunk(b'LIST', kind + b''.join(chunks))


def _zones(zones):
    """[(ジェネレータの番号, 値)] の列の列を、(bag, gen) に直す。値の組は範囲（下限, 上限）"""
    bag, gen, n = b'', b'', 0
    for z in zones:
        bag += struct.pack('<HH', n, 0)
        for op, v in z:
            gen += struct.pack('<HBB', op, *v) if isinstance(v, tuple) else struct.pack('<Hh', op, v)
            n += 1
    return bag, gen, n


def build(samples, instruments, presets, info=()):
    """samples: [(名前, 16bit の整数の列, 周波数, 基準ノート, 補正セント, (ループの始まり, 終わり), 種類, 相手の番号)]
    instruments: [(名前, ゾーンの列)]   presets: [(バンク, 番号, 名前, ゾーンの列)]
    """
    smpl, shdr = b'', b''
    for name, pcm, rate, root, corr, loop, kind, link in samples:
        start = len(smpl) // 2
        smpl += struct.pack(f'<{len(pcm)}h', *pcm) + b'\0' * 92
        shdr += struct.pack('<20sIIIIIBbHH', name.encode(), start, start + len(pcm), start + loop[0], start + loop[1],
                            rate, root, corr, link, kind)
    shdr += struct.pack('<20sIIIIIBbHH', b'EOS', 0, 0, 0, 0, 0, 0, 0, 0, 0)

    def headers(items, pack, last):
        head, bags, gens, nb, ng = b'', b'', b'', 0, 0
        for item in items:
            head += pack(item, nb)
            bag, gen, n = _zones(item[-1])
            for i in range(0, len(bag), 4):
                bags += struct.pack('<HH', struct.unpack_from('<H', bag, i)[0] + ng, 0)
            gens, ng, nb = gens + gen, ng + n, nb + len(item[-1])
        return head + last(nb), bags + struct.pack('<HH', ng, 0), gens + b'\0' * 4

    phdr, pbag, pgen = headers(presets, lambda p, b: struct.pack('<20sHHHIII', p[2].encode(), p[1], p[0], b, 0, 0, 0),
                               lambda b: struct.pack('<20sHHHIII', b'EOP', 0, 0, b, 0, 0, 0))
    inst, ibag, igen = headers(instruments, lambda p, b: struct.pack('<20sH', p[0].encode(), b),
                               lambda b: struct.pack('<20sH', b'EOI', b))
    mod = b'\0' * 10
    body = b'sfbk' + _list(b'INFO', _chunk(b'ifil', struct.pack('<HH', 2, 1)), _chunk(b'INAM', b'test font\0'),
                           *(_chunk(k, v) for k, v in info)) \
        + _list(b'sdta', _chunk(b'smpl', smpl)) \
        + _list(b'pdta', _chunk(b'phdr', phdr), _chunk(b'pbag', pbag), _chunk(b'pmod', mod), _chunk(b'pgen', pgen),
                _chunk(b'inst', inst), _chunk(b'ibag', ibag), _chunk(b'imod', mod), _chunk(b'igen', igen),
                _chunk(b'shdr', shdr))
    return b'RIFF' + struct.pack('<I', len(body)) + body
