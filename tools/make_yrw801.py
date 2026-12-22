"""Linux の sound/drivers/opl4/yrw801.c から sf2opl4/yrw801.py を作る。

    py tools/make_yrw801.py yrw801.c

yrw801.c は、BSD 系の条件か GPL 2 以降かを選べる。BSD 系の条件で受け取るので、ファイルの頭の著作権表示と条件を
そのまま写す。写す欄は、このツールが使う音程・音量・定位だけ。エンベロープ・LFO・トレモロを書き直す値と、
既定のビブラートの深さは、値の根拠が分からないので写さない。
"""
import hashlib
import re
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / 'sf2opl4' / 'yrw801.py'
NUM = r'(-?(?:0x[0-9a-fA-F]+|\d+))'
ROW = re.compile(r'\{' + r'\s*,\s*'.join([NUM] * 2) + r'\s*,\s*\{' + r'\s*,\s*'.join([NUM] * 12) + r'\}\}')
# opl4_sound の並び：tone, pitch_offset, key_scaling, panpot, vibrato, tone_attenuate, volume_factor, レジスタ 5 つ
KEEP = (0, 1, 2, 3, 5, 6)


def main(path):
    raw = Path(path).read_bytes()
    src = raw.decode('utf-8')
    notice = re.match(r'/\*\n(.*?)\n \*/\n', src, re.S)
    if not notice or 'Clemens Ladisch' not in notice[1]:
        sys.exit('著作権表示が見つからない')
    blocks = {tag: (name, body) for tag, name, body in
              re.findall(r'regions_(\w+)\[\] = \{(?: /\* (.*?) \*/)?(.*?)\n\};', src, re.S)}
    order = re.findall(r'REGION\((\w+)\)', src.split('snd_yrw801_regions[0x81]', 1)[1])
    if [t.lstrip('_') for t in order] != [f'{i:02x}' for i in range(128)] + ['drums']:
        sys.exit(f'音色の並びが想定と違う: {order[:3]}…')

    def regions(tag):
        name, body = blocks[tag]
        rows = [tuple(int(x, 0) for x in m.groups()) for m in ROW.finditer(body)]
        # 読めなかった行を黙って落とさない
        if len(rows) != body.count('\n\t{'):
            sys.exit(f'{tag} の行を読み切れない')
        return name, [(lo, hi, *(s[i] for i in KEEP)) for lo, hi, *s in rows]

    blob = hashlib.sha1(b'blob %d\0' % len(raw) + raw).hexdigest()
    lines = [
        '"""YRW801（MoonSound などに載る純正の波形 ROM）の GM の音色表。',
        '',
        f'tools/make_yrw801.py が Linux の sound/drivers/opl4/yrw801.c（git の blob {blob[:12]}）から作った。手で直さない。',
        '元のファイルは、下の条件か GPL 2 以降かを選べる。この表は下の条件で受け取っている。',
        '"""',
        *[('# ' + line[3:]).rstrip() if line.startswith(' * ') or line == ' *' else '# ' + line
          for line in notice[1].split('\n')],
        '',
        '# 1 行が表の 1 つの領域：(ノートの下限, ノートの上限, 波形番号, pitch_offset, key_scaling, 定位, tone_attenuate,',
        '# volume_factor)。並びは元の表のまま',
        'MELODIC = (',
    ]
    for i in range(128):
        name, rows = regions(f'{i:02x}')
        lines.append(f'    ({name!r}, (')
        lines += [f'        {r},' for r in rows]
        lines.append('    )),')
    lines += [')', '', 'DRUMS = (']
    lines += [f'    {r},' for r in regions('drums')[1]]
    lines += [')', '']
    OUT.write_text('\n'.join(lines), encoding='utf-8', newline='\n')
    print(f'{OUT}: blob {blob}')


if __name__ == '__main__':
    main(sys.argv[1])
