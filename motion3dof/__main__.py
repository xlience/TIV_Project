"""Запуск: python -m motion3dof"""
from __future__ import annotations

import sys


def main() -> int:
    from PySide6 import QtWidgets          # PySide6 импортируем ДО pyqtgraph, чтобы он выбрал его
    import pyqtgraph as pg

    from .core.config import load_config
    from .core.engine import MotionEngine
    from .gui.main_window import MainWindow

    pg.setConfigOptions(antialias=True)
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("Motion3DOF")
    app.setStyle("Fusion")
    pal = app.palette()                      # тёмная тема
    from PySide6.QtGui import QColor, QPalette
    for role, c in ((QPalette.Window, "#202329"), (QPalette.WindowText, "#e6e6e6"),
                    (QPalette.Base, "#16181c"), (QPalette.AlternateBase, "#24272e"),
                    (QPalette.Text, "#e6e6e6"), (QPalette.Button, "#2d3139"),
                    (QPalette.ButtonText, "#e6e6e6"), (QPalette.Highlight, "#2f7fd1"),
                    (QPalette.ToolTipBase, "#2d3139"), (QPalette.ToolTipText, "#e6e6e6")):
        pal.setColor(role, QColor(c))
    app.setPalette(pal)

    cfg = load_config()
    engine = MotionEngine(cfg)
    engine.start()
    win = MainWindow(engine, cfg)
    win.show()
    code = app.exec()
    engine.stop()
    engine.join(2)
    return code


if __name__ == "__main__":
    sys.exit(main())
