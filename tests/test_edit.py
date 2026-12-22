"""手動の指定、ループの編集、プロジェクトファイル、試聴用の再生の試験。

    py -m unittest discover -s tests
"""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
import make_sf2
from sf2opl4 import build, edit, image, player, sf2
from sf2opl4.edit import WaveEdit
from sf2opl4.project import Project, ProjectError, Settings
from test_convert import INST, KEYS, MODES, SAMPLE, simple, sine


def three(bank=0):
    """鍵域ごとに違う波形を 3 つ持つ音色。1 周期は 100・80・60 サンプル"""
    samples = [(f's{i}', sine(4000, p), 44100, 48 + 12 * i, 0, (400, 3600), 1, 0) for i, p in enumerate((100, 80, 60))]
    return simple([[(KEYS, (48 + 12 * i, 59 + 12 * i)), (MODES, 1), (SAMPLE, i)] for i in range(3)], samples, bank)


def planned(data, edits=None, **options):
    f = sf2.SoundFont(data)
    return build.plan(f, f.presets, build.Options(**options), edits)


def pitch_of(x, near):
    sp = np.abs(np.fft.rfft(x * np.hanning(len(x)), 1 << 19))
    hz = np.arange(len(sp)) * 44100 / (1 << 19)
    ok = (hz > near * .7) & (hz < near * 1.4)
    return hz[ok][np.argmax(sp[ok])]


class Editing(unittest.TestCase):
    def setUp(self):
        self.ids = list(planned(three()).sources)

    def test_ids_do_not_change_with_edits(self):
        again = planned(three(), {self.ids[0]: WaveEdit(rate=11025, loop=(500, 1500))})
        self.assertEqual(list(again.sources), self.ids)

    def test_rate(self):
        p = planned(three(), {self.ids[1]: WaveEdit(rate=11025)})
        rates = [p.rate(p.sources[i]) for i in self.ids]
        self.assertEqual((rates[0], rates[2]), (44100, 44100))
        self.assertAlmostEqual(rates[1], 11025, delta=1)

    def test_rate_never_goes_up(self):
        p = planned(three(), {self.ids[0]: WaveEdit(rate=96000)})
        self.assertEqual(p.rate(p.sources[self.ids[0]]), 44100)

    def test_loop_can_move_past_the_original_end(self):
        s = planned(three(), {self.ids[0]: WaveEdit(loop=(1000, 3900))}).sources[self.ids[0]]
        self.assertEqual((len(s.pcm), s.loop), (3900, 1000))
        one = planned(three(), {self.ids[0]: WaveEdit(one_shot=True, end=900)}).sources[self.ids[0]]
        self.assertEqual((len(one.pcm), one.loop), (900, None))

    def test_dropped_wave_is_replaced_by_the_neighbour(self):
        p = planned(three(), {self.ids[1]: WaveEdit(drop=True)})
        self.assertEqual({w.source.name for w in p.order}, {'s0', 's2'})
        covered = sorted(k for z in p.zones((0, 0)) for k in range(z.key[0], z.key[1] + 1))
        self.assertEqual(covered, list(range(48, 84)))

    def test_dropped_drum_falls_silent(self):
        p = planned(three(bank=128), {self.ids[1]: WaveEdit(drop=True)})
        covered = sorted(k for z in p.zones((128, 0)) for k in range(z.key[0], z.key[1] + 1))
        self.assertEqual(covered, [*range(48, 60), *range(72, 84)])

    def test_preset_left_without_sound_is_not_written(self):
        samples = [(n, sine(4000, p), 44100, 60, 0, (400, 3600), 1, 0) for n, p in (('x', 100), ('y', 80))]
        f = sf2.SoundFont(make_sf2.build(samples, [(n, [[(MODES, 1), (SAMPLE, i)]]) for i, n in enumerate('ab')],
                                         [(0, i, f'p{i}', [[(INST, i)]]) for i in range(2)]))
        ids = list(build.plan(f, f.presets, build.Options()).sources)
        layout = image.LAYOUTS['rom']
        p = build.plan(f, f.presets, build.Options(), {ids[0]: WaveEdit(drop=True)})
        got = image.read(image.write(p.bank(), layout, image.info_text([])))
        self.assertEqual([q['name'] for q in got['programs']], ['p1'])
        self.assertTrue(any('p0' in line for line in p.report))

    def test_dropping_everything_is_an_error(self):
        with self.assertRaises(build.BuildError):
            planned(three(bank=128), {i: WaveEdit(drop=True) for i in self.ids})

    def test_kept_wave_survives_fitting(self):
        full = planned(three())
        for i in self.ids:
            p = planned(three(), {i: WaveEdit(keep=True)}, wave_limit=1, fit=True)
            self.assertEqual([w.source.id for w in p.order], [i])
        self.assertEqual(len(full.order), 3)

    def test_editing_one_wave_does_not_change_what_is_thinned(self):
        rng = np.random.default_rng(3)
        samples = [(f'n{i}', rng.integers(-9000, 9000, 20000).tolist(), 44100, 30 + 5 * i, 0, (100, 19900), 1, 0)
                   for i in range(12)]
        f = sf2.SoundFont(simple([[(KEYS, (28 + 5 * i, 32 + 5 * i)), (MODES, 1), (SAMPLE, i)] for i in range(12)], samples))
        o = build.Options(capacity=150000, overhead=lambda *_: 8000, fit=True)
        plain = build.plan(f, f.presets, o)
        used = [w.source.id for w in plain.order]
        self.assertLess(len(used), 12)
        # 1 つを短くすると、空いた場所はほかの波形の周波数に回る
        cut = build.plan(f, f.presets, o, {used[0]: WaveEdit(loop=(100, 1000))})
        self.assertEqual([w.source.id for w in cut.order], used)
        self.assertGreater(sum(cut.fractions.values()), sum(plain.fractions.values()))
        self.assertTrue(cut.fits)
        # 途中の計算を使い回しても、使い回さなくても同じ
        cache = {}
        build.plan(f, f.presets, o, None, cache=cache)
        again = build.plan(f, f.presets, o, {used[0]: WaveEdit(loop=(100, 1000))}, cache=cache)
        self.assertEqual({s.id: x for s, x in again.fractions.items()}, {s.id: x for s, x in cut.fractions.items()})

    def test_plan_reports_overflow_without_raising(self):
        p = planned(three(), wave_limit=2)
        self.assertFalse(p.fits)
        with self.assertRaises(build.BuildError):
            p.bank()

    def test_size_is_exact(self):
        p = planned(three(), {self.ids[0]: WaveEdit(rate=9000), self.ids[1]: WaveEdit(one_shot=True)}, bits=12)
        self.assertEqual(p.size, sum(len(d.encoded) for d in p.bank().data.values()))


class Loops(unittest.TestCase):
    def test_crossfade_joins_the_seam(self):
        # 周期 100 の波を、半周期ずれた長さでループさせる。継ぎ目で波が裏返る
        x = np.array(sine(3000, 100), float)
        loop, end = 1000, 2050
        jump = lambda p: abs((p[-1]) - p[loop - 1])
        raw, mixed = x[:end], edit.crossfade(x[:end], loop, 400)
        self.assertLess(jump(mixed), 1)
        self.assertGreater(jump(raw), 1000)
        self.assertTrue((mixed[:end - 400] == raw[:end - 400]).all())

    def test_find_loop_finds_the_matching_phase(self):
        x = np.array(sine(6000, 100), float)
        got, error = edit.find_loop(x, 44100, 1037, 5000)
        self.assertEqual((5000 - got) % 100, 0)
        self.assertLess(abs(got - 1037), 101)
        self.assertLess(error, 1e-6)
        self.assertGreater(edit.seam_error(x, 1037, 5000, 200), 0.1)

    def test_find_loop_at_the_edges(self):
        x = np.array(sine(300, 50), float)
        for loop, end in ((0, 300), (299, 300), (10, 40)):
            got, _ = edit.find_loop(x, 44100, loop, end)
            self.assertTrue(0 <= got < end)


class ProjectFile(unittest.TestCase):
    def test_roundtrip_gives_the_same_image(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / 'フォント').mkdir()
            (d / 'フォント/a.sf2').write_bytes(three())
            p = Project(d / 'フォント/a.sf2', Settings(bits=16), [(0, 0)])
            p.open_font()
            first = list(p.plan().sources)[0]
            p.edits = {first: WaveEdit(rate=22050, loop=(500, 1500), crossfade=100), 'unused': WaveEdit()}
            p.save(d / 'p.sf2opl4')
            q, notes = Project.load(d / 'p.sf2opl4')
            q.open_font()
            self.assertEqual((notes, q.settings, q.presets, q.edits), ([], p.settings, p.presets, {first: p.edits[first]}))
            for n, x in (('p.bin', p), ('q.bin', q)):
                x.export(x.plan(), d / n)
            self.assertEqual((d / 'p.bin').read_bytes(), (d / 'q.bin').read_bytes())
            body = json.loads((d / 'p.sf2opl4').read_text(encoding='utf-8'))
            self.assertEqual(body['sf2'], 'フォント/a.sf2')

            (d / 'フォント/a.sf2').write_bytes(three(bank=128))
            self.assertEqual(len(Project.load(d / 'p.sf2opl4')[1]), 1)
            (d / 'フォント/a.sf2').unlink()
            with self.assertRaises(ProjectError):
                Project.load(d / 'p.sf2opl4')

    def test_fitom_bank_tells_where_the_header_table_is(self):
        # FITOM_X の wave_table_header は、512KiB 単位で数えたヘッダ表の位置。200000h なら 4。番地 0 の像には書かない
        with tempfile.TemporaryDirectory() as d:
            Path(d, 'a.sf2').write_bytes(three())
            for layout, header, first in (('rom', None, 0), ('ram', 4, 384)):
                p = Project(Path(d, 'a.sf2'), Settings(layout=layout))
                p.open_font()
                _, files = p.export(p.plan(), Path(d, layout + '.bin'))
                bank = json.loads(files[1].read_text(encoding='utf-8'))
                self.assertEqual(bank.get('wave_table_header'), header)
                waves = {z['wave_index'] for q in bank['patches'] for z in q['zones']}
                self.assertEqual(waves, {first, first + 1, first + 2})

    def test_rom_tones(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / 'a.sf2').write_bytes(three())
            p = Project(d / 'a.sf2', Settings(layout='ram', rom_tones='yrw801'), [(0, 0)])
            p.open_font()
            p.save(d / 'p.sf2opl4')
            q, _ = Project.load(d / 'p.sf2opl4')
            q.open_font()
            self.assertEqual(q.settings.rom_tones, 'yrw801')
            bank, files = q.export(q.plan(), d / 'a.bin')
            self.assertIn('YRW801 の音色表から入れた音色: 128', bank.report)
            self.assertIn('SF2 の音色と番号が同じなので入れなかった YRW801 の音色: 1（0:0）', bank.report)
            read = image.read(files[0].read_bytes())
            self.assertIn('rom_tones=yrw801', read['info'].split('\n'))
            self.assertEqual(sum(x['rom'] for x in read['programs']), 128)
            # FITOM_X は YRW801 の音色を自前で持つので、音色バンクには入れない
            patches = json.loads(files[1].read_text(encoding='utf-8'))['patches']
            self.assertEqual([x['prog'] for x in patches], [0])
            for bad in (Settings(layout='rom', rom_tones='yrw801'), Settings(layout='ram', rom_tones='yrw802')):
                with self.assertRaises(ProjectError):
                    bad.frame()

    def test_rom_tones_take_room(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, 'a.sf2').write_bytes(three())
            p = Project(Path(d, 'a.sf2'), Settings(layout='ram'), [(0, 0)])
            p.open_font()
            _, files = p.export(p.plan(), Path(d, 'plain.bin'), False)
            p.settings.size = files[0].stat().st_size + 4000
            self.assertTrue(p.plan().fits)
            p.settings.rom_tones = 'yrw801'
            self.assertFalse(p.plan().fits)
            # 周波数を下げて収めた像が、書いても枠に収まる。付随情報を数え漏らすと、書くときに溢れる
            p.settings.fit = True
            plan = p.plan()
            self.assertTrue(plan.fits)
            _, files = p.export(plan, Path(d, 'rom.bin'), False)
            self.assertLessEqual(files[0].stat().st_size, p.settings.size)

    def test_rejects_other_files(self):
        with tempfile.TemporaryDirectory() as d:
            for i, text in enumerate(('{}', '[]', 'x', '{"format": "sf2opl4-project", "version": 99}')):
                f = Path(d, f'{i}.sf2opl4')
                f.write_text(text)
                with self.assertRaises(ProjectError):
                    Project.load(f)


class Playing(unittest.TestCase):
    def test_note_has_the_right_pitch_before_and_after(self):
        # 音色のノート 64 は、周期 80・44100Hz・基準ノート 60 の波形を 4 半音上で鳴らす
        want = 44100 / 80 * 2 ** (4 / 12)
        ids = list(planned(three()).sources)
        p = planned(three(), {ids[1]: WaveEdit(rate=9000)})
        for original in (False, True):
            voices = player.note(p, (0, 0), 64, 100, original)
            x = player.render(voices, 1, .1)
            self.assertEqual(len(voices), 1)
            self.assertAlmostEqual(1200 * math.log2(pitch_of(x[:40000, 0], want) / want), 0, delta=2)

    def test_loudness_is_the_same_before_and_after(self):
        p = planned(three())
        a, b = (np.sqrt((player.render(player.note(p, (0, 0), 50, 100, o), .5, 0) ** 2).mean()) for o in (False, True))
        self.assertAlmostEqual(20 * math.log10(a / b), 0, delta=.2)

    def test_note_outside_the_zones_is_silent(self):
        self.assertEqual(player.note(planned(three()), (0, 0), 20, 100), [])

    def test_release_and_one_shot(self):
        p = planned(three())
        x = player.render(player.note(p, (0, 0), 60, 127), .3, .3)
        self.assertGreater(np.abs(x[:12000]).max(), .1)
        self.assertEqual(np.abs(x[-4000:]).max(), 0)
        ids = list(p.sources)
        q = planned(three(), {ids[1]: WaveEdit(one_shot=True)})
        for original in (False, True):
            y = player.render(player.note(q, (0, 0), 60, 127, original), .5, 0)
            self.assertGreater(np.abs(y[3000:3900]).max(), .05)
            self.assertLess(np.abs(y[4100:]).max(), 1e-6)

    def test_vibrato_depth_matches_the_manual(self):
        flat = player.Voice(np.array(sine(1000, 20), float), 100, 9 * 1536, bytes((0, 0xF0, 0, 0xFF, 0)), 0)
        deep = player.Voice(flat.pcm, 100, 9 * 1536, bytes((4 << 3 | 7, 0xF0, 0, 0xFF, 0)), 0)
        n = 44100

        def swing(v):
            """ゼロ交差の間隔から求めた、1 周期ごとの音程のずれ（セント）"""
            x = player.render_voice(v, n, n)[:, 0]
            i = np.flatnonzero((x[:-1] < 0) & (x[1:] >= 0))
            return 1200 * np.log2(20 / np.diff(i + x[i] / (x[i] - x[i + 1])))
        self.assertAlmostEqual(swing(deep).max(), 79.3, delta=1)
        self.assertAlmostEqual(swing(deep).min(), -83.1, delta=1)      # F-number で -48/1024
        self.assertLess(np.abs(swing(flat)).max(), .1)


if __name__ == '__main__':
    unittest.main()
