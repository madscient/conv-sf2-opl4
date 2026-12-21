"""SF2 を OPL4 (YMF278B) の波形の像に変換するコマンド。"""
import argparse
import re
import sys
from functools import partial
from pathlib import Path

from . import build, fitom, image, sf2


def _size(text):
    m = re.fullmatch(r'(\d+)([KM]?)', text.upper())
    if not m:
        raise argparse.ArgumentTypeError(f'大きさは 4M・512K・バイト数のどれかで書く: {text}')
    return int(m[1]) << {'': 0, 'K': 10, 'M': 20}[m[2]]


def _presets(text):
    """「バンク」か「バンク:番号」か「バンク:番号-番号」を、カンマで並べた指定"""
    out = []
    for part in text.split(','):
        m = re.fullmatch(r'\s*(\d+)(?::(\d+)(?:-(\d+))?)?\s*', part)
        if not m:
            raise argparse.ArgumentTypeError(f'音色の指定が読めない: {part}（例 0:0-127,128:0）')
        a = int(m[2]) if m[2] else 0
        b = int(m[3]) if m[3] else (a if m[2] else 127)
        out.append((int(m[1]), a, b))
    return out


def convert(a):
    font = sf2.SoundFont(Path(a.input).read_bytes())
    presets = font.presets
    if a.presets:
        for bank, lo, hi in a.presets:
            if not any(p.bank == bank and lo <= p.prog <= hi for p in presets):
                raise build.BuildError(f'指定された音色が SF2 に無い: {bank}:{lo}-{hi}')
        presets = [p for p in presets if any(p.bank == b and lo <= p.prog <= hi for b, lo, hi in a.presets)]

    base = image.LAYOUTS[a.layout]
    if a.size and a.size > base.capacity:
        raise build.BuildError(f'--size は {a.layout} では {base.capacity} バイトまで')
    layout = image.Layout(base.base, base.first_wave, base.waves, a.size or base.capacity)
    info = image.info_text([('source', Path(a.input).name), ('name', font.info.get('INAM')),
                            ('engineer', font.info.get('IENG')), ('copyright', font.info.get('ICOP')),
                            ('comment', font.info.get('ICMT'))])
    bank = build.build(font, presets, build.Options(
        bits=a.bits, wave_limit=layout.waves, capacity=layout.capacity, overhead=partial(image.overhead, layout, info),
        max_rate=a.max_rate, max_layers=a.max_layers, single_velocity=a.single_velocity, fit=a.fit,
        attenuation_scale=a.attenuation_scale))
    data = image.write(bank, layout, info)

    out = Path(a.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    print('\n'.join(bank.report))
    print(f'{out}: {len(data)} バイト、音色 {len(bank.programs)}、波形 {len(bank.waves)}'
          f'（番号 {layout.first_wave}〜{layout.first_wave + len(bank.waves) - 1}）')
    if not a.no_json:
        title = font.info.get('INAM') or Path(a.input).stem
        for number, patches in fitom.zone_banks(bank, layout.first_wave).items():
            path = out.with_name(f'{out.stem}.bank{number:03d}.samplezonebank.json')
            path.write_text(fitom.dump(f'{image.display_name(title)} bank {number}', patches), encoding='utf-8',
                            newline='\n')
            print(path)


def list_presets(a):
    for p in sf2.SoundFont(Path(a.input).read_bytes()).presets:
        print(f'{p.bank}:{p.prog}\t{image.display_name(p.name)}\tゾーン {len(p.zones)}')


def dump(a):
    d = image.read(Path(a.input).read_bytes())
    print(f'書式 {d["version"][0]}.{d["version"][1]}、番地 {d["base"]:06X}h から {d["image_size"]} バイト、'
          f'波形 {d["wave_count"]}（番号 {d["first_wave"]}〜）、付随情報 {d["block_size"]} バイト')
    print(d['info'][:400])
    for p in d['programs']:
        print(f'\n{p["bank"]}:{p["prog"]} {p["name"]}{" [ドラム]" if p["drum"] else ""}')
        for z in p['zones']:
            w = d['waves'][z['wave']]
            print(f'  段{z["layer"]} ノート{z["key"][0]}-{z["key"][1]} ベロシティ{z["vel"][0]}-{z["vel"][1]}'
                  f' 波形{z["wave"]}({w["name"]}, {w["rate"]}Hz, {w["bits"]}bit, {w["length"]}/{w["loop"]})'
                  f' 音程{z["pitch_offset"]}/{z["key_scaling"]}% 音量{z["tone_attenuate"]}/{z["volume_factor"]}'
                  f' 定位{z["pan"]:+d} 排他{z["exclusive"]} EG {w["regs"].hex(" ")}')


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(prog='sf2opl4', description='SF2 を OPL4 (YMF278B) の波形の像に変換する')
    sub = ap.add_subparsers(required=True, metavar='コマンド')

    c = sub.add_parser('convert', help='SF2 を像に変換する')
    c.add_argument('input', help='SF2 ファイル')
    c.add_argument('output', help='書き出す像のファイル')
    c.add_argument('--layout', choices=list(image.LAYOUTS), default='rom',
                   help='rom: 純正 ROM と置き換える（0 番地から、512 波形、最大 4M）。'
                        'ram: 純正 ROM の後ろの RAM に足す（200000h から、波形 384〜511、最大 2M）。既定は rom')
    c.add_argument('--size', type=_size, help='像の大きさの上限（例 2M、640K）。省くと --layout の最大')
    c.add_argument('--presets', type=_presets, metavar='指定', help='変換する音色。例 0:0-127,128:0。省くと全部')
    c.add_argument('--fit', action='store_true', help='枠に収まらないとき、音色の作りを間引いて収める')
    c.add_argument('--bits', type=int, choices=(8, 12, 16), default=12, help='波形のビット数。既定は 12')
    c.add_argument('--max-rate', type=int, default=0, metavar='HZ', help='波形の標本化周波数の上限')
    c.add_argument('--max-layers', type=int, choices=range(1, build.MAX_LAYERS + 1), default=0, metavar='数',
                   help='同時に鳴らす波形の重ねの上限')
    c.add_argument('--single-velocity', action='store_true', help='ベロシティによる波形の切り替えをやめる')
    c.add_argument('--attenuation-scale', type=float, default=0.4, metavar='倍率',
                   help='SF2 の initialAttenuation に掛ける倍率。既定は 0.4（E-mu の音源と同じ扱い）。規格の文面どおりは 1')
    c.add_argument('--no-json', action='store_true', help='FITOM_X 用の samplezonebank.json を書かない')
    c.set_defaults(run=convert)

    p = sub.add_parser('list', help='SF2 の音色の一覧を出す')
    p.add_argument('input')
    p.set_defaults(run=list_presets)

    p = sub.add_parser('dump', help='像の付随情報を読んで出す')
    p.add_argument('input')
    p.set_defaults(run=dump)

    a = ap.parse_args()
    try:
        a.run(a)
    except (build.BuildError, sf2.Sf2Error, image.ImageError, OSError) as e:
        sys.exit(f'エラー: {e}')


if __name__ == '__main__':
    main()
