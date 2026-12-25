"""Per-user desktop instance ownership and window activation."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, QStandardPaths, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket


class DesktopInstance(QObject):
    show_requested = Signal()

    def __init__(self, directory: Path | None = None):
        super().__init__()
        root = directory or Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation))
        root.mkdir(parents=True, exist_ok=True)
        self.lock = QLockFile(str(root / 'desktop.lock'))
        self.lock.setStaleLockTime(0)
        self.name = 'NatureStudio-' + hashlib.sha256(str(root.resolve()).casefold().encode()).hexdigest()[:24]
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.newConnection.connect(self._accept)
        self.owned = False
        self._sockets: set[QLocalSocket] = set()

    def acquire(self) -> bool:
        if not self.lock.tryLock(0):
            # Wait for the first instance to acknowledge the request. A successful
            # connection alone can precede its event loop, especially at startup.
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                socket = QLocalSocket()
                socket.connectToServer(self.name)
                if socket.waitForConnected(200):
                    socket.write(b'SHOW\n')
                    socket.waitForBytesWritten(500)
                    if socket.waitForReadyRead(2000) and b'OK' in bytes(socket.readAll()):
                        socket.disconnectFromServer()
                        return False
                    socket.disconnectFromServer()
                time.sleep(0.05)
            raise RuntimeError('Another Studio instance owns the desktop lock but is not responding.')
        self.owned = True
        QLocalServer.removeServer(self.name)
        if not self.server.listen(self.name):
            self.close()
            raise RuntimeError('Could not start the desktop activation channel.')
        return True

    def _accept(self) -> None:
        while self.server.hasPendingConnections():
            socket = self.server.nextPendingConnection()
            if socket is None:
                continue
            self._sockets.add(socket)
            socket.readyRead.connect(self._read_request)
            socket.disconnected.connect(self._socket_disconnected)
            if socket.bytesAvailable():
                self._read_socket(socket)

    def _read_request(self) -> None:
        socket = self.sender()
        if isinstance(socket, QLocalSocket):
            self._read_socket(socket)

    def _read_socket(self, socket: QLocalSocket) -> None:
        if b'SHOW' in bytes(socket.readAll()):
            self.show_requested.emit()
            socket.write(b'OK\n')
            socket.flush()
        socket.disconnectFromServer()

    def _socket_disconnected(self) -> None:
        socket = self.sender()
        if isinstance(socket, QLocalSocket):
            self._sockets.discard(socket)
            socket.deleteLater()

    def close(self) -> None:
        if self.owned:
            for socket in tuple(self._sockets):
                socket.readyRead.disconnect(self._read_request)
                socket.disconnected.disconnect(self._socket_disconnected)
                socket.abort()
                socket.deleteLater()
            self._sockets.clear()
            self.server.close()
            self.lock.unlock()
            self.owned = False
