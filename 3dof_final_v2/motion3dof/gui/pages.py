"""Вкладки главного окна."""
from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from ..core import launcher
from ..core import protocol as pr
from ..core.config import AppConfig, CueingParams, Geometry, save_config
from ..core.cueing import Pose
from ..core.engine import MODE_MANUAL, MODE_SIGNAL, MODE_SYNTH, MotionEngine, SignalParams, Snapshot
from ..core.games import GAMES
from .platform_view import PlatformView
from .widgets import ConfigForm, PosePlot, PoseBars, TelemetryPanel


# ---------------------------------------------------------------- Игры
class GameTile(QtWidgets.QFrame):
    launch = QtCore.Signal(object)

    def __init__(self, game, parent=None):
        super().__init__(parent)
        self.game = game
        self.setFrameShape(QtWidgets.QFrame.StyledPanel)
        self.setFixedWidth(230)
        lay = QtWidgets.QVBoxLayout(self)
        self.cover = QtWidgets.QLabel(game.title)
        self.cover.setFixedSize(206, 300)
        self.cover.setAlignment(QtCore.Qt.AlignCenter)
        self.cover.setWordWrap(True)
        self.cover.setStyleSheet("background:#2b2f38;color:#ddd;font-size:16px;border-radius:6px;")
        lay.addWidget(self.cover)
        self.title = QtWidgets.QLabel(f"<b>{game.title}</b>")
        self.title.setWordWrap(True)
        lay.addWidget(self.title)
        self.state = QtWidgets.QLabel("…")
        lay.addWidget(self.state)
        self.btn = QtWidgets.QPushButton("Запустить")
        self.btn.setMinimumHeight(36)
        self.btn.clicked.connect(lambda: self.launch.emit(self.game))
        lay.addWidget(self.btn)

    def refresh(self, libs):
        if not self.game.steam_appid:
            self.state.setText("Запускайте игру сами (не из Steam)")
            self.btn.setEnabled(False)
            return
        installed = launcher.is_installed(self.game.steam_appid, libs)
        self.state.setText("Установлена" if installed else "Не найдена в Steam")
        self.btn.setEnabled(installed or not libs)   # Steam не найден — даём попробовать
        img = launcher.cover_image(self.game.steam_appid)
        if img:
            pm = QtGui.QPixmap(str(img))
            if not pm.isNull():
                self.cover.setPixmap(pm.scaled(self.cover.size(), QtCore.Qt.KeepAspectRatio,
                                               QtCore.Qt.SmoothTransformation))

    def set_running(self, running: bool):
        self.setStyleSheet("GameTile{border:2px solid #3fbf5f;border-radius:8px;}" if running else "")
        if running:
            self.state.setText("● Запущена")


class GamesPage(QtWidgets.QWidget):
    def __init__(self, engine: MotionEngine, set_mode, parent=None):
        super().__init__(parent)
        self.engine, self.set_mode = engine, set_mode
        lay = QtWidgets.QVBoxLayout(self)
        self.banner = QtWidgets.QLabel()
        self.banner.setStyleSheet("font-size:15px;padding:8px;background:#2b2f38;border-radius:6px;")
        lay.addWidget(self.banner)
        row = QtWidgets.QHBoxLayout()
        self.tiles = []
        for g in GAMES:
            t = GameTile(g)
            t.launch.connect(self._launch)
            row.addWidget(t)
            self.tiles.append(t)
        row.addStretch(1)
        lay.addLayout(row)
        hint = QtWidgets.QLabel(
            "Игру можно запускать и отсюда, и как обычно через Steam: программа сама найдёт "
            "запущенную игру и начнёт читать телеметрию. Совет: ставьте в игре режим окна "
            "«без рамки» (borderless), тогда окно 3D на втором мониторе не будет сворачиваться.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#999")
        lay.addWidget(hint)
        lay.addStretch(1)
        self.refresh()

    def refresh(self):
        libs = launcher.library_folders()
        for t in self.tiles:
            t.refresh(libs)

    def _launch(self, game):
        try:
            launcher.launch(game.steam_appid)
        except OSError as e:
            QtWidgets.QMessageBox.warning(self, "Запуск", f"Не удалось открыть Steam: {e}")
            return
        self.set_mode("game")

    def update_from(self, s: Snapshot):
        g = s.game
        if s.mode != "game":
            self.banner.setText("Источник сейчас не игра — переключите «Источник» на «Игра» в панели сверху.")
        elif g is None:
            self.banner.setText("⏳ Ожидание игры… Запустите одну из игр ниже или через Steam.")
        elif g.kind == "indirect":
            self.banner.setText(f"✅ Обнаружена: <b>{g.title}</b> — телеметрии нет, движение оценивается "
                                "по клавишам/рулю (вкладка «Без телеметрии»)")
        else:
            st = {"live": "едем", "pause": "пауза", "replay": "повтор", "off": "в меню"}
            state = st[s.frame.status] if s.frame else "ждём данные shared memory"
            self.banner.setText(f"✅ Обнаружена: <b>{g.title}</b> — {state}")
        for t in self.tiles:
            t.set_running(g is not None and t.game.key == g.key)


# ---------------------------------------------------------------- Монитор
class MonitorPage(QtWidgets.QWidget):
    def __init__(self, cfg: AppConfig, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QHBoxLayout(self)
        left = QtWidgets.QVBoxLayout()
        self.view = PlatformView(cfg.geometry)
        left.addWidget(self.view, 3)
        self.plot = PosePlot()
        left.addWidget(self.plot, 1)
        lay.addLayout(left, 3)

        right = QtWidgets.QVBoxLayout()
        self.telemetry = TelemetryPanel()
        right.addWidget(self.telemetry)
        box = QtWidgets.QGroupBox("Поза и приводы (заливка — факт, голубая линия — цель)")
        bl = QtWidgets.QVBoxLayout(box)
        self.bars = PoseBars(cfg.cueing)
        bl.addWidget(self.bars)
        right.addWidget(box)
        legend = QtWidgets.QLabel("Оранжевая рама — фактическое положение, голубой каркас — "
                                  "целевое. Красный привод — цель вне его хода.")
        legend.setWordWrap(True)
        legend.setStyleSheet("color:#999")
        right.addWidget(legend)
        right.addStretch(1)
        lay.addLayout(right, 1)

    def update_from(self, s: Snapshot):
        self.view.set_pose(s.actual_pose, s.target_pose, s.saturated)
        self.plot.push(s)
        self.telemetry.update_from(s)
        self.bars.update_from(s)


# ---------------------------------------------------------------- Тест
class TestPage(QtWidgets.QWidget):
    def __init__(self, engine: MotionEngine, cfg: AppConfig, set_mode, parent=None):
        super().__init__(parent)
        self.engine, self.cfg, self.set_mode = engine, cfg, set_mode
        lay = QtWidgets.QHBoxLayout(self)
        controls = QtWidgets.QVBoxLayout()
        lay.addLayout(controls, 2)

        # ручное управление
        man = QtWidgets.QGroupBox("Ручное управление")
        ml = QtWidgets.QFormLayout(man)
        self.sliders = {}
        for axis, title in (("pitch", "Pitch (нос вверх +)"), ("roll", "Roll (левый борт вверх +)"),
                            ("heave", "Heave (вверх +)")):
            s = QtWidgets.QSlider(QtCore.Qt.Horizontal)
            s.setRange(-100, 100)
            s.valueChanged.connect(self._manual_changed)
            self.sliders[axis] = s
            ml.addRow(title, s)
        zero = QtWidgets.QPushButton("В нейтраль")
        zero.clicked.connect(self._zero)
        ml.addRow(zero)
        note = QtWidgets.QLabel("Ползунки задают долю от пределов из «Настроек». "
                                "Любое движение ползунка включает ручной режим.")
        note.setWordWrap(True)
        ml.addRow(note)
        controls.addWidget(man)

        # генератор
        gen = QtWidgets.QGroupBox("Генератор сигнала")
        gl_ = QtWidgets.QFormLayout(gen)
        self.axis = QtWidgets.QComboBox()
        for k, t in (("pitch", "Pitch"), ("roll", "Roll"), ("heave", "Heave")):
            self.axis.addItem(t, k)
        self.wave = QtWidgets.QComboBox()
        for k, t in (("sine", "Синус"), ("square", "Меандр (ступенька)"), ("triangle", "Треугольник")):
            self.wave.addItem(t, k)
        self.amp = QtWidgets.QSpinBox(); self.amp.setRange(1, 100); self.amp.setValue(50); self.amp.setSuffix(" %")
        self.freq = QtWidgets.QDoubleSpinBox(); self.freq.setRange(0.05, 20); self.freq.setValue(0.5)
        self.freq.setSingleStep(0.1); self.freq.setSuffix(" Гц")
        for w in (self.axis, self.wave):
            w.currentIndexChanged.connect(self._signal_changed)
        for w in (self.amp, self.freq):
            w.valueChanged.connect(self._signal_changed)
        gl_.addRow("Ось", self.axis)
        gl_.addRow("Форма", self.wave)
        gl_.addRow("Амплитуда", self.amp)
        gl_.addRow("Частота", self.freq)
        start = QtWidgets.QPushButton("Запустить генератор")
        start.clicked.connect(lambda: (self._signal_changed(), self.set_mode(MODE_SIGNAL)))
        gl_.addRow(start)
        note2 = QtWidgets.QLabel("Меандр показывает предел скорости приводов: голубой каркас "
                                 "прыгает сразу, рама догоняет его с реальной скоростью.")
        note2.setWordWrap(True)
        gl_.addRow(note2)
        synth = QtWidgets.QPushButton("Запустить синтетический круг (cueing без игры)")
        synth.clicked.connect(lambda: self.set_mode(MODE_SYNTH))
        gl_.addRow(synth)
        controls.addWidget(gen)
        controls.addStretch(1)

        # 3D-модель и шкалы: сразу видно, насколько наклоняется платформа
        view_box = QtWidgets.QGroupBox("Платформа (оранжевая рама — факт, голубой каркас — цель)")
        vl = QtWidgets.QVBoxLayout(view_box)
        self.view = PlatformView(cfg.geometry)
        vl.addWidget(self.view, 3)
        self.bars = PoseBars(cfg.cueing)
        vl.addWidget(self.bars)
        lay.addWidget(view_box, 3)

    def update_from(self, s: Snapshot):
        self.view.set_pose(s.actual_pose, s.target_pose, s.saturated)
        self.bars.update_from(s)

    def _manual_changed(self):
        c = self.cfg.cueing
        v = {k: s.value() / 100 for k, s in self.sliders.items()}
        self.engine.set_manual_pose(Pose(v["pitch"] * c.max_pitch, v["roll"] * c.max_roll,
                                         v["heave"] * c.max_heave))
        self.set_mode(MODE_MANUAL)

    def _zero(self):
        for s in self.sliders.values():
            s.blockSignals(True); s.setValue(0); s.blockSignals(False)
        self._manual_changed()

    def _signal_changed(self, *_):
        self.engine.set_signal(SignalParams(self.axis.currentData(), self.wave.currentData(),
                                            self.amp.value() / 100, self.freq.value()))


# ---------------------------------------------------------------- Калибровка
class CalibrationPage(QtWidgets.QWidget):
    def __init__(self, engine: MotionEngine, cfg: AppConfig, parent=None):
        super().__init__(parent)
        self.engine, self.cfg = engine, cfg
        lay = QtWidgets.QVBoxLayout(self)

        dev = QtWidgets.QGroupBox("Устройство")
        dl = QtWidgets.QHBoxLayout(dev)
        self.kind = QtWidgets.QComboBox()
        self.kind.addItem("Нет платформы (только 3D-модель)", "sim")
        self.kind.addItem("ESP32 по USB (платформа + 3D-модель)", "serial")
        self.kind.addItem("NodeMCU + TB6600: правый передний актуатор", "fr_actuator")
        self.kind.setCurrentIndex(max(0, self.kind.findData(cfg.device.kind)))
        self.port = QtWidgets.QComboBox(); self.port.setEditable(True)
        self.port.setMinimumWidth(120)
        self.baud = QtWidgets.QComboBox(); self.baud.setEditable(True)
        for b in ("115200", "500000", "921600", "2000000"):
            self.baud.addItem(b)
        self.baud.setCurrentText(str(cfg.device.baud))
        refresh = QtWidgets.QPushButton("⟳"); refresh.setFixedWidth(32)
        refresh.clicked.connect(self._list_ports)
        connect = QtWidgets.QPushButton("Подключить")
        connect.clicked.connect(self._connect)
        self.kind.currentIndexChanged.connect(self._kind_changed)
        for w in (QtWidgets.QLabel("Тип:"), self.kind, QtWidgets.QLabel("Порт:"), self.port, refresh,
                  QtWidgets.QLabel("Скорость:"), self.baud, connect):
            dl.addWidget(w)
        dl.addStretch(1)
        lay.addWidget(dev)
        self._list_ports()

        fr = QtWidgets.QGroupBox("Актуатор NodeMCU + TB6600 (правый передний): направление и ход")
        frl = QtWidgets.QVBoxLayout(fr)
        note = QtWidgets.QLabel(
            "Прошивка не изменяется. Нейтраль (384 шага ≈ 15,1 мм) и крайние точки хода (0…30,20 мм) заданы прошивкой и не настраиваются. "
            "Если при «Платформа: ВКЛ» и наклоне Pitch + актуатор идёт вниз, а на 3D-модели правый передний привод идёт вверх — "
            "включите «Инвертировать направление».")
        note.setWordWrap(True)
        frl.addWidget(note)
        self.fr_form = ConfigForm(cfg.fr)
        self.fr_form.changed.connect(lambda: self.engine.apply_config(self.cfg))
        frl.addWidget(self.fr_form)
        lay.addWidget(fr)

        cal = QtWidgets.QGroupBox("Автокалибровка")
        cl = QtWidgets.QVBoxLayout(cal)
        text = QtWidgets.QLabel(
            "Порядок: движение выключается → каждый привод по очереди медленно идёт вниз до "
            "упора (концевик или рост тока), затем вверх до упора; контроллер запоминает "
            "показания датчика в крайних точках → все приводы выходят в середину хода. "
            "Перед запуском уберите всё из-под платформы и не сидите на ней. "
            "Для актуатора NodeMCU кнопка отправляет прошивке команду H (вниз до концевика, отход 30 шагов, центр); "
            "эта же калибровка выполняется автоматически при каждом открытии порта (плата перезагружается).")
        text.setWordWrap(True)
        cl.addWidget(text)
        row = QtWidgets.QHBoxLayout()
        self.start = QtWidgets.QPushButton("Запустить автокалибровку")
        self.start.setMinimumHeight(36)
        self.start.clicked.connect(self._home)
        row.addWidget(self.start)
        self.progress = QtWidgets.QProgressBar()
        row.addWidget(self.progress, 1)
        cl.addLayout(row)
        self.table = QtWidgets.QTableWidget(4, 5)
        self.table.setHorizontalHeaderLabels(["Позиция", "Цель", "Датчик: низ", "Датчик: верх", "Состояние"])
        self.table.setVerticalHeaderLabels([f"Привод {i}" for i in (1, 2, 3, 4)])
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setMaximumHeight(170)
        cl.addWidget(self.table)
        self.state = QtWidgets.QLabel()
        cl.addWidget(self.state)
        lay.addWidget(cal)
        lay.addStretch(1)

    def _list_ports(self):
        cur = self.port.currentText() or self.cfg.device.port
        self.port.clear()
        try:
            from serial.tools import list_ports
            for p in list_ports.comports():
                self.port.addItem(p.device, p.device)
        except ImportError:
            pass
        self.port.setCurrentText(cur)

    def _kind_changed(self, *_):
        if self.kind.currentData() == "fr_actuator":
            self.baud.setCurrentText("115200")           # скорость прошивки ACEVO_Motion
        elif self.baud.currentText() == "115200":
            self.baud.setCurrentText("921600")

    def _connect(self):
        kind = self.kind.currentData()
        d = self.cfg.device
        d.kind, d.port = kind, self.port.currentText()
        try:
            d.baud = int(self.baud.currentText())
        except ValueError:
            pass
        try:
            self.engine.use_device(kind, d.port, d.baud)
        except Exception as e:
            QtWidgets.QMessageBox.warning(self, "Подключение", str(e))
            return
        save_config(self.cfg)

    def _home(self):
        r = QtWidgets.QMessageBox.question(
            self, "Автокалибровка", "Платформа будет двигаться до упоров. Под ней и на ней никого нет?")
        if r == QtWidgets.QMessageBox.Yes:
            self.engine.start_homing()

    def update_from(self, s: Snapshot):
        self.progress.setValue(s.homing_progress)
        self.start.setEnabled(s.device_state != pr.STATE_HOMING)
        flags = []
        if s.device_flags & pr.FLAG_WATCHDOG: flags.append("watchdog")
        if s.device_flags & pr.FLAG_LIMIT: flags.append("концевик")
        if s.device_flags & pr.FLAG_OVERCURRENT: flags.append("перегрузка по току")
        if s.hw_present:
            conn = ("на связи — двигается платформа и 3D-модель" if s.hw_connected else
                    "НЕТ СВЯЗИ — платформа не двигается, 3D-модель работает в симуляции")
        else:
            conn = "платформа не подключена — двигается только 3D-модель"
        twist = f"; скручивание рамы {s.plane_error_mm:.1f} мм" if s.n == 4 else ""
        extra = ""
        if s.hw_present and s.hw_connected and len(s.hw_slots) < 4:
            extra = (f"; реальные приводы: {', '.join(str(i + 1) for i in s.hw_slots)}, остальные — симуляция"
                     + ("; положение реального привода рассчитано (прошивка его не сообщает)" if s.hw_estimated else ""))
        if s.device_message:
            extra += f"; прошивка: {s.device_message}"
        self.state.setText(f"{s.device_name}: {pr.STATE_NAMES.get(s.device_state, '?')}; {conn}{twist}{extra}"
                           + (f"; флаги: {', '.join(flags)}" if flags else ""))
        cal = list(s.calibration or []) + [None] * 4
        for i in range(4):
            if i >= s.n:
                vals = ["—"] * 5
            else:
                vals = [f"{s.positions[i] * 100:.1f} %", f"{s.targets[i] * 100:.1f} %",
                        str(cal[i][0]) if cal[i] else "—", str(cal[i][1]) if cal[i] else "—",
                        ("вне хода!" if s.saturated[i] else "ок") + (" · реальный" if i in s.hw_slots else "")]
            for j, v in enumerate(vals):
                item = self.table.item(i, j)
                if item is None:
                    item = QtWidgets.QTableWidgetItem()
                    self.table.setItem(i, j, item)
                item.setText(v)


# ---------------------------------------------------------------- Настройки
class SettingsPage(QtWidgets.QWidget):
    geometry_changed = QtCore.Signal()

    def __init__(self, engine: MotionEngine, cfg: AppConfig, parent=None):
        super().__init__(parent)
        self.engine, self.cfg = engine, cfg
        lay = QtWidgets.QVBoxLayout(self)
        row = QtWidgets.QHBoxLayout()
        self.geo = ConfigForm(cfg.geometry)
        self.cue = ConfigForm(cfg.cueing)
        for title, form in (("Геометрия платформы (X вперёд, Y влево, Z вверх; 0 — центр поворота)", self.geo),
                            ("Motion cueing", self.cue)):
            gb = QtWidgets.QGroupBox(title)
            gl_ = QtWidgets.QVBoxLayout(gb)
            sc = QtWidgets.QScrollArea(); sc.setWidgetResizable(True); sc.setWidget(form)
            gl_.addWidget(sc)
            row.addWidget(gb, 1)
        lay.addLayout(row, 1)
        self.geo.changed.connect(self._geo_changed)
        self.cue.changed.connect(self._apply)

        btns = QtWidgets.QHBoxLayout()
        save = QtWidgets.QPushButton("Сохранить")
        save.clicked.connect(self._save)
        reset = QtWidgets.QPushButton("Сбросить по умолчанию")
        reset.clicked.connect(self._reset)
        self.msg = QtWidgets.QLabel()
        for w in (save, reset, self.msg):
            btns.addWidget(w)
        btns.addStretch(1)
        lay.addLayout(btns)

    def _apply(self):
        self.engine.apply_config(self.cfg)
        self.msg.setText("Изменения применены (не сохранены)")

    def _geo_changed(self):
        self._apply()
        self.geometry_changed.emit()

    def _save(self):
        p = save_config(self.cfg)
        self.msg.setText(f"Сохранено: {p}")

    def _reset(self):
        self.cfg.geometry = Geometry()
        self.cfg.cueing = CueingParams()
        self.geo.load(self.cfg.geometry)
        self.cue.load(self.cfg.cueing)
        self._geo_changed()
