"""画面の操作の試験。窓も音も出さない。PySide6 が無ければ飛ばす。

    python -m unittest discover -s tests
"""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ['QT_QPA_PLATFORM'] = 'offscreen'
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
import numpy as np

try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox
except ImportError:
    raise unittest.SkipTest('PySide6 が無い')

import make_sf2
from sf2opl4 import image
from sf2opl4.edit import NO_EDIT, WaveEdit
from sf2opl4.gui import audio, window
from sf2opl4.project import Project
from test_convert import INST, KEYS, MODES, SAMPLE, sine

LEFT = Qt.MouseButton.LeftButton


class FakeSink:
    def __init__(self):
        self.buffer, self.position, self.starts = None, 0, 0

    def start(self, buffer):
        self.buffer, self.position, self.starts = buffer, 4410, self.starts + 1

    def replace(self, buffer):
        self.buffer = buffer

    def stop(self):
        self.buffer = None

    def close(self):
        self.stop()


def font():
    samples = [(f's{i}', sine(8000, p), 44100, 48 + 12 * i, 0, (1000, 7000), 1, 0) for i, p in enumerate((100, 80, 60))]
    zones = [[(KEYS, (48 + 12 * i, 59 + 12 * i)), (MODES, 1), (SAMPLE, i)] for i in range(3)]
    return make_sf2.build(samples, [('i', zones), ('j', zones[:1])],
                          [(0, 0, 'Alpha', [[(INST, 0)]]), (0, 5, 'Beta', [[(INST, 1)]]), (128, 0, 'Kit', [[(INST, 0)]])])


class Window(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name, 'a.sf2')
        self.path.write_bytes(font())
        self.w = window.MainWindow(FakeSink())
        self.w.show()
        self.w.open_path(self.path)
        self.settle()

    def tearDown(self):
        self.w.dirty = False
        self.w.close()
        self.w.deleteLater()
        self.app.processEvents()
        self.dir.cleanup()

    def settle(self):
        end = time.time() + 20
        while self.w.timer.isActive() or self.w.planner.running or self.w.writer.running:
            self.app.processEvents()
            time.sleep(.002)
            self.assertLess(time.time(), end)
        self.app.processEvents()

    def choose(self, *presets):
        self.w._check(lambda b, n: (b, n) in presets)
        self.settle()

    def test_choosing_presets_updates_the_meter(self):
        self.assertIsNone(self.w.plan)
        self.assertFalse(self.w.actions_['export'].isEnabled())
        self.w.items[0, 5].setCheckState(0, Qt.CheckState.Checked)
        self.settle()
        self.assertEqual(self.w.project.presets, [(0, 5)])
        self.assertIn('1 / 512', self.w.wave_bar.format())
        self.choose((0, 0), (0, 5))
        self.assertIn('3 / 512', self.w.wave_bar.format())
        self.assertTrue(self.w.actions_['export'].isEnabled())
        self.choose()
        self.assertIsNone(self.w.plan)

    def test_dragging_the_loop_markers(self):
        self.choose((0, 0))
        w, v = self.w, self.w.view
        self.assertEqual((w.source.loop, len(w.source.pcm)), (1000, 7000))
        at = lambda sample: QPoint(round(v._to_x(sample)), 20)
        QTest.mousePress(v, LEFT, pos=at(7000))
        QTest.mouseMove(v, at(5000))
        self.assertEqual(w.project.edits, {})           # 引いている間は、まだ指定にしない
        self.assertAlmostEqual(len(w.source.pcm), 5000, delta=30)
        QTest.mouseRelease(v, LEFT, pos=at(5000))
        e = w.project.edits[w.source.id]
        self.assertEqual(e.loop[0], 1000)
        self.assertAlmostEqual(e.loop[1], 5000, delta=30)
        self.assertEqual((w.mode.currentIndex(), w.loop_end.value()), (window.BY_HAND, e.loop[1]))
        self.settle()
        self.assertEqual(len(w.plan.sources[w.source.id].pcm), e.loop[1])
        w.reset.click()
        self.assertEqual((w.project.edits, w.source.edit, w.source.loop), ({}, NO_EDIT, 1000))

    def test_controls_make_edits(self):
        self.choose((0, 0))
        w = self.w
        w.rate.setEditText('11025')
        w._rate_typed()
        w.mix.setValue(10)
        w.keep.setChecked(True)
        e = w.project.edits[w.source.id]
        self.assertEqual((e.rate, e.crossfade, e.keep), (11025, 441, True))
        w.drop.setChecked(True)                         # 「残す」と「使わない」は同時に選べない
        self.assertEqual((w.project.edits[w.source.id].keep, w.keep.isChecked()), (False, False))
        w.drop.setChecked(False)
        self.settle()
        self.assertAlmostEqual(w.plan.rate(w.plan.sources[w.source.id]), 11025, delta=5)
        w.rate.setEditText('でたらめ')
        w._rate_typed()
        self.assertEqual(w.project.edits[w.source.id].rate, 11025)
        w.mode.setCurrentIndex(window.NO_LOOP)
        self.assertTrue(w.project.edits[w.source.id].one_shot)
        self.assertFalse(w.find.isEnabled())
        w.mode.setCurrentIndex(window.FROM_SF2)
        self.assertEqual((w.source.loop, len(w.source.pcm)), (1000, 7000))

    def test_dropping_the_only_wave_can_be_undone(self):
        self.choose((0, 5), (0, 0))
        w = self.w
        w.tree.setCurrentItem(w.items[0, 5])
        w.drop.setChecked(True)
        self.settle()
        self.assertEqual((w.table.rowCount(), w.table.item(0, 0).text(), w.drop.isChecked()), (1, '外した', True))
        w.drop.setChecked(False)
        self.settle()
        self.assertEqual(w.table.item(0, 0).text(), '使う')

    def test_find_loop_button(self):
        self.choose((0, 0))
        self.w._loop_moved(1033, 7000, True)
        self.w.find.click()
        self.assertEqual((7000 - self.w.source.loop) % 100, 0)

    def test_playing_keys(self):
        self.choose((0, 0))
        w = self.w
        keys, sink = w.keyboard, w.sink
        point = lambda k: keys._rect(k).center().toPoint() + QPoint(0, 20 if k in keys.white else 0)
        QTest.mousePress(keys, LEFT, pos=point(60))
        self.assertGreater(np.abs(sink.buffer).max(), .05)
        self.assertEqual(len(sink.buffer), int(audio.HOLD * 44100))
        QTest.mouseMove(keys, point(62))                # 押したまま隣の鍵へ
        self.assertEqual(sink.starts, 2)
        QTest.mouseRelease(keys, LEFT, pos=point(62))
        self.assertLess(len(sink.buffer), 44100 * 3)
        QTest.mousePress(keys, LEFT, pos=point(30))     # 鳴る範囲の外
        self.assertIsNone(sink.buffer)
        QTest.mouseRelease(keys, LEFT, pos=point(30))
        w.what.setCurrentIndex(1)
        for which in (0, 1):
            w.which.setCurrentIndex(which)
            QTest.mousePress(keys, LEFT, pos=point(30))
            self.assertGreater(np.abs(sink.buffer).max(), .05)
            QTest.mouseRelease(keys, LEFT, pos=point(30))

    def test_unchosen_preset_can_be_heard_and_edited(self):
        self.choose((0, 5))
        w = self.w
        w.tree.setCurrentItem(w.items[128, 0])
        self.assertEqual(w.table.rowCount(), 3)
        self.assertEqual(w.table.item(0, 0).text(), '—')
        w._press(60)
        self.assertGreater(np.abs(w.sink.buffer).max(), .05)

    def test_table_keeps_the_selection_when_sorted_and_refilled(self):
        self.choose((0, 0))
        w = self.w
        w.table.sortByColumn(1, Qt.SortOrder.DescendingOrder)
        w.table.selectRow(0)
        self.assertEqual(w.source.name, 's2')
        w._change(rate=22050)
        self.settle()
        self.assertEqual(w.source.name, 's2')
        self.assertEqual(w.table.item(w.table.currentRow(), 1).text(), 's2')
        w.scope.setCurrentIndex(1)
        self.assertEqual((w.source.name, w.table.rowCount(), w.what.currentIndex()), ('s2', 3, 1))

    def test_overflow_is_shown_and_blocks_export(self):
        w = self.w
        w.fit.setChecked(False)
        w.layout_.setCurrentIndex(w.layout_.findData('ram'))
        w.size_.addItem('小', 20000)
        w.size_.setCurrentIndex(w.size_.count() - 1)
        self.choose((0, 0))
        self.assertFalse(w.plan.fits)
        self.assertIn('収まりません', w.state.text())
        self.assertFalse(w.actions_['export'].isEnabled())
        w.fit.setChecked(True)
        self.settle()
        self.assertTrue(w.plan.fits)

    def test_rom_tones_only_for_ram(self):
        w = self.w
        self.choose((0, 0))
        self.assertFalse(w.rom_tones_.isEnabled())
        w.layout_.setCurrentIndex(w.layout_.findData('ram'))
        self.settle()
        self.assertTrue(w.rom_tones_.isEnabled())
        plain = w.plan.limit
        w.rom_tones_.setCurrentIndex(w.rom_tones_.findData('yrw801'))
        self.settle()
        self.assertEqual(w.project.settings.rom_tones, 'yrw801')
        self.assertLess(w.plan.limit, plain)
        w.layout_.setCurrentIndex(w.layout_.findData('rom'))
        self.settle()
        self.assertEqual((w.project.settings.rom_tones, w.rom_tones_.currentData(), w.rom_tones_.isEnabled()),
                         ('', '', False))

    def test_save_reopen_and_export(self):
        w = self.w
        self.choose((0, 0), (128, 0))
        w._change(rate=16000)
        w.bits.setCurrentIndex(w.bits.findData(16))
        self.settle()
        self.assertTrue(w.dirty)
        saved = Path(self.dir.name, 'p.sf2opl4')
        self.assertTrue(w._save_to(saved))
        self.assertFalse(w.dirty)
        with mock.patch.object(w, '_show_text') as shown:
            w.export(Path(self.dir.name, 'gui.bin'))
            self.settle()
        self.assertIn('gui.bin', shown.call_args[0][1])

        p, notes = Project.load(saved)
        p.open_font()
        p.export(p.plan(), Path(self.dir.name, 'cli.bin'))
        data = Path(self.dir.name, 'gui.bin').read_bytes()
        self.assertEqual((notes, data), ([], Path(self.dir.name, 'cli.bin').read_bytes()))
        self.assertEqual([(q['bank'], q['prog']) for q in image.read(data)['programs']], [(0, 0), (128, 0)])

        w.open_path(saved)
        self.settle()
        self.assertEqual((w.project.presets, w.bits.currentData(), list(w.project.edits.values())),
                         ([(0, 0), (128, 0)], 16, [WaveEdit(rate=16000)]))
        self.assertFalse(w.dirty)

    def test_broken_files_are_reported(self):
        bad = Path(self.dir.name, 'bad.sf2')
        bad.write_bytes(b'not a font')
        with mock.patch.object(QMessageBox, 'warning') as warned:
            self.w.open_path(bad)
        self.assertEqual(warned.call_count, 1)
        self.assertEqual(self.w.project.sf2, self.path)     # 開いていたものは残る

    def test_unsaved_changes_are_asked(self):
        self.choose((0, 0))
        b = QMessageBox.StandardButton
        with mock.patch.object(QMessageBox, 'question', return_value=b.Cancel):
            self.assertFalse(self.w._may_discard())
        with mock.patch.object(QMessageBox, 'question', return_value=b.Discard):
            self.assertTrue(self.w._may_discard())

    def test_starts_without_a_console(self):
        # 起動スクリプトは pythonw で立ち上げるので、標準出力と標準エラー出力が無い
        code = ('import sys; sys.stdout = sys.stderr = None; sys.argv = ["x", "gui", sys.argv[1]]\n'
                'from PySide6.QtCore import QTimer\nfrom PySide6.QtWidgets import QApplication\n'
                'from sf2opl4 import __main__, gui\nfrom sf2opl4.gui import window\n'
                'show = window.MainWindow.show\n'
                'def later(w):\n    show(w); QTimer.singleShot(300, lambda: sys.exit(0 if w.project else 5)); w.dirty = False\n'
                'window.MainWindow.show = later\n__main__.main()')
        p = subprocess.run([sys.executable, '-c', code, str(self.path)], cwd=ROOT, timeout=60)
        self.assertEqual(p.returncode, 0)

    def test_search(self):
        self.w.search.setText('bet')
        hidden = {k: i.isHidden() for k, i in self.w._leaves()}
        self.assertEqual(hidden, {(0, 0): True, (0, 5): False, (128, 0): True})
        self.assertTrue(self.w.items[128].isHidden())

    def test_missing_audio_device_is_shown_not_raised(self):
        class PortAudioError(Exception):
            pass
        PortAudioError.__module__ = 'sounddevice'
        self.choose((0, 0))
        with mock.patch.object(self.w.sink, 'start', side_effect=PortAudioError('装置が無い')):
            self.w._press(60)
        self.assertIn('装置が無い', self.w.statusBar().currentMessage())


if __name__ == '__main__':
    unittest.main()
