import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtGui import QTextCursor  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from fb2editor import library as libmod  # noqa: E402
from fb2editor.library import Library  # noqa: E402
from fb2editor.projects import ProjectStore  # noqa: E402

app = QApplication.instance() or QApplication([])


def _fb2(title: str, author: str, chapters=4, paras=30, word="слово") -> bytes:
    secs = "".join(
        f"<section><title><p>Глава {c}</p></title>"
        + "".join(f"<p>Абзац {c}.{i} " + f"{word} " * (20 + i % 17) + "</p>" for i in range(paras))
        + "</section>" for c in range(1, chapters + 1))
    return ('<?xml version="1.0" encoding="utf-8"?><FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            f"<description><title-info><genre>prose</genre><author><first-name>{author}</first-name></author>"
            f"<book-title>{title}</book-title><lang>ru</lang></title-info></description>"
            f"<body>{secs}</body></FictionBook>").encode()


def _files(tmp, n=3):
    paths = []
    for i in range(n):
        p = os.path.join(tmp, f"b{i}.fb2")
        with open(p, "wb") as fh:
            fh.write(_fb2(f"Книга {chr(1040 + i)}", f"Автор{i}", word="ёжик" if i == 1 else "слово"))
        paths.append(p)
    return paths


def test_library_add_sort_search_limit():
    tmp = tempfile.mkdtemp()
    lib = Library(tmp)
    paths = _files(tmp, 3)
    books = [lib.add(p)[0] for p in paths]
    assert books[0]["title"] == "Книга А" and books[0]["author"] == "Автор0"
    # the same file is not added twice
    again, new, _ = lib.add(paths[0])
    assert not new and again["id"] == books[0]["id"] and len(lib.books) == 3
    lib.touch_open(books[2])
    time.sleep(0.01)
    lib.touch_open(books[0])
    lib.touch_open(books[0])
    assert [b["title"] for b in lib.sorted_books("opened")][:2] == ["Книга А", "Книга В"]
    assert [b["title"] for b in lib.sorted_books("title", False)] == ["Книга А", "Книга Б", "Книга В"]
    assert lib.sorted_books("opens")[0]["id"] == books[0]["id"]
    assert [b["id"] for b in lib.filter("автор1")] == [books[1]["id"]]
    assert lib.search_text("ёжик") == {books[1]["id"]: lib.search_text("ёжик")[books[1]["id"]]}
    lib.set_category([books[0]["id"], books[1]["id"]], "История")
    assert lib.categories() == libmod.PRESET_CATEGORIES + ["История"]
    # persisted
    assert Library(tmp).get(books[0]["id"])["category"] == "История"
    # at most MAX_BOOKS: the book opened longest ago goes away
    old = libmod.MAX_BOOKS
    libmod.MAX_BOOKS = 3
    try:
        extra = os.path.join(tmp, "extra.fb2")
        with open(extra, "wb") as fh:
            fh.write(_fb2("Новая", "Кто-то"))
        _b, new, removed = lib.add(extra)
        assert new and removed["id"] == books[1]["id"] and len(lib.books) == 3
    finally:
        libmod.MAX_BOOKS = old


def _reader(tmp):
    from fb2editor.reader import ReaderWindow

    store = ProjectStore(os.path.join(tmp, "data"))
    w = ReaderWindow(store)
    w.resize(1200, 800)
    w.show()
    return store, w


def test_reader_position_notes_toc_pages_and_search():
    tmp = tempfile.mkdtemp()
    paths = _files(tmp, 2)
    store, w = _reader(tmp)
    w.add_books(paths[:1])  # a single file opens right away
    tab = w.current_tab()
    assert tab is not None and tab.book["title"] == "Книга А"
    app.processEvents()
    # table of contents
    assert tab.toc.topLevelItemCount() == 4 and tab.toc.topLevelItem(2).text(0) == "Глава 3"
    tab._toc_clicked(tab.toc.topLevelItem(2))
    app.processEvents()
    assert tab.top_block()[0].text() == "Глава 3"
    # pages
    cur, total = tab.pages()
    assert total > 5 and 1 < cur < total
    tab.go_page(3)
    assert tab.pages()[0] == 3
    # a note on a selected word
    doc = tab.view.document()
    block = next(doc.findBlockByNumber(i) for i in range(doc.blockCount())
                 if doc.findBlockByNumber(i).text().startswith("Абзац 2.5 "))
    c = QTextCursor(doc)
    c.setPosition(block.position())
    c.setPosition(block.position() + 5, QTextCursor.MoveMode.KeepAnchor)
    tab.view.setTextCursor(c)
    start, end = tab.view.note_span()
    tab.notes.add("left", tab.view, start, end, "важное место")
    assert tab.notes_list.count() == 1
    # search in the book
    w.find_edit.setText("Абзац 4.7")
    w._find_all()
    w.find()
    assert tab.view.textCursor().selectedText() == "Абзац 4.7"
    # reading position: go somewhere, close the window, open a new one
    tab._toc_clicked(tab.toc.topLevelItem(3))
    app.processEvents()
    top_text = tab.top_block()[0].text()
    w.close()
    from fb2editor.reader import ReaderWindow

    w2 = ReaderWindow(store)
    w2.resize(1200, 800)
    w2.show()
    app.processEvents()
    tab2 = w2.current_tab()
    assert tab2 is not None and tab2.book["title"] == "Книга А"  # tabs are restored
    tab2.restore_position()
    app.processEvents()
    assert tab2.top_block()[0].text() == top_text
    assert tab2.notes_list.count() == 1 and "важное место" in tab2.notes_list.item(0).text()
    r = tab2.notes.range_of(tab2.notes.items[0]["id"])
    c = QTextCursor(tab2.view.document())
    c.setPosition(r[0])
    c.setPosition(r[1], QTextCursor.MoveMode.KeepAnchor)
    assert c.selectedText() == "Абзац"
    w2.close()


def test_home_list_sort_group_and_text_search():
    tmp = tempfile.mkdtemp()
    paths = _files(tmp, 3)
    _store, w = _reader(tmp)
    w.add_books(paths)
    home = w.home
    assert home.tree.topLevelItemCount() == 3
    w.library.set_category([w.library.books[0]["id"]], "Романы")
    home.group.setChecked(True)
    groups = [home.tree.topLevelItem(i).text(0) for i in range(home.tree.topLevelItemCount())]
    assert groups[3].startswith("Романы") and groups[-1].startswith("Без категории")
    home.group.setChecked(False)
    home.sort.setCurrentIndex(home.sort.findData("title"))
    home.order.setChecked(False)
    assert [home.tree.topLevelItem(i).text(0) for i in range(3)] == ["Книга А", "Книга Б", "Книга В"]
    home.search.setText("Автор2")
    home.refresh()
    assert home.tree.topLevelItemCount() == 1
    home.search.setText("ёжик")
    home.in_text.setChecked(True)
    home.refresh()
    assert home.tree.topLevelItemCount() == 1 and "совп." in home.tree.topLevelItem(0).text(0)
    # opening from a text search shows the first match
    home._activated(home.tree.topLevelItem(0))
    from PySide6.QtTest import QTest

    QTest.qWait(150)
    tab = w.current_tab()
    assert tab.view.textCursor().selectedText().casefold() == "ёжик"
    w.close()


def test_two_windows_open_close_theme_and_open_in_editor():
    from fb2editor import shell

    tmp = tempfile.mkdtemp()
    paths = _files(tmp, 1)
    store = ProjectStore(os.path.join(tmp, "data"))
    shell._windows.clear()
    shell.store(store)
    store.settings["windows"] = {"editor": True, "reader": True}
    shell.start()
    editor, reader = shell.window("editor", create=False), shell.window("reader", create=False)
    assert editor.isVisible() and reader.isVisible()
    # the theme follows in both windows
    reader._toggle_theme(True)
    assert editor.dark and editor.act["theme"].isChecked()
    reader._toggle_theme(False)
    assert not editor.dark
    # a book from the library opens in the editor as a one-book project
    reader.add_books(paths)
    reader.open_in_editor(reader.library.books[0]["id"])
    assert editor.project is not None and editor.project.single and editor.left.editor.book is not None
    # closing the reader while the editor stays: next start opens only the editor
    reader.close()
    assert store.settings["windows"] == {"editor": True, "reader": False}
    editor.left.editor.document().setModified(False)
    editor.close()
    assert store.settings["windows"]["editor"] is True  # the last window stays remembered
    shell._windows.clear()


def test_stretch_page_width_keeps_font_size():
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest

    tmp = tempfile.mkdtemp()
    paths = _files(tmp, 2)
    store, w = _reader(tmp)
    w.resize(1500, 800)
    w.add_books(paths)
    t1 = w.open_book(w.library.books[0]["id"])
    t2 = w.open_book(w.library.books[1]["id"])
    QTest.qWait(50)
    v = t2.view
    font_before = v.document().defaultFont().pointSizeF()
    width_before = v.viewport().width()
    # drag the right edge of the page 100 px to the right
    handle = v._handles[1]
    start = handle.mapToGlobal(QPoint(handle.width() // 2, 50))

    def mouse(kind, gpos, button=Qt.MouseButton.LeftButton):
        local = handle.mapFromGlobal(gpos)
        ev = QMouseEvent(kind, QPointF(local), QPointF(gpos), button,
                         button if kind != QMouseEvent.Type.MouseButtonRelease else Qt.MouseButton.NoButton,
                         Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(handle, ev)

    mouse(QMouseEvent.Type.MouseButtonPress, start)
    mouse(QMouseEvent.Type.MouseMove, start + QPoint(100, 0))
    mouse(QMouseEvent.Type.MouseButtonRelease, start + QPoint(100, 0))
    app.processEvents()
    assert v.viewport().width() > width_before + 150  # both edges moved
    assert v.document().defaultFont().pointSizeF() == font_before
    assert abs(v.document().textWidth() - v.viewport().width()) < 1
    # the same width in the other open book, remembered for the next start
    chars = w.rs["page_chars"]
    assert chars > ReaderViewDefault() and t1.view.column_chars == chars
    # double click on the edge: back to the usual width
    QApplication.sendEvent(handle, QMouseEvent(QMouseEvent.Type.MouseButtonDblClick, QPointF(5, 5), QPointF(start),
                                               Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                                               Qt.KeyboardModifier.NoModifier))
    app.processEvents()
    assert w.rs["page_chars"] == ReaderViewDefault() and t1.view.column_chars == ReaderViewDefault()
    w.close()


def ReaderViewDefault():
    from fb2editor.reader import ReaderView

    return ReaderView.DEFAULT_CHARS


def test_preset_categories():
    from fb2editor.library import PRESET_CATEGORIES

    assert PRESET_CATEGORIES == ["Наши переводы", "Наши работы", "Рекомендуемая литература"]
    tmp = tempfile.mkdtemp()
    paths = _files(tmp, 3)
    _store, w = _reader(tmp)
    w.add_books(paths)
    lib, home = w.library, w.home
    assert lib.categories() == PRESET_CATEGORIES  # available before any book is in them
    lib.set_category([lib.books[0]["id"]], "Своя")
    home._assign([lib.books[1]["id"]], "Наши работы")
    assert lib.categories() == PRESET_CATEGORIES + ["Своя"]
    home.group.setChecked(True)
    heads = [home.tree.topLevelItem(i).data(0, Qt_UserRole1()) for i in range(home.tree.topLevelItemCount())]
    assert heads == PRESET_CATEGORIES + ["Своя", "Без категории"]
    assert home.tree.topLevelItem(0).childCount() == 0 and home.tree.topLevelItem(1).childCount() == 1
    w.close()


def Qt_UserRole1():
    from PySide6.QtCore import Qt

    return Qt.ItemDataRole.UserRole + 1


def test_recent_books_from_file_manager():
    tmp = tempfile.mkdtemp()
    paths = _files(tmp, 3)
    lib = Library(tmp)
    r, new, _ = lib.add(paths[0], recent=True)
    assert new and r["recent"] and lib.recent() == [r] and lib.saved() == []
    # adding the same file to the library moves it there
    b, new, _ = lib.add(paths[0])
    assert not new and b["id"] == r["id"] and not b["recent"] and lib.saved() == [b]
    # the recent list has its own limit, not counted in the library's 200
    old = libmod.MAX_RECENT
    libmod.MAX_RECENT = 1
    try:
        r1 = lib.add(paths[1], recent=True)[0]
        r2, _new, gone = lib.add(paths[2], recent=True)
        assert gone["id"] == r1["id"] and [x["id"] for x in lib.recent()] == [r2["id"]]
    finally:
        libmod.MAX_RECENT = old
    lib.keep_book(r2["id"], "Наши работы")
    assert not lib.get(r2["id"])["recent"] and lib.get(r2["id"])["category"] == "Наши работы"

    # in the reader: opened from the file manager -> tab with a "save" banner, listed under "Недавние"
    tmp2 = tempfile.mkdtemp()
    p2 = _files(tmp2, 1)
    _store, w = _reader(tmp2)
    w.open_paths(p2)
    tab = w.current_tab()
    assert tab is not None and tab.book["recent"] and not tab.banner.isHidden()
    w.home.show_recent(True)
    assert w.home.tree.topLevelItemCount() == 1
    w.home.show_recent(False)
    assert w.home.tree.topLevelItemCount() == 0
    w.keep_books([tab.book["id"]], "Наши переводы")
    assert tab.banner.isHidden() and w.home.tree.topLevelItemCount() == 1
    assert tab.book["category"] == "Наши переводы"
    w.close()


def test_second_start_hands_files_to_the_running_program():
    import subprocess

    from PySide6.QtTest import QTest

    from fb2editor import instance

    tmp = tempfile.mkdtemp()
    book = _files(tmp, 1)[0]
    assert instance.book_paths([book, os.path.join(tmp, "nope.fb2"), "--flag"]) == [book]
    name = f"fb2-test-{os.getpid()}"
    assert not instance.send_to_running([book], name=name, timeout=100)  # nothing is running yet
    got = []
    listener = instance.Listener(name)
    listener.received.connect(got.extend)
    # a second start of the program is a separate process
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = ("import sys; sys.path.insert(0, sys.argv[1]);"
            "from PySide6.QtCore import QCoreApplication; app = QCoreApplication([]);"
            "from fb2editor import instance;"
            "sys.exit(0 if instance.send_to_running([sys.argv[3]], name=sys.argv[2], timeout=3000) else 3)")
    proc = subprocess.Popen([sys.executable, "-c", code, root, name, book])
    for _ in range(400):
        if got and proc.poll() is not None:
            break
        QTest.qWait(25)
    assert got == [book]
    assert proc.wait(timeout=10) == 0
    listener.server.close()
