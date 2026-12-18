"""Reader window: a Sumatra-PDF-like reader with a library of up to 200 books.

* The "Главная" tab lists the library: sort, search (in the list and in the
  text of the books) and grouping by category.
* Every open book is a tab with a side panel (table of contents and notes),
  pages, zoom and search.  The reading position and the notes of each book are
  kept in the library and restored, together with the open tabs.
"""

from __future__ import annotations

import math
import os
import time
from bisect import bisect_right

from PySide6.QtCore import QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QFontMetrics, QKeySequence, QPainter, QTextCursor, QTextDocument
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import shell, theme
from .editor import BookEditor
from .fb2doc import block_kind, block_path, load_fb2, read_fb2_bytes
from .library import MAX_BOOKS, MAX_RECENT, NO_CATEGORY, PRESET_CATEGORIES, SORTS, Library
from .notes import NoteDialog, Notes, _short
from .projects import ProjectStore

APP_TITLE = "Читалка FB2"
FB2_FILTER = "Книги FB2 (*.fb2 *.fb2.zip *.zip);;Все файлы (*)"
ZOOM_DEFAULT, ZOOM_MIN, ZOOM_MAX = 14, 7, 40


def _hbar(*widgets, margins=(0, 0, 0, 0), spacing=4):
    row = QHBoxLayout()
    row.setContentsMargins(*margins)
    row.setSpacing(spacing)
    for w in widgets:
        if w is None:
            row.addStretch(1)
        elif isinstance(w, int):
            row.addSpacing(w)
        else:
            row.addWidget(w)
    return row


def _sep() -> QFrame:
    f = QFrame()
    f.setObjectName("sep")
    f.setFixedWidth(1)
    return f


# --------------------------------------------------------------------------- #
#  Book view
# --------------------------------------------------------------------------- #


class _EdgeHandle(QWidget):
    """A grip on the left or right edge of the page: drag it to make the page wider or narrower."""

    def __init__(self, view: "ReaderView", side: int):
        super().__init__(view)
        self.view = view
        self.side = side  # -1: left edge, +1: right edge
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self.setToolTip("Потяните, чтобы изменить ширину страницы (шрифт не меняется).\n"
                        "Двойной щелчок — обычная ширина.")
        self.setMouseTracking(True)
        self._press = None
        self._hover = False

    def enterEvent(self, _e):
        self._hover = True
        self.update()

    def leaveEvent(self, _e):
        self._hover = False
        self.update()

    def paintEvent(self, _e):
        if not (self._hover or self._press is not None):
            return
        p = QPainter(self)
        col = QColor(self.palette().highlight().color())
        col.setAlpha(140)
        p.fillRect(self.width() // 2 - 1, 0, 3, self.height(), col)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._press = (e.globalPosition().x(), self.view.column_px())
            self.update()

    def mouseMoveEvent(self, e):
        if self._press is None:
            return
        x0, px0 = self._press
        dx = (e.globalPosition().x() - x0) * self.side
        self.view.set_column_px(px0 + 2 * dx)  # the page stays centred: both edges move

    def mouseReleaseEvent(self, _e):
        if self._press is not None:
            self._press = None
            self.update()
            self.view.columnChanged.emit(self.view.column_chars)

    def mouseDoubleClickEvent(self, _e):
        self.view.column_chars = ReaderView.DEFAULT_CHARS
        self.view._update_gutter_width()
        self.view.columnChanged.emit(self.view.column_chars)


class ReaderView(BookEditor):
    """Read-only book view: a paper column on a grey background."""

    MAX_COLUMN_CHARS = 72
    DEFAULT_CHARS = 72
    MIN_CHARS, MAX_CHARS = 25, 400
    columnChanged = Signal(int)

    def __init__(self, parent=None, column_chars: int | None = None):
        self.column_chars = column_chars or self.DEFAULT_CHARS
        self._handles = []
        super().__init__("left", parent)
        self.setObjectName("readerView")
        self.show_numbers = False
        self._handles = [_EdgeHandle(self, -1), _EdgeHandle(self, 1)]
        self._make_read_only()
        self._place_gutter()

    # -- page width ----------------------------------------------------- #
    def _char_px(self) -> float:
        return max(1, QFontMetrics(self.document().defaultFont()).averageCharWidth())

    def column_px(self) -> float:
        """Width of the text on the page in pixels."""
        return self._char_px() * self.column_chars

    def set_column_px(self, px: float):
        chars = int(round(px / self._char_px()))
        # no wider than the window allows
        room = self.contentsRect().width() - self.verticalScrollBar().sizeHint().width() \
            - 2 * self.document().documentMargin()
        max_chars = max(self.MIN_CHARS, int(room / self._char_px()))
        chars = max(self.MIN_CHARS, min(self.MAX_CHARS, max_chars, chars))
        if chars != self.column_chars:
            keep = self._top_position()
            self.column_chars = chars
            self._update_gutter_width()
            self._restore_top(keep)

    def set_column_chars(self, chars: int):
        if chars != self.column_chars:
            keep = self._top_position()
            self.column_chars = chars
            self._update_gutter_width()
            self._restore_top(keep)

    def _top_position(self) -> int:
        doc = self.document()
        return max(0, doc.documentLayout().hitTest(
            QPointF(doc.documentMargin() + 1, self.verticalScrollBar().value() + 2), Qt.HitTestAccuracy.FuzzyHit))

    def _restore_top(self, pos: int):
        block = self.document().findBlock(pos)
        rect = self.document().documentLayout().blockBoundingRect(block)
        self.verticalScrollBar().setValue(int(rect.y()))

    def _place_gutter(self):
        super()._place_gutter()
        if not self._handles:
            return
        vp = self.viewport().geometry()
        w = 12
        self._handles[0].setGeometry(vp.left() - w // 2, vp.top(), w, vp.height())
        self._handles[1].setGeometry(vp.right() - w // 2 + 1, vp.top(), w, vp.height())
        for h in self._handles:
            h.raise_()

    def set_paper(self, color: str):
        """The page itself (the viewport) is paper; the margins around it stay grey."""
        self.viewport().setStyleSheet(f"background: {color};")

    def _make_read_only(self):
        self.setReadOnly(True)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                     | Qt.TextInteractionFlag.LinksAccessibleByMouse)

    def set_book(self, doc, book):
        super().set_book(doc, book)
        self._make_read_only()

    def page_step(self) -> int:
        return max(40, int(self.viewport().height() * 0.92))

    def keyPressEvent(self, e):
        sb = self.verticalScrollBar()
        key, mods = e.key(), e.modifiers()
        if key == Qt.Key.Key_Space:
            step = -self.page_step() if mods & Qt.KeyboardModifier.ShiftModifier else self.page_step()
            sb.setValue(sb.value() + step)
            return
        if key == Qt.Key.Key_PageDown:
            sb.setValue(sb.value() + self.page_step())
            return
        if key == Qt.Key.Key_PageUp:
            sb.setValue(sb.value() - self.page_step())
            return
        if key == Qt.Key.Key_Home and mods & Qt.KeyboardModifier.ControlModifier:
            sb.setValue(0)
            return
        if key == Qt.Key.Key_End and mods & Qt.KeyboardModifier.ControlModifier:
            sb.setValue(sb.maximum())
            return
        if key == Qt.Key.Key_Down:
            sb.setValue(sb.value() + 40)
            return
        if key == Qt.Key.Key_Up:
            sb.setValue(sb.value() - 40)
            return
        super().keyPressEvent(e)


class _EntryStore:
    """Lets the project Notes manager keep a library book's notes."""

    def __init__(self, book: dict, library: Library):
        self.data = book
        self.library = library

    def save_state(self):
        self.library.save()


class BookTab(QWidget):
    def __init__(self, win: "ReaderWindow", book: dict):
        super().__init__()
        self.win = win
        self.book = book
        self.lib = win.library
        self._toc_blocks: list[int] = []
        self._toc_items: list[QTreeWidgetItem] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.banner = QFrame()
        self.banner.setObjectName("findBar")
        info = QLabel("Книга открыта из проводника и лежит в «Недавних». Место чтения и заметки "
                      "сохраняются; чтобы книга осталась насовсем, сохраните её в библиотеку.")
        info.setWordWrap(True)
        keep = QToolButton()
        keep.setText("Сохранить в библиотеку")
        keep.setObjectName("textButton")
        keep.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        keep.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        keep.clicked.connect(lambda: win.keep_books([book["id"]]))
        cats = QMenu(keep)
        for name in win.library.categories():
            cats.addAction(f"Сохранить в «{name}»", lambda n=name: win.keep_books([book["id"]], n))
        keep.setMenu(cats)
        self.banner.setLayout(_hbar(info, 12, keep, margins=(14, 6, 10, 6), spacing=6))
        self.banner.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        lay.addWidget(self.banner)
        self.banner.setVisible(bool(book.get("recent")))
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.setChildrenCollapsible(False)
        lay.addWidget(self.split, 1)

        self.side = QTabWidget()
        self.side.setObjectName("readerSide")
        self.side.setDocumentMode(True)
        self.side.setMinimumWidth(200)
        self.toc = QTreeWidget()
        self.toc.setHeaderHidden(True)
        self.toc.setIndentation(14)
        self.toc.itemClicked.connect(self._toc_clicked)
        self.side.addTab(self.toc, "Закладки")
        notes_box = QWidget()
        nl = QVBoxLayout(notes_box)
        nl.setContentsMargins(6, 6, 6, 6)
        self.notes_list = QListWidget()
        self.notes_list.setObjectName("readerNotes")
        self.notes_list.setWordWrap(True)
        self.notes_list.itemClicked.connect(lambda it: self.goto_note(it.data(Qt.ItemDataRole.UserRole)))
        self.notes_list.itemDoubleClicked.connect(lambda it: self.edit_note(it.data(Qt.ItemDataRole.UserRole)))
        self.notes_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.notes_list.customContextMenuRequested.connect(self._notes_menu)
        self.notes_empty = QLabel("Выделите текст и нажмите Ctrl+Alt+M\nили «Добавить заметку…» в меню\n"
                                  "правой кнопки мыши.")
        self.notes_empty.setObjectName("muted")
        self.notes_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.notes_empty.setWordWrap(True)
        nl.addWidget(self.notes_list, 1)
        nl.addWidget(self.notes_empty, 1)
        self.side.addTab(notes_box, "Заметки")
        self.split.addWidget(self.side)

        self.view = ReaderView(column_chars=int(win.rs.get("page_chars", ReaderView.DEFAULT_CHARS)))
        self.view.set_paper((theme.DARK if win.dark else theme.LIGHT)["paper"])
        self.split.addWidget(self.view)
        self.split.setStretchFactor(1, 1)
        self.split.setSizes(win.rs.get("split", [280, 1000]))

        doc, fb = load_fb2(read_fb2_bytes(self.lib.file_of(book)))
        self.view.set_book(doc, fb)
        self.view.apply_view(win.reader_font())
        self.notes = Notes(self)
        self.notes.set_project(_EntryStore(book, self.lib))
        self.notes.attach("left", self.view)
        self.notes.changed.connect(self.refresh_notes)
        self.build_toc()
        self.refresh_notes()

        v = self.view
        v.zoomRequested.connect(win.change_zoom)
        v.columnChanged.connect(win.set_page_width)
        v.noteAddRequested.connect(self.add_note)
        v.noteClicked.connect(self.select_note)
        v.noteEditRequested.connect(self.edit_note)
        v.noteDeleteRequested.connect(self.delete_note)
        v.noteJumped.connect(lambda: win.statusBar().showMessage("Alt+← — вернуться обратно", 4000))
        self._pos_timer = QTimer(self)
        self._pos_timer.setSingleShot(True)
        self._pos_timer.setInterval(1200)
        self._pos_timer.timeout.connect(self.save_position)
        v.verticalScrollBar().valueChanged.connect(self._scrolled)
        v.verticalScrollBar().rangeChanged.connect(lambda *_: win.update_page())

    # -- position ----------------------------------------------------------- #
    def _scrolled(self, *_):
        self._pos_timer.start()
        self.win.update_page()
        self._track_chapter()

    def top_block(self):
        doc = self.view.document()
        pos = doc.documentLayout().hitTest(QPointF(doc.documentMargin() + 1, self.view.verticalScrollBar().value() + 2),
                                           Qt.HitTestAccuracy.FuzzyHit)
        return doc.findBlock(max(0, pos)), max(0, pos)

    def percent(self) -> float:
        sb = self.view.verticalScrollBar()
        if sb.maximum() <= 0:
            return 100.0
        if sb.value() >= sb.maximum():
            return 100.0
        _block, pos = self.top_block()
        return min(100.0, pos * 100 / max(1, self.view.document().characterCount() - 1))

    def save_position(self):
        doc = self.view.document()
        block, _pos = self.top_block()
        rect = doc.documentLayout().blockBoundingRect(block)
        frac = (self.view.verticalScrollBar().value() - rect.y()) / rect.height() if rect.height() > 0 else 0.0
        self.book["pos"] = {"block": block.blockNumber(), "frac": max(0.0, min(1.0, frac))}
        self.book["percent"] = round(self.percent(), 1)
        self.notes.sync_back()
        try:
            self.lib.save()
        except OSError:
            pass

    def restore_position(self):
        pos = self.book.get("pos")
        if not pos:
            return
        doc = self.view.document()
        block = doc.findBlockByNumber(min(int(pos.get("block", 0)), doc.blockCount() - 1))
        rect = doc.documentLayout().blockBoundingRect(block)
        self.view.verticalScrollBar().setValue(int(round(rect.y() + rect.height() * float(pos.get("frac", 0)))))
        c = QTextCursor(block)
        self.view.setTextCursor(c)
        self.view.verticalScrollBar().setValue(int(round(rect.y() + rect.height() * float(pos.get("frac", 0)))))

    # -- pages -------------------------------------------------------------- #
    def pages(self) -> tuple[int, int]:
        sb = self.view.verticalScrollBar()
        step = self.view.page_step()
        total = max(1, math.ceil((sb.maximum() + self.view.viewport().height()) / step))
        current = min(total, sb.value() // step + 1)
        if sb.value() >= sb.maximum() > 0:
            current = total
        return current, total

    def go_page(self, n: int):
        _cur, total = self.pages()
        n = max(1, min(total, n))
        self.view.verticalScrollBar().setValue((n - 1) * self.view.page_step())

    # -- table of contents -------------------------------------------------- #
    def build_toc(self):
        self.toc.clear()
        self._toc_blocks, self._toc_items = [], []
        doc = self.view.document()
        stack: list[tuple[int, QTreeWidgetItem]] = []
        b = doc.begin()
        prev_kind, prev_path = None, None
        while b.isValid():
            kind, path = block_kind(b), block_path(b)
            if kind == "title" and not (prev_kind == "title" and prev_path == path):
                parts, nb = [], b
                while nb.isValid() and block_kind(nb) == "title" and block_path(nb) == path and len(parts) < 3:
                    if nb.text().strip():
                        parts.append(nb.text().strip())
                    nb = nb.next()
                text = " · ".join(parts)
                if text:
                    depth = max(1, sum(1 for k in path.split("/") if k.startswith("section:")))
                    while stack and stack[-1][0] >= depth:
                        stack.pop()
                    item = QTreeWidgetItem([_short(text, 90)])
                    item.setToolTip(0, text)
                    item.setData(0, Qt.ItemDataRole.UserRole, b.blockNumber())
                    if stack:
                        stack[-1][1].addChild(item)
                    else:
                        self.toc.addTopLevelItem(item)
                    stack.append((depth, item))
                    self._toc_blocks.append(b.blockNumber())
                    self._toc_items.append(item)
            prev_kind, prev_path = kind, path
            b = b.next()
        self.toc.expandToDepth(0)
        if not self._toc_items:
            empty = QTreeWidgetItem(["В книге нет глав"])
            empty.setDisabled(True)
            self.toc.addTopLevelItem(empty)

    def _toc_clicked(self, item, _col=0):
        number = item.data(0, Qt.ItemDataRole.UserRole)
        if number is None:
            return
        doc = self.view.document()
        block = doc.findBlockByNumber(int(number))
        rect = doc.documentLayout().blockBoundingRect(block)
        self.view.verticalScrollBar().setValue(int(rect.y()))
        self.view.setTextCursor(QTextCursor(block))
        self.view.setFocus()

    def _track_chapter(self):
        if not self._toc_blocks:
            return
        top = self.top_block()[0].blockNumber()
        i = bisect_right(self._toc_blocks, top + 1) - 1
        if i >= 0:
            item = self._toc_items[i]
            if self.toc.currentItem() is not item:
                self.toc.blockSignals(True)
                self.toc.setCurrentItem(item)
                self.toc.scrollToItem(item)
                self.toc.blockSignals(False)

    # -- notes -------------------------------------------------------------- #
    def refresh_notes(self):
        self.notes_list.clear()
        for n in self.notes.ordered():
            quote = _short(n.get("quote", ""), 120)
            text = n.get("text", "") or "(без текста)"
            item = QListWidgetItem(f"«{quote}»\n{text}" if quote else text)
            item.setData(Qt.ItemDataRole.UserRole, n["id"])
            item.setToolTip(text)
            self.notes_list.addItem(item)
        has = self.notes_list.count() > 0
        self.notes_list.setVisible(has)
        self.notes_empty.setVisible(not has)
        self.side.setTabText(1, f"Заметки · {self.notes_list.count()}" if has else "Заметки")

    def add_note(self):
        start, end = self.view.note_span()
        c = QTextCursor(self.view.document())
        c.setPosition(start)
        c.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        dlg = NoteDialog(c.selectedText().replace(" ", " "), "", "", self.win)
        if dlg.exec() != NoteDialog.DialogCode.Accepted:
            return
        n = self.notes.add("left", self.view, start, end, dlg.text())
        self.side.setCurrentIndex(1)
        self.win.show_side(True)
        self.select_note(n["id"])

    def select_note(self, nid: str):
        self.side.setCurrentIndex(1)
        self.win.show_side(True)
        for i in range(self.notes_list.count()):
            it = self.notes_list.item(i)
            if it.data(Qt.ItemDataRole.UserRole) == nid:
                self.notes_list.setCurrentItem(it)
                self.notes_list.scrollToItem(it)

    def goto_note(self, nid: str):
        r = self.notes.range_of(nid)
        if not r:
            return
        doc = self.view.document()
        c = QTextCursor(doc)
        c.setPosition(r[0])
        c.setPosition(r[1], QTextCursor.MoveMode.KeepAnchor)
        self.view.setTextCursor(c)
        rect = doc.documentLayout().blockBoundingRect(c.block())
        self.view.verticalScrollBar().setValue(int(rect.y() - self.view.viewport().height() * 0.3))
        self.view.flash_block(c.block().blockNumber())

    def edit_note(self, nid: str):
        n = self.notes.get(nid)
        if not n:
            return
        dlg = NoteDialog(n.get("quote", ""), n.get("text", ""), "", self.win)
        if dlg.exec() == NoteDialog.DialogCode.Accepted:
            self.notes.edit(nid, dlg.text())

    def delete_note(self, nid: str):
        n = self.notes.get(nid)
        if n and QMessageBox.question(self.win, "Удалить заметку",
                                      f"Удалить заметку «{_short(n.get('text') or n.get('quote', ''), 60)}»?") \
                == QMessageBox.StandardButton.Yes:
            self.notes.remove(nid)

    def _notes_menu(self, pos):
        item = self.notes_list.itemAt(pos)
        if not item:
            return
        nid = item.data(Qt.ItemDataRole.UserRole)
        m = QMenu(self)
        m.addAction("Перейти к месту", lambda: self.goto_note(nid))
        m.addAction("Изменить…", lambda: self.edit_note(nid))
        m.addSeparator()
        m.addAction("Удалить", lambda: self.delete_note(nid))
        m.exec(self.notes_list.mapToGlobal(pos))

    # -- search ------------------------------------------------------------- #
    def find_all(self, text: str, case: bool) -> int:
        hits = []
        if text:
            doc = self.view.document()
            flags = QTextDocument.FindFlag.FindCaseSensitively if case else QTextDocument.FindFlag(0)
            c = doc.find(text, 0, flags)
            while not c.isNull() and len(hits) < 20000:
                hits.append((c.selectionStart(), c.selectionEnd()))
                if c.selectionEnd() <= c.selectionStart():
                    break
                c = doc.find(text, c.selectionEnd(), flags)
        self.view.set_find_hits(hits)
        return len(hits)

    def find_next(self, text: str, case: bool, backward: bool = False) -> bool:
        if not text:
            return False
        doc = self.view.document()
        flags = QTextDocument.FindFlag.FindCaseSensitively if case else QTextDocument.FindFlag(0)
        if backward:
            flags |= QTextDocument.FindFlag.FindBackward
        start = self.view.textCursor()
        if not start.hasSelection() and not backward:
            # start from the top of the page, as a reader expects
            start = QTextCursor(doc)
            start.setPosition(self.top_block()[1])
        c = doc.find(text, start, flags)
        if c.isNull():
            wrap = QTextCursor(doc)
            if backward:
                wrap.movePosition(QTextCursor.MoveOperation.End)
            c = doc.find(text, wrap, flags)
        if c.isNull():
            return False
        self.view.setTextCursor(c)
        rect = doc.documentLayout().blockBoundingRect(c.block())
        sb = self.view.verticalScrollBar()
        if not (sb.value() <= rect.y() <= sb.value() + self.view.viewport().height() - 40):
            sb.setValue(int(rect.y() - self.view.viewport().height() * 0.3))
        return True


# --------------------------------------------------------------------------- #
#  Library ("Главная")
# --------------------------------------------------------------------------- #


class HomeTab(QWidget):
    COLUMNS = ["Название", "Автор", "Категория", "Прочитано", "Открыта", "Открытий"]
    COLUMN_SORT = ["title", "author", None, "progress", "opened", "opens"]

    def __init__(self, win: "ReaderWindow"):
        super().__init__()
        self.win = win
        self.lib = win.library
        rs = win.rs
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 10)
        lay.setSpacing(10)

        self.mode_lib = QToolButton()
        self.mode_recent = QToolButton()
        for b in (self.mode_lib, self.mode_recent):
            b.setCheckable(True)
            b.setAutoExclusive(True)
            b.setStyleSheet("QToolButton { font-size: 13pt; font-weight: 700; padding: 4px 12px; }")
        self.mode_recent.setToolTip("Книги, открытые из проводника. Нужные можно сохранить в библиотеку.")
        self.mode_lib.setChecked(rs.get("mode", "library") != "recent")
        self.mode_recent.setChecked(rs.get("mode", "library") == "recent")
        self.count = QLabel("")
        self.count.setObjectName("muted")
        add = QPushButton("Добавить книги…")
        add.setObjectName("primary")
        add.clicked.connect(win.add_books)
        lay.addLayout(_hbar(self.mode_lib, self.mode_recent, 10, self.count, None, add, spacing=2))

        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по названию, автору, категории…")
        self.search.setClearButtonEnabled(True)
        self.in_text = QCheckBox("и в тексте книг")
        self.in_text.setToolTip("Искать слова внутри книг; открытая книга покажет первое совпадение")
        self.sort = QComboBox()
        for key, label in SORTS.items():
            self.sort.addItem(label, key)
        self.sort.setCurrentIndex(max(0, self.sort.findData(rs.get("sort", "opened"))))
        self.order = QToolButton()
        self.order.setCheckable(True)
        self.order.setChecked(rs.get("descending", True))
        self.order.setToolTip("Порядок сортировки")
        self.group = QCheckBox("По категориям")
        self.group.setChecked(rs.get("group", False))
        lay.addLayout(_hbar(self.search, self.in_text, 12, QLabel("Сортировка:"), self.sort, self.order, 12,
                            self.group, spacing=6))

        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(self.COLUMNS))
        self.tree.setHeaderLabels(self.COLUMNS)
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(False)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        hdr = self.tree.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in ((1, 200), (2, 140), (3, 90), (4, 130), (5, 80)):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.tree.setColumnWidth(col, width)
        hdr.setSectionsClickable(True)
        hdr.sectionClicked.connect(self._header_clicked)
        self.tree.itemActivated.connect(self._activated)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.tree, 1)
        self.empty = QLabel("В библиотеке пока нет книг.\n\nНажмите «Добавить книги…», Ctrl+O\n"
                            "или перетащите файлы FB2 в это окно.")
        self.empty.setObjectName("muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.empty, 1)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(300)
        self._timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda: self._timer.start())
        self.in_text.toggled.connect(self.refresh)
        self.sort.currentIndexChanged.connect(self.refresh)
        self.order.toggled.connect(self.refresh)
        self.group.toggled.connect(self.refresh)
        self.mode_lib.toggled.connect(lambda on: on and self.refresh())
        self.mode_recent.toggled.connect(lambda on: on and self.refresh())
        self.matches: dict[str, int] = {}
        self.refresh()

    def recent_mode(self) -> bool:
        return self.mode_recent.isChecked()

    def show_recent(self, on: bool):
        (self.mode_recent if on else self.mode_lib).setChecked(True)

    def text_query(self) -> str:
        return self.search.text().strip() if self.in_text.isChecked() else ""

    def _header_clicked(self, col: int):
        key = self.COLUMN_SORT[col]
        if col == 2:
            self.group.setChecked(not self.group.isChecked())
            return
        if key is None:
            return
        if self.sort.currentData() == key:
            self.order.setChecked(not self.order.isChecked())
        else:
            self.sort.setCurrentIndex(self.sort.findData(key))

    def refresh(self):
        rs = self.win.rs
        rs["sort"], rs["descending"], rs["group"] = self.sort.currentData(), self.order.isChecked(), \
            self.group.isChecked()
        recent = self.recent_mode()
        rs["mode"] = "recent" if recent else "library"
        pool = self.lib.recent() if recent else self.lib.saved()
        self.mode_lib.setText(f"Библиотека · {len(self.lib.saved())}")
        self.mode_recent.setText(f"Недавние · {len(self.lib.recent())}")
        self.order.setText("↓" if self.order.isChecked() else "↑")
        selected = {it.data(0, Qt.ItemDataRole.UserRole) for it in self.tree.selectedItems()}
        query = self.search.text().strip()
        if self.in_text.isChecked() and len(query) >= 2:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                self.matches = self.lib.search_text(query, pool)
            finally:
                QApplication.restoreOverrideCursor()
            books = [b for b in pool if b["id"] in self.matches]
        else:
            self.matches = {}
            books = self.lib.filter(query, pool)
        books = self.lib.sorted_books(self.sort.currentData(), self.order.isChecked(), books)
        self.tree.clear()
        self.tree.setRootIsDecorated(self.group.isChecked())
        open_ids = self.win.open_ids()
        if self.group.isChecked():
            groups: dict[str, list[dict]] = {}
            if not query and not recent:  # the preset categories are always shown, even while empty
                for name in PRESET_CATEGORIES:
                    groups[name] = []
            for b in books:
                groups.setdefault(b.get("category") or NO_CATEGORY, []).append(b)

            def order(n):
                if n in PRESET_CATEGORIES:
                    return (0, PRESET_CATEGORIES.index(n), "")
                return (2 if n == NO_CATEGORY else 1, 0, n.casefold())

            names = sorted(groups, key=order)
            for name in names:
                head = QTreeWidgetItem([f"{name}  ·  {len(groups[name])}"])
                head.setData(0, Qt.ItemDataRole.UserRole + 1, name)
                f = head.font(0)
                f.setBold(True)
                head.setFont(0, f)
                head.setFirstColumnSpanned(True)
                head.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self.tree.addTopLevelItem(head)
                for b in groups[name]:
                    head.addChild(self._item(b, open_ids))
                head.setExpanded(True)
                head.setFirstColumnSpanned(True)
        else:
            for b in books:
                self.tree.addTopLevelItem(self._item(b, open_ids))
        for it in self._all_items():
            if it.data(0, Qt.ItemDataRole.UserRole) in selected:
                it.setSelected(True)
        total = len(pool)
        shown = len(books)
        if self.win.current_tab() is None:
            self.win.status.setText(f"{len(self.lib.saved())} книг в библиотеке, {len(self.lib.recent())} недавних")
        txt = (f"{total} из {MAX_RECENT} · самые старые убираются сами" if recent
               else f"{total} из {MAX_BOOKS} книг")
        if query:
            txt += f" · найдено: {shown}"
        self.count.setText(txt)
        has_books = total > 0
        self.tree.setVisible(has_books)
        self.empty.setText(
            "Здесь появляются книги, открытые из проводника\n(двойной щелчок по файлу .fb2 или «Открыть с помощью»).\n\n"
            "Нужную книгу можно сохранить в библиотеку." if recent else
            "В библиотеке пока нет книг.\n\nНажмите «Добавить книги…», Ctrl+O\nили перетащите файлы FB2 в это окно.")
        self.empty.setVisible(not has_books)

    def _item(self, b: dict, open_ids: set) -> QTreeWidgetItem:
        opened = time.strftime("%d.%m.%Y %H:%M", time.localtime(b["opened"])) if b.get("opened") else "—"
        title = b.get("title") or "Без названия"
        if b["id"] in self.matches:
            title += f"   [{self.matches[b['id']]} совп.]"
        item = QTreeWidgetItem([
            title, b.get("author", ""), b.get("category") or "",
            f"{float(b.get('percent') or 0):.1f}%".replace(".", ","), opened, str(b.get("opens", 0)),
        ])
        item.setData(0, Qt.ItemDataRole.UserRole, b["id"])
        item.setToolTip(0, f"{b.get('title', '')}\n{b.get('author', '')}\nФайл: {b.get('source', '')}")
        for col in (3, 5):
            item.setTextAlignment(col, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if b["id"] in open_ids:
            f = item.font(0)
            f.setBold(True)
            item.setFont(0, f)
        return item

    def _all_items(self):
        out = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            out.append(top)
            for j in range(top.childCount()):
                out.append(top.child(j))
        return out

    def selected_ids(self) -> list[str]:
        return [it.data(0, Qt.ItemDataRole.UserRole) for it in self.tree.selectedItems()
                if it.data(0, Qt.ItemDataRole.UserRole)]

    def _activated(self, item, _col=0):
        bid = item.data(0, Qt.ItemDataRole.UserRole)
        if bid:
            self.win.open_book(bid, find=self.text_query())

    def _menu(self, pos):
        item = self.tree.itemAt(pos)
        if not item or not item.data(0, Qt.ItemDataRole.UserRole):
            return
        if not item.isSelected():
            self.tree.clearSelection()
            item.setSelected(True)
        ids = self.selected_ids()
        m = QMenu(self)
        m.addAction("Открыть", lambda: [self.win.open_book(i, find=self.text_query()) for i in ids])
        if len(ids) == 1:
            m.addAction("Открыть в редакторе", lambda: self.win.open_in_editor(ids[0]))
        if self.recent_mode():
            m.addSeparator()
            m.addAction("Сохранить в библиотеку", lambda: self.win.keep_books(ids))
            into = m.addMenu("Сохранить в категорию")
            for name in self.lib.categories():
                into.addAction(name, lambda n=name: self.win.keep_books(ids, n))
            m.addSeparator()
            m.addAction("Убрать из недавних…", lambda: self.win.remove_books(ids))
            m.exec(self.tree.viewport().mapToGlobal(pos))
            return
        current = {self.lib.get(i).get("category", "") for i in ids if self.lib.get(i)}
        cat_menu = m.addMenu("Категория")
        for name in self.lib.categories():
            a = cat_menu.addAction(name, lambda n=name: self._assign(ids, n))
            a.setCheckable(True)
            a.setChecked(current == {name})
            if name == PRESET_CATEGORIES[-1] and len(self.lib.categories()) > len(PRESET_CATEGORIES):
                cat_menu.addSeparator()
        cat_menu.addSeparator()
        none = cat_menu.addAction(NO_CATEGORY, lambda: self._assign(ids, ""))
        none.setCheckable(True)
        none.setChecked(current == {""})
        cat_menu.addAction("Другая…", lambda: self.set_category(ids))
        m.addSeparator()
        m.addAction("Убрать из библиотеки…", lambda: self.win.remove_books(ids))
        m.exec(self.tree.viewport().mapToGlobal(pos))

    def _assign(self, ids: list[str], name: str):
        self.lib.set_category(ids, name)
        self.refresh()

    def set_category(self, ids: list[str]):
        cats = self.lib.categories()
        current = self.lib.get(ids[0]).get("category", "") if ids else ""
        name, ok = QInputDialog.getItem(self, "Категория", "Категория (можно ввести новую; пусто — без категории):",
                                        [""] + cats, (cats.index(current) + 1) if current in cats else 0, True)
        if ok:
            self.lib.set_category(ids, name)
            self.refresh()


# --------------------------------------------------------------------------- #
#  Window
# --------------------------------------------------------------------------- #


class ReaderWindow(QMainWindow):
    def __init__(self, store: ProjectStore | None = None, library: Library | None = None):
        super().__init__()
        self.store = store or shell.store()
        shell.store(self.store)
        shell.register("reader", self)
        self.settings = self.store.settings
        self.rs = self.settings.setdefault("reader", {})
        self.library = library or Library(self.store.base)
        self.zoom = int(self.rs.get("zoom", ZOOM_DEFAULT))
        self.font_family = self.rs.get("font", "Georgia")
        self.dark = self.settings.get("theme", "light") == "dark"
        self.setWindowTitle(APP_TITLE)
        self.setWindowIcon(theme.app_icon())
        self.setAcceptDrops(True)
        self.resize(1280, 860)
        self._build()
        theme.bus().themeChanged.connect(self._theme_changed)
        self._apply_theme(apply_app=QApplication.instance().styleSheet() == "")
        geo = self.rs.get("geometry")
        if geo:
            try:
                self.restoreGeometry(bytes.fromhex(geo))
            except ValueError:
                pass
        self._restore_session()

    # -- UI ----------------------------------------------------------------- #
    def _act(self, text, slot, keys=(), checkable=False):
        a = QAction(text, self)
        if keys:
            a.setShortcuts([QKeySequence(k) for k in keys])
            sc = a.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
            a.setToolTip(f"{text}  ({sc})")
        else:
            a.setToolTip(text)
        a.setCheckable(checkable)
        (a.toggled if checkable else a.triggered).connect(slot)
        self.addAction(a)
        return a

    def _btn(self, action, glyph):
        b = QToolButton()
        b.setDefaultAction(action)
        b.setIconSize(theme.ICON_SIZE)
        b.setProperty("glyph", glyph)
        self._glyph_buttons.append(b)
        return b

    def _build(self):
        self._glyph_buttons: list[QToolButton] = []
        self.a_side = self._act("Закладки и заметки", self.show_side, ["F12"], True)
        self.a_open = self._act("Добавить книги", self.add_books, ["Ctrl+O"])
        self.a_prev = self._act("Предыдущая страница", lambda: self._page_step(-1), ["Ctrl+Left"])
        self.a_next = self._act("Следующая страница", lambda: self._page_step(1), ["Ctrl+Right"])
        self.a_zin = self._act("Крупнее", lambda: self.change_zoom(1), ["Ctrl++", "Ctrl+="])
        self.a_zout = self._act("Мельче", lambda: self.change_zoom(-1), ["Ctrl+-"])
        self._act("Обычный размер", lambda: self.change_zoom(0), ["Ctrl+0"])
        self.a_find = self._act("Найти", self._focus_find, ["Ctrl+F"])
        self.a_fprev = self._act("Найти назад", lambda: self.find(backward=True), ["Shift+F3"])
        self.a_fnext = self._act("Найти далее", lambda: self.find(), ["F3"])
        self.a_theme = self._act("Тёмная тема", self._toggle_theme, ["Ctrl+Shift+D"], True)
        self.a_full = self._act("Во весь экран", self._toggle_full, ["F11"])
        self.a_editor = self._act("Редактор", lambda: shell.show("editor", self.store), ["Ctrl+E"])
        self._act("Закрыть вкладку", self.close_current, ["Ctrl+W", "Ctrl+F4"])
        self._act("Следующая вкладка", lambda: self._tab_step(1), ["Ctrl+Tab"])
        self._act("Предыдущая вкладка", lambda: self._tab_step(-1), ["Ctrl+Shift+Tab"])
        self._act("Главная", lambda: self.tabs.setCurrentIndex(0), ["Alt+Home"])
        self._act("Заметка", self._add_note, ["Ctrl+Alt+M"])
        self.a_esc = self._act("Выйти из полноэкранного режима", self._leave_full, ["Esc"])
        self.a_esc.setEnabled(False)

        root = QWidget()
        v = QVBoxLayout(root)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        bar = QFrame()
        bar.setObjectName("topBar")
        self.page_edit = QLineEdit()
        self.page_edit.setFixedWidth(56)
        self.page_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_edit.returnPressed.connect(self._page_entered)
        self.page_total = QLabel("/ —")
        self.zoom_label = QLabel("")
        self.zoom_label.setMinimumWidth(44)
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.find_edit = QLineEdit()
        self.find_edit.setPlaceholderText("Найти в книге…")
        self.find_edit.setClearButtonEnabled(True)
        self.find_edit.setMinimumWidth(160)
        self.find_edit.setMaximumWidth(280)
        self.find_edit.returnPressed.connect(lambda: self.find(
            backward=bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)))
        self.find_case = QCheckBox("Aa")
        self.find_case.setToolTip("Учитывать регистр")
        self.find_info = QLabel("")
        self.find_info.setObjectName("muted")
        self._find_timer = QTimer(self)
        self._find_timer.setSingleShot(True)
        self._find_timer.setInterval(300)
        self._find_timer.timeout.connect(self._find_all)
        self.find_edit.textChanged.connect(lambda: self._find_timer.start())
        self.find_case.toggled.connect(self._find_all)
        editor_btn = self._btn(self.a_editor, "edit")
        editor_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        row = _hbar(self._btn(self.a_side, "menu"), self._btn(self.a_open, "open"), _sep(),
                    QLabel("Страница:"), self.page_edit, self.page_total,
                    self._btn(self.a_prev, "left"), self._btn(self.a_next, "right"), _sep(),
                    self._btn(self.a_zout, "zoom_out"), self.zoom_label, self._btn(self.a_zin, "zoom_in"), _sep(),
                    QLabel("Найти:"), self.find_edit, self._btn(self.a_fprev, "up"), self._btn(self.a_fnext, "down"),
                    self.find_case, self.find_info, None,
                    self._btn(self.a_theme, "theme"), self._btn(self.a_full, "fullscreen"), _sep(), editor_btn,
                    margins=(8, 5, 10, 5), spacing=3)
        bar.setLayout(row)
        self.page_widgets = [self.page_edit, self.page_total]
        v.addWidget(bar)

        self.status = QLabel("")
        self.statusBar().addPermanentWidget(self.status)
        self.statusBar().setSizeGripEnabled(False)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("readerTabs")
        self.tabs.setDocumentMode(True)
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.home = HomeTab(self)
        self.tabs.addTab(self.home, "Главная")
        self.tabs.tabBar().setTabButton(0, self.tabs.tabBar().ButtonPosition.RightSide, None)
        self.tabs.tabBar().tabMoved.connect(self._keep_home_first)
        v.addWidget(self.tabs, 1)
        self.setCentralWidget(root)
        self.a_side.setChecked(self.rs.get("side", True))
        self._update_zoom_label()

    # -- theme -------------------------------------------------------------- #
    def _apply_theme(self, apply_app=True):
        c = theme.apply_app(self.dark) if apply_app else (theme.DARK if self.dark else theme.LIGHT)
        col = c["text"]
        for b in self._glyph_buttons:
            b.defaultAction().setIcon(theme.glyph_icon(b.property("glyph"), col))
        for t in self.book_tabs():
            t.view.set_paper(c["paper"])
        self.a_theme.blockSignals(True)
        self.a_theme.setChecked(self.dark)
        self.a_theme.blockSignals(False)
        self.home.order.setStyleSheet("font-weight: 700;")

    def _toggle_theme(self, on: bool):
        self.dark = on
        self.settings["theme"] = "dark" if on else "light"
        self._apply_theme()
        theme.bus().themeChanged.emit(on)

    def _theme_changed(self, dark: bool):
        if dark != self.dark:
            self.dark = dark
        self._apply_theme(apply_app=False)

    # -- tabs and books ----------------------------------------------------- #
    def book_tabs(self) -> list[BookTab]:
        return [self.tabs.widget(i) for i in range(self.tabs.count()) if isinstance(self.tabs.widget(i), BookTab)]

    def open_ids(self) -> set[str]:
        return {t.book["id"] for t in self.book_tabs()}

    def current_tab(self) -> BookTab | None:
        w = self.tabs.currentWidget()
        return w if isinstance(w, BookTab) else None

    def open_book(self, bid: str, find: str = "", activate: bool = True, count: bool = True) -> BookTab | None:
        for t in self.book_tabs():
            if t.book["id"] == bid:
                if activate:
                    self.tabs.setCurrentWidget(t)
                if find:
                    self._start_find(find)
                return t
        book = self.library.get(bid)
        if not book:
            return None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            tab = BookTab(self, book)
        except Exception as exc:  # noqa: BLE001
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, APP_TITLE, f"Не удалось открыть книгу:\n{exc}")
            return None
        QApplication.restoreOverrideCursor()
        title = book.get("title") or "Без названия"
        i = self.tabs.addTab(tab, _short(title, 28))
        self.tabs.setTabToolTip(i, f"{title}\n{book.get('author', '')}")
        tab.side.setVisible(self.a_side.isChecked())
        if count:
            self.library.touch_open(book)
        if activate:
            self.tabs.setCurrentIndex(i)
        QTimer.singleShot(0, tab.restore_position)
        if find:
            QTimer.singleShot(30, lambda: self._start_find(find))
        self.home.refresh()
        return tab

    def _start_find(self, text: str):
        self.find_edit.setText(text)
        self._find_all()
        self.find()

    def close_tab(self, index: int):
        w = self.tabs.widget(index)
        if not isinstance(w, BookTab):
            return
        w.save_position()
        self.tabs.removeTab(index)
        w.deleteLater()
        self.home.refresh()
        self._save_session()

    def close_current(self):
        if self.tabs.currentIndex() > 0:
            self.close_tab(self.tabs.currentIndex())

    def _tab_step(self, step: int):
        n = self.tabs.count()
        self.tabs.setCurrentIndex((self.tabs.currentIndex() + step) % n)

    def _keep_home_first(self, *_):
        if self.tabs.indexOf(self.home) != 0:
            self.tabs.tabBar().blockSignals(True)
            self.tabs.tabBar().moveTab(self.tabs.indexOf(self.home), 0)
            self.tabs.tabBar().blockSignals(False)

    def _tab_changed(self, _i: int):
        tab = self.current_tab()
        for w in self.page_widgets:
            w.setEnabled(tab is not None)
        if tab is None:
            self.setWindowTitle(APP_TITLE)
            self.home.refresh()
        else:
            self.setWindowTitle(f"{tab.book.get('title', '')} — {APP_TITLE}")
            tab.side.setVisible(self.a_side.isChecked())
            if self.find_edit.text():
                self._find_all()
        self.update_page()

    def update_page(self):
        tab = self.current_tab()
        if tab is None:
            self.page_edit.setText("")
            self.page_total.setText("/ —")
            self.status.setText(f"{len(self.library.books)} книг в библиотеке")
            return
        cur, total = tab.pages()
        if not self.page_edit.hasFocus():
            self.page_edit.setText(str(cur))
        self.page_total.setText(f"/ {total}")
        self.status.setText(f"Прочитано {tab.percent():.1f}%".replace(".", ","))

    def _page_entered(self):
        tab = self.current_tab()
        if tab is None:
            return
        try:
            tab.go_page(int(self.page_edit.text()))
        except ValueError:
            pass
        tab.view.setFocus()

    def _page_step(self, step: int):
        tab = self.current_tab()
        if tab:
            cur, _total = tab.pages()
            tab.go_page(cur + step)

    def show_side(self, on: bool):
        if self.a_side.isChecked() != on:
            self.a_side.setChecked(on)
            return
        self.rs["side"] = on
        for t in self.book_tabs():
            t.side.setVisible(on)

    def _add_note(self):
        tab = self.current_tab()
        if tab:
            tab.add_note()

    # -- library ------------------------------------------------------------ #
    def add_books(self, paths: list[str] | None = None):
        if not paths:
            paths, _ = QFileDialog.getOpenFileNames(self, "Добавить книги", self.rs.get("dir", os.path.expanduser("~")),
                                                    FB2_FILTER)
        if not paths:
            return
        self.rs["dir"] = os.path.dirname(paths[0])
        last, errors, removed = None, [], []
        for path in paths:
            try:
                book, _new, gone = self.library.add(path, keep=self.open_ids())
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{os.path.basename(path)}: {exc}")
                continue
            if gone:
                removed.append(gone.get("title", ""))
            last = book
        self.home.refresh()
        if removed:
            QMessageBox.information(self, APP_TITLE, f"В библиотеке может быть не больше {MAX_BOOKS} книг. "
                                    "Убраны давно не открывавшиеся:\n\n" + "\n".join(removed))
        if errors:
            QMessageBox.warning(self, APP_TITLE, "Не удалось добавить:\n\n" + "\n".join(errors))
        if last is not None and len(paths) == 1:
            self.open_book(last["id"])

    def open_paths(self, paths: list[str]):
        """Books opened from the file manager: into 'recent' (unless already in the library), shown at once."""
        last, errors = None, []
        for path in paths:
            try:
                book, _new, _gone = self.library.add(path, keep=self.open_ids(), recent=True)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{os.path.basename(path)}: {exc}")
                continue
            if book.get("source") != os.path.abspath(path):
                book["source"] = os.path.abspath(path)
            last = book
            self.open_book(book["id"])
        self.home.refresh()
        if errors:
            QMessageBox.warning(self, APP_TITLE, "Не удалось открыть:\n\n" + "\n".join(errors))
        return last

    def keep_books(self, ids: list[str], category: str | None = None):
        """Save books from 'recent' into the library."""
        removed = []
        for bid in ids:
            gone = self.library.keep_book(bid, category, keep=self.open_ids())
            if gone:
                removed.append(gone.get("title", ""))
        for t in self.book_tabs():
            t.banner.setVisible(bool(t.book.get("recent")))
        self.home.refresh()
        where = f" (категория «{category}»)" if category else ""
        self.statusBar().showMessage(f"Сохранено в библиотеку{where}", 4000)
        if removed:
            QMessageBox.information(self, APP_TITLE, f"В библиотеке может быть не больше {MAX_BOOKS} книг. "
                                    "Убраны давно не открывавшиеся:\n\n" + "\n".join(removed))

    def remove_books(self, ids: list[str]):
        names = [self.library.get(i).get("title", "") for i in ids if self.library.get(i)]
        if not names:
            return
        if QMessageBox.question(self, APP_TITLE, "Убрать эти книги вместе с местом чтения и заметками?\n\n"
                                + "\n".join(names[:15]) + ("\n…" if len(names) > 15 else "")) \
                != QMessageBox.StandardButton.Yes:
            return
        for t in self.book_tabs():
            if t.book["id"] in ids:
                self.tabs.removeTab(self.tabs.indexOf(t))
                t.deleteLater()
        for i in ids:
            self.library.remove(i)
        self.home.refresh()
        self._save_session()

    def open_in_editor(self, bid: str):
        book = self.library.get(bid)
        if not book:
            return
        path = book.get("source") if os.path.exists(book.get("source", "")) else self.library.file_of(book)
        editor = shell.show("editor", self.store)
        editor.open_book(path)

    # -- search ------------------------------------------------------------- #
    def _focus_find(self):
        self.find_edit.setFocus()
        self.find_edit.selectAll()

    def _find_all(self):
        self._find_timer.stop()
        tab = self.current_tab()
        if tab is None:
            if self.find_edit.text():
                self.home.search.setText(self.find_edit.text())
                self.home.in_text.setChecked(True)
            return
        n = tab.find_all(self.find_edit.text(), self.find_case.isChecked())
        self.find_info.setText(f"{n}" if self.find_edit.text() else "")

    def find(self, backward: bool = False):
        if self._find_timer.isActive():
            self._find_all()
        tab = self.current_tab()
        if tab is None:
            return
        if not tab.find_next(self.find_edit.text(), self.find_case.isChecked(), backward):
            if self.find_edit.text():
                self.statusBar().showMessage("Не найдено", 2500)

    # -- zoom / view -------------------------------------------------------- #
    def reader_font(self) -> QFont:
        f = QFont(self.font_family)
        f.setPointSizeF(self.zoom)
        return f

    def change_zoom(self, step: int):
        z = ZOOM_DEFAULT if step == 0 else max(ZOOM_MIN, min(ZOOM_MAX, self.zoom + step))
        if z == self.zoom:
            return
        self.zoom = z
        self.rs["zoom"] = z
        for t in self.book_tabs():
            block, _pos = t.top_block()
            t.view.apply_view(self.reader_font())
            rect = t.view.document().documentLayout().blockBoundingRect(block)
            t.view.verticalScrollBar().setValue(int(rect.y()))
        self._update_zoom_label()
        self.update_page()

    def set_page_width(self, chars: int):
        """The page was stretched in one tab: the same width for all books."""
        self.rs["page_chars"] = chars
        for t in self.book_tabs():
            t.view.set_column_chars(chars)
        self.update_page()

    def _update_zoom_label(self):
        self.zoom_label.setText(f"{round(self.zoom / ZOOM_DEFAULT * 100)}%")

    def _toggle_full(self):
        if self.isFullScreen():
            self._leave_full()
        else:
            self._was_max = self.isMaximized()
            self.showFullScreen()
            self.a_esc.setEnabled(True)

    def _leave_full(self):
        self.a_esc.setEnabled(False)
        if self.isFullScreen():
            if getattr(self, "_was_max", False):
                self.showMaximized()
            else:
                self.showNormal()

    # -- session ------------------------------------------------------------ #
    def _restore_session(self):
        ids = [i for i in self.rs.get("tabs", []) if self.library.get(i)]
        for bid in ids:
            self.open_book(bid, activate=False, count=False)
        active = self.rs.get("active")
        for t in self.book_tabs():
            if t.book["id"] == active:
                self.tabs.setCurrentWidget(t)
        self._tab_changed(self.tabs.currentIndex())

    def _save_session(self):
        tabs = self.book_tabs()
        self.rs["tabs"] = [t.book["id"] for t in tabs]
        cur = self.current_tab()
        self.rs["active"] = cur.book["id"] if cur else None
        if tabs:
            self.rs["split"] = tabs[0].split.sizes()
        try:
            self.store.save_settings()
        except OSError:
            pass

    def save_all(self):
        for t in self.book_tabs():
            t.save_position()
        self.rs["geometry"] = bytes(self.saveGeometry().data()).hex()
        self._save_session()

    def closeEvent(self, e):
        self.save_all()
        shell.closed("reader")
        e.accept()

    # -- drag & drop -------------------------------------------------------- #
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.toLocalFile()]
        paths = [p for p in paths if p.lower().endswith((".fb2", ".zip"))]
        if paths:
            self.add_books(paths)

