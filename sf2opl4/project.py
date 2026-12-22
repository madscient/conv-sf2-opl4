"""変換の指定のひとまとまり。画面とコマンドの両方がこれを通して変換する。

ファイル（*.sf2opl4）は UTF-8 の JSON。書式は doc/project.md。
"""
import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import build, fitom, image, rom_tones, sf2
from .edit import WaveEdit

FORMAT = 'sf2opl4-project'
VERSION = 1
SUFFIX = '.sf2opl4'


class ProjectError(Exception):
    pass


@dataclass
class Settings:
    layout: str = 'rom'
    size: int = 0               # 像の大きさの上限。0 なら置き方ごとの最大
    bits: int = 12
    fit: bool = False
    max_rate: int = 0
    max_layers: int = 0
    single_velocity: bool = False
    attenuation_scale: float = 0.4
    rom_tones: str = ''         # 一緒に入れる純正 ROM の音色表（rom_tones.TABLES の名前）。空なら入れない

    def frame(self):
        base = image.LAYOUTS[self.layout]
        if self.size > base.capacity:
            raise ProjectError(f'像の大きさは {self.layout} では {base.capacity} バイトまで')
        if self.rom_tones:
            if self.rom_tones not in rom_tones.TABLES:
                raise ProjectError(f'知らない音色表: {self.rom_tones}（' + '・'.join(rom_tones.TABLES) + ' のどれか）')
            if not base.first_wave:
                raise ProjectError('純正 ROM の音色表を入れられるのは、RAM に足す像（ram）だけ')
        return image.Layout(base.base, base.first_wave, base.waves, self.size or base.capacity)


@dataclass
class Project:
    sf2: Path
    settings: Settings = field(default_factory=Settings)
    presets: list = None        # [(バンク, 番号)]。None なら全部
    edits: dict = field(default_factory=dict)       # {Source.id: WaveEdit}
    names: dict = field(default_factory=dict)       # {Source.id: 波形名}。ファイルを人が読むため

    def open_font(self):
        self.font = sf2.SoundFont(Path(self.sf2).read_bytes())
        return self.font

    def chosen(self):
        if self.presets is None:
            return self.font.presets
        wanted = set(self.presets)
        found = [p for p in self.font.presets if (p.bank, p.prog) in wanted]
        missing = wanted - {(p.bank, p.prog) for p in found}
        if missing:
            raise ProjectError('指定された音色が SF2 に無い: ' + ', '.join(f'{b}:{n}' for b, n in sorted(missing)))
        return found

    def info(self):
        i = self.font.info
        return image.info_text([('source', Path(self.sf2).name), ('name', i.get('INAM')), ('engineer', i.get('IENG')),
                                ('copyright', i.get('ICOP')), ('comment', i.get('ICMT')),
                                ('rom_tones', self.settings.rom_tones)])

    def rom(self):
        """一緒に入れる ROM の音色。像の音色と番号が同じものも含む"""
        return rom_tones.programs(self.settings.rom_tones) if self.settings.rom_tones else []

    def plan(self, tick=lambda: None, cache=None):
        s, frame = self.settings, self.settings.frame()
        rom = tuple((p.bank, p.prog, len(p.zones)) for p in self.rom())
        options = build.Options(
            bits=s.bits, wave_limit=frame.waves, capacity=frame.capacity,
            overhead=image.Overhead(frame, self.info(), rom), max_rate=s.max_rate, max_layers=s.max_layers,
            single_velocity=s.single_velocity, fit=s.fit, attenuation_scale=s.attenuation_scale)
        return build.plan(self.font, self.chosen(), options, self.edits, tick, cache)

    def export(self, plan, output, with_json=True, tick=lambda: None):
        """像と FITOM_X 用の音色バンクを書く。(Bank, 書いたファイルの列) を返す"""
        output, frame = Path(output), self.settings.frame()
        bank = plan.bank(tick)
        rom, given = rom_tones.merge({(p.bank, p.prog) for p in bank.programs}, self.rom())
        if self.settings.rom_tones:
            name = self.settings.rom_tones.upper()
            bank.report.append(f'{name} の音色表から入れた音色: {len(rom)}')
            if given:
                bank.report.append(f'SF2 の音色と番号が同じなので入れなかった {name} の音色: {len(given)}'
                                   f'（{rom_tones.numbers(given)}）')
        data = image.write(bank, frame, self.info(), rom)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(data)
        written = [output]
        if with_json:
            title = image.display_name(self.font.info.get('INAM') or Path(self.sf2).stem)
            for number, patches in fitom.zone_banks(bank, frame.first_wave).items():
                path = output.with_name(f'{output.stem}.bank{number:03d}.samplezonebank.json')
                path.write_text(fitom.dump(f'{title} bank {number}', patches, frame.base), encoding='utf-8', newline='\n')
                written.append(path)
        return bank, written

    def save(self, path):
        path = Path(path)
        source = Path(self.sf2).resolve()
        try:
            where = Path(os.path.relpath(source, path.resolve().parent)).as_posix()
        except ValueError:      # Windows の別のドライブ
            where = source.as_posix()
        waves = {k: {'name': self.names.get(k, ''), **e.to_json()} for k, e in sorted(self.edits.items()) if e.to_json()}
        body = {'format': FORMAT, 'version': VERSION, 'sf2': where, 'sf2_sha256': _digest(source),
                'settings': asdict(self.settings),
                'presets': None if self.presets is None else [f'{b}:{n}' for b, n in sorted(self.presets)], 'waves': waves}
        path.write_text(json.dumps(body, ensure_ascii=False, indent=1) + '\n', encoding='utf-8', newline='\n')

    @classmethod
    def load(cls, path):
        """(Project, 注意の列) を返す"""
        path = Path(path)
        try:
            d = json.loads(path.read_text(encoding='utf-8'))
            if d.get('format') != FORMAT:
                raise ProjectError(f'{path.name} は sf2opl4 のプロジェクトではない')
            if d['version'] > VERSION:
                raise ProjectError(f'{path.name} は新しい版の sf2opl4 で作られている（版 {d["version"]}）')
            known = {k: v for k, v in d['settings'].items() if k in Settings.__dataclass_fields__}
            presets = None if d['presets'] is None else [tuple(map(int, p.split(':'))) for p in d['presets']]
            out = cls((path.parent / d['sf2']).resolve(), Settings(**known), presets,
                      {k: WaveEdit.from_json(e) for k, e in d['waves'].items()},
                      {k: e.get('name', '') for k, e in d['waves'].items()})
            out.settings.frame()
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise ProjectError(f'{path.name} を読めない: {e!r}') from e
        if not out.sf2.is_file():
            raise ProjectError(f'プロジェクトの指す SF2 が無い: {out.sf2}')
        notes = [] if _digest(out.sf2) == d.get('sf2_sha256') else [
            f'{out.sf2.name} の中身が、プロジェクトを作ったときと違う。波形ごとの指定が合わないことがある']
        return out, notes


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
