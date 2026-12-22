"""Вкладки для игр без телеметрии: «Без телеметрии» и «Память игры»."""
from __future__ import annotations

import threading

from PySide6 import QtCore, QtWidgets

from ..core.config import AppConfig, save_config
from ..core.engine import MODE_INDIRECT, MotionEngine, Snapshot
from ..core.memwatch import DTYPES, ROLES, MemoryWatcher, ScanTooBroad, Scanner, parse_address
from .widgets import CenterBar, ConfigForm

ROLE_TITLES = {"speed_kmh": "скорость (км/ч)", "rpm": "обороты", "nitro": "нитро (флаг)",
               "other": "другое"}


# ---------------------------------------------------------------- Без телеметрии
class IndirectPage(QtWidgets.QWidget):
    def __init__(self, engine: MotionEngine, cfg: AppConfig, set_mode, parent=None):
        super().__init__(parent)
        self.engine, self.cfg = engine, cfg
        lay = QtWidgets.QHBoxLayout(self)

        left = QtWidgets.QVBoxLayout()
        intro = QtWidgets.QLabel(
            "Для игр без телеметрии (например Need for Speed: Underground 2) движение оценивается по "
            "вашим действиям: стрелки или руль задают наклон, газ и тормоз — продольное ускорение, "
            "нитро — рывок и тряску. Если на вкладке «Память игры» найдены адреса скорости и нитро, "
            "они уточняют оценку. Программа только ЧИТАЕТ клавиши и память, в игру ничего не отправляет.")
        intro.setWordWrap(True)
        left.addWidget(intro)
        start = QtWidgets.QPushButton("Включить режим «Игра без телеметрии»")
        start.setMinimumHeight(36)
        start.clicked.connect(lambda: set_mode(MODE_INDIRECT))
        left.addWidget(start)

        box = QtWidgets.QGroupBox("Что сейчас видит программа")
        bl = QtWidgets.QVBoxLayout(box)
        self.state = QtWidgets.QLabel("—")
        self.steer = CenterBar("Руль (+ вправо)", 100, "%")
        self.thr = CenterBar("Газ", 100, "%")
        self.brk = CenterBar("Тормоз", 100, "%")
        self.est = QtWidgets.QLabel("—")
        self.mem = QtWidgets.QLabel("—")
        for w in (self.state, self.steer, self.thr, self.brk, self.est, self.mem):
            bl.addWidget(w)
        left.addWidget(box)
        hint = QtWidgets.QLabel(
            "Проверка: переключитесь в окно игры и жмите стрелки. Руль и газ должны двигаться, пока "
            "окно игры активно. Окно программы не реагирует на клавиши (платформа в нейтрали). "
            "Клавиши по умолчанию: ↑ газ, ↓ тормоз, ←→ руль, пробел ручник, N нитро — "
            "подстройте справа под настройки управления игры.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#999")
        left.addWidget(hint)
        left.addStretch(1)
        lay.addLayout(left, 1)

        self.form = ConfigForm(cfg.indirect)
        self.form.changed.connect(self._changed)
        sc = QtWidgets.QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(self.form)
        gb = QtWidgets.QGroupBox("Клавиши, руль, модель автомобиля, нитро")
        QtWidgets.QVBoxLayout(gb).addWidget(sc)
        lay.addWidget(gb, 1)

    def _changed(self):
        self.engine.apply_config(self.cfg)

    def update_from(self, s: Snapshot):
        i = s.input
        if i is None:
            self.state.setText("Режим не включён или игра ещё не обнаружена.")
            for b in (self.steer, self.thr, self.brk):
                b.set_values(0, 0)
            self.est.setText("—")
            self.mem.setText("—")
            return
        self.state.setText(("Окно игры активно" if i.focused else "Окно игры НЕ активно — платформа в нейтрали")
                           + f"; ввод: {i.device}" + ("; НИТРО" if i.nitro else ""))
        self.steer.set_values(i.steer * 100, i.steer * 100)
        self.thr.set_values(i.throttle * 100, i.throttle * 100)
        self.brk.set_values(i.brake * 100, i.brake * 100)
        f = s.frame
        if f:
            self.est.setText(f"Оценка: {f.speed_kmh:.0f} км/ч, продольное {f.acc_long:+.2f} g, "
                             f"поперечное {f.acc_lat:+.2f} g, вертикальное {f.acc_vert:+.2f} g")
        m = s.memory
        if m is not None and m.values:
            self.mem.setText("Память игры: " + ", ".join(f"{k}={v:.1f}" for k, v in m.values.items()))
        else:
            self.mem.setText("Память игры: адреса не настроены (необязательно)")


# ---------------------------------------------------------------- Память игры
class MemoryPage(QtWidgets.QWidget):
    """Поиск адресов скорости/нитро в памяти старой одиночной игры."""

    def __init__(self, engine: MotionEngine, cfg: AppConfig, parent=None):
        super().__init__(parent)
        self.engine, self.cfg = engine, cfg
        self.scanner: Scanner | None = None
        self._job: dict | None = None
        lay = QtWidgets.QVBoxLayout(self)

        warn = QtWidgets.QLabel(
            "<b>Только для одиночных офлайн-игр.</b> Программа лишь читает память (ReadProcessMemory), "
            "ничего не записывает и не внедряет. В онлайн-играх и играх с античитом не используйте. "
            "Если игра запущена «от администратора», запустите и эту программу так же.")
        warn.setWordWrap(True)
        lay.addWidget(warn)

        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Процесс игры:"))
        self.proc = QtWidgets.QLineEdit(cfg.indirect.process_name)
        self.proc.setMaximumWidth(220)
        row.addWidget(self.proc)
        btn = QtWidgets.QPushButton("Подключиться")
        btn.clicked.connect(self._attach)
        row.addWidget(btn)
        self.attach_lbl = QtWidgets.QLabel("не подключено")
        row.addWidget(self.attach_lbl, 1)
        lay.addLayout(row)

        how = QtWidgets.QLabel(
            "<b>Как найти скорость.</b> 1) Начните заезд и держите постоянную скорость. 2) Нажмите "
            "«Первый скан: неизвестное» (или впишите скорость со спидометра и нажмите «Первый скан: "
            "по значению»). 3) Разгонитесь → «Увеличилось»; затормозите → «Уменьшилось»; держите "
            "скорость → «Не менялось». Повторяйте, пока не останется десяток адресов. 4) Выберите "
            "адрес, роль «скорость», нажмите «В слежение» — значение должно повторять спидометр. "
            "Если игра показывает мили, поставьте множитель 1.609.")
        how.setWordWrap(True)
        how.setStyleSheet("color:#999")
        lay.addWidget(how)

        sg = QtWidgets.QGroupBox("Сканер")
        sl = QtWidgets.QVBoxLayout(sg)
        r1 = QtWidgets.QHBoxLayout()
        self.dtype = QtWidgets.QComboBox()
        for k in DTYPES:
            self.dtype.addItem(k, k)
        self.value = QtWidgets.QLineEdit()
        self.value.setPlaceholderText("значение")
        self.value.setMaximumWidth(110)
        self.tol = QtWidgets.QLineEdit("0.5")
        self.tol.setMaximumWidth(60)
        self.skip0 = QtWidgets.QCheckBox("без нулей")
        self.skip0.setChecked(True)
        for w in (QtWidgets.QLabel("Тип:"), self.dtype, QtWidgets.QLabel("Значение:"), self.value,
                  QtWidgets.QLabel("±"), self.tol, self.skip0):
            r1.addWidget(w)
        b1 = QtWidgets.QPushButton("Первый скан: по значению")
        b1.clicked.connect(lambda: self._first(True))
        b2 = QtWidgets.QPushButton("Первый скан: неизвестное")
        b2.clicked.connect(lambda: self._first(False))
        r1.addWidget(b1)
        r1.addWidget(b2)
        r1.addStretch(1)
        sl.addLayout(r1)
        r2 = QtWidgets.QHBoxLayout()
        self.filter_btns = []
        for mode, title in (("changed", "Изменилось"), ("unchanged", "Не менялось"),
                            ("increased", "Увеличилось"), ("decreased", "Уменьшилось"),
                            ("exact", "Равно значению")):
            b = QtWidgets.QPushButton(title)
            b.clicked.connect(lambda _=False, m=mode: self._next(m))
            r2.addWidget(b)
            self.filter_btns.append(b)
        reset = QtWidgets.QPushButton("Сбросить")
        reset.clicked.connect(self._reset)
        r2.addWidget(reset)
        r2.addStretch(1)
        sl.addLayout(r2)
        self.count = QtWidgets.QLabel("Сканирование не начато")
        sl.addWidget(self.count)
        self.results = QtWidgets.QTableWidget(0, 2)
        self.results.setHorizontalHeaderLabels(["Адрес", "Значение сейчас"])
        self.results.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.results.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.results.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.results.setMaximumHeight(170)
        sl.addWidget(self.results)
        r3 = QtWidgets.QHBoxLayout()
        self.role = QtWidgets.QComboBox()
        for r in ROLES:
            self.role.addItem(ROLE_TITLES[r], r)
        self.label = QtWidgets.QLineEdit("скорость")
        self.label.setMaximumWidth(140)
        self.scale = QtWidgets.QLineEdit("1.0")
        self.scale.setMaximumWidth(60)
        add = QtWidgets.QPushButton("В слежение")
        add.clicked.connect(self._add_watch)
        for w in (QtWidgets.QLabel("Роль:"), self.role, QtWidgets.QLabel("Имя:"), self.label,
                  QtWidgets.QLabel("Множитель:"), self.scale, add):
            r3.addWidget(w)
        r3.addStretch(1)
        sl.addLayout(r3)
        lay.addWidget(sg)

        wg = QtWidgets.QGroupBox("Слежение (используется в режиме «Игра без телеметрии»)")
        wl = QtWidgets.QVBoxLayout(wg)
        self.watch = QtWidgets.QTableWidget(0, 5)
        self.watch.setHorizontalHeaderLabels(["Имя", "Адрес", "Тип", "Роль", "Значение"])
        self.watch.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.watch.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.watch.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        wl.addWidget(self.watch)
        r4 = QtWidgets.QHBoxLayout()
        rm = QtWidgets.QPushButton("Удалить выбранное")
        rm.clicked.connect(self._remove_watch)
        save = QtWidgets.QPushButton("Сохранить адреса")
        save.clicked.connect(self._save)
        self.msg = QtWidgets.QLabel()
        for w in (rm, save, self.msg):
            r4.addWidget(w)
        r4.addStretch(1)
        wl.addLayout(r4)
        lay.addWidget(wg, 1)
        self._fill_watch()

    # ----- подключение
    def _attach(self):
        name = self.proc.text().strip()
        try:
            ok = self.engine.attach_memory(name)
        except Exception as e:
            self.attach_lbl.setText(f"ошибка: {e}")
            return
        self.attach_lbl.setText(f"подключено к {name}" if ok else
                                f"не удалось: процесс {name} не найден или нет прав")
        self.cfg.indirect.process_name = name
        self.scanner = None

    # ----- сканирование (в фоновом потоке: большой регион может занять секунды)
    def _make_scanner(self) -> Scanner | None:
        if self.engine.memory is None or not self.engine.memory.alive():
            self.count.setText("Сначала нажмите «Подключиться» (игра должна быть запущена).")
            return None
        if self.scanner is None or self.scanner.dtype_name != self.dtype.currentData():
            self.scanner = Scanner(self.engine.memory, self.dtype.currentData())
        return self.scanner

    def _num(self, edit: QtWidgets.QLineEdit, default=None):
        try:
            return float(edit.text().replace(",", "."))
        except ValueError:
            return default

    def _start_job(self, fn, text):
        if self._job is not None:
            return
        self.count.setText(text)
        job = {"done": False, "error": None}

        def run():
            try:
                fn()
            except ScanTooBroad as e:
                job["error"] = f"{e}. Уточните значение или сканируйте во время движения."
            except Exception as e:
                job["error"] = f"{type(e).__name__}: {e}"
            job["done"] = True
        self._job = job
        threading.Thread(target=run, daemon=True).start()

    def _first(self, by_value: bool):
        sc = self._make_scanner()
        if sc is None:
            return
        val = self._num(self.value)
        if by_value and val is None:
            self.count.setText("Введите значение со спидометра.")
            return
        tol, skip = self._num(self.tol, 0.5), self.skip0.isChecked()
        self._start_job(lambda: sc.first_scan(val if by_value else None, tol, skip),
                        "Идёт первый скан… (может занять до минуты)")

    def _next(self, mode: str):
        sc = self.scanner
        if sc is None or sc.count == 0:
            self.count.setText("Сначала сделайте первый скан.")
            return
        val = self._num(self.value)
        if mode == "exact" and val is None:
            self.count.setText("Введите значение.")
            return
        tol = self._num(self.tol, 0.5)
        self._start_job(lambda: sc.next_scan(mode, val, tol), "Фильтрация…")

    def _reset(self):
        if self.scanner:
            self.scanner.reset()
        self.results.setRowCount(0)
        self.count.setText("Сканирование сброшено")

    def _show_results(self):
        sc = self.scanner
        rows = sc.top(200) if sc else []
        self.results.setRowCount(len(rows))
        for r, (addr, val) in enumerate(rows):
            for c, text in enumerate((f"0x{addr:X}", f"{val:.4g}")):
                item = self.results.item(r, c)
                if item is None:
                    item = QtWidgets.QTableWidgetItem()
                    self.results.setItem(r, c, item)
                item.setText(text)
        n = sc.count if sc else 0
        self.count.setText(f"Найдено адресов: {n:,}" + (" (показаны первые 200)" if n > 200 else "")
                           + ("" if n > 1 else "  — " + ("нет совпадений" if n == 0 else "остался один")))

    # ----- слежение
    def _add_watch(self):
        row = self.results.currentRow()
        if row < 0 or self.scanner is None:
            self.msg.setText("Выберите адрес в таблице результатов.")
            return
        addr = self.results.item(row, 0).text()
        scale = self._num(self.scale, 1.0)
        self.cfg.watches.append({"label": self.label.text() or addr, "address": addr,
                                 "type": self.scanner.dtype_name, "role": self.role.currentData(),
                                 "scale": scale})
        self._fill_watch()
        self._apply()

    def _remove_watch(self):
        row = self.watch.currentRow()
        if 0 <= row < len(self.cfg.watches):
            del self.cfg.watches[row]
            self._fill_watch()
            self._apply()

    def _apply(self):
        self.engine.apply_config(self.cfg)

    def _save(self):
        self.msg.setText(f"Сохранено: {save_config(self.cfg)}")

    def _fill_watch(self):
        self.watch.setRowCount(len(self.cfg.watches))
        for r, w in enumerate(self.cfg.watches):
            for c, text in enumerate((w.get("label", ""), w.get("address", ""), w.get("type", ""),
                                      ROLE_TITLES.get(w.get("role", "other"), ""), "—")):
                item = self.watch.item(r, c)
                if item is None:
                    item = QtWidgets.QTableWidgetItem()
                    self.watch.setItem(r, c, item)
                item.setText(text)

    def update_from(self, s: Snapshot):
        job = self._job
        if job is not None and job["done"]:
            self._job = None
            if job["error"]:
                self.count.setText(job["error"])
            else:
                self._show_results()
        mem = self.engine.memory
        if mem is not None and mem.alive():
            watcher = MemoryWatcher(mem, self.cfg.watches)
            vals = watcher.read().values
            for r, w in enumerate(self.cfg.watches):
                item = self.watch.item(r, 4)
                if item is not None:
                    v = vals.get(w.get("label", ""))
                    item.setText("—" if v is None else f"{v:.2f}")
        elif mem is not None:
            self.attach_lbl.setText("процесс игры завершён")
