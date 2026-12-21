"""変換した像を、元の SF2 を FluidSynth で鳴らしたものと比べる。音は出ない。

    py tools/compare_fluidsynth.py SF2 IMAGE --bin DIR [--bin DIR ...] [--key 60] [--velocity 100] [--ymfm-speed]

音色ごとに、音程の差（セント）と、3 つの区間の音量の差（dB）を出す。音量は一定の差が付くので、ばらつきを見る。
--fit で間引いた像では、代用した音や捨てた重ねのぶんだけ音量の差がばらつく。
既定では ymfm のエンベロープの速さを実チップに合わせて描画する。--ymfm-speed で、そのままの速さにする。
libfluidsynth-3.dll も --bin のどこかに要る。
"""
import argparse
import ctypes as C
import os
import sys
from pathlib import Path

import numpy as np

import render
from sf2opl4 import image

ON, REST = 1000, 400
SPANS = ((0.0, 0.15), (0.15, 0.4), (0.7, 1.0))


class Fluid:
    def __init__(self, dll, font):
        os.add_dll_directory(str(dll.parent))
        f = self.f = C.CDLL(str(dll))
        ptr, num = C.c_void_p, C.c_int
        for name, result, *args in (
                ('new_fluid_settings', ptr), ('new_fluid_synth', ptr, ptr),
                ('fluid_settings_setnum', num, ptr, C.c_char_p, C.c_double),
                ('fluid_settings_setint', num, ptr, C.c_char_p, num),
                ('fluid_synth_sfload', num, ptr, C.c_char_p, num),
                ('fluid_synth_program_select', num, ptr, num, num, num, num),
                ('fluid_synth_noteon', num, ptr, num, num, num), ('fluid_synth_noteoff', num, ptr, num, num),
                ('fluid_synth_all_sounds_off', num, ptr, num),
                ('fluid_synth_write_float', num, ptr, num, ptr, num, num, ptr, num, num)):
            getattr(f, name).restype, getattr(f, name).argtypes = result, args
        settings = f.new_fluid_settings()
        f.fluid_settings_setnum(settings, b'synth.sample-rate', float(render.RATE))
        for k in (b'synth.reverb.active', b'synth.chorus.active'):
            f.fluid_settings_setint(settings, k, 0)
        self.synth = f.new_fluid_synth(settings)
        self.font = f.fluid_synth_sfload(self.synth, str(font).encode(), 1)
        if self.font < 0:
            sys.exit(f'FluidSynth が {font} を読めない')

    def _run(self, ms):
        n = ms * render.RATE // 1000
        x = np.zeros((n, 2), np.float32)
        self.f.fluid_synth_write_float(self.synth, n, x.ctypes.data, 0, 2, x.ctypes.data, 1, 2)
        return x.astype(float)

    def note(self, bank, prog, key, velocity):
        self.f.fluid_synth_all_sounds_off(self.synth, 0)
        self._run(300)
        self.f.fluid_synth_program_select(self.synth, 0, self.font, bank, prog)
        self.f.fluid_synth_noteon(self.synth, 0, key, velocity)
        x = self._run(ON)
        self.f.fluid_synth_noteoff(self.synth, 0, key)
        return x


def _spectrum(x):
    n = 1 << 17
    s = np.abs(np.fft.rfft(x * np.hanning(len(x)), n))
    hz = 50 * 2 ** (np.arange(0, 7 * 1200, 2) / 1200)
    v = np.interp(hz * n / render.RATE, np.arange(len(s)), s)
    v = np.log(v + v.max() * 1e-3 + 1e-12)
    return v - v.mean()


def cents(a, b):
    """対数周波数のスペクトルを ±900 セントの範囲でずらし、最もよく重なる位置（2 セント刻み）"""
    a, b = _spectrum(a), _spectrum(b)
    lags = range(-450, 451)
    score = [np.dot(a[max(-k, 0):len(a) - max(k, 0)], b[max(k, 0):len(b) - max(-k, 0)]) for k in lags]
    return lags[int(np.argmax(score))] * 2


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('sf2')
    ap.add_argument('image')
    ap.add_argument('--key', type=int, default=60)
    ap.add_argument('--velocity', type=int, default=100)
    ap.add_argument('--ymfm-speed', action='store_true')
    render.add_arguments(ap)
    a = ap.parse_args()

    data = Path(a.image).read_bytes()
    info = image.read(data)
    jobs = [(p, v) for p in info['programs'] if (v := render.voices(p, a.key, a.velocity))]
    ours = render.render(data, info, [(v, a.key) for _, v in jobs], a.bin, ON, REST, not a.ymfm_speed)
    fluid = Fluid(render.find(a.bin, 'libfluidsynth-3.dll'), Path(a.sf2).resolve())
    cut = lambda x, s: x[int(s[0] * render.RATE):int(s[1] * render.RATE)]
    rows = []
    for (p, v), x in zip(jobs, ours):
        y = fluid.note(p['bank'], p['prog'], a.key, a.velocity)
        c = cents(cut(y, (.15, .6)).sum(1), cut(x, (.15, .6)).sum(1))
        d = [render.db(cut(x, s)) - render.db(cut(y, s)) for s in SPANS]
        rows.append((c, *d))
        print(f'{p["bank"]}:{p["prog"]:<3d} {p["name"]:20.20s} 段{len(v)} 音程{c:+5d}c  音量'
              + ' '.join(f'{e:+6.1f}' for e in d) + ' dB')
    t = np.array(rows)
    print(f'{len(rows)} 音色。音程の差が 5 セントを超えたもの {(np.abs(t[:, 0]) > 5).sum()}。'
          f'音量の差の中央値 {np.median(t[:, 1:], 0).round(1)}、四分位の幅 '
          f'{(np.percentile(t[:, 1:], 75, 0) - np.percentile(t[:, 1:], 25, 0)).round(1)}')


if __name__ == '__main__':
    main()
