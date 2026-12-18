"""Reader library: up to 200 books with reading positions, notes and categories.

Books are copied into the library folder, so they stay readable when the
original file is moved.  Layout (inside the application data folder)::

    library/library.json      list of books
    library/books/<id>.fb2    copy of each book
    library/text/<id>.txt     plain text of each book (for full-text search)
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid

from lxml import etree

from .fb2doc import read_fb2_bytes
from .projects import _atomic_write, app_data_dir

MAX_BOOKS = 200
MAX_RECENT = 50  # books opened from the file manager wait here until saved to the library
NO_CATEGORY = "Без категории"
# categories that always exist, in this order, even when no book is in them yet
PRESET_CATEGORIES = ["Наши переводы", "Наши работы", "Рекомендуемая литература"]

SORTS = {
    "opened": "Последнее открытие",
    "title": "Название",
    "opens": "Число открытий",
    "added": "Дата добавления",
    "author": "Автор",
    "progress": "Прочитано",
}


def _local(el) -> str:
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def book_info(data: bytes) -> dict:
    """Title, author, language, genres and plain text of an FB2 file."""
    parser = etree.XMLParser(recover=True, huge_tree=True, resolve_entities=False, no_network=True)
    root = etree.fromstring(data, parser)
    if root is None:
        raise ValueError("Файл не является корректным FB2/XML")
    info = {"title": "", "author": "", "lang": "", "genres": [], "text": ""}
    title_info = next((el for el in root.iter() if _local(el) == "title-info"), None)
    if title_info is not None:
        for el in title_info:
            tag = _local(el)
            if tag == "book-title" and not info["title"]:
                info["title"] = " ".join("".join(el.itertext()).split())
            elif tag == "author" and not info["author"]:
                parts = {_local(c): " ".join("".join(c.itertext()).split()) for c in el}
                name = " ".join(p for p in (parts.get("first-name"), parts.get("middle-name"),
                                            parts.get("last-name")) if p)
                info["author"] = name or parts.get("nickname", "")
            elif tag == "lang":
                info["lang"] = (el.text or "").strip()
            elif tag == "genre" and el.text:
                info["genres"].append(el.text.strip())
    chunks = []
    for body in root:
        if _local(body) == "body":
            for p in body.iter():
                if _local(p) in ("p", "v", "subtitle", "text-author"):
                    chunks.append(" ".join("".join(p.itertext()).split()))
    info["text"] = "\n".join(c for c in chunks if c)
    return info


class Library:
    def __init__(self, base: str | None = None):
        self.dir = os.path.join(base or app_data_dir(), "library")
        os.makedirs(os.path.join(self.dir, "books"), exist_ok=True)
        os.makedirs(os.path.join(self.dir, "text"), exist_ok=True)
        self.path = os.path.join(self.dir, "library.json")
        self.books: list[dict] = []
        try:
            with open(self.path, encoding="utf-8") as fh:
                self.books = json.load(fh).get("books", [])
        except (OSError, ValueError):
            self.books = []

    # ------------------------------------------------------------------ #
    def save(self):
        data = json.dumps({"books": self.books}, ensure_ascii=False, indent=1).encode("utf-8")
        _atomic_write(self.path, data)

    def get(self, bid: str) -> dict | None:
        return next((b for b in self.books if b["id"] == bid), None)

    def file_of(self, book: dict) -> str:
        return os.path.join(self.dir, "books", f"{book['id']}.fb2")

    def text_file(self, book: dict) -> str:
        return os.path.join(self.dir, "text", f"{book['id']}.txt")

    def saved(self) -> list[dict]:
        return [b for b in self.books if not b.get("recent")]

    def recent(self) -> list[dict]:
        return [b for b in self.books if b.get("recent")]

    def _make_room(self, recent: bool, keep: set[str]) -> dict | None:
        """Drop the book opened longest ago when the library (or the recent list) is full."""
        group = self.recent() if recent else self.saved()
        limit = MAX_RECENT if recent else MAX_BOOKS
        if len(group) < limit:
            return None
        candidates = [b for b in group if b["id"] not in keep] or group
        gone = min(candidates, key=lambda b: b.get("opened") or b.get("added", 0))
        self.remove(gone["id"], save=False)
        return gone

    def keep_book(self, bid: str, category: str | None = None, keep: set[str] | None = None) -> dict | None:
        """Move a book from 'recent' into the library. Returns a book removed to make room, if any."""
        book = self.get(bid)
        if not book:
            return None
        removed = None
        if book.get("recent"):
            removed = self._make_room(False, (keep or set()) | {bid})
            book["recent"] = False
            book["added"] = time.time()
        if category is not None:
            book["category"] = category.strip()
        self.save()
        return removed

    def categories(self) -> list[str]:
        """The preset categories first, then the user's own ones alphabetically."""
        own = {b.get("category") or NO_CATEGORY for b in self.books} - {NO_CATEGORY} - set(PRESET_CATEGORIES)
        return PRESET_CATEGORIES + sorted(own, key=str.casefold)

    # ------------------------------------------------------------------ #
    def add(self, path: str, keep: set[str] | None = None, recent: bool = False) -> tuple[dict, bool, dict | None]:
        """Add a book file. Returns (book, is_new, removed_book_or_None).

        ``recent=True`` puts the book into the 'recent' list (a book opened from
        the file manager); otherwise it goes into the library.  A file that is
        already known (same contents or same original path) is not added twice;
        adding a recent book to the library moves it there.  When the library
        (or the recent list) is full, the book opened longest ago that is not in
        ``keep`` is removed to make room.
        """
        data = read_fb2_bytes(path)
        digest = hashlib.sha1(data).hexdigest()
        src = os.path.normcase(os.path.abspath(path))
        for b in self.books:
            if b.get("sha1") == digest or os.path.normcase(os.path.abspath(b.get("source", ""))) == src:
                removed = None
                if not recent and b.get("recent"):
                    removed = self.keep_book(b["id"], keep=keep)
                return b, False, removed
        info = book_info(data)
        removed = self._make_room(recent, keep or set())
        bid = uuid.uuid4().hex[:12]
        now = time.time()
        book = {
            "id": bid, "title": info["title"] or os.path.splitext(os.path.basename(path))[0],
            "author": info["author"], "lang": info["lang"], "genres": info["genres"],
            "category": "", "source": os.path.abspath(path), "sha1": digest, "size": len(data),
            "added": now, "opened": 0, "opens": 0, "percent": 0.0, "pos": None, "notes": [],
            "recent": bool(recent),
        }
        _atomic_write(self.file_of(book), data)
        _atomic_write(self.text_file(book), info["text"].encode("utf-8"))
        self.books.append(book)
        self.save()
        return book, True, removed

    def remove(self, bid: str, save: bool = True):
        book = self.get(bid)
        if not book:
            return
        for path in (self.file_of(book), self.text_file(book)):
            try:
                os.remove(path)
            except OSError:
                pass
        self.books.remove(book)
        if save:
            self.save()

    def touch_open(self, book: dict):
        book["opened"] = time.time()
        book["opens"] = int(book.get("opens", 0)) + 1
        self.save()

    def set_category(self, ids: list[str], category: str):
        for bid in ids:
            b = self.get(bid)
            if b:
                b["category"] = category.strip()
        self.save()

    # ------------------------------------------------------------------ #
    def sorted_books(self, key: str = "opened", descending: bool = True, books=None) -> list[dict]:
        books = list(self.books if books is None else books)
        if key == "title":
            k = lambda b: (b.get("title") or "").casefold()  # noqa: E731
        elif key == "author":
            k = lambda b: ((b.get("author") or "").casefold(), (b.get("title") or "").casefold())  # noqa: E731
        elif key == "opens":
            k = lambda b: (int(b.get("opens", 0)), b.get("opened") or 0)  # noqa: E731
        elif key == "added":
            k = lambda b: b.get("added", 0)  # noqa: E731
        elif key == "progress":
            k = lambda b: float(b.get("percent") or 0)  # noqa: E731
        else:
            k = lambda b: (b.get("opened") or 0, b.get("added", 0))  # noqa: E731
        return sorted(books, key=k, reverse=descending)

    def filter(self, query: str, books=None) -> list[dict]:
        books = self.books if books is None else books
        q = query.casefold().strip()
        if not q:
            return list(books)
        out = []
        for b in books:
            hay = " ".join(str(b.get(f) or "") for f in ("title", "author", "category", "lang")).casefold()
            if all(word in hay for word in q.split()):
                out.append(b)
        return out

    def search_text(self, query: str, books=None) -> dict[str, int]:
        """Book id -> number of occurrences of the query in the book's text."""
        q = query.casefold().strip()
        out: dict[str, int] = {}
        if len(q) < 2:
            return out
        for b in (self.books if books is None else books):
            try:
                with open(self.text_file(b), encoding="utf-8") as fh:
                    n = fh.read().casefold().count(q)
            except OSError:
                continue
            if n:
                out[b["id"]] = n
        return out
