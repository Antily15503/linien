"""
Per-lock context for the lock2ha GUI.

The original panels get everything from the one global app object
(``get_linien_app_instance().parameters`` / ``.control`` / ...). In the lock2ha GUI
every panel instead gets the ``LockContext`` of the window it lives in, which offers
the same attributes but bound to lock 1 or lock 2.

Panels are created by ``uic.loadUi`` inside their window's constructor, so the window
is built inside ``building(context)`` and the panels pick the context up with
``current_lock_context()``.
"""

from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Iterator, Optional

from linien_client.connection import LinienClient
from linien_gui.double_lock_ui import config
from linien_gui.double_lock_ui.lock2_wrapper import Lock2Control, Lock2Parameters
from PyQt5 import QtCore
from PyQt5.QtCore import pyqtSignal

if TYPE_CHECKING:
    from linien_gui.double_lock_ui.double_lock_app import DoubleLockApp

DL_UI_PATH = Path(__file__).parent.resolve()

_current_context: Optional["LockContext"] = None


def current_lock_context() -> "LockContext":
    if _current_context is None:
        raise RuntimeError(
            "lock2ha widget created outside of a LockContext (use building(context))"
        )
    return _current_context


@contextmanager
def building(context: "LockContext") -> Iterator[None]:
    global _current_context
    previous = _current_context
    _current_context = context
    try:
        yield
    finally:
        _current_context = previous


class LockContext(QtCore.QObject):
    """Everything the panels of one lock window need (mimics ``LinienApp``)."""

    connection_established = pyqtSignal()

    def __init__(self, app: "DoubleLockApp", lock_id: int) -> None:
        super().__init__()
        self.app = app
        self.lock_id = lock_id
        self.info = config.LOCKS[lock_id]
        self.name = self.info["name"]

        # imported here to avoid circular imports (the windows import this module)
        from linien_gui.double_lock_ui.dl_main_window import MainWindow
        from linien_gui.double_lock_ui.dl_psd_window import PSDWindow

        with building(self):
            self.main_window = MainWindow()
            self.psd_window = PSDWindow()

    # -- shared with the app (one connection, one settings file) --
    @property
    def settings(self):
        return self.app.settings

    @property
    def client(self) -> LinienClient:
        return self.app.client

    def on_client_connected(self, client: LinienClient) -> None:
        if self.lock_id == 1:
            # lock 1 = the existing server parameters, unchanged
            self.parameters = client.parameters
            self.control = client.control
        else:
            self.parameters = Lock2Parameters(client.parameters)
            self.control = Lock2Control(client.control)
        self.connection_established.emit()

    # -- buttons that exist in both windows and act on the whole board --
    def quit(self) -> None:
        self.app.quit()

    def shutdown(self) -> None:
        self.app.shutdown()

    def open_device_manager(self) -> None:
        self.app.open_device_manager()

    # -- per lock --
    def close_all_secondary_windows(self) -> None:
        # called when this lock's main window closes: only close this lock's PSD window
        self.psd_window.hide()

    def open_psd_window(self) -> None:
        # first hiding it, then showing it brings it to foreground
        self.psd_window.hide()
        self.psd_window.show()
