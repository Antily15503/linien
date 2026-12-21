"""Start-up dialog: choose the single-lock or the lock2ha interface."""

from pathlib import Path
from typing import Optional

# Only PyQt5 here: this dialog runs in a temporary QApplication before the real app
# exists, so nothing that imports pyqtgraph may be imported by this module.
from PyQt5 import QtGui, QtWidgets

ICON_PATH = Path(__file__).parents[1] / "icon.ico"


def set_window_icon(window: QtWidgets.QWidget) -> None:
    window.setWindowIcon(QtGui.QIcon(str(ICON_PATH)))

SINGLE_LOCK = "single lock"
LOCK2HA = "lock2ha"


class ModeDialog(QtWidgets.QDialog):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.setWindowTitle("Linien: choose interface")
        set_window_icon(self)
        self.mode: Optional[str] = None

        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(QtWidgets.QLabel("Which interface do you want to use?"))

        single_button = QtWidgets.QPushButton("Single lock")
        single_button.setToolTip("The normal Linien interface (one lock).")
        single_button.clicked.connect(lambda: self.choose(SINGLE_LOCK))
        layout.addWidget(single_button)

        lock2ha_button = QtWidgets.QPushButton("lock2ha")
        lock2ha_button.setToolTip(
            "Two locks on one board: Lock 1 (IN 1 -> OUT 1) and "
            "Lock 2 (IN 2 -> OUT 2), each in its own window."
        )
        lock2ha_button.clicked.connect(lambda: self.choose(LOCK2HA))
        layout.addWidget(lock2ha_button)

        single_button.setDefault(True)

    def choose(self, mode: str) -> None:
        self.mode = mode
        self.accept()


def ask_mode() -> Optional[str]:
    """Show the dialog and return SINGLE_LOCK, LOCK2HA or None (dialog closed)."""
    dialog = ModeDialog()
    dialog.exec_()
    mode = dialog.mode
    dialog.deleteLater()
    return mode
