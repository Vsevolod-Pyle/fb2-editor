"""Translation sessions: timed stretches of work from one paragraph to another.

A session is started at a paragraph (the timer runs), and finished at the
paragraph the work reached.  Each finished session records its time, the
paragraphs covered and how much of the book is done — by paragraphs and by
text — both at the end of the session and as the session's own share.

Sessions are kept in the project (``project.json``); a running session
survives closing the program: its timer goes on from the saved start time.
"""

from __future__ import annotations

import time
import uuid

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)


def fmt_duration(seconds: float) -> str:
    s = int(max(0, seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def pct(value: float) -> str:
    return f"{value:.1f}%".replace(".", ",")


def active(project) -> dict | None:
    return project.data.get("active_session") if project else None


def sessions(project) -> list[dict]:
    return project.data.setdefault("sessions", [])


def elapsed(session: dict) -> float:
    return time.time() - float(session.get("started", time.time()))


def start(project, side: str, paragraph: int, stats: dict) -> dict:
    s = {"id": uuid.uuid4().hex[:10], "side": side, "started": time.time(), "from": paragraph,
         "from_pct_paras": stats["paras"], "from_pct_text": stats["text"]}
    project.data["active_session"] = s
    project.save_state()
    return s


def finish(project, paragraph: int, stats: dict, total: int, note: str = "") -> dict:
    s = dict(project.data.pop("active_session"))
    s["ended"] = time.time()
    s["seconds"] = round(s["ended"] - s["started"])
    s["to"] = paragraph
    s["paragraphs"] = max(0, paragraph - int(s["from"]) + 1)
    s["total"] = total
    s["pct_paras"] = stats["paras"]  # how much of the book is done, at the end of the session
    s["pct_text"] = stats["text"]
    s["session_pct_paras"] = round(s["paragraphs"] * 100 / max(1, total), 2)  # the session's own share
    s["session_pct_text"] = round(max(0.0, stats["text"] - stats["text_before_from"]), 2)
    s["note"] = note
    sessions(project).append(s)
    project.save_state()
    return s


def cancel(project):
    project.data.pop("active_session", None)
    project.save_state()


# --------------------------------------------------------------------------- #
#  Dialogs
# --------------------------------------------------------------------------- #


class _Base(QDialog):
    def __init__(self, title: str, hint: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(440)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(22, 20, 22, 18)
        self.lay.setSpacing(10)
        head = QLabel(title)
        head.setStyleSheet("font-size: 13pt; font-weight: 700;")
        self.lay.addWidget(head)
        h = QLabel(hint)
        h.setObjectName("muted")
        h.setWordWrap(True)
        self.lay.addWidget(h)
        self.form = QFormLayout()
        self.form.setHorizontalSpacing(12)
        self.lay.addLayout(self.form)

    def buttons(self, ok_text: str, extra: QPushButton | None = None):
        row = QHBoxLayout()
        if extra is not None:
            row.addWidget(extra)
        row.addStretch(1)
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        ok = QPushButton(ok_text)
        ok.setObjectName("primary")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(ok)
        self.lay.addSpacing(4)
        self.lay.addLayout(row)


class StartDialog(_Base):
    """Where the session starts: book and paragraph number."""

    def __init__(self, labels: dict, available: list[str], side: str, totals: dict, current: dict, parent=None):
        super().__init__("Начать сессию перевода",
                         "Укажите абзац, с которого начинаете. Номер — как «¶ N» в заголовке книги. "
                         "После нажатия «Начать» пойдёт таймер.", parent)
        self.side = QComboBox()
        for s in available:
            self.side.addItem(labels[s], s)
        self.side.setCurrentIndex(max(0, self.side.findData(side)))
        self.para = QSpinBox()
        self.para.setMinimumWidth(110)
        self.total = QLabel("")
        self._totals, self._current = totals, current
        self.side.currentIndexChanged.connect(self._side_changed)
        self.form.addRow("Книга:", self.side)
        row = QHBoxLayout()
        row.addWidget(self.para)
        row.addSpacing(8)
        row.addWidget(self.total)
        row.addStretch(1)
        self.form.addRow("С абзаца:", row)
        self._side_changed()
        self.buttons("Начать")
        self.para.setFocus()
        self.para.selectAll()

    def _side_changed(self, *_):
        s = self.side.currentData()
        total = max(1, self._totals.get(s, 1))
        self.para.setRange(1, total)
        self.para.setValue(min(total, max(1, self._current.get(s, 1))))
        self.total.setText(f"из {total}")

    def values(self) -> tuple[str, int]:
        return self.side.currentData(), self.para.value()


class EndDialog(_Base):
    """Where the session ends: the last paragraph done and an optional note."""

    def __init__(self, label: str, start_para: int, total: int, current: int, seconds: float, parent=None):
        super().__init__("Завершить сессию",
                         f"Книга {label}. Сессия идёт {fmt_duration(seconds)}, начата с абзаца {start_para}. "
                         "Укажите последний абзац, который вы закончили.", parent)
        self.para = QSpinBox()
        self.para.setMinimumWidth(110)
        self.para.setRange(1, max(1, total))
        self.para.setValue(min(max(1, total), max(start_para, current)))
        row = QHBoxLayout()
        row.addWidget(self.para)
        row.addSpacing(8)
        row.addWidget(QLabel(f"из {total}"))
        row.addStretch(1)
        self.form.addRow("Закончил на абзаце:", row)
        self.note = QLineEdit()
        self.note.setPlaceholderText("Комментарий (необязательно)")
        self.form.addRow("Комментарий:", self.note)
        self.discard = False
        drop = QPushButton("Отменить сессию")
        drop.setObjectName("danger")
        drop.setToolTip("Не записывать эту сессию")
        drop.clicked.connect(self._drop)
        self.buttons("Записать сессию", drop)
        self.para.setFocus()
        self.para.selectAll()

    def _drop(self):
        if QMessageBox.question(self, "Отменить сессию", "Отменить сессию, не записывая её?") == \
                QMessageBox.StandardButton.Yes:
            self.discard = True
            self.accept()

    def values(self) -> tuple[int, str]:
        return self.para.value(), self.note.text().strip()


class SessionsWindow(QDialog):
    """All finished sessions of the open project, with totals."""

    COLS = ["Дата", "Время", "Книга", "Абзацы", "Пройдено", "Сессия: по абзацам", "Сессия: по тексту",
            "Готово: по абзацам", "Готово: по тексту", "Комментарий"]

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Сессии перевода")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.resize(1180, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)
        self.head = QLabel("")
        self.head.setStyleSheet("font-size: 15pt; font-weight: 700;")
        lay.addWidget(self.head)
        self.summary = QLabel("")
        self.summary.setObjectName("muted")
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        hdr = self.table.horizontalHeader()
        for col in range(len(self.COLS) - 1):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(len(self.COLS) - 1, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        delete = QPushButton("Удалить выбранную")
        delete.setObjectName("danger")
        delete.clicked.connect(self._delete)
        row.addWidget(delete)
        row.addStretch(1)
        close = QPushButton("Закрыть")
        close.clicked.connect(self.close)
        row.addWidget(close)
        lay.addLayout(row)
        self.refresh()

    def refresh(self):
        p = self.win.project
        items = list(reversed(sessions(p))) if p else []
        self.head.setText(f"Сессии перевода · {p.name}" if p else "Сессии перевода")
        self.table.setRowCount(len(items))
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        for row, s in enumerate(items):
            vals = [
                time.strftime("%d.%m.%Y %H:%M", time.localtime(s["started"])),
                fmt_duration(s.get("seconds", 0)),
                p.label(s.get("side", "left")),
                f"{s['from']}–{s['to']}",
                str(s.get("paragraphs", 0)),
                pct(s.get("session_pct_paras", 0)),
                pct(s.get("session_pct_text", 0)),
                pct(s.get("pct_paras", 0)),
                pct(s.get("pct_text", 0)),
                s.get("note", ""),
            ]
            for col, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if 1 <= col <= 8:
                    it.setTextAlignment(right)
                it.setData(Qt.ItemDataRole.UserRole, s["id"])
                self.table.setItem(row, col, it)
        done = sessions(p) if p else []
        secs = sum(s.get("seconds", 0) for s in done)
        paras = sum(s.get("paragraphs", 0) for s in done)
        speed = paras / (secs / 3600) if secs > 60 else 0
        text = (f"Сессий: {len(done)} · общее время {fmt_duration(secs)} · пройдено абзацев: {paras}"
                + (f" · в среднем {speed:.0f} абзацев в час".replace(".", ",") if speed else ""))
        if done:
            last = done[-1]
            text += f" · готово сейчас: {pct(last.get('pct_paras', 0))} по абзацам, " \
                    f"{pct(last.get('pct_text', 0))} по тексту"
        run = active(p)
        if run:
            text += f"\nИдёт сессия: {fmt_duration(elapsed(run))}, начата с абзаца {run['from']}."
        self.summary.setText(text)

    def _delete(self):
        p = self.win.project
        row = self.table.currentRow()
        if not p or row < 0:
            return
        sid = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if QMessageBox.question(self, "Удалить сессию", "Удалить выбранную сессию из журнала?") != \
                QMessageBox.StandardButton.Yes:
            return
        p.data["sessions"] = [s for s in sessions(p) if s["id"] != sid]
        p.save_state()
        self.refresh()

