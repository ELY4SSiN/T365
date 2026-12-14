"""HP DesignJet T630 Desktop Monitor — Application Entry Point."""

from __future__ import annotations

import argparse
import ctypes
import logging
import sys

from PySide6.QtCore import Qt
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from src import __app_name__, __version__
from src.config import load_settings
from src.i18n import set_language
from src.logging_setup import configure_logging
from src.ui.main_window import MainWindow

SINGLE_INSTANCE_KEY = "HPDesignJetT630DesktopMonitor_SingleInstance_v1"


def _set_windows_app_id() -> None:
    """Register an explicit AppUserModelID so Windows 10/11 toasts & taskbar group cleanly."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "HPDesignJetT630.DesktopMonitor.1"
        )
    except Exception:
        pass


def _notify_existing_instance() -> bool:
    """If another instance is already running, ask it to show its window and return True."""
    sock = QLocalSocket()
    sock.connectToServer(SINGLE_INSTANCE_KEY)
    if sock.waitForConnected(400):
        sock.write(b"SHOW")
        sock.flush()
        sock.waitForBytesWritten(300)
        sock.disconnectFromServer()
        return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__app_name__)
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Start minimized in the Windows system tray.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable verbose debug logging.",
    )
    args, qt_args = parser.parse_known_args()

    log_file = configure_logging(logging.DEBUG if args.debug else logging.INFO)
    logger = logging.getLogger(__name__)
    logger.info("Starting %s v%s (log: %s)", __app_name__, __version__, log_file)

    _set_windows_app_id()

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication([sys.argv[0]] + qt_args)
    app.setApplicationName(__app_name__)
    app.setApplicationVersion(__version__)
    app.setQuitOnLastWindowClosed(False)

    if _notify_existing_instance():
        logger.info("Another instance is already running; brought existing window to front.")
        return 0

    settings = load_settings()
    set_language(settings.language)
    window = MainWindow(settings)

    # Single-instance IPC server so double-clicking shortcut restores the tray window
    QLocalServer.removeServer(SINGLE_INSTANCE_KEY)
    ipc_server = QLocalServer(app)
    if ipc_server.listen(SINGLE_INSTANCE_KEY):
        def _on_new_connection() -> None:
            client = ipc_server.nextPendingConnection()
            if client is not None:
                client.waitForReadyRead(200)
                client.readAll()
                client.disconnectFromServer()
                client.deleteLater()
            window.bring_to_front()

        ipc_server.newConnection.connect(_on_new_connection)

    if args.minimized or settings.start_minimized:
        logger.info("Starting minimized in Windows system tray.")
    else:
        window.show()

    exit_code = app.exec()
    ipc_server.close()
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
