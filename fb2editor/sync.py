"""Synchronised scrolling of the two books.

When the books are *bound*, every paragraph carries an anchor number (block
property ``P_ANCHOR``) shared with its counterpart in the other book; the
anchors survive inserting and deleting paragraphs, so the pairing stays
correct while the text is edited.  Paragraphs between two anchors are mapped
proportionally.

Without anchors, books are aligned by chapters (blocks that start a title).
Inside a chapter, if both sides have the same number of non-empty paragraphs,
paragraphs are matched one-to-one; otherwise the chapter is mapped
proportionally.
"""

from __future__ import annotations

from bisect import bisect_right

from PySide6.QtCore import QObject, QPointF, Qt
from PySide6.QtGui import QTextCursor

from .fb2doc import P_ANCHOR, P_KIND, P_PATH


class _Index:
    __slots__ = ("revision", "content", "anchors", "pair", "where", "_labels")

    def __init__(self, doc):
        self.revision = doc.revision()
        self.content: list[int] = []  # block numbers of non-empty blocks
        self.anchors: list[int] = [0]  # indices into content where chapters start
        self.pair: list[int] = []  # anchor number per content paragraph (0: none)
        self.where: dict[int, int] = {}  # anchor number -> content index
        self._labels = None
        prev_kind, prev_path, prev_body = None, None, None
        b = doc.begin()
        while b.isValid():
            bf = b.blockFormat()
            kind = bf.property(P_KIND)
            path = bf.property(P_PATH) or ""
            body = path.split("/", 1)[0]
            if b.text().strip():
                new_title = kind == "title" and not (prev_kind == "title" and prev_path == path)
                new_body = prev_body is not None and body != prev_body
                if (new_title or new_body) and self.content and self.anchors[-1] != len(self.content):
                    self.anchors.append(len(self.content))
                a = bf.property(P_ANCHOR)
                a = int(a) if a else 0
                if a and a in self.where:
                    a = 0  # a split paragraph: the first half keeps the anchor
                if a:
                    self.where[a] = len(self.content)
                self.pair.append(a)
                self.content.append(b.blockNumber())
                prev_kind, prev_path, prev_body = kind, path, body
            b = b.next()

    @property
    def bound(self) -> bool:
        return bool(self.where)

    def label(self, k: int) -> str:
        """Paragraph number shown in the margin: the anchor, or 'N.i' for paragraphs added after N."""
        if not self.where:
            return str(k + 1)
        if self._labels is None:
            labels, last, extra = [], 0, 0
            for a in self.pair:
                if a:
                    last, extra = a, 0
                    labels.append(str(a))
                else:
                    extra += 1
                    labels.append(f"{last}.{extra}")
            self._labels = labels
        return self._labels[k]


class ScrollSync(QObject):
    def __init__(self, a, b, parent=None):
        super().__init__(parent)
        self.editors = (a, b)
        self.enabled = True
        self.paused = False
        self._busy = False
        self._cache: dict[int, _Index] = {}
        self._pairs_cache: dict = {}
        self.use_anchors = True
        for e in self.editors:
            e.sync = self
            e.verticalScrollBar().valueChanged.connect(lambda _v, src=e: self._on_scroll(src))

    # ---------------------------------------------------------------- #
    def index(self, editor) -> _Index:
        doc = editor.document()
        idx = self._cache.get(id(doc))
        if idx is None or idx.revision != doc.revision():
            idx = _Index(doc)
            self._cache = {k: v for k, v in self._cache.items() if k in {id(e.document()) for e in self.editors}}
            self._cache[id(doc)] = idx
        return idx

    @staticmethod
    def _block_y(editor, number: int) -> float:
        doc = editor.document()
        if number >= doc.blockCount():
            return doc.documentLayout().documentSize().height()
        return doc.documentLayout().blockBoundingRect(doc.findBlockByNumber(number)).y()

    def _content_y(self, editor, idx: _Index, k: int) -> float:
        if k >= len(idx.content):
            return editor.document().documentLayout().documentSize().height()
        return self._block_y(editor, idx.content[k])

    def _segment(self, idx: _Index, other: _Index, k: int):
        n = min(len(idx.anchors), len(other.anchors))
        anchors = idx.anchors[:n]
        i = max(0, bisect_right(anchors, k) - 1)
        s0 = idx.anchors[i]
        s1 = idx.anchors[i + 1] if i + 1 < n else len(idx.content)
        d0 = other.anchors[i]
        d1 = other.anchors[i + 1] if i + 1 < n else len(other.content)
        return s0, s1, d0, d1

    # ---------------------------------------------------------------- #
    #  Anchors (paragraph binding)
    # ---------------------------------------------------------------- #
    def pairs(self, si: _Index, di: _Index) -> list[tuple[int, int]]:
        """(src content index, dst content index) of anchored paragraph pairs, both increasing."""
        if not self.use_anchors or not si.where or not di.where:
            return []
        key = (id(si), id(di))
        hit = self._pairs_cache.get(key)
        if hit is not None and hit[0] == (si.revision, di.revision):
            return hit[1]
        out, last = [], -1
        for sk, a in enumerate(si.pair):
            if a:
                dk = di.where.get(a)
                if dk is not None and dk > last:
                    out.append((sk, dk))
                    last = dk
        if len(self._pairs_cache) > 8:
            self._pairs_cache.clear()
        self._pairs_cache[key] = ((si.revision, di.revision), out)
        return out

    def bind(self) -> int:
        """Pair the paragraphs of both books as they are now and mark them with anchors.

        Returns the number of pairs.  Paragraphs are matched chapter by chapter
        (one to one where the counts agree, proportionally elsewhere); every
        paragraph is used at most once and the order is kept.
        """
        a, b = self.editors
        self.use_anchors = False
        try:
            ia, ib = self.index(a), self.index(b)
            left, right = [0] * len(ia.content), [0] * len(ib.content)
            last, n = -1, 0
            for k in range(len(ia.content)):
                t = self._legacy_index(ia, ib, k)
                if t > last:
                    n += 1
                    left[k], right[t] = n, n
                    last = t
        finally:
            self.use_anchors = True
        self.set_anchors(a, left)
        self.set_anchors(b, right)
        return n

    def _legacy_index(self, si: _Index, di: _Index, k: int) -> int:
        s0, s1, d0, d1 = self._segment(si, di, k)
        if s1 - s0 == d1 - d0:
            t = d0 + (k - s0)
        else:
            t = d0 + int(round((k - s0) * (d1 - d0) / max(1, s1 - s0)))
        return min(max(t, 0), len(di.content) - 1)

    def anchors_of(self, editor) -> list[int]:
        return list(self.index(editor).pair)

    def set_anchors(self, editor, values: list[int]) -> bool:
        """Put anchors on the paragraphs of a book (one value per non-empty paragraph).

        Not an edit: the undo history and the 'modified' flag are kept as they were
        (the undo history is emptied only if the book had unsaved changes).
        """
        doc = editor.document()
        idx = _Index(doc)
        if len(values) != len(idx.content):
            return False
        wanted = dict(zip(idx.content, values))
        modified, undo = doc.isModified(), doc.isUndoRedoEnabled()
        doc.setUndoRedoEnabled(False)
        try:
            b = doc.begin()
            while b.isValid():
                bf = b.blockFormat()
                v = wanted.get(b.blockNumber(), 0)
                cur = bf.property(P_ANCHOR) or 0
                if v != cur:
                    if v:
                        bf.setProperty(P_ANCHOR, v)
                    else:
                        bf.clearProperty(P_ANCHOR)
                    QTextCursor(b).setBlockFormat(bf)
                b = b.next()
        finally:
            doc.setUndoRedoEnabled(undo)
            doc.setModified(modified)
        return True

    def content_index_at(self, editor, idx: _Index, y: float) -> int:
        doc = editor.document()
        pos = doc.documentLayout().hitTest(QPointF(doc.documentMargin() + 2, y), Qt.HitTestAccuracy.FuzzyHit)
        if pos < 0:
            return len(idx.content) - 1
        number = doc.findBlock(pos).blockNumber()
        return max(0, bisect_right(idx.content, number) - 1)

    def map_y(self, src, dst, y: float) -> float:
        si, di = self.index(src), self.index(dst)
        if not si.content or not di.content:
            return 0.0
        k = self.content_index_at(src, si, y)
        pairs = self.pairs(si, di)
        if pairs:
            return self._map_by_pairs(src, dst, si, di, pairs, k, y)
        s0, s1, d0, d1 = self._segment(si, di, k)
        if s1 - s0 == d1 - d0 and s1 > s0:
            ya, yb = self._content_y(src, si, k), self._content_y(src, si, k + 1)
            f = 0.0 if yb <= ya else min(1.0, max(0.0, (y - ya) / (yb - ya)))
            t = d0 + (k - s0)
            ta, tb = self._content_y(dst, di, t), self._content_y(dst, di, t + 1)
            return ta + f * (tb - ta)
        ya = self._content_y(src, si, s0) if s0 else 0.0
        yb = self._content_y(src, si, s1)
        f = 0.0 if yb <= ya else min(1.0, max(0.0, (y - ya) / (yb - ya)))
        ta = self._content_y(dst, di, d0) if d0 else 0.0
        tb = self._content_y(dst, di, d1)
        return ta + f * (tb - ta)

    def _around(self, pairs, k, n_src, n_dst):
        """The anchored pairs before/at and after content index k (with virtual ends)."""
        sks = [p[0] for p in pairs]
        i = bisect_right(sks, k) - 1
        lo = pairs[i] if i >= 0 else (-1, -1)
        hi = pairs[i + 1] if i + 1 < len(pairs) else (n_src, n_dst)
        return lo, hi

    def _map_by_pairs(self, src, dst, si, di, pairs, k, y) -> float:
        (s0, d0), (s1, d1) = self._around(pairs, k, len(si.content), len(di.content))
        if s0 == k:  # an anchored paragraph: the same place inside its counterpart
            ya, yb = self._content_y(src, si, k), self._content_y(src, si, k + 1)
            f = 0.0 if yb <= ya else min(1.0, max(0.0, (y - ya) / (yb - ya)))
            ta, tb = self._content_y(dst, di, d0), self._content_y(dst, di, d0 + 1)
            return ta + f * (tb - ta)
        # paragraphs added between two anchors: proportionally between them
        ya = self._content_y(src, si, s0 + 1) if s0 >= 0 else 0.0
        yb = self._content_y(src, si, s1)
        f = 0.0 if yb <= ya else min(1.0, max(0.0, (y - ya) / (yb - ya)))
        ta = self._content_y(dst, di, d0 + 1) if d0 >= 0 else 0.0
        tb = self._content_y(dst, di, d1)
        return ta + f * (tb - ta)

    def paired_block(self, src, block_number: int) -> int:
        """Block number in the other editor that corresponds to a block of src."""
        dst = self.editors[1] if src is self.editors[0] else self.editors[0]
        si, di = self.index(src), self.index(dst)
        if not si.content or not di.content:
            return -1
        k = max(0, bisect_right(si.content, block_number) - 1)
        pairs = self.pairs(si, di)
        if pairs:
            (s0, d0), (s1, d1) = self._around(pairs, k, len(si.content), len(di.content))
            if s0 == k:
                return di.content[d0]
            lo, hi = d0 + 1, d1 - 1
            if hi < lo:  # nothing between the anchors on the other side
                t = max(d0, 0)
            else:
                span = max(1, s1 - s0 - 1)
                t = lo + int(round((k - s0 - 1) * (hi - lo) / span))
            return di.content[min(max(t, 0), len(di.content) - 1)]
        s0, s1, d0, d1 = self._segment(si, di, k)
        if s1 - s0 == d1 - d0:
            t = d0 + (k - s0)
        else:
            span = max(1, s1 - s0)
            t = d0 + int(round((k - s0) * (d1 - d0) / span))
        t = min(max(t, 0), len(di.content) - 1)
        return di.content[t]

    # ---------------------------------------------------------------- #
    def _on_scroll(self, src):
        if not self.enabled or self.paused or self._busy:
            return
        self.align(src)

    def align(self, src):
        dst = self.editors[1] if src is self.editors[0] else self.editors[0]
        if src.book is None or dst.book is None:
            return
        ratio = 0.3
        ref = src.verticalScrollBar().value() + src.viewport().height() * ratio
        y = self.map_y(src, dst, ref)
        self._busy = True
        try:
            dst.verticalScrollBar().setValue(int(round(y - dst.viewport().height() * ratio)))
        finally:
            self._busy = False
