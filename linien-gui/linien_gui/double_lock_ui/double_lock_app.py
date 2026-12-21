"""
lock2ha application: one connection to the board, two windows (lock 1 and lock 2).

Same job as ``linien_gui.app.LinienApp``, but after connecting it opens one window per
lock instead of a single main window. The device manager is the original one.
"""

import logging
import sys

from linien_client.connection import LinienClient
from linien_gui.config import UI_PATH, load_settings
from linien_gui.double_lock_ui.context import DL_UI_PATH, LockContext
from linien_gui.ui.device_manager import DeviceManager
from linien_gui.ui.version_checker import VersionCheckerThread
from PyQt5 import QtWidgets
from PyQt5.QtCore import pyqtSignal
from pyqtgraph.Qt import QtCore

# uic imports promoted widgets by module name: "dl_*" from here, "spin_box" from ui/
for _path in (str(DL_UI_PATH), str(UI_PATH)):
    if _path not in sys.path:
        sys.path.append(_path)

logger = logging.getLogger(__name__)
logger.setLevel(logging.DEBUG)


class DoubleLockApp(QtWidgets.QApplication):
    connection_established = pyqtSignal()

    def __init__(self, *args, **kwargs):
        super(DoubleLockApp, self).__init__(*args, **kwargs)

        self.settings = load_settings()

        self.locks = {lock_id: LockContext(self, lock_id) for lock_id in (1, 2)}
        self.device_manager = DeviceManager()
        self.device_manager.show()

        self.aboutToQuit.connect(self.quit)

    @property
    def main_windows(self):
        return [lock.main_window for lock in self.locks.values()]

    def client_connected(self, client: LinienClient):
        self.device_manager.hide()

        self.client = client
        self.control = client.control
        self.parameters = client.parameters

        for lock in self.locks.values():
            lock.on_client_connected(client)
            lock.main_window.show(client.device.host, client.device.name)
        self.place_windows_side_by_side()

        self.connection_established.emit()

        self.periodically_check_for_changed_parameters()

        self.check_for_new_version()

    def place_windows_side_by_side(self):
        screen = self.primaryScreen().availableGeometry()
        half = screen.width() // 2
        for idx, window in enumerate(self.main_windows):
            window.setGeometry(
                screen.x() + idx * half, screen.y() + 30, half, screen.height() - 60
            )

    def periodically_check_for_changed_parameters(self):
        # one poll serves both locks: lock 2's server parameters arrive through the
        # same connection; lock 2's local placeholders (TESTING) notify themselves
        if hasattr(self, "client") and self.client and self.client.connected:
            try:
                self.parameters.check_for_changed_parameters()
            except AttributeError:
                logger.exception("check_for_changed_parameters() failed")

            QtCore.QTimer.singleShot(50, self.periodically_check_for_changed_parameters)

    def shutdown(self):
        self.client.control.exposed_shutdown()
        self.quit()

    def open_device_manager(self):
        for window in self.main_windows:
            window.hide()
        self.close_all_secondary_windows()
        self.device_manager.show()

        self.client.disconnect()
        del self.client

    def close_all_secondary_windows(self):
        for lock in self.locks.values():
            lock.psd_window.hide()

    def check_for_new_version(self):
        self.version_checker = VersionCheckerThread()
        self.version_checker.check_done.connect(self.new_version_available)
        self.version_checker.start()

    def new_version_available(self, new_version_available):
        if new_version_available:
            logger.info("New version available")
            for window in self.main_windows:
                window.show_new_version_available()
        else:
            logger.info("No new version available")
            QtCore.QTimer.singleShot(1000 * 60 * 60, self.check_for_new_version)
