"""FITOM_X の音色バンク（*.samplezonebank.json）を作る。"""
import json

from .image import display_name


def zone_banks(bank, first_wave):
    """{SF2 のバンク番号: JSON の文字列}。FITOM_X は 1 つのノートに 1 つの波形だけを鳴らすので、1 段目だけを書く"""
    out = {}
    for p in bank.programs:
        zones = []
        for z in p.zones:
            if z.layer:
                continue
            item = {'key_min': z.key[0], 'key_max': z.key[1]}
            if z.vel != (0, 127):
                item.update(vel_min=z.vel[0], vel_max=z.vel[1])
            item.update(
                wave_index=first_wave + z.wave, name=display_name(bank.waves[z.wave].source.name),
                pitch_offset=min(max(z.pitch_offset, -32768), 32767),
                # FITOM_X は 8bit で受けるので、255 を超えると下位だけが残る
                key_scaling=min(z.key_scaling, 255),
                tone_attenuate=z.tone_attenuate, volume_factor=z.volume_factor)
            zones.append(item)
        if zones:
            out.setdefault(p.bank, []).append({'prog': p.prog, 'name': display_name(p.name), 'zones': zones})
    return out


def dump(name, patches, base):
    """base は像を置く番地。0 でなければ、波形 384 以降のヘッダ表の位置（512KiB 単位の番号）を書く"""
    where = {'wave_table_header': base >> 19} if base else {}
    return json.dumps({'name': name, **where, 'patches': patches}, ensure_ascii=False, indent=1) + '\n'
