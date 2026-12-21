"""波形の表示、ループの継ぎ目の表示、鍵盤。"""
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

START, END, MIX = QColor(40, 160, 90), QColor(210, 80, 60), QColor(220, 160, 30)
FIRST_KEY, LAST_KEY = 21, 108
BLACK = {1, 3, 6, 8, 10}
NAMES = ('C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B')


def key_name(key):
    return f'{NAMES[key % 12]}{key // 12 - 1}'


def _faint(color, alpha):
    c = QColor(color)
    c.setAlpha(alpha)
    return c


def _draw_wave(p, rect, x, first, last, color):
    """x の first〜last（実数のサンプル位置）を rect いっぱいに描く"""
    width = max(int(rect.width()), 1)
    per = (last - first) / width
    mid, scale = rect.center().y(), rect.height() / 2 / 32768 * 0.95
    p.setPen(QPen(color, 1))
    if per <= 2:
        a, b = max(int(first), 0), min(int(last) + 2, len(x))
        if b > a:
            p.drawPolyline(QPolygonF([QPointF(rect.left() + (i - first) / per, mid - v * scale)
                                      for i, v in zip(range(a, b), x[a:b].tolist())]))
        return
    edge = np.clip((first + np.arange(width + 1) * per).astype(int), 0, len(x))
    for column, (a, b) in enumerate(zip(edge[:-1].tolist(), edge[1:].tolist())):
        if b > a:
            part = x[a:b]
            left = rect.left() + column
            p.drawLine(QPointF(left, mid - float(part.max()) * scale), QPointF(left, mid - float(part.min()) * scale + 1))


class WaveView(QWidget):
    """波形の全体。緑の線がループの始まり、赤の線がループの終わり。線は動かせる"""
    loopMoved = Signal(int, int, bool)      # 始まり、終わり、手を離したか

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(130)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.x, self.loop, self.end, self.mix = np.zeros(0), None, 0, 0
        self.first, self.last = 0.0, 1.0
        self._drag = None

    def set_wave(self, x):
        self.x = x
        self.first, self.last = 0.0, float(max(len(x), 1))
        self.update()

    def set_loop(self, loop, end, mix=0):
        self.loop, self.end, self.mix = loop, end, mix
        self.update()

    def _to_x(self, sample):
        return (sample - self.first) / (self.last - self.first) * self.width()

    def _to_sample(self, x):
        return self.first + x / max(self.width(), 1) * (self.last - self.first)

    def paintEvent(self, _event):
        p = QPainter(self)
        area = QRectF(self.rect())
        p.fillRect(area, self.palette().base())
        if not len(self.x):
            return
        text = self.palette().text().color()
        if self.loop is not None:
            a, b = self._to_x(self.loop), self._to_x(self.end)
            p.fillRect(QRectF(a, 0, b - a, area.height()), _faint(START, 28))
            if self.mix:
                m = self._to_x(self.end - self.mix)
                p.fillRect(QRectF(m, 0, b - m, area.height()), _faint(MIX, 60))
        p.setPen(QPen(_faint(text, 60), 1))
        p.drawLine(QPointF(0, area.center().y()), QPointF(area.width(), area.center().y()))
        _draw_wave(p, area, self.x, self.first, self.last, _faint(text, 190))
        # 使わない部分を薄くする
        used = self._to_x(self.end)
        if used < area.width():
            p.fillRect(QRectF(used, 0, area.width() - used, area.height()), _faint(self.palette().base().color(), 170))
        for sample, color in ((self.loop, START), (self.end, END)):
            if sample is not None:
                x = self._to_x(sample)
                p.setPen(QPen(color, 2))
                p.drawLine(QPointF(x, 0), QPointF(x, area.height()))

    def _near(self, x):
        marks = [(abs(self._to_x(s) - x), name) for name, s in (('end', self.end), ('loop', self.loop)) if s is not None]
        near = min(marks, default=(99, None))
        return near[1] if near[0] <= 6 else None

    def mousePressEvent(self, e):
        x = e.position().x()
        name = self._near(x) if e.button() == Qt.MouseButton.LeftButton else None
        self._drag = (name, x, self.first, self.last)

    def mouseMoveEvent(self, e):
        x = e.position().x()
        if self._drag is None:
            self.setCursor(Qt.CursorShape.SizeHorCursor if self._near(x) else Qt.CursorShape.ArrowCursor)
            return
        name, start, first, last = self._drag
        if name is None:
            self._show(first - (x - start) / max(self.width(), 1) * (last - first), last - first)
            return
        at = int(round(self._to_sample(x)))
        loop = 0 if self.loop is None else self.loop
        if name == 'loop':
            loop = min(max(at, 0), self.end - 2)
        else:
            self.end = min(max(at, loop + 2), len(self.x))
        if self.loop is not None:
            self.loop = loop
        self.update()
        self.loopMoved.emit(loop, self.end, False)

    def mouseReleaseEvent(self, _event):
        if self._drag and self._drag[0]:
            self.loopMoved.emit(self.loop or 0, self.end, True)
        self._drag = None

    def wheelEvent(self, e):
        if len(self.x):
            self.zoom(0.8 ** (e.angleDelta().y() / 120), self._to_sample(e.position().x()))

    def zoom(self, factor, center):
        span = min(max((self.last - self.first) * factor, 32), len(self.x))
        self._show(center - (center - self.first) * span / (self.last - self.first), span)

    def _show(self, first, span):
        first = min(max(first, 0), len(self.x) - span)
        self.first, self.last = first, first + span
        self.update()


class SeamView(QWidget):
    """ループの継ぎ目。左半分が終わりの直前、右半分が始まりの直後。鳴らすとこの順に続く"""
    HALF = 160

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(220, 130)
        self.x, self.loop, self.end = np.zeros(0), None, 0

    def set_loop(self, x, loop):
        self.x, self.loop, self.end = x, loop, len(x)
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        area = QRectF(self.rect())
        p.fillRect(area, self.palette().base())
        text = self.palette().text().color()
        if self.loop is None:
            p.setPen(_faint(text, 130))
            p.drawText(area, Qt.AlignmentFlag.AlignCenter, 'ループなし')
            return
        half = area.width() / 2
        left, right = QRectF(0, 0, half, area.height()), QRectF(half, 0, half, area.height())
        n = self.HALF
        # 薄い線は、継ぎ目が完全に合うときに重なるはずの、ループの始まりの直前の音
        p.save()
        p.setClipRect(left)
        _draw_wave(p, left, self.x, self.loop - n, self.loop, _faint(START, 150))
        _draw_wave(p, left, self.x, self.end - n, self.end, text)
        p.restore()
        turn = self.x[self.loop:]
        p.setClipRect(right)
        _draw_wave(p, right, np.resize(turn, max(n + 2, len(turn))), 0, n, text)
        p.setClipping(False)
        p.setPen(QPen(END, 1, Qt.PenStyle.DashLine))
        p.drawLine(QPointF(half, 0), QPointF(half, area.height()))


class Keyboard(QWidget):
    pressed = Signal(int)
    released = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(64)
        self.setMaximumHeight(110)
        self.keys, self.root, self.down = range(0), None, None
        whites = [k for k in range(FIRST_KEY, LAST_KEY + 1) if k % 12 not in BLACK]
        self.white = {k: i for i, k in enumerate(whites)}

    def set_range(self, keys, root=None):
        """鳴る範囲と、基準ノートに印を付ける"""
        self.keys, self.root = keys, root
        self.update()

    def _rect(self, key):
        w = self.width() / len(self.white)
        if key in self.white:
            return QRectF(self.white[key] * w, 0, w, self.height())
        return QRectF((self.white[key - 1] + 1) * w - w * 0.3, 0, w * 0.6, self.height() * 0.62)

    def key_at(self, point):
        black = [k for k in range(FIRST_KEY, LAST_KEY + 1) if k not in self.white]
        for k in (*black, *self.white):
            if self._rect(k).contains(point):
                return k
        return None

    def paintEvent(self, _event):
        p = QPainter(self)
        for black in (False, True):
            for k in range(FIRST_KEY, LAST_KEY + 1):
                if (k in self.white) is black:
                    continue
                r = self._rect(k)
                color = QColor(45, 45, 48) if black else QColor(250, 250, 248)
                if k == self.down:
                    color = MIX
                elif k in self.keys:
                    color = QColor(40, 110, 80) if black else QColor(190, 232, 208)
                p.fillRect(r, color)
                p.setPen(QPen(QColor(120, 120, 120), 1))
                p.drawRect(r)
                if k == self.root:
                    p.setBrush(END)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.drawEllipse(QPointF(r.center().x(), r.bottom() - 8), 3.5, 3.5)
                    p.setBrush(Qt.BrushStyle.NoBrush)
                if not black and k % 12 == 0 and k != self.root:
                    p.setPen(QColor(110, 110, 110))
                    p.drawText(r.adjusted(0, 0, 0, -2), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
                               key_name(k))

    def _press(self, point):
        key = self.key_at(point)
        if key != self.down:
            if self.down is not None:
                self.released.emit()
            self.down = key
            self.update()
            if key is not None:
                self.pressed.emit(key)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._press(e.position())

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.MouseButton.LeftButton:
            self._press(e.position())
        else:
            key = self.key_at(e.position())
            self.setToolTip('' if key is None else f'{key_name(key)}（{key}）')

    def mouseReleaseEvent(self, _event):
        if self.down is not None:
            self.down = None
            self.update()
            self.released.emit()
