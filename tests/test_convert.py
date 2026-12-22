"""変換の試験。期待値は、書式の文書・SF2 の規格・手計算から取り、変換器の式からは作らない。

    py -m unittest discover -s tests
"""
import math
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
import make_sf2
from sf2opl4 import awm, build, envelope, image, resample, rom_tones, sf2, yrw801

SAMPLE, INST, KEYS, VELS, MODES, ROOTKEY, ATT, PAN = 53, 41, 43, 44, 54, 58, 48, 17


def sine(n, period, amp=20000):
    return [round(amp * math.sin(2 * math.pi * i / period)) for i in range(n)]


def convert(font, layout='rom', **options):
    f = sf2.SoundFont(font)
    lay = image.LAYOUTS[layout]
    info = image.info_text([('name', f.info.get('INAM'))])
    o = build.Options(wave_limit=lay.waves, capacity=options.pop('capacity', lay.capacity),
                      overhead=image.Overhead(lay, info), **options)
    b = build.build(f, f.presets, o)
    return b, image.write(b, lay, info)


def simple(zones, samples=None, bank=0):
    samples = samples or [('sine', sine(1000, 100), 44100, 60, 0, (100, 900), 1, 0)]
    return make_sf2.build(samples, [('inst', zones)], [(bank, 0, 'preset', [[(INST, 0)]])])


class Encoding(unittest.TestCase):
    def test_12bit_layout(self):
        # 2 サンプル 123h・ABCh は、上位 8bit・下位 4bit どうし（後の標本が上）・上位 8bit の順に並ぶ
        self.assertEqual(awm.encode([0x1230, 0xABC0 - 0x10000], 12), bytes([0x12, 0xC3, 0xAB]))

    def test_roundtrip(self):
        x = np.array([0, 16, -16, 32752, -32768, 4096, -4096])
        for bits in (12, 16):
            self.assertEqual(awm.decode(awm.encode(x, bits), bits, len(x)).tolist(), x.tolist())
        self.assertEqual(awm.data_size(12, 7), len(awm.encode(x, 12)))

    def test_header_matches_genuine_rom(self):
        # 純正 ROM の波形 300 のヘッダ。番地 19D697h、ループ 11236、長さ 19762
        want = bytes.fromhex('59d6972be4b2ce00f2130800')
        self.assertEqual(awm.header(12, 0x19D697, 11236, 19762, bytes.fromhex('00f2130800')), want)

    def test_pitch_of_native_rate(self):
        # 44100Hz のまま読むのは Octave=1・F-number=0（像を描画して確かめた値）
        self.assertEqual(awm.octave_fnum(awm.pitch_of_rate(44100)), (1, 0))
        self.assertEqual(awm.octave_fnum(awm.pitch_of_rate(22050)), (0, 0))


class Envelope(unittest.TestCase):
    def test_decay_speed_matches_manual(self):
        # マニュアルの DAMP の値：実効レート 48 で、-12dB まで 256 サンプル
        self.assertAlmostEqual(12 / awm.decay_db_per_s(48) * 44100, 256, delta=1)

    def test_sustained_and_percussive(self):
        def regs(**k):
            e = envelope.Envelope(**{**dict(attack=.001, hold=.001, decay=.001, sustain=0, release=.001), **k})
            return envelope.registers(e, [60], lambda n: awm.PITCH_NATIVE)
        flat = regs()
        self.assertEqual((flat[1], flat[2]), (0xF0, 0x00))
        half = regs(sustain=12, decay=1)
        self.assertEqual(half[2] >> 4, 4)               # 3dB 刻みの 4
        self.assertEqual(half[2] & 15, 0)               # 届いたら保つ
        self.assertGreater(half[1] & 15, 0)
        slow, fast = (awm.effective_rate(r[1] & 15, r[3] >> 4, 1, 0)
                      for r in (regs(sustain=100, decay=20), regs(sustain=100, decay=.5)))
        self.assertAlmostEqual(math.log2(awm.decay_db_per_s(slow) / 5), 0, delta=.3)
        self.assertAlmostEqual(math.log2(awm.decay_db_per_s(fast) / 200), 0, delta=.3)


class Resample(unittest.TestCase):
    def test_loop_length_is_whole_and_tone_survives(self):
        # 1 周期 100.5 サンプル、ループは 10 周期ぶんの 1005 サンプル
        x = np.sin(2 * np.pi * np.arange(3005) / 100.5) * 10000
        y, loop, ratio = resample.resample(x, 2000, 0.5, 64)
        length = len(y) - loop
        self.assertAlmostEqual(length / ratio, 1005)
        long = np.concatenate([y, np.tile(y[loop:], 20)])
        want = 10000 * np.sin(2 * np.pi * (np.arange(len(long)) - loop + 2000 * ratio) / (100.5 * ratio))
        # 端（始まりの無音との境）を除いて、元の正弦波の続きになる
        self.assertLess(np.abs(long[100:] - want[100:]).max(), 30)

    def test_short_loop_is_unrolled(self):
        y, loop, ratio = resample.resample(np.arange(50.), 30, 1, 64)
        self.assertEqual((ratio, loop), (1, 30))
        self.assertGreaterEqual(len(y) - loop, 64)
        self.assertEqual((len(y) - loop) % 20, 0)

    def test_loss_falls_on_bright_sound(self):
        t = np.arange(8192) / 44100
        dark, bright = np.sin(2 * np.pi * 200 * t), np.sin(2 * np.pi * 200 * t) + np.sin(2 * np.pi * 9000 * t)
        a, b = (resample.loss_curve(x, 44100, [1, .25])[1] for x in (dark, bright))
        self.assertLess(a, 0.01)
        self.assertGreater(b, 0.2)


class Reading(unittest.TestCase):
    def test_generators_add_and_ranges_intersect(self):
        font = make_sf2.build(
            [('s', sine(1000, 100), 44100, 60, 0, (100, 900), 1, 0)],
            [('i', [[(ATT, 100)], [(KEYS, (10, 80)), (SAMPLE, 0)], [(KEYS, (81, 90)), (ATT, 30), (SAMPLE, 0)]])],
            [(0, 5, 'p', [[(51, 1)], [(KEYS, (40, 85)), (ATT, 20), (INST, 0)]])])
        p, = sf2.SoundFont(font).presets
        self.assertEqual([(z.key, z.g(ATT), z.g(51)) for z in p.zones], [((40, 80), 120, 1), ((81, 85), 50, 1)])

    def test_rejects_other_files(self):
        with self.assertRaises(sf2.Sf2Error):
            sf2.SoundFont(b'RIFF\x04\0\0\0WAVE')


class Building(unittest.TestCase):
    def test_overlapping_zones_become_layers_without_holes(self):
        loud, soft = [(KEYS, (0, 60)), (ATT, 0), (SAMPLE, 0)], [(KEYS, (50, 127)), (ATT, 0), (PAN, 500), (SAMPLE, 1)]
        samples = [(n, sine(1000, 100, a), 44100, 60, 0, (100, 900), 1, 0) for n, a in (('loud', 20000), ('soft', 2000))]
        b, _ = convert(simple([loud, soft], samples))
        got = {(z.layer, z.key, b.waves[z.wave].source.name, z.pan) for z in b.programs[0].zones}
        self.assertEqual(got, {(0, (0, 60), 'loud', 0), (1, (50, 60), 'soft', 7), (0, (61, 127), 'soft', 7)})

    def test_stereo_pair_is_mixed(self):
        a, c = sine(1000, 100, 10000), [0] * 1000
        samples = [('L', a, 44100, 60, 0, (100, 900), 4, 1), ('R', c, 44100, 60, 0, (100, 900), 2, 0)]
        b, _ = convert(simple([[(PAN, -500), (MODES, 1), (SAMPLE, 0)], [(PAN, 500), (MODES, 1), (SAMPLE, 1)]], samples))
        z, = b.programs[0].zones
        self.assertEqual((z.pan, len(b.waves)), (0, 1))
        self.assertAlmostEqual(np.abs(b.waves[0].source.pcm).max(), 5000, delta=5)

    def test_same_sound_shares_a_wave(self):
        b, _ = convert(simple([[(KEYS, (0, 59)), (SAMPLE, 0)], [(KEYS, (60, 127)), (ATT, 100), (SAMPLE, 0)]]))
        z = b.programs[0].zones
        self.assertEqual((len(b.waves), len(z)), (1, 2))
        # 10dB × 0.4 = 4dB。0.375dB 刻みで 11 段
        self.assertEqual(z[1].tone_attenuate - z[0].tone_attenuate, 11)

    def test_doubled_zone_becomes_one_louder(self):
        one, _ = convert(simple([[(ATT, 200), (SAMPLE, 0)]]))
        two, _ = convert(simple([[(ATT, 200), (SAMPLE, 0)]] * 2))
        a, b = one.programs[0].zones, two.programs[0].zones
        self.assertEqual((len(a), len(b)), (1, 1))
        self.assertEqual(a[0].tone_attenuate - b[0].tone_attenuate, 16)     # 2 倍は 6.02dB
        three, _ = convert(simple([[(ATT, 200), (SAMPLE, 0)]] * 3))
        self.assertEqual(a[0].tone_attenuate - three.programs[0].zones[0].tone_attenuate, 25)  # 3 倍は 9.54dB

    def test_pan_keeps_the_difference_between_sides(self):
        b, _ = convert(simple([[(KEYS, (i, i)), (PAN, p), (SAMPLE, 0)] for i, p in enumerate((0, 250, -250, 500, -500))]))
        # パワー一定の定位で 3/4 の位置は、左右の差が 7.7dB。3dB 刻みで 3 段
        self.assertEqual([z.pan for z in b.programs[0].zones], [0, 3, -3, 7, -7])

    def test_dropped_layer_leaves_its_loudness(self):
        samples = [(n, sine(1000, p, 10000), 44100, 60, 0, (100, 900), 1, 0) for n, p in (('x', 100), ('y', 80))]
        font = simple([[(ATT, 200), (SAMPLE, 0)], [(ATT, 200), (SAMPLE, 1)]], samples)
        both, one = convert(font)[0].programs[0].zones, convert(font, max_layers=1)[0].programs[0].zones
        self.assertEqual((len(both), len(one)), (2, 1))
        self.assertEqual(both[0].tone_attenuate - one[0].tone_attenuate, 8)     # 3dB

    def test_overflow_stops_unless_fit(self):
        rng = np.random.default_rng(1)
        samples = [(f'n{i}', rng.integers(-9000, 9000, 20000).tolist(), 44100, 30 + 5 * i, 0, (100, 19900), 1, 0)
                   for i in range(12)]
        font = simple([[(KEYS, (28 + 5 * i, 32 + 5 * i)), (MODES, 1), (SAMPLE, i)] for i in range(12)], samples)
        with self.assertRaises(build.BuildError):
            convert(font, capacity=150000)
        b, data = convert(font, capacity=150000, fit=True)
        self.assertLessEqual(len(data), 150000)
        covered = sorted(k for z in b.programs[0].zones for k in range(z.key[0], z.key[1] + 1))
        self.assertEqual(covered, list(range(28, 88)))

    def test_drum_notes_are_never_replaced(self):
        samples = [(f'd{i}', sine(20000, 20 + i), 44100, 60, 0, (0, 0), 1, 0) for i in range(6)]
        zones = [[(KEYS, (40 + i, 40 + i)), (SAMPLE, i)] for i in range(6)]
        b, _ = convert(simple(zones, samples, bank=128), capacity=60000, fit=True)
        self.assertEqual([b.waves[z.wave].source.name for z in b.programs[0].zones], [f'd{i}' for i in range(6)])

    def test_long_sample_is_brought_under_the_limit(self):
        b, _ = convert(simple([[(SAMPLE, 0)]], [('long', sine(150000, 100), 44100, 60, 0, (0, 0), 1, 0)]))
        d, = b.data.values()
        self.assertLessEqual(d.length, 65535)
        self.assertAlmostEqual((d.length - 64) / d.rate, 150000 / 44100, delta=0.01)


class Format(unittest.TestCase):
    """doc/format.md の表を手で写した読み方で、像を読む"""

    def check(self, layout, table, base, first):
        b, data = convert(simple([[(KEYS, (0, 59)), (MODES, 1), (SAMPLE, 0)], [(KEYS, (60, 99)), (57, 3), (SAMPLE, 0)]]),
                          layout)
        self.assertEqual(data[table:table + 8], b'OPL4AWM\x1a')
        major, minor, head, size, at, wave, count, total, chunks = struct.unpack_from('<BBHIIHHIH', data, table + 8)
        self.assertEqual((major, minor, head, at, wave, count, total, chunks),
                         (1, 1, 32, base, first, 2, len(data), 4))
        found = {}
        for i in range(chunks):
            cid, off, length, n, stride = struct.unpack_from('<4sIIHH', data, table + head + 16 * i)
            self.assertEqual((off % 4, length), (0, n * stride))
            found[cid] = off, n, stride
        off, n, stride = found[b'PROG']
        self.assertEqual((n, stride), (1, 32))
        bank, prog, flags, zone, zones, layers = struct.unpack_from('<HBBHHB', data, off)
        self.assertEqual((bank, prog, flags, zone, zones, layers), (0, 0, 0, 0, 2, 1))
        self.assertEqual(data[off + 12:off + 32].rstrip(b'\0'), b'preset')
        off, n, stride = found[b'ZONE']
        self.assertEqual((n, stride), (2, 16))
        rows = [struct.unpack_from('<4BHhHBBbBB', data, off + 16 * i) for i in range(2)]
        self.assertEqual([r[:4] for r in rows], [(0, 59, 0, 127), (60, 99, 0, 127)])
        self.assertEqual({r[4] for r in rows}, {first, first + 1})
        # 44100Hz・基準ノート 60 の波形：ノート 60 で 13824 になるので、7680 との差が入る
        self.assertEqual([r[5:7] for r in rows], [(13824 - 7680, 100)] * 2)
        self.assertEqual([r[11] for r in rows], [0, 3])
        off, n, stride = found[b'WAVE']
        self.assertEqual((n, stride), (2, 32))
        self.assertEqual({struct.unpack_from('<IBB', data, off + 32 * i + 20) for i in range(2)}, {(44100, 60, 0), (44100, 60, 1)})
        for i in range(2):
            h = data[12 * i:12 * i + 12]
            address = (h[0] & 0x3F) << 16 | h[1] << 8 | h[2]
            self.assertGreaterEqual(address, base + table + size)
            self.assertLess(address, base + len(data))
        off, n, stride = found[b'INFO']
        self.assertEqual(data[off:off + n], b'name=test font\0')
        return data

    def test_rom(self):
        self.check('rom', 0x1800, 0, 0)

    def test_ram(self):
        data = self.check('ram', 0x600, 0x200000, 384)
        whole = image.read(bytes(0x200000) + data)
        self.assertEqual(whole['programs'], image.read(data)['programs'])

    def test_command(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d, 'a.sf2'), Path(d, 'a.bin')
            src.write_bytes(simple([[(SAMPLE, 0)]]))

            def run(*args):
                return subprocess.run([sys.executable, '-m', 'sf2opl4', *map(str, args)], cwd=ROOT, capture_output=True,
                                      text=True, encoding='utf-8')
            self.assertEqual(run('convert', src, out).returncode, 0)
            self.assertTrue(Path(d, 'a.bank000.samplezonebank.json').exists())
            self.assertIn('0:0 preset', run('dump', out).stdout)
            bad = run('convert', src, out, '--presets', '0:1')
            self.assertEqual(bad.returncode, 1)
            self.assertIn('0:1-1', bad.stderr)

            self.assertEqual(run('convert', src, out, '--layout', 'ram', '--rom-tones', 'yrw801').returncode, 0)
            shown = run('dump', out).stdout
            self.assertIn('0:1 Bright Acoustic Pian [純正 ROM]', shown)
            self.assertIn(' 波形300(純正 ROM) ', shown)
            self.assertEqual(run('convert', src, out, '--rom-tones', 'yrw801').returncode, 1)


class RomTones(unittest.TestCase):
    """期待値は、Linux の sound/drivers/opl4/yrw801.c の行から手で写した"""

    def test_overlapping_regions_are_split_into_layers(self):
        # Electric Grand Piano。鍵域を分けた 10 個の領域の後に、全鍵域の領域（波形 06Ch）が 1 つある。
        # 表の順で先に当たる方が段 0 なので、全鍵域の領域は、ほかの領域の無いノートでは段 0、あるノートでは段 1
        p = rom_tones.programs('yrw801')[2]
        self.assertEqual((p.bank, p.prog, p.name, p.rom), (0, 2, 'Electric Grand Piano', True))
        wide = (108, 6375, -1, 194)
        split = [((20, 45), 300, 7476), ((46, 51), 301, 6818), ((52, 57), 302, 5901), ((58, 63), 303, 5292),
                 ((64, 69), 304, 4262), ((70, 75), 305, 3627), ((76, 82), 306, 3118), ((83, 88), 307, 2083),
                 ((89, 94), 308, 1446), ((95, 109), 309, 1917)]
        want = [(0, (0, 19), *wide), *[(0, k, w, o, 1, 174) for k, w, o in split], (0, (110, 127), *wide),
                (1, (20, 109), *wide)]
        self.assertEqual([(z.layer, z.key, z.wave, z.pitch_offset, z.pan, z.volume_factor) for z in p.zones], want)
        self.assertEqual({(z.vel, z.key_scaling, z.tone_attenuate, z.exclusive) for z in p.zones}, {((0, 127), 100, 0, 0)})

    def test_every_note_plays_what_alsa_plays(self):
        # ALSA のドライバは、ノートに当てはまる領域を表の順に 2 つまで鳴らす。段の順に当てはまるゾーンが、それと同じ
        progs = rom_tones.programs('yrw801')
        self.assertEqual([(p.bank, p.prog) for p in progs], [(0, n) for n in range(128)] + [(128, 0)])
        self.assertEqual(sum(len(p.zones) for p in progs), 631)
        for p, (_, regions) in zip(progs, [*yrw801.MELODIC, ('', yrw801.DRUMS)]):
            for key in range(128):
                want = [(w, o, s, pan, t, v) for lo, hi, w, o, s, pan, t, v in regions if lo <= key <= hi][:2]
                hits = [z for z in p.zones if z.key[0] <= key <= z.key[1]]
                self.assertEqual([z.layer for z in hits], list(range(len(hits))), (p.prog, key))
                got = [(z.wave, z.pitch_offset, z.key_scaling, z.pan, z.tone_attenuate, z.volume_factor) for z in hits]
                self.assertEqual(got, want, (p.bank, p.prog, key))

    def test_ram_image_carries_rom_programs(self):
        b, _ = convert(simple([[(SAMPLE, 0)]]), 'ram')
        rom, given = rom_tones.merge({(0, 0)}, rom_tones.programs('yrw801'))
        self.assertEqual([(p.bank, p.prog) for p in given], [(0, 0)])
        data = image.write(b, image.LAYOUTS['ram'], b'\0', rom)
        major, minor, head = struct.unpack_from('<BBH', data, 0x600 + 8)
        self.assertEqual((major, minor), (1, 1))
        found = {}
        for i in range(struct.unpack_from('<H', data, 0x600 + 28)[0]):
            cid, off, length, n, stride = struct.unpack_from('<4sIIHH', data, 0x600 + head + 16 * i)
            found[cid] = off, n
        off, n = found[b'PROG']
        progs = [struct.unpack_from('<HBBHH', data, off + 32 * i) for i in range(n)]
        # SF2 の 0:0 が先頭で、ROM の 0:0 の代わり。ROM の音色は bit1 が 1
        self.assertEqual([p[:3] for p in progs], [(0, 0, 0)] + [(0, k, 2) for k in range(1, 128)] + [(128, 0, 3)])
        self.assertEqual(data[off + 32 + 12:off + 64], b'Bright Acoustic Pian')
        zone_at = found[b'ZONE'][0]

        def zones(p):
            return [struct.unpack_from('<4BHhHBBbBB', data, zone_at + 16 * (p[3] + i)) for i in range(p[4])]
        self.assertEqual({z[4] for z in zones(progs[0])}, {384})
        # {0x14, 0x2d, {0x12c,7474,100, 0,0,0x00,0xc8,…}}
        self.assertEqual(zones(progs[1])[0], (20, 45, 0, 127, 300, 7474, 100, 0, 200, 0, 0, 0))
        # ドラムの最初の行 {0x18, 0x18, {0x0cb,6397,100, 3,0,0x00,0xf4,…}}
        self.assertEqual(zones(progs[128])[0], (24, 24, 0, 127, 203, 6397, 100, 0, 244, 3, 0, 0))
        read = image.read(bytes(0x200000) + data)
        self.assertEqual(sum(p['rom'] for p in read['programs']), 128)

    def test_rom_programs_need_the_rom_below(self):
        b, _ = convert(simple([[(SAMPLE, 0)]]), 'rom')
        with self.assertRaises(image.ImageError):
            image.write(b, image.LAYOUTS['rom'], b'\0', rom_tones.programs('yrw801'))


if __name__ == '__main__':
    unittest.main()
