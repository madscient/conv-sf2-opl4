"""試聴のための AWM の再生。エミュレータの DLL を使わずに、実チップの動きを numpy で計算する。

エンベロープ・LFO・読み出しの補間を持つ。ミキサーと FM 部は無い。出力は 44100Hz のステレオ。
"""
from dataclasses import dataclass

import numpy as np

from . import awm

RATE = awm.CHIP_RATE
FULL = 0.5                      # 最大の振幅の波形を最大の音量で鳴らしたときの出力
_ATTACK = np.array(awm.attack_curve(), float)


@dataclass
class Voice:
    pcm: np.ndarray             # -32768〜32767 の尺度
    loop: int                   # None ならループせずに終わる
    pitch: float                # 1/128 半音。doc/format.md の pitch
    regs: bytes                 # 波形ヘッダの最後の 5 バイト
    level: float                # Total Level（0.375dB 単位）
    pan: int = 0


def _envelope(regs, octave, fnum, held, count):
    """サンプルごとの減衰の段数。held はキーオンから離すまでのサンプル数"""
    _, ar_d1, dl_d2, rc_rr, _ = regs
    speed = [awm._speed(awm.effective_rate(r, rc_rr >> 4, octave, fnum))
             for r in (ar_d1 >> 4, ar_d1 & 15, dl_d2 & 15, rc_rr & 15)]
    instant = awm.effective_rate(ar_d1 >> 4, rc_rr >> 4, octave, fnum) >= 63
    sustain = (31 if dl_d2 >> 4 == 15 else dl_d2 >> 4) * 32

    n = np.arange(max(held, 1), dtype=float)
    if instant:
        top, env = 0.0, np.zeros(len(n))
    elif speed[0]:
        top = (len(_ATTACK) - 1) / speed[0]
        env = _ATTACK[np.minimum(n * speed[0], len(_ATTACK) - 1).astype(int)]
    else:
        top, env = np.inf, np.full(len(n), float(awm.ENV_SILENT))
    after = n > top
    first = np.minimum((n[after] - top) * speed[1], sustain) if sustain else np.zeros(after.sum())
    turn = top + (sustain / speed[1] if sustain and speed[1] else np.inf if sustain else 0)
    env[after] = first + np.maximum(n[after] - turn, 0) * speed[2]
    rest = np.arange(1, count - len(n) + 1) * speed[3] + env[-1]
    return np.concatenate([env, rest])[:count]


def _triangle(cycles):
    """0 から上がって 1、-1、0 と動く三角波"""
    x = (cycles + 0.25) % 1
    return 1 - np.abs(x * 4 - 2)


def _read(pcm, loop, end, pos):
    """サンプルの間を直線で補間して読む。最後のサンプルの次は、ループの始まり"""
    i = np.minimum(pos.astype(int), end - 1)
    after = np.where(i + 1 < end, i + 1, loop)
    frac = pos - i
    return pcm[i] * (1 - frac) + pcm[after] * frac


def render_voice(v, held, count):
    octave, fnum = awm.octave_fnum(v.pitch)
    env = _envelope(v.regs, octave, fnum, held, count)
    speed, vib, am = v.regs[0] >> 3 & 7, v.regs[0] & 7, v.regs[4] & 7
    scale = 2.0 ** (octave - 1) / 1024
    if vib or am:
        cycles = np.arange(count) * awm.LFO_HZ[speed] / RATE
    if am:
        env = env + (1 - np.abs(cycles % 1 * 2 - 1)) * awm.AM_DB[am] / awm.ENV_DB
    if vib:
        step = (1024 + fnum + _triangle(cycles) * awm.VIB_STEPS[vib]) * scale
        pos = np.concatenate([[0], np.cumsum(step)[:-1]])
    else:
        pos = np.arange(count) * ((1024 + fnum) * scale)

    pcm, end = v.pcm, len(v.pcm)
    if v.loop is None:
        pcm, loop = np.concatenate([pcm, np.zeros(2)]), end
        end += 1
    else:
        loop = v.loop
    pos = np.where(pos < end, pos, loop + (pos - loop) % (end - loop))
    wave = _read(pcm, loop, end, pos)

    gain = 10 ** (-(env * awm.ENV_DB + v.level * awm.TL_DB) / 20)
    wave = np.where(env < awm.ENV_SILENT, wave * gain, 0) * (FULL / 32768)
    # 定位は片側だけを 1 段 3dB で下げる。7 で片側が消える
    side = 0 if abs(v.pan) >= 7 else 10 ** (-3 * abs(v.pan) / 20)
    return np.stack([wave * (side if v.pan > 0 else 1), wave * (side if v.pan < 0 else 1)], 1)


def render(voices, held, rest):
    """held 秒押して離し、rest 秒の余韻までを [サンプル][左右] の実数（±1）で返す"""
    n, count = int(held * RATE), int((held + rest) * RATE)
    out = np.zeros((count, 2))
    for v in voices:
        out += render_voice(v, n, count)
    return out


def level_of(velocity):
    """ベロシティによる減衰（Total Level の段数）。CC#7・CC#11 が最大のときの、GM の 40·log10(v/127) dB"""
    return 127 - velocity


def note(plan, preset, key, velocity, original=False):
    """計画の中の音色を 1 ノート鳴らすときの Voice の列

    original なら、標本化周波数を下げる前・符号化する前の波形で鳴らす。音程・音量・エンベロープは同じにする。
    """
    out = []
    for z in plan.zones(preset):
        if not (z.key[0] <= key <= z.key[1] and z.vel[0] <= velocity <= z.vel[1]):
            continue
        source = plan.order[z.wave].source
        pitch = (key - 60) * 128 * z.key_scaling / 100 + 60 * 128 + z.pitch_offset
        level = min(max(z.tone_attenuate - 8 + level_of(velocity), 0), 126)
        out.append(_voice(plan, source, plan.registers(z.wave), pitch, level, z.pan, original))
    return out


def _voice(plan, source, regs, pitch, level, pan, original):
    return make_voice(source, plan.data(source), plan.options.bits, regs, pitch, level, pan, original)


def make_voice(source, data, bits, regs, pitch, level, pan=0, original=False):
    """pitch と level は、符号化した波形（data）を鳴らすときの値。original なら、元の波形で同じ音になるように直す"""
    if original:
        return Voice(source.pcm, source.loop, pitch + 0x600 * np.log2(source.rate / data.rate), regs,
                     level - data.gain_steps, pan)
    return Voice(awm.decode(data.encoded, bits, len(data.pcm)).astype(float), data.loop, pitch, regs, level, pan)
