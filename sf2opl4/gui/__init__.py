"""波形を選び、直し、聴いて、像を書き出す画面。"""
import sys
import traceback


def main(file=None):
    from PySide6.QtWidgets import QApplication, QMessageBox

    from .window import MainWindow

    app = QApplication(sys.argv[:1])
    app.setApplicationName('sf2opl4')
    window = MainWindow()

    def report(kind, value, trace):
        # 起動スクリプトはコンソールを持たないので、画面に出さないと誰にも見えない
        text = ''.join(traceback.format_exception(kind, value, trace))
        if sys.stderr:
            sys.stderr.write(text)
        box = QMessageBox(QMessageBox.Icon.Critical, 'sf2opl4', f'思わぬ誤りが起きました。\n{value!r}', parent=window)
        box.setDetailedText(text)
        box.exec()
    sys.excepthook = report
    window.show()
    if file:
        window.open_path(file)
    return app.exec()
