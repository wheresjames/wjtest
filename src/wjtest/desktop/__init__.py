"""The tray and the desktop widget."""

# Their Qt: PySide6 is what wjtest installs and recommends (LGPL, as Qt is; QtCore, QtGui and
# QtWidgets are all they use, hence -Essentials). PyQt6 works too, as a distribution's package
# (python3-pyqt6), so a Linux desktop needs nothing from pip. No Qt imported here.
QT_PIP = "PySide6-Essentials"
QT_NEEDED = ("Qt for Python: PySide6 (pip install PySide6-Essentials), or the distribution's "
             "PyQt6 or PySide6 (e.g. apt install python3-pyqt6)")
