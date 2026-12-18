"""The two windows of the program: the editor and the reader.

Either can be opened or closed on its own; the program ends when the last one
is closed, and the next start opens the windows that were open.
"""

from __future__ import annotations

from .projects import ProjectStore

_store: ProjectStore | None = None
_windows: dict[str, object] = {}


def store(given: ProjectStore | None = None) -> ProjectStore:
    global _store
    if given is not None:
        _store = given
    if _store is None:
        _store = ProjectStore()
    return _store


def register(kind: str, window):
    _windows[kind] = window


def window(kind: str, given_store: ProjectStore | None = None, create: bool = True):
    w = _windows.get(kind)
    try:
        if w is not None:
            w.objectName()  # raises if the C++ object is gone
    except RuntimeError:
        w = None
    if w is None and create:
        st = store(given_store)
        if kind == "editor":
            from .app import MainWindow

            w = MainWindow(st)
        else:
            from .reader import ReaderWindow

            w = ReaderWindow(st)
        _windows[kind] = w
    return w


def show(kind: str, given_store: ProjectStore | None = None):
    w = window(kind, given_store)
    if w.isMinimized():
        w.showNormal()
    else:
        w.show()
    w.raise_()
    w.activateWindow()
    _set_open(kind, True)
    return w


def _set_open(kind: str, is_open: bool):
    st = store()
    st.settings.setdefault("windows", {})[kind] = is_open
    try:
        st.save_settings()
    except OSError:
        pass


def closed(kind: str):
    """A window was closed: remember it unless it was the last one."""
    others = [w for k, w in _windows.items() if k != kind and w is not None and _visible(w)]
    if others:
        _set_open(kind, False)


def _visible(w) -> bool:
    try:
        return w.isVisible()
    except RuntimeError:
        return False


def start():
    st = store()
    wanted = st.settings.get("windows") or {}
    kinds = [k for k in ("editor", "reader") if wanted.get(k)] or ["editor"]
    shown = [show(k) for k in kinds]
    return shown[0]
