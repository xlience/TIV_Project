"""Главное окно: панель управления сверху и вкладки."""
from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from ..core import protocol as pr
from ..core.config import AppConfig, save_config
from ..core.engine import MODES, MotionEngine
from .pages import CalibrationPage, GamesPage, MonitorPage, SettingsPage, TestPage
from .pages_indirect import IndirectPage, MemoryPage

GUI_FPS = 30


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, engine: MotionEngine, cfg: AppConfig):
        super().__init__()
        self.engine, self.cfg = engine, cfg
        self.setWindowTitle("Motion 3DOF — платформа на 4 приводах: игры с телеметрией и без")
        self.resize(1400, 860)

        # ---- верхняя панель: источник, движение, E-STOP
        tb = QtWidgets.QToolBar("Управление")
        tb.setMovable(False)
        tb.setIconSize(QtCore.QSize(16, 16))
        self.addToolBar(tb)
        tb.addWidget(QtWidgets.QLabel(" Источник: "))
        self.mode = QtWidgets.QComboBox()
        for k, t in MODES.items():
            self.mode.addItem(t, k)
        self.mode.currentIndexChanged.connect(lambda: self.engine.set_mode(self.mode.currentData()))
        tb.addWidget(self.mode)
        tb.addSeparator()
        self.arm = QtWidgets.QPushButton()
        self.arm.setCheckable(True)
        self.arm.setMinimumWidth(170)
        self.arm.toggled.connect(self._arm_toggled)
        tb.addWidget(self.arm)
        tb.addSeparator()
        self.estop = QtWidgets.QPushButton("E-STOP  (F1)")
        self.estop.setMinimumWidth(150)
        self.estop.setStyleSheet("QPushButton{background:#c0392b;color:white;font-weight:bold;"
                                 "padding:6px;border-radius:4px;}")
        self.estop.clicked.connect(self._estop)
        tb.addWidget(self.estop)
        # F1, а не пробел: пробел в большинстве игр — ручник
        sc = QtGui.QShortcut(QtGui.QKeySequence("F1"), self)
        sc.setContext(QtCore.Qt.ApplicationShortcut)
        sc.activated.connect(self._estop)

        # ---- вкладки
        self.tabs = QtWidgets.QTabWidget()
        self.setCentralWidget(self.tabs)
        self.games = GamesPage(engine, self.set_mode)
        self.monitor = MonitorPage(cfg)
        self.test = TestPage(engine, cfg, self.set_mode)
        self.indirect = IndirectPage(engine, cfg, self.set_mode)
        self.memory_page = MemoryPage(engine, cfg)
        self.calib = CalibrationPage(engine, cfg)
        self.settings = SettingsPage(engine, cfg)
        self.settings.geometry_changed.connect(self._geometry_changed)
        for w, t in ((self.games, "Игры"), (self.monitor, "Монитор"), (self.test, "Тест движений"),
                     (self.indirect, "Без телеметрии"), (self.memory_page, "Память игры"),
                     (self.calib, "Калибровка"), (self.settings, "Настройки")):
            self.tabs.addTab(w, t)

        self.status = QtWidgets.QLabel()
        self.statusBar().addPermanentWidget(self.status)

        self._sync_arm(engine.armed)
        if getattr(cfg, "migrated", False):
            self.statusBar().showMessage(
                "Настройки обновлены до новой версии: флаги «Инвертировать…» сброшены, проверьте знаки в игре "
                "(торможение — нос вниз, правый поворот — левый борт вниз).", 20000)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._refresh)
        self.timer.start(int(1000 / GUI_FPS))

    # ---------- действия
    def set_mode(self, mode: str):
        i = self.mode.findData(mode)
        if i >= 0 and i != self.mode.currentIndex():
            self.mode.setCurrentIndex(i)      # сигнал сам вызовет engine.set_mode
        else:
            self.engine.set_mode(mode)

    def _arm_toggled(self, on: bool):
        self.engine.set_armed(on)
        self._sync_arm(on)

    def _sync_arm(self, on: bool):
        self.arm.blockSignals(True)
        self.arm.setChecked(on)
        self.arm.blockSignals(False)
        self.arm.setText("Платформа: ВКЛ" if on else "Платформа: ВЫКЛ")
        self.arm.setToolTip("Включает движение РЕАЛЬНОЙ платформы. 3D-модель двигается всегда.")
        self.arm.setStyleSheet("QPushButton{background:%s;color:white;padding:6px;border-radius:4px;}"
                               % ("#27ae60" if on else "#555"))

    def _estop(self):
        self.engine.estop()
        self._sync_arm(False)

    def _geometry_changed(self):
        self.monitor.view.set_geometry(self.cfg.geometry)
        self.monitor.bars.set_limits(self.cfg.cueing)
        self.test.view.set_geometry(self.cfg.geometry)
        self.test.bars.set_limits(self.cfg.cueing)

    # ---------- обновление по таймеру
    def _refresh(self):
        s = self.engine.snapshot()
        if s.armed != self.arm.isChecked():
            self._sync_arm(s.armed)
        page = self.tabs.currentWidget()
        if page is self.monitor:
            self.monitor.update_from(s)
        elif page is self.test:
            self.test.update_from(s)
        elif page is self.games:
            self.games.update_from(s)
        elif page is self.calib:
            self.calib.update_from(s)
        elif page is self.indirect:
            self.indirect.update_from(s)
        elif page is self.memory_page:
            self.memory_page.update_from(s)
        if s.hw_present:
            dev = ("платформа на связи: " if s.hw_connected else "ПЛАТФОРМА НЕ ОТВЕЧАЕТ (3D — симуляция): ") \
                + pr.STATE_NAMES.get(s.device_state, "?")
        else:
            dev = "платформа не подключена — двигается только 3D-модель"
        game = s.game.title if s.game else "игра не обнаружена"
        self.status.setText(f"{game}   |   {dev}   |   цикл {s.loop_hz:.0f} Гц"
                            + (f"   |   ⚠ {s.error}" if s.error else ""))

    def closeEvent(self, e):
        save_config(self.cfg)
        super().closeEvent(e)
