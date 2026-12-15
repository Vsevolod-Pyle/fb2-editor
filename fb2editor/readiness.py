"""Translation readiness: how much of each project has been proofread, and its publishing status.

The readiness of a project is either counted automatically — the furthest
point of the text the user has reached in the proofread book — or set by hand.
Once it reaches 100 %, three publishing marks can be ticked.
"""

from __future__ import annotations

import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .projects import SIDES

STAGES = [
    (20, "#e5484d", "до 20%"),
    (40, "#e8b400", "20–40%"),
    (60, "#30a46c", "40–60%"),
    (100.01, "#12a5a5", "60–100%"),
]
DONE_MARK = "✔"
MARKS = [("ready", "Готова к публикации"), ("approved", "Согласована к публикации"), ("published", "Опубликована")]


def color_for(pct: float) -> str:
    for limit, color, _label in STAGES:
        if pct < limit:
            return color
    return STAGES[-1][1]


def settings_of(project) -> dict:
    r = project.data.setdefault("readiness", {})
    r.setdefault("mode", "auto")
    r.setdefault("manual", 0.0)
    r.setdefault("side", "left")
    for key, _label in MARKS:
        r.setdefault(key, False)
    return r


def auto_percent(project, side: str) -> float:
    return float(project.state.get("read_max", {}).get(side, 0.0))


def percent_of(project) -> float:
    r = settings_of(project)
    if r["mode"] == "manual":
        return max(0.0, min(100.0, float(r["manual"])))
    return max(0.0, min(100.0, auto_percent(project, r["side"])))


def note_reading(project, side: str, percent: float):
    """Remember the furthest point of the text reached in a book (for the automatic readiness)."""
    st = project.state.setdefault("read_max", {})
    if percent > st.get(side, 0.0) + 0.05:
        st[side] = round(min(100.0, percent), 1)


def status_text(project) -> str:
    r = settings_of(project)
    for key, label in reversed(MARKS):
        if r.get(key):
            return label
    pct = percent_of(project)
    return "Вычитка завершена" if pct >= 100 else "В работе"


def progress_style(pct: float) -> str:
    return (f"QProgressBar {{ border: 1px solid rgba(128,128,128,0.35); border-radius: 6px; text-align: center;"
            f" height: 18px; }} QProgressBar::chunk {{ background: {color_for(pct)}; border-radius: 5px; }}")


class ReadinessWindow(QDialog):
    """List of all translation projects with their readiness and publishing marks."""

    COLS = ["Проект", "Готовность", "Учёт", "% вручную", "Вычитывается", *[m[1] for m in MARKS], ""]

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Готовность переводов")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.resize(1180, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)
        head = QLabel("Готовность переводов")
        head.setStyleSheet("font-size: 15pt; font-weight: 700;")
        lay.addWidget(head)
        hint = QLabel("Готовность считается автоматически — по тому, до какого места дочитана выбранная книга, "
                      "или выставляется вручную. Отметки о публикации доступны, когда вычитка дошла до 100%.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, len(self.COLS)):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(1, 180)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        lay.addWidget(self.table, 1)
        legend = QHBoxLayout()
        legend.addWidget(QLabel("Цвета:"))
        for _limit, color, label in STAGES:
            chip = QLabel(f"  {label}  ")
            chip.setStyleSheet(f"background: {color}; color: white; border-radius: 5px; padding: 2px 6px;")
            legend.addWidget(chip)
        done = QLabel(f"  100% {DONE_MARK}  ")
        done.setStyleSheet(f"background: {STAGES[-1][1]}; color: white; border-radius: 5px; padding: 2px 6px;"
                           " font-weight: 700;")
        legend.addWidget(done)
        legend.addStretch(1)
        close = QPushButton("Закрыть")
        close.clicked.connect(self.close)
        legend.addWidget(close)
        lay.addLayout(legend)
        self.refresh()

    def projects(self):
        live = self.win.project
        out = []
        for p in self.win.store.list():
            out.append(live if live is not None and live.id == p.id else p)
        return sorted(out, key=lambda p: (-percent_of(p), p.name.casefold()))

    def refresh(self):
        if self.win.project is not None:
            self.win.update_progress()
        projects = self.projects()
        self.table.setRowCount(len(projects))
        for row, p in enumerate(projects):
            self._fill_row(row, p)
        self.table.resizeRowsToContents()

    def _fill_row(self, row: int, p):
        r = settings_of(p)
        pct = percent_of(p)
        name = QTableWidgetItem(p.name)
        name.setToolTip(f"{p.name}\nИзменён: {time.strftime('%d.%m.%Y %H:%M', time.localtime(p.updated))}\n"
                        f"Статус: {status_text(p)}")
        self.table.setItem(row, 0, name)

        bar = QProgressBar()
        bar.setRange(0, 1000)
        bar.setValue(int(round(pct * 10)))
        bar.setFormat((f"{pct:.1f}%".replace(".", ",")) + (f"  {DONE_MARK}" if pct >= 100 else ""))
        bar.setStyleSheet(progress_style(pct))
        bar.setMinimumWidth(160)
        self.table.setCellWidget(row, 1, self._wrap(bar))

        mode = QComboBox()
        mode.addItem("Авто", "auto")
        mode.addItem("Вручную", "manual")
        mode.setCurrentIndex(0 if r["mode"] == "auto" else 1)
        mode.setToolTip("Авто — по тому, сколько текста пройдено; вручную — своё значение")
        mode.currentIndexChanged.connect(lambda _i, p=p, m=mode: self._set(p, "mode", m.currentData()))
        self.table.setCellWidget(row, 2, self._wrap(mode))

        spin = QDoubleSpinBox()
        spin.setRange(0, 100)
        spin.setDecimals(1)
        spin.setSingleStep(5)
        spin.setSuffix(" %")
        spin.setValue(float(r["manual"]) if r["mode"] == "manual" else pct)
        spin.setEnabled(r["mode"] == "manual")
        spin.editingFinished.connect(lambda p=p, s=spin: self._set(p, "manual", s.value()))
        self.table.setCellWidget(row, 3, self._wrap(spin))

        side = QComboBox()
        for s in SIDES:
            if p.versions(s):
                side.addItem(p.label(s), s)
        side.setCurrentIndex(max(0, side.findData(r["side"])))
        side.setEnabled(side.count() > 1 and r["mode"] == "auto")
        side.setToolTip("Книга, по которой считается автоматическая готовность")
        side.currentIndexChanged.connect(lambda _i, p=p, c=side: self._set(p, "side", c.currentData()))
        self.table.setCellWidget(row, 4, self._wrap(side))

        for col, (key, label) in enumerate(MARKS, start=5):
            cb = QCheckBox()
            cb.setChecked(bool(r.get(key)))
            cb.setEnabled(pct >= 100)
            cb.setToolTip(label if pct >= 100 else "Доступно после завершения вычитки (100%)")
            cb.toggled.connect(lambda on, p=p, k=key: self._set(p, k, on, refresh=False))
            self.table.setCellWidget(row, col, self._wrap(cb, center=True))

        open_btn = QPushButton("Открыть")
        open_btn.clicked.connect(lambda _=False, pid=p.id: (self.win.open_project(pid), self.win.raise_()))
        self.table.setCellWidget(row, len(self.COLS) - 1, self._wrap(open_btn))

    @staticmethod
    def _wrap(w: QWidget, center: bool = False) -> QWidget:
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(6, 3, 6, 3)
        if center:
            h.addStretch(1)
        h.addWidget(w)
        if center:
            h.addStretch(1)
        return box

    def _set(self, project, key: str, value, refresh: bool = True):
        r = settings_of(project)
        if r.get(key) == value:
            return
        r[key] = value
        try:
            project.save_state()
        except OSError:
            pass
        self.win.sidebar.refresh(self.win.project.id if self.win.project else None)
        if refresh:
            self.refresh()


def chip_color(project) -> QColor:
    return QColor(color_for(percent_of(project)))
