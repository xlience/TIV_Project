"""Мелкие виджеты: центрированные шкалы, графики, автоформа настроек."""
from __future__ import annotations

from collections import deque
from dataclasses import fields

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from ..core.engine import Snapshot


class CenterBar(QtWidgets.QWidget):
    """Шкала с нулём посередине: заливка — факт, рамка-маркер — цель."""

    def __init__(self, title: str, limit: float, unit: str, parent=None):
        super().__init__(parent)
        self.title, self.limit, self.unit = title, limit, unit
        self.actual = self.target = 0.0
        self.alarm = False
        self.setMinimumHeight(34)

    def set_values(self, actual: float, target: float, alarm: bool = False):
        self.actual, self.target, self.alarm = actual, target, alarm
        self.update()

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        r = self.rect().adjusted(1, 16, -1, -1)
        p.fillRect(r, QtGui.QColor(45, 48, 55))
        cx = r.center().x()
        half = r.width() / 2
        lim = self.limit or 1.0
        clamp = lambda v: max(-1.0, min(1.0, v / lim))
        a = clamp(self.actual) * half
        color = QtGui.QColor(220, 60, 60) if self.alarm else QtGui.QColor(230, 150, 40)
        p.fillRect(QtCore.QRectF(min(cx, cx + a), r.top() + 3, abs(a), r.height() - 6), color)
        t = cx + clamp(self.target) * half
        p.setPen(QtGui.QPen(QtGui.QColor(80, 220, 255), 2))
        p.drawLine(QtCore.QPointF(t, r.top()), QtCore.QPointF(t, r.bottom()))
        p.setPen(QtGui.QColor(120, 120, 130))
        p.drawLine(cx, r.top(), cx, r.bottom())
        p.setPen(QtGui.QColor(220, 220, 225))
        p.drawText(QtCore.QRect(0, 0, self.width(), 15), QtCore.Qt.AlignLeft,
                   f"{self.title}: {self.actual:+.1f} {self.unit}  (цель {self.target:+.1f})")


class PoseBars(QtWidgets.QWidget):
    def __init__(self, cueing, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.pitch = CenterBar("Pitch", cueing.max_pitch, "°")
        self.roll = CenterBar("Roll", cueing.max_roll, "°")
        self.heave = CenterBar("Heave", cueing.max_heave, "мм")
        self.acts = [CenterBar(f"Привод {i + 1}", 50, "%") for i in range(4)]
        for w in (self.pitch, self.roll, self.heave):
            lay.addWidget(w)
        lay.addSpacing(6)
        for w in self.acts:
            lay.addWidget(w)

    def set_limits(self, c):
        self.pitch.limit, self.roll.limit, self.heave.limit = c.max_pitch, c.max_roll, c.max_heave

    def update_from(self, s: Snapshot):
        a, t = s.actual_pose, s.target_pose
        self.pitch.set_values(a.pitch, t.pitch)
        self.roll.set_values(a.roll, t.roll)
        self.heave.set_values(a.heave, t.heave)
        for i, bar in enumerate(self.acts):
            bar.setVisible(i < s.n)
            if i < s.n:
                bar.set_values((s.positions[i] - 0.5) * 100, (s.targets[i] - 0.5) * 100, s.saturated[i])


class PosePlot(pg.PlotWidget):
    """Последние N секунд позы: сплошная — факт, пунктир — цель."""

    def __init__(self, seconds: float = 10, rate: float = 30, parent=None):
        super().__init__(parent)
        self.n = int(seconds * rate)
        self.setBackground((24, 26, 31))
        self.showGrid(x=True, y=True, alpha=0.2)
        self.addLegend(offset=(5, 5))
        self.setLabel("left", "° / мм×0.2")
        self.setMouseEnabled(False, False)
        self.buf = {k: deque([0.0] * self.n, maxlen=self.n) for k in
                    ("pa", "ra", "ha", "pt", "rt", "ht")}
        self.x = np.linspace(-seconds, 0, self.n)
        mk = lambda c, name, dash=False: self.plot(
            name=name, pen=pg.mkPen(c, width=2, style=QtCore.Qt.DashLine if dash else QtCore.Qt.SolidLine))
        self.curves = {
            "pa": mk((240, 160, 40), "pitch"), "ra": mk((90, 200, 90), "roll"),
            "ha": mk((120, 160, 255), "heave×0.2"),
            "pt": mk((240, 160, 40), None, True), "rt": mk((90, 200, 90), None, True),
            "ht": mk((120, 160, 255), None, True),
        }
        self.setMinimumHeight(140)

    def push(self, s: Snapshot):
        a, t = s.actual_pose, s.target_pose
        for k, v in (("pa", a.pitch), ("ra", a.roll), ("ha", a.heave * 0.2),
                     ("pt", t.pitch), ("rt", t.roll), ("ht", t.heave * 0.2)):
            self.buf[k].append(v)
        for k, c in self.curves.items():
            c.setData(self.x, np.fromiter(self.buf[k], float, self.n))


class TelemetryPanel(QtWidgets.QGroupBox):
    def __init__(self, parent=None):
        super().__init__("Телеметрия", parent)
        form = QtWidgets.QFormLayout(self)
        self.lbl = {}
        for key, title in (("source", "Источник"), ("status", "Статус"), ("speed", "Скорость"),
                           ("gear", "Передача"), ("long", "Продольное"), ("lat", "Поперечное"),
                           ("vert", "Вертикальное"), ("pedals", "Газ / тормоз"),
                           ("input", "Ввод (руль, нитро)"), ("loop", "Цикл")):
            self.lbl[key] = QtWidgets.QLabel("—")
            form.addRow(title + ":", self.lbl[key])

    def update_from(self, s: Snapshot):
        f = s.frame
        self.lbl["source"].setText(s.source_name or "нет")
        self.lbl["loop"].setText(f"{s.loop_hz:.0f} Гц" + (f"  ⚠ {s.error}" if s.error else ""))
        if f is None:
            for k in ("status", "speed", "gear", "long", "lat", "vert", "pedals", "input"):
                self.lbl[k].setText("—")
            if s.game:
                self.lbl["status"].setText("игра запущена, ждём данные")
            return
        status = {"live": "едем", "pause": "пауза", "replay": "повтор", "off": "меню"}[f.status]
        self.lbl["status"].setText(status + ("  (данные не обновляются)" if f.stale else "")
                                  + ("  — оценка по вводу, не телеметрия" if f.inferred else ""))
        self.lbl["input"].setText(f"руль {f.steer * 100:+.0f}%" + ("   НИТРО" if f.nitro else "")
                                  if f.inferred else "—")
        self.lbl["speed"].setText(f"{f.speed_kmh:.0f} км/ч")
        self.lbl["gear"].setText({-1: "R", 0: "N"}.get(f.gear, str(f.gear)))
        self.lbl["long"].setText(f"{f.acc_long:+.2f} g")
        self.lbl["lat"].setText(f"{f.acc_lat:+.2f} g")
        self.lbl["vert"].setText(f"{f.acc_vert:+.2f} g")
        self.lbl["pedals"].setText(f"{f.gas * 100:.0f}% / {f.brake * 100:.0f}%")


class ConfigForm(QtWidgets.QWidget):
    """Строит форму по полям dataclass (метаданные label/unit/min/max/step/choices)."""
    changed = QtCore.Signal()

    CHOICE_TITLES = {"sim": "нет (только 3D-модель)", "serial": "ESP32 (Serial)",
                     "keyboard": "клавиатура", "wheel": "руль (DirectInput)",
                     "gamepad": "геймпад Xbox"}

    def __init__(self, obj, parent=None):
        super().__init__(parent)
        self.obj = obj
        self.form = QtWidgets.QFormLayout(self)
        self.editors = {}
        for f in fields(obj):
            md = f.metadata
            if not md:
                continue
            w = self._make_editor(f, md, getattr(obj, f.name))
            self.editors[f.name] = w
            label = md["label"] + (f", {md['unit']}" if md.get("unit") else "")
            self.form.addRow(label, w)

    def _make_editor(self, f, md, value):
        name = f.name
        if md.get("choices"):
            w = QtWidgets.QComboBox()
            for c in md["choices"]:
                w.addItem(self.CHOICE_TITLES.get(c, str(c)), c)
            w.setCurrentIndex(max(0, w.findData(value)))
            w.currentIndexChanged.connect(lambda _=0, w=w: self._set(name, w.currentData()))
        elif isinstance(value, bool):
            w = QtWidgets.QCheckBox()
            w.setChecked(value)
            w.toggled.connect(lambda v: self._set(name, bool(v)))
        elif isinstance(value, int):
            w = QtWidgets.QSpinBox()
            w.setRange(int(md.get("min") or 0), int(md.get("max") or 10 ** 9))
            w.setValue(value)
            w.valueChanged.connect(lambda v: self._set(name, int(v)))
        elif isinstance(value, float):
            w = QtWidgets.QDoubleSpinBox()
            w.setDecimals(2)
            w.setRange(md.get("min") if md.get("min") is not None else -1e6,
                       md.get("max") if md.get("max") is not None else 1e6)
            w.setSingleStep(md.get("step") or 0.1)
            w.setValue(value)
            w.setKeyboardTracking(False)
            w.valueChanged.connect(lambda v: self._set(name, float(v)))
        else:
            w = QtWidgets.QLineEdit(str(value))
            w.editingFinished.connect(lambda w=w: self._set(name, w.text()))
        return w

    def _set(self, name, value):
        setattr(self.obj, name, value)
        self.changed.emit()

    def load(self, obj):
        """Показать значения другого объекта того же типа (после «Сбросить»)."""
        self.obj = obj
        for name, w in self.editors.items():
            v = getattr(obj, name)
            w.blockSignals(True)
            if isinstance(w, QtWidgets.QComboBox):
                w.setCurrentIndex(max(0, w.findData(v)))
            elif isinstance(w, QtWidgets.QCheckBox):
                w.setChecked(v)
            elif isinstance(w, (QtWidgets.QSpinBox, QtWidgets.QDoubleSpinBox)):
                w.setValue(v)
            else:
                w.setText(str(v))
            w.blockSignals(False)
