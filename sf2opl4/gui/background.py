"""時間のかかる計算を別のスレッドで走らせる。新しい依頼が来たら、走っているものを止めて替える。"""
import threading

from PySide6.QtCore import QObject, Signal


class Cancelled(Exception):
    pass


class Background(QObject):
    finished = Signal(object, object)       # (結果, 例外)。中止したものは知らせない
    busy = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread, self._next, self._stop = None, None, threading.Event()
        self._ended.connect(self._end)

    _ended = Signal(object, object)

    @property
    def running(self):
        return self._thread is not None

    def start(self, work):
        """work(tick) を走らせる。tick は途中で何度も呼んでもらう"""
        if self._thread is not None:
            self._next = work
            self._stop.set()
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, args=(work,), daemon=True)
        self.busy.emit(True)
        self._thread.start()

    def cancel(self):
        self._next = None
        self._stop.set()

    def wait(self):
        if self._thread is not None:
            self._thread.join()

    def _tick(self):
        if self._stop.is_set():
            raise Cancelled

    def _run(self, work):
        try:
            result, error = work(self._tick), None
        except Exception as e:      # noqa: BLE001  （画面の側で種類ごとに扱う）
            result, error = None, e
        self._ended.emit(result, error)

    def _end(self, result, error):
        self._thread.join()
        self._thread = None
        work, self._next = self._next, None
        if work is not None:
            self.start(work)
            return
        self.busy.emit(False)
        if not isinstance(error, Cancelled):
            self.finished.emit(result, error)
