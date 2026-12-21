"""音の出口。描画済みの波形を流し、鍵を離したら余韻のある波形に差し替える。"""
import threading

import numpy as np

from .. import player

HOLD = 6.0              # 押し続けられる秒数
REST = 2.5              # 離した後に描画する秒数
MARGIN = 0.03           # 差し替えの計算が終わるまでに進むぶん


class Sink:
    """sounddevice の出力。最初に鳴らすときに開く"""

    def __init__(self):
        self.lock = threading.Lock()
        self.buffer, self.position, self.stream = None, 0, None

    def start(self, buffer):
        if self.stream is None:
            import sounddevice
            self.stream = sounddevice.OutputStream(samplerate=player.RATE, channels=2, dtype='float32',
                                                   latency='low', callback=self._fill)
            self.stream.start()
        with self.lock:
            self.buffer, self.position = buffer.astype(np.float32), 0

    def replace(self, buffer):
        with self.lock:
            if self.buffer is not None:
                self.buffer = buffer.astype(np.float32)

    def stop(self):
        with self.lock:
            self.buffer = None

    def close(self):
        self.stop()
        if self.stream is not None:
            self.stream.close()
            self.stream = None

    def _fill(self, out, frames, _time, _status):
        out.fill(0)
        with self.lock:
            if self.buffer is None:
                return
            part = self.buffer[self.position:self.position + frames]
            out[:len(part)] = np.clip(part, -1, 1)
            self.position += frames


class NotePlayer:
    """鍵を押して離す、の 1 音"""

    def __init__(self, sink):
        self.sink, self.voices = sink, []

    def press(self, voices):
        self.voices = voices
        if voices:
            self.sink.start(player.render(voices, HOLD, 0))
        else:
            self.sink.stop()

    def release(self):
        if self.voices:
            held = min(self.sink.position / player.RATE + MARGIN, HOLD)
            self.sink.replace(player.render(self.voices, held, REST))
            self.voices = []

    def stop(self):
        self.voices = []
        self.sink.stop()
