"""本体の窓。左で音色と変換の指定を選び、右で波形を直して聴く。"""
import dataclasses
from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QProgressDialog, QPushButton,
                               QSlider, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import awm, build, edit, image, player, rom_tones, sf2
from ..edit import NO_EDIT
from ..project import SUFFIX, Project, ProjectError, Settings
from ..rates import data_length
from ..zones import DRUM_BANK
from .audio import NotePlayer, Sink
from .background import Background
from .widgets import Keyboard, SeamView, WaveView, key_name

SIZES = [('最大', 0), ('2 MiB', 2 << 20), ('1 MiB', 1 << 20), ('640 KiB', 640 << 10), ('512 KiB', 512 << 10),
         ('256 KiB', 256 << 10), ('128 KiB', 128 << 10)]
RATES = (44100, 32000, 22050, 16000, 11025, 8000)
FROM_SF2, BY_HAND, NO_LOOP = range(3)
FAILURES = (build.BuildError, ProjectError, sf2.Sf2Error, image.ImageError, OSError)
COLUMNS = ('状態', '波形', 'ノート', 'ベロシティ', '段', '元の周波数', '変換後', '長さ', '容量', 'ループ')


class Cell(QTableWidgetItem):
    """数で並べ替えられるセル"""

    def __init__(self, text, order=None):
        super().__init__(text)
        self.order = text if order is None else order
        self.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)

    def __lt__(self, other):
        return self.order < other.order


class MainWindow(QMainWindow):
    def __init__(self, sink=None):
        super().__init__()
        self.project, self.path, self.dirty = None, None, False
        self.plan, self.solos, self.cache = None, {}, {}
        self.preset, self.source, self.rows = None, None, []
        self._draft, self._loading = None, False
        self.sink = sink or Sink()
        self.player = NotePlayer(self.sink)
        self.planner, self.writer = Background(self), Background(self)
        self.planner.finished.connect(self._planned)
        self.planner.busy.connect(lambda on: self.working.setText('計算中…' if on else ''))
        self.writer.finished.connect(self._written)
        self.timer = QTimer(self, singleShot=True, interval=250)
        self.timer.timeout.connect(self._request_plan)
        self._build()
        self._show_title()
        self._enable()

    # ---- 組み立て ----

    def _build(self):
        bar = self.addToolBar('操作')
        bar.setMovable(False)
        self.actions_ = {}
        for name, text, key, run in (
                ('open', '開く', QKeySequence.StandardKey.Open, self.ask_open),
                ('save', '保存', QKeySequence.StandardKey.Save, self.save),
                ('save_as', '別名で保存', QKeySequence.StandardKey.SaveAs, self.save_as),
                ('export', '像を書き出す', QKeySequence('Ctrl+E'), self.ask_export)):
            a = QAction(text, self)
            a.setShortcut(key)
            a.triggered.connect(lambda _=False, f=run: f())
            bar.addAction(a)
            self.actions_[name] = a

        self.wave_bar, self.byte_bar = QProgressBar(), QProgressBar()
        for b in (self.wave_bar, self.byte_bar):
            b.setRange(0, 1000)
            b.setMinimumWidth(220)
            b.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.working, self.state = QLabel(), QLabel()
        self.details = QPushButton('変換の内訳')
        self.details.clicked.connect(lambda: self._show_text('変換の内訳', '\n'.join(self.plan.report) or '変えたものはありません。'))
        meter = QHBoxLayout()
        for w, stretch in ((self.wave_bar, 1), (self.byte_bar, 1), (self.state, 2), (self.working, 0), (self.details, 0)):
            meter.addWidget(w, stretch)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self._left())
        split.addWidget(self._right())
        split.setStretchFactor(1, 1)
        split.setSizes([310, 890])
        body = QWidget()
        box = QVBoxLayout(body)
        box.addLayout(meter)
        box.addWidget(split, 1)
        self.body = body
        self.setCentralWidget(body)
        self.setAcceptDrops(True)
        self.resize(1200, 800)
        self.statusBar().showMessage('SF2 かプロジェクトを開いてください（ここへ落としても開けます）')

    def _left(self):
        self.search = QLineEdit(placeholderText='音色を探す', clearButtonEnabled=True)
        self.search.textChanged.connect(self._filter)
        self.tree = QTreeWidget(headerHidden=True, uniformRowHeights=True)
        self.tree.itemChanged.connect(self._checked)
        self.tree.currentItemChanged.connect(lambda item, _: self._select_preset(item))
        gm, none = QPushButton('GM 一式'), QPushButton('全部外す')
        gm.setToolTip('バンク 0 の全部と、最初のドラムセットを選ぶ')
        gm.clicked.connect(lambda: self._check(lambda b, n: b == 0 or (b, n) == self._first_drum()))
        none.clicked.connect(lambda: self._check(lambda b, n: False))
        buttons = QHBoxLayout()
        buttons.addWidget(gm)
        buttons.addWidget(none)

        self.layout_ = QComboBox()
        self.layout_.addItem('純正 ROM と置き換え（512 波形）', 'rom')
        self.layout_.addItem('RAM に足す（128 波形）', 'ram')
        self.rom_tones_ = QComboBox(enabled=False)
        self.rom_tones_.addItem('入れない', '')
        for name in rom_tones.TABLES:
            self.rom_tones_.addItem(name.upper(), name)
        self.rom_tones_.setToolTip('純正 ROM の音色表も像に入れる。像を読むソフトが、ROM の音色と足した音色を同じ表から'
                                   '鳴らせる。RAM に足す像のときだけ選べる。SF2 の音色と番号が同じものは入れない')
        self.size_ = QComboBox()
        self.bits = QComboBox()
        for n in (8, 12, 16):
            self.bits.addItem(f'{n} bit', n)
        self.layers = QComboBox()
        for text, n in (('元のまま', 0), ('1 つ', 1), ('2 つまで', 2)):
            self.layers.addItem(text, n)
        self.max_rate = QComboBox()
        self.max_rate.addItem('なし', 0)
        for r in RATES:
            self.max_rate.addItem(f'{r} Hz', r)
        self.scale = QDoubleSpinBox(minimum=0, maximum=2, singleStep=0.1, decimals=2)
        self.scale.setToolTip('SF2 に書かれた減衰に掛ける倍率。音色の間の音量の釣り合いがおかしいときは 1 を試す')
        self.fit = QCheckBox('収まらなければ自動で間引く')
        self.single = QCheckBox('ベロシティで波形を切り替えない')
        for w in (self.layout_, self.rom_tones_, self.size_, self.bits, self.layers, self.max_rate):
            w.currentIndexChanged.connect(self._settings_changed)
        self.scale.valueChanged.connect(self._settings_changed)
        for w in (self.fit, self.single):
            w.toggled.connect(self._settings_changed)
        form = QFormLayout()
        for text, w in (('置き方', self.layout_), ('ROM の音色表', self.rom_tones_), ('大きさの上限', self.size_),
                        ('ビット数', self.bits), ('周波数の上限', self.max_rate), ('波形の重ね', self.layers),
                        ('減衰の倍率', self.scale)):
            form.addRow(text, w)
        form.addRow(self.fit)
        form.addRow(self.single)

        w = QWidget()
        box = QVBoxLayout(w)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(self.search)
        box.addWidget(self.tree, 1)
        box.addLayout(buttons)
        box.addLayout(form)
        return w

    def _right(self):
        self.scope = QComboBox()
        self.scope.addItems(['選んだ音色の波形', '変換に使う全部の波形'])
        self.scope.currentIndexChanged.connect(self._scope_changed)
        self.heading = QLabel()
        top = QHBoxLayout()
        top.addWidget(self.heading, 1)
        top.addWidget(QLabel('表に出すもの'))
        top.addWidget(self.scope)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(22)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(-1, Qt.SortOrder.AscendingOrder)
        self.table.currentCellChanged.connect(lambda row, *_: self._row_selected(row))
        upper = QWidget()
        box = QVBoxLayout(upper)
        box.setContentsMargins(0, 0, 0, 0)
        box.addLayout(top)
        box.addWidget(self.table)

        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(upper)
        split.addWidget(self._editor())
        split.setSizes([300, 420])
        return split

    def _editor(self):
        self.wave_name = QLabel('波形を選んでください')
        self.view, self.seam = WaveView(), SeamView()
        self.view.setToolTip('緑：ループの始まり、赤：終わり。線を引いて動かす。ホイールで拡大、何も無い所を引いて移動')
        self.seam.setToolTip('ループの継ぎ目。左が終わりの直前、右が始まりの直後。薄い線と重なるほど滑らかにつながる')
        self.view.loopMoved.connect(self._loop_moved)
        views = QHBoxLayout()
        views.addWidget(self.view, 3)
        views.addWidget(self.seam, 1)

        self.mode = QComboBox()
        self.mode.addItems(['SF2 のまま', '手動', 'ループなし'])
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.loop_start, self.loop_end = QSpinBox(), QSpinBox()
        for w in (self.loop_start, self.loop_end):
            w.setKeyboardTracking(False)
            w.setGroupSeparatorShown(True)
            w.valueChanged.connect(lambda _: self._loop_typed())
        self.find = QPushButton('合う位置を探す')
        self.find.setToolTip('終わりを動かさずに、始まりを前後 20 ミリ秒の中で動かして、継ぎ目が最もよく合う所を選ぶ')
        self.find.clicked.connect(self._find_loop)
        self.mix = QDoubleSpinBox(maximum=2000, decimals=1, singleStep=5, suffix=' ms')
        self.mix.setKeyboardTracking(False)
        self.mix.setToolTip('ループの終わりを、始まりの直前の音へ少しずつ混ぜる長さ。継ぎ目の合わない音をなじませる')
        self.mix.valueChanged.connect(lambda ms: self._change(crossfade=round(ms / 1000 * self.source.rate)))
        self.rate = QComboBox(editable=True)
        self.rate.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.rate.activated.connect(lambda _: self._rate_typed())
        self.rate.lineEdit().editingFinished.connect(self._rate_typed)
        self.keep, self.drop = QCheckBox('必ず残す'), QCheckBox('使わない')
        self.keep.setToolTip('自動の間引きで消さない')
        self.drop.setToolTip('隣の鍵域の波形で代用する。ドラムのセットでは、そのノートが鳴らなくなる')
        self.keep.toggled.connect(lambda on: self._change(keep=on, **({'drop': False} if on else {})))
        self.drop.toggled.connect(lambda on: self._change(drop=on, **({'keep': False} if on else {})))
        self.reset = QPushButton('指定を消す')
        self.reset.setToolTip('この波形への手動の指定を全部消して、自動に戻す')
        self.reset.clicked.connect(lambda: self._set_edit(NO_EDIT))
        self.note = QLabel()
        grid = QGridLayout()
        for column, (text, w) in enumerate((('ループ', self.mode), ('始まり', self.loop_start), ('終わり', self.loop_end),
                                            ('', self.find), ('継ぎ目を混ぜる', self.mix), ('変換後の周波数', self.rate))):
            grid.addWidget(QLabel(text), 0, column)
            grid.addWidget(w, 1, column)
        grid.addWidget(self.keep, 0, 6)
        grid.addWidget(self.drop, 1, 6)
        grid.addWidget(self.reset, 1, 7)
        grid.setColumnStretch(8, 1)

        self.what = QComboBox()
        self.what.addItems(['音色を鳴らす', '選んだ波形だけを鳴らす'])
        self.what.currentIndexChanged.connect(lambda _: self._mark_keys())
        self.which = QComboBox()
        self.which.addItems(['変換後の音', '元の音'])
        self.velocity = QSlider(Qt.Orientation.Horizontal, minimum=1, maximum=127, value=100)
        self.velocity.setMaximumWidth(160)
        self.velocity_text = QLabel('100')
        self.velocity.valueChanged.connect(lambda v: self.velocity_text.setText(str(v)))
        stop = QPushButton('止める')
        stop.clicked.connect(self.player.stop)
        play = QHBoxLayout()
        for w in (self.what, self.which, QLabel('ベロシティ'), self.velocity, self.velocity_text, stop):
            play.addWidget(w)
        play.addStretch(1)
        self.keyboard = Keyboard()
        self.keyboard.pressed.connect(self._press)
        self.keyboard.released.connect(self.player.release)

        w = QWidget()
        box = QVBoxLayout(w)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(self.wave_name)
        box.addLayout(views, 1)
        box.addLayout(grid)
        box.addWidget(self.note)
        box.addLayout(play)
        box.addWidget(self.keyboard)
        return w

    # ---- 開く・保存・書き出し ----

    def ask_open(self):
        if self._may_discard():
            path, _ = QFileDialog.getOpenFileName(self, '開く', self._folder(), f'SF2 とプロジェクト (*.sf2 *{SUFFIX})')
            if path:
                self.open_path(path)

    def open_path(self, path):
        path, notes = Path(path), []
        try:
            if path.suffix.lower() == SUFFIX:
                project, notes = Project.load(path)
            else:
                project = Project(path, Settings(fit=True), [])
            project.open_font()
        except FAILURES as e:
            QMessageBox.warning(self, '開けません', str(e))
            return
        self.planner.cancel()
        self.player.stop()
        self.project, self.path = project, path if path.suffix.lower() == SUFFIX else None
        self.plan, self.solos, self.cache, self.preset, self.source = None, {}, {}, None, None
        if project.presets is None:
            project.presets = [(p.bank, p.prog) for p in project.font.presets]
        self._show_settings()
        self._fill_tree()
        self._enable()
        self._show_meter()
        self.dirty = False
        self._show_title()
        self._request_plan()
        self.statusBar().showMessage(f'{path.name} を開きました', 5000)
        if notes:
            QMessageBox.information(self, '確かめてください', '\n'.join(notes))

    def save(self):
        return self._save_to(self.path) if self.path else self.save_as()

    def save_as(self):
        start = self.path or Path(self.project.sf2).with_suffix(SUFFIX)
        path, _ = QFileDialog.getSaveFileName(self, 'プロジェクトを保存', str(start), f'プロジェクト (*{SUFFIX})')
        return bool(path) and self._save_to(Path(path).with_suffix(SUFFIX))

    def _save_to(self, path):
        try:
            self.project.save(path)
        except OSError as e:
            QMessageBox.warning(self, '保存できません', str(e))
            return False
        self.path, self.dirty = Path(path), False
        self._show_title()
        self.statusBar().showMessage(f'{self.path.name} に保存しました', 5000)
        return True

    def ask_export(self):
        start = (self.path or Path(self.project.sf2)).with_suffix('.bin')
        path, _ = QFileDialog.getSaveFileName(self, '像を書き出す', str(start), '波形の像 (*.bin)')
        if path:
            self.export(path)

    def export(self, path):
        project, cache = self._snapshot(), self.cache

        def work(tick):
            plan = project.plan(tick, cache)
            return project.export(plan, path, tick=tick)
        self.progress = QProgressDialog('像を書き出しています', '中止', 0, 0, self)
        self.progress.setWindowModality(Qt.WindowModality.WindowModal)
        self.progress.setMinimumDuration(300)
        self.progress.canceled.connect(self.writer.cancel)
        self.writer.start(work)

    def _written(self, result, error):
        self.progress.close()
        if error is not None:
            if not isinstance(error, FAILURES):
                raise error
            QMessageBox.warning(self, '書き出せません', str(error))
            return
        bank, files = result
        size = files[0].stat().st_size
        self._show_text('書き出しました', '\n'.join(
            [f'{files[0]}（{size:,} バイト、音色 {len(bank.programs)}、波形 {len(bank.waves)}）', *map(str, files[1:]), '',
             *bank.report]))

    def _snapshot(self):
        """裏の計算に渡す写し。計算の途中で画面から変えられても影響しない"""
        p = dataclasses.replace(self.project, settings=dataclasses.replace(self.project.settings),
                                presets=list(self.project.presets), edits=dict(self.project.edits))
        p.font = self.project.font
        return p

    def _may_discard(self):
        if not self.dirty:
            return True
        b = QMessageBox.StandardButton
        got = QMessageBox.question(self, '保存していません', '今の指定を保存しますか？', b.Save | b.Discard | b.Cancel)
        return self.save() if got == b.Save else got == b.Discard

    def closeEvent(self, e):
        if not self._may_discard():
            e.ignore()
            return
        self.timer.stop()
        for b in (self.planner, self.writer):
            b.cancel()
            b.wait()
        self.sink.close()
        e.accept()

    def dragEnterEvent(self, e):
        urls = e.mimeData().urls()
        if len(urls) == 1 and Path(urls[0].toLocalFile()).suffix.lower() in ('.sf2', SUFFIX):
            e.acceptProposedAction()

    def dropEvent(self, e):
        path = e.mimeData().urls()[0].toLocalFile()
        if self._may_discard():
            self.open_path(path)

    def _folder(self):
        return str(Path(self.path or self.project.sf2).parent) if self.project else ''

    # ---- 指定と計画 ----

    def _touched(self):
        """指定が変わった。少し待ってから計画を立て直す（続けて変えたときに、何度も計算しないため）"""
        self.dirty = True
        self._show_title()
        self.solos = {}
        if len(self.cache) > 4000:
            self.cache = {}
        self.timer.start()

    def _request_plan(self):
        if self.project is None:
            return
        self.timer.stop()
        if not self.project.presets:
            self.planner.cancel()
            self.plan = None
            self._show_meter()
            self._fill_table()
            return
        project, cache = self._snapshot(), self.cache
        self.planner.start(lambda tick: project.plan(tick, cache))

    def _planned(self, plan, error):
        if self.project is None or not self.project.presets:
            return
        if error is not None and not isinstance(error, FAILURES):
            raise error
        self.plan = plan
        self._show_meter('' if error is None else str(error))
        self._fill_table()

    def _solo(self, preset):
        """1 つの音色だけの計画。変換に選んでいない音色や、間引かれた波形を聴くために使う"""
        if preset not in self.solos:
            s = self.project.settings
            found = next(p for p in self.project.font.presets if (p.bank, p.prog) == preset)
            # 外した波形も表に出し、聴いて戻せるようにする
            edits = {k: dataclasses.replace(e, drop=False) for k, e in self.project.edits.items()}
            try:
                self.solos[preset] = build.plan(
                    self.project.font, [found], build.Options(bits=s.bits, wave_limit=1 << 30, max_rate=s.max_rate,
                                                              attenuation_scale=s.attenuation_scale),
                    edits, cache=self.cache)
            except build.BuildError:
                self.solos[preset] = None
        return self.solos[preset]

    def _show_meter(self, error=''):
        red = 'QProgressBar::chunk { background: #d2503c; }'
        if self.plan is None:
            for b in (self.wave_bar, self.byte_bar):
                b.setValue(0)
                b.setStyleSheet('')
            self.wave_bar.setFormat('波形 —')
            self.byte_bar.setFormat('容量 —')
            self.state.setText(error or ('変換する音色に印を付けてください' if self.project else ''))
        else:
            p, frame = self.plan, self.project.settings.frame()
            total = frame.capacity - p.limit + p.size
            for b, used, limit, text in (
                    (self.wave_bar, len(p.order), frame.waves, f'波形 {len(p.order)} / {frame.waves}'),
                    (self.byte_bar, total, frame.capacity, f'容量 {total / 1024:,.0f} / {frame.capacity / 1024:,.0f} KiB')):
                b.setValue(min(round(used / limit * 1000), 1000))
                b.setFormat(text)
                b.setStyleSheet(red if used > limit else '')
            lowered = sum(f < 1 for f in p.fractions.values())
            self.state.setText('収まりません。音色を減らすか、自動の間引きを使ってください' if not p.fits else
                               f'収まっています（{len(p.fractions)} 種の音のうち {lowered} 種の周波数を下げる）' if lowered else
                               '収まっています')
        self.details.setEnabled(self.plan is not None)
        self.actions_['export'].setEnabled(self.plan is not None and self.plan.fits)

    def _show_settings(self):
        s = self.project.settings
        self._loading = True
        self.layout_.setCurrentIndex(self.layout_.findData(s.layout))
        self.rom_tones_.setCurrentIndex(max(self.rom_tones_.findData(s.rom_tones), 0))
        self.rom_tones_.setEnabled(image.LAYOUTS[s.layout].first_wave > 0)
        self._fill_sizes()
        for w, v in ((self.bits, s.bits), (self.layers, s.max_layers), (self.max_rate, s.max_rate)):
            if w.findData(v) < 0:
                w.addItem(str(v), v)
            w.setCurrentIndex(w.findData(v))
        self.scale.setValue(s.attenuation_scale)
        self.fit.setChecked(s.fit)
        self.single.setChecked(s.single_velocity)
        self._loading = False

    def _fill_sizes(self):
        top, now = image.LAYOUTS[self.layout_.currentData()].capacity, self.project.settings.size
        self.size_.clear()
        for text, n in SIZES:
            if n < top:
                self.size_.addItem(text if n else f'最大（{top >> 20} MiB）', n)
        if self.size_.findData(now) < 0 and now < top:
            self.size_.addItem(f'{now:,} バイト', now)
        self.size_.setCurrentIndex(max(self.size_.findData(now), 0))

    def _settings_changed(self, *_):
        if self._loading or self.project is None:
            return
        s = self.project.settings
        if s.layout != self.layout_.currentData():
            s.layout = self.layout_.currentData()
            self._loading = True
            self._fill_sizes()
            ram = image.LAYOUTS[s.layout].first_wave > 0
            if not ram:
                self.rom_tones_.setCurrentIndex(0)
            self.rom_tones_.setEnabled(ram)
            self._loading = False
        s.rom_tones = self.rom_tones_.currentData()
        s.size, s.bits = self.size_.currentData(), self.bits.currentData()
        s.max_layers, s.max_rate = self.layers.currentData(), self.max_rate.currentData()
        s.attenuation_scale = round(self.scale.value(), 2)
        s.fit, s.single_velocity = self.fit.isChecked(), self.single.isChecked()
        self._draft = None
        self._touched()

    # ---- 音色の木 ----

    def _fill_tree(self):
        self._loading = True
        self.tree.clear()
        self.items, chosen = {}, set(self.project.presets)
        for p in self.project.font.presets:
            top = self.items.get(p.bank)
            if top is None:
                top = self.items[p.bank] = QTreeWidgetItem(self.tree, [
                    'ドラムのセット' if p.bank == DRUM_BANK else f'バンク {p.bank}'])
                top.setFlags(top.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsAutoTristate)
            item = self.items[p.bank, p.prog] = QTreeWidgetItem(top, [f'{p.prog:3d}  {image.display_name(p.name)}'])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setData(0, Qt.ItemDataRole.UserRole, (p.bank, p.prog))
            item.setCheckState(0, Qt.CheckState.Checked if (p.bank, p.prog) in chosen else Qt.CheckState.Unchecked)
        self._loading = False
        first = self.tree.topLevelItem(0)
        if first:
            first.setExpanded(True)
            self.tree.setCurrentItem(first.child(0))

    def _leaves(self):
        return [(k, i) for k, i in self.items.items() if isinstance(k, tuple)]

    def _first_drum(self):
        return min((k for k, _ in self._leaves() if k[0] == DRUM_BANK), default=None)

    def _check(self, wanted):
        self._loading = True
        for (bank, prog), item in self._leaves():
            item.setCheckState(0, Qt.CheckState.Checked if wanted(bank, prog) else Qt.CheckState.Unchecked)
        self._loading = False
        self._checked()

    def _checked(self, *_):
        if self._loading:
            return
        chosen = [k for k, i in self._leaves() if i.checkState(0) == Qt.CheckState.Checked]
        if chosen != self.project.presets:
            self.project.presets = chosen
            self._touched()

    def _filter(self, text):
        text = text.strip().lower()
        for (bank, _), item in self._leaves() if self.project else ():
            item.setHidden(text not in item.text(0).lower())
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            some = any(not top.child(j).isHidden() for j in range(top.childCount()))
            top.setHidden(not some)
            if text and some:
                top.setExpanded(True)

    def _select_preset(self, item):
        preset = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if preset and preset != self.preset:
            self.preset, self.source = preset, None
            self.scope.setCurrentIndex(0)
            self._fill_table()

    # ---- 波形の表 ----

    def _grid(self, plan):
        return next((g for g in plan.grids if (g.bank, g.prog) == self.preset), None) if plan else None

    def _table_rows(self):
        """[(Source, 段, ノートの範囲, ベロシティの範囲, 状態, 倍率か None)]"""
        if self.scope.currentIndex() == 1:
            plan, found = self.plan, {}
            for g in plan.grids if plan else ():
                for layer, cells in enumerate(g.grid):
                    for i in np.unique(cells[cells >= 0]):
                        self._span_of(found, g.zones[i].source, layer, cells == i)
            return [(s, *span, self._word(s, True), plan.fractions[s]) for s, span in found.items()]
        if self.preset is None:
            return []
        solo, chosen = self._solo(self.preset), self._grid(self.plan)
        if solo is None:
            return []
        found, grid = {}, solo.grids[0]
        for layer, cells in enumerate(grid.original):
            for i in np.unique(cells[cells >= 0]):
                self._span_of(found, grid.zones[i].source, layer, cells == i)
        used = {chosen.zones[i].source.id for i in np.unique(chosen.grid[chosen.grid >= 0])} if chosen else None
        out = []
        for s, span in found.items():
            fraction = None
            if used is not None and s.id in used:
                fraction = self.plan.fractions[self.plan.sources[s.id]]
            out.append((s, *span, self._word(s, None if used is None else s.id in used), fraction))
        return out

    @staticmethod
    def _span_of(found, source, layer, mask):
        keys, vels = np.flatnonzero(mask.any(1)), np.flatnonzero(mask.any(0))
        old = found.get(source, (layer, (127, 0), (127, 0)))
        found[source] = (min(old[0], layer), (min(old[1][0], int(keys[0])), max(old[1][1], int(keys[-1]))),
                         (min(old[2][0], int(vels[0])), max(old[2][1], int(vels[-1]))))

    def _word(self, source, used):
        e = self.project.edits.get(source.id, NO_EDIT)
        word = '外した' if e.drop else '—' if used is None else '使う' if used else '間引き'
        return word + (' ＊' if e != NO_EDIT and not e.drop else '')

    def _scope_changed(self, scope):
        # 全部の波形を見ているときは、左で選んだ音色と関係の無い波形も選べるので、波形だけを鳴らす
        self.what.setCurrentIndex(scope)
        self._fill_table()

    def _fill_table(self):
        if self.project is None:
            return
        keep = self.source.id if self.source else None
        self.rows = self._table_rows()
        bits = self.project.settings.bits
        t = self.table
        t.blockSignals(True)
        t.setSortingEnabled(False)
        t.setRowCount(len(self.rows))
        for r, (s, layer, key, vel, word, fraction) in enumerate(self.rows):
            size = 0 if fraction is None else awm.data_size(bits, data_length(s, fraction))
            rate = None if fraction is None else round(s.rate * fraction)
            cells = [Cell(word), Cell(image.display_name(s.name)),
                     Cell(key_name(key[0]) if key[0] == key[1] else f'{key_name(key[0])}〜{key_name(key[1])}', key),
                     Cell('全部' if vel == (0, 127) else f'{vel[0]}〜{vel[1]}', vel), Cell(str(layer + 1), layer),
                     Cell(f'{s.rate:,.0f}', s.rate), Cell('' if rate is None else f'{rate:,}', rate or 0),
                     Cell(f'{len(s.pcm) / s.rate:.2f} 秒', len(s.pcm) / s.rate),
                     Cell(f'{size / 1024:.1f} KiB' if size else '', size), Cell('なし' if s.loop is None else 'あり')]
            cells[0].setData(Qt.ItemDataRole.UserRole, s.id)
            for c, cell in enumerate(cells):
                if c >= 4:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if fraction is None and self.plan is not None:
                    cell.setForeground(self.palette().placeholderText())
                t.setItem(r, c, cell)
        t.setSortingEnabled(True)
        for c in (0, 2, 3, 4, 5, 6, 7, 8, 9):
            t.resizeColumnToContents(c)
        t.blockSignals(False)
        if self.scope.currentIndex() == 1:
            self.heading.setText(f'変換に使う波形：{len(self.rows)} 種')
        elif self.preset:
            name = self.items[self.preset].text(0).split(maxsplit=1)[-1]
            self.heading.setText(f'{self.preset[0]}:{self.preset[1]}　{name}')
        ids = [t.item(r, 0).data(Qt.ItemDataRole.UserRole) for r in range(len(self.rows))]
        row = ids.index(keep) if keep in ids else 0 if ids and keep is None else -1
        if row >= 0:
            t.blockSignals(True)
            t.selectRow(row)
            t.blockSignals(False)
            self._row_selected(row)
        elif not ids:
            self.source = None
            self._show_wave()

    def _row_selected(self, row):
        if row < 0 or self.table.item(row, 0) is None:
            return
        wanted = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        source = next(r[0] for r in self.rows if r[0].id == wanted)
        # 表の波形は計画から来るので、計画に渡していない指定（「使わない」など）が落ちている
        now = self.project.edits.get(wanted, NO_EDIT)
        if source.edit != now:
            source = dataclasses.replace(source, edit=now)
        new = self.source is None or self.source.id != source.id
        self.source, self._draft = source, None
        self._show_wave(new)

    # ---- 波形の編集 ----

    def _edit(self):
        return self.project.edits.get(self.source.id, NO_EDIT)

    def _change(self, **changes):
        if not self._loading and self.source is not None:
            self._set_edit(dataclasses.replace(self._edit(), **changes))

    def _set_edit(self, new, final=True):
        """final でなければ、線を引いている途中。表示だけを変える"""
        if self.source is None:
            return
        if final and new != self._edit():
            if new == NO_EDIT:
                self.project.edits.pop(self.source.id, None)
            else:
                self.project.edits[self.source.id] = new
                self.project.names[self.source.id] = image.display_name(self.source.name)
            self._touched()
        self.source = dataclasses.replace(self.source, edit=new)
        self._draft = None
        self._show_wave()

    def _show_wave(self, new=False):
        s, on = self.source, self.source is not None
        for w in (self.mode, self.loop_start, self.loop_end, self.find, self.mix, self.rate, self.keep, self.drop,
                  self.reset):
            w.setEnabled(on)
        if not on:
            self.wave_name.setText('波形を選んでください')
            self.view.set_wave(np.zeros(0))
            self.seam.set_loop(np.zeros(0), None)
            self.note.clear()
            self._mark_keys()
            return
        e = s.edit
        self._loading = True
        if new or self.view.x is not s.full:
            self.view.set_wave(s.full)
        self.view.set_loop(s.loop, len(s.pcm), min(e.crossfade, s.loop, len(s.pcm) - s.loop) if s.loop is not None else 0)
        self.seam.set_loop(s.pcm, s.loop)
        self.mode.setCurrentIndex(NO_LOOP if e.one_shot else BY_HAND if e.loop else FROM_SF2)
        self.loop_start.setRange(0, max(len(s.pcm) - 2, 0))
        self.loop_end.setRange((s.loop or 0) + 2, len(s.full))
        self.loop_start.setValue(s.loop or 0)
        self.loop_end.setValue(len(s.pcm))
        looped = s.loop is not None
        for w in (self.loop_start, self.find, self.mix):
            w.setEnabled(looped)
        self.mix.setValue(e.crossfade / s.rate * 1000)
        self.rate.clear()
        self.rate.addItem('自動', 0)
        for r in dict.fromkeys([round(s.rate), *(r for r in RATES if r < s.rate)]):
            self.rate.addItem(f'{r} Hz', r)
        self.rate.setEditText(f'{e.rate:g} Hz' if e.rate else '自動')
        self.keep.setChecked(e.keep)
        self.drop.setChecked(e.drop)
        self.reset.setEnabled(e != NO_EDIT)
        self._loading = False
        root = s.root if s.root <= 127 else 60
        self.wave_name.setText(f'<b>{image.display_name(s.name)}</b>　基準ノート {key_name(root)}　'
                               f'{s.rate:,.0f} Hz　{len(s.full):,} サンプル')
        text = [f'使う長さ {len(s.pcm) / s.rate:.2f} 秒']
        if looped:
            error = edit.seam_error(s.pcm, s.loop, len(s.pcm), max(int(0.01 * s.rate), 16))
            text += [f'ループ {(len(s.pcm) - s.loop) / s.rate:.3f} 秒', f'継ぎ目のずれ {error * 100:.1f}%']
        fraction = self._fraction()
        text.append(f'変換後 {round(s.rate * fraction):,} Hz、'
                    f'{awm.data_size(self.project.settings.bits, data_length(s, fraction)) / 1024:.1f} KiB')
        self.note.setText('　'.join(text))
        self._mark_keys()

    def _mode_changed(self, mode):
        if self._loading or self.source is None:
            return
        s, old = self.source, self._edit()
        if mode == FROM_SF2:
            self._set_edit(dataclasses.replace(old, loop=None, one_shot=False, end=0, crossfade=0))
        elif mode == NO_LOOP:
            self._set_edit(dataclasses.replace(old, loop=None, one_shot=True, end=len(s.pcm), crossfade=0))
        else:
            start = s.loop if s.loop is not None else len(s.pcm) // 2
            self._set_edit(dataclasses.replace(old, loop=(start, len(s.pcm)), one_shot=False, end=0))

    def _loop_moved(self, start, end, final):
        old = self._edit()
        if self.source.loop is None:
            new = dataclasses.replace(old, one_shot=True, end=end)
        else:
            new = dataclasses.replace(old, loop=(start, end), one_shot=False, end=0)
        self._set_edit(new, final)

    def _loop_typed(self):
        if not self._loading and self.source is not None:
            self._loop_moved(self.loop_start.value(), self.loop_end.value(), True)

    def _find_loop(self):
        s = self.source
        start, error = edit.find_loop(s.full, s.rate, s.loop, len(s.pcm))
        if start == s.loop:
            self.statusBar().showMessage('今の位置が、近くでいちばんよく合っています', 5000)
        else:
            self._loop_moved(start, len(s.pcm), True)
            self.statusBar().showMessage(f'始まりを {start:,} に動かしました（継ぎ目のずれ {error * 100:.1f}%）', 5000)

    def _rate_typed(self):
        if self._loading or self.source is None:
            return
        text = self.rate.currentText().lower().replace('hz', '').replace(',', '').strip()
        try:
            rate = 0 if text in ('自動', '', '0') else float(text)
        except ValueError:
            rate = self._edit().rate
        # 元の周波数と同じ値も残す。自動なら下げられる音を、下げさせない指定になる
        self._change(rate=min(max(rate, 1000), self.source.rate) if rate else 0)
        self._show_wave()

    # ---- 鳴らす ----

    def _fraction(self):
        """選んだ波形の、変換後の標本化周波数の倍率"""
        s = self.source
        if s.edit.rate:
            return min(s.edit.rate / s.rate, 1)
        for plan in (self.plan, self._solo(self.preset) if self.preset else None):
            found = plan.sources.get(s.id) if plan else None
            if found in (plan.fractions if plan else ()):
                return plan.fractions[found]
        return 1.0

    def _registers(self):
        for plan in (self.plan, self._solo(self.preset) if self.preset else None):
            for i, w in enumerate(plan.order if plan else ()):
                if w.source.id == self.source.id:
                    return plan.registers(i)
        return bytes((0, 0xF0, 0, 0xF9, 0))

    def _mark_keys(self):
        if self.what.currentIndex() == 1 and self.source is not None:
            self.keyboard.set_range(range(128), self.source.root if self.source.root <= 127 else 60)
            return
        plan = self._voice_plan()
        grid = self._grid(plan)
        keys = np.flatnonzero((grid.grid >= 0).any((0, 2))) if grid else ()
        self.keyboard.set_range(set(map(int, keys)))

    def _voice_plan(self):
        if self.project is None or self.preset is None:
            return None
        return self.plan if self._grid(self.plan) else self._solo(self.preset)

    def _voices(self, key):
        original = self.which.currentIndex() == 1
        if self.what.currentIndex() == 0:
            plan = self._voice_plan()
            return player.note(plan, self.preset, key, self.velocity.value(), original) if plan else []
        if self.source is None:
            return []
        s, bits = self.source, self.project.settings.bits
        if self._draft is None:
            self._draft = build.encoded(s, self._fraction(), bits, self.cache)
        d = self._draft
        pitch = awm.pitch_of_rate(d.rate) + 128 * (key - (s.root if s.root <= 127 else 60))
        level = d.gain_steps + player.level_of(self.velocity.value())
        return [player.make_voice(s, d, bits, self._registers(), pitch, level, original=original)]

    def _press(self, key):
        if self.project is None:
            return
        try:
            self.player.press(self._voices(key))
        except build.BuildError as e:
            self.statusBar().showMessage(str(e), 8000)
        except Exception as e:      # noqa: BLE001  （音声の部品の例外の型は、入っている環境で変わる）
            if type(e).__module__.split('.')[0] not in ('sounddevice', 'builtins') or isinstance(e, (TypeError, ValueError)):
                raise
            self.statusBar().showMessage(f'音を出せません: {e}', 8000)

    # ---- 表示 ----

    def _enable(self):
        on = self.project is not None
        self.body.setEnabled(on)
        for name in ('save', 'save_as', 'export'):
            self.actions_[name].setEnabled(on)
        self._show_meter()

    def _show_title(self):
        name = (self.path or Path(self.project.sf2)).name if self.project else ''
        self.setWindowTitle(f'{name}{"＊" if self.dirty else ""} — sf2opl4' if name else 'sf2opl4')

    def _show_text(self, title, text):
        d = QDialog(self, windowTitle=title)
        box = QVBoxLayout(d)
        view = QPlainTextEdit(text, readOnly=True)
        box.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(d.reject)
        box.addWidget(buttons)
        d.resize(720, 360)
        d.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        d.open()
        return d
