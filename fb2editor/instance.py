"""Opening books from the file manager.

* Paths given on the command line (double click on a .fb2 file, "Open with",
  dropping a file on the .exe) are opened in the reader.
* Only one copy of the program runs: a second start hands its files to the
  running one through a local socket and exits.
* On Windows the program adds itself to the "Open with" list for .fb2 files
  (per user, without changing the default program).
"""

from __future__ import annotations

import getpass
import json
import os
import sys

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

BOOK_EXT = (".fb2", ".zip", ".fb2.zip")


def server_name() -> str:
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001
        user = "user"
    return f"FB2TranslationEditor-{user}"


def book_paths(argv: list[str]) -> list[str]:
    return [os.path.abspath(a) for a in argv if a.lower().endswith(BOOK_EXT) and os.path.isfile(a)]


def send_to_running(paths: list[str], name: str | None = None, timeout: int = 400) -> bool:
    """Give the files to a running copy of the program. False if none is running.

    The message ends with a newline, and the sender waits for the running
    program to answer before disconnecting: on Windows a named pipe drops data
    that was not read yet when the sender goes away.
    """
    sock = QLocalSocket()
    sock.connectToServer(name or server_name())
    if not sock.waitForConnected(timeout):
        return False
    sock.write(json.dumps({"open": paths}).encode("utf-8") + b"\n")
    sock.flush()
    sock.waitForBytesWritten(3000)
    sock.waitForReadyRead(5000)  # the "ok" from the running program
    sock.disconnectFromServer()
    if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
        sock.waitForDisconnected(1000)
    return True


class Listener(QObject):
    """Receives files from later starts of the program."""

    received = Signal(list)

    def __init__(self, name: str | None = None, parent=None):
        super().__init__(parent)
        self._buffers: dict[int, bytes] = {}
        self.server = QLocalServer(self)
        name = name or server_name()
        if not self.server.listen(name):
            QLocalServer.removeServer(name)  # a stale socket left by a crash
            self.server.listen(name)
        self.server.newConnection.connect(self._connection)

    def _connection(self):
        while self.server.hasPendingConnections():
            sock = self.server.nextPendingConnection()
            self._buffers[id(sock)] = b""
            sock.readyRead.connect(lambda s=sock: self._read(s))
            sock.disconnected.connect(lambda s=sock: self._closed(s))
            if sock.bytesAvailable():
                self._read(sock)

    def _closed(self, sock):
        self._buffers.pop(id(sock), None)
        sock.deleteLater()

    def _read(self, sock):
        buf = self._buffers.get(id(sock), b"") + bytes(sock.readAll().data())
        if b"\n" not in buf:
            self._buffers[id(sock)] = buf  # the message came in pieces: wait for the rest
            return
        line, _rest = buf.split(b"\n", 1)
        self._buffers[id(sock)] = b""
        sock.write(b"ok\n")
        sock.flush()
        try:
            paths = json.loads(line.decode("utf-8")).get("open", [])
        except (ValueError, AttributeError):
            return
        self.received.emit([p for p in paths if isinstance(p, str)])


def register_open_with():
    """Windows: offer the program in "Open with" for .fb2 files (current user only)."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return
    try:
        import ctypes
        import winreg

        exe = sys.executable
        command = f'"{exe}" "%1"'
        progid = "FB2TranslationEditor.fb2"
        base = r"Software\Classes"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{base}\{progid}") as k:
            winreg.SetValueEx(k, None, 0, winreg.REG_SZ, "Книга FB2")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{base}\{progid}\DefaultIcon") as k:
            winreg.SetValueEx(k, None, 0, winreg.REG_SZ, f'"{exe}",0')
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{base}\{progid}\shell\open\command") as k:
            winreg.SetValueEx(k, None, 0, winreg.REG_SZ, command)
        for ext in (".fb2", ".zip"):
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{base}\{ext}\OpenWithProgids") as k:
                winreg.SetValueEx(k, progid, 0, winreg.REG_NONE, b"")
        app_key = rf"{base}\Applications\{os.path.basename(exe)}"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, app_key) as k:
            winreg.SetValueEx(k, "FriendlyAppName", 0, winreg.REG_SZ, "FB2 Translation Editor")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{app_key}\SupportedTypes") as k:
            winreg.SetValueEx(k, ".fb2", 0, winreg.REG_SZ, "")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{app_key}\shell\open\command") as k:
            winreg.SetValueEx(k, None, 0, winreg.REG_SZ, command)
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED
    except Exception:  # noqa: BLE001
        pass
