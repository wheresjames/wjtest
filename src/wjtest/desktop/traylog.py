"""The tray's error log: what went wrong, with the details needed to
fix it, in a dialog that copies or saves them.

Standard library and Qt only, like the tray itself.
"""

from __future__ import annotations

import os
import platform
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

try:  # PySide6 (what wjtest installs: LGPL, like Qt), else PyQt6 (a distribution's python3-pyqt6)
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QFont, QFontDatabase, QGuiApplication
    from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                                   QPlainTextEdit, QPushButton, QSplitter, QVBoxLayout, QWidget)
    QT = "PySide6"
except ImportError:  # pragma: no cover - whichever binding is installed
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtGui import QFont, QFontDatabase, QGuiApplication
    from PyQt6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                                 QPlainTextEdit, QPushButton, QSplitter, QVBoxLayout, QWidget)
    QT = "PyQt6"

from .. import __version__
from ..host.diagnose import diagnose, log_tail  # noqa: F401 (the tray imports them from here)

MAX_ENTRIES = 200


@dataclass
class Entry:
    title: str
    detail: str = ""
    hint: str = ""
    when: float = field(default_factory=time.time)
    count: int = 1

    @property
    def stamp(self) -> str:
        return time.strftime("%H:%M:%S", time.localtime(self.when))

    def text(self) -> str:
        head = f"[{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self.when))}] {self.title}"
        if self.count > 1:
            head += f" (×{self.count})"
        parts = [head]
        if self.hint:
            parts.append(self.hint)
        if self.detail:
            parts.append(self.detail.rstrip())
        return "\n\n".join(parts)


class ErrorLog:
    """The errors since the tray started. The same error again (a failing poll) counts up
    instead of filling the list."""

    def __init__(self, layout, on_change=None):
        self.layout = layout
        self.entries: list[Entry] = []
        self.unseen = 0
        self.on_change = on_change or (lambda entry: None)

    def add(self, title: str, detail: str = "", hint: str = "") -> Entry:
        last = self.entries[-1] if self.entries else None
        if last and (last.title, last.detail) == (title, detail):
            last.count += 1
            last.when = time.time()
            self.on_change(None)
            return last
        e = Entry(title, detail, hint)
        self.entries.append(e)
        del self.entries[:-MAX_ENTRIES]
        self.unseen += 1
        self.on_change(e)
        return e

    def clear(self) -> None:
        self.entries.clear()
        self.unseen = 0
        self.on_change(None)

    def environment(self) -> str:
        daemon_py = os.environ.get("WJTEST_PYTHON") or sys.executable
        return "\n".join([
            f"wjtest {__version__}",
            f"tray: Python {platform.python_version()} ({sys.executable}), {QT}",
            f"wjtestd runs with: {daemon_py}",
            f"WJTEST_HOME: {self.layout.root}",
            f"daemon log: {self.layout.state / 'wjtestd.log'}",
            f"system: {platform.platform()}",
        ])

    def report(self, entries: list[Entry] | None = None) -> str:
        entries = self.entries if entries is None else entries
        body = "\n\n" + ("-" * 72 + "\n").join(e.text() + "\n" for e in entries) if entries else "\n\nno errors"
        return f"wjtest tray: error report\n\n{self.environment()}{body}"


# ---- the dialog -----------------------------------------------------------------------------

class ErrorDialog(QDialog):
    def __init__(self, log: ErrorLog):
        super().__init__()
        self.log = log
        self.setWindowTitle("wjtest: errors")
        self.resize(820, 560)
        self.summary = QLabel()
        self.list = QListWidget()
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.detail.setFont(mono)
        self.detail.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        # What to do about it, in words, above the raw details.
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.hint.setStyleSheet("background: #fff4d6; color: #5a4300; border: 1px solid #e8c873; "
                                "border-radius: 4px; padding: 6px;")
        lower = QWidget()
        lb = QVBoxLayout(lower)
        lb.setContentsMargins(0, 0, 0, 0)
        lb.addWidget(self.hint)
        lb.addWidget(self.detail, 1)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.list)
        split.addWidget(lower)
        split.setSizes([140, 420])

        self.status = QLabel()
        self.status.setStyleSheet("color: gray")
        buttons = QHBoxLayout()
        self.b_copy = QPushButton("Copy")
        self.b_copy.setToolTip("Copy this error and the environment to the clipboard")
        b_all = QPushButton("Copy all")
        b_save = QPushButton("Save…")
        b_clear = QPushButton("Clear")
        b_close = QPushButton("Close")
        for b in (self.b_copy, b_all, b_save):
            buttons.addWidget(b)
        buttons.addWidget(self.status, 1)
        buttons.addWidget(b_clear)
        buttons.addWidget(b_close)
        b_close.setDefault(True)

        box = QVBoxLayout(self)
        box.addWidget(self.summary)
        box.addWidget(split, 1)
        box.addLayout(buttons)

        self.list.currentRowChanged.connect(self.show_entry)
        self.b_copy.clicked.connect(self.copy_one)
        b_all.clicked.connect(lambda: self.copy(self.log.report(), "all errors"))
        b_save.clicked.connect(self.save)
        b_clear.clicked.connect(self.clear)
        b_close.clicked.connect(self.close)
        self.reload()

    def reload(self) -> None:
        """Fills the list from the log, newest first, keeping the selection on the newest."""
        es = self.log.entries
        self.summary.setText(f"{len(es)} error{'s' if len(es) != 1 else ''} since the tray started"
                             if es else "No errors.")
        self.list.clear()
        for e in reversed(es):
            label = f"{e.stamp}   {e.title}" + (f"   (×{e.count})" if e.count > 1 else "")
            self.list.addItem(QListWidgetItem(label))
        self.b_copy.setEnabled(bool(es))
        if es:
            self.list.setCurrentRow(0)
        else:
            self.detail.setPlainText("")
            self.hint.setVisible(False)
        self.log.unseen = 0

    def current(self) -> Entry | None:
        row = self.list.currentRow()
        es = self.log.entries
        return es[len(es) - 1 - row] if 0 <= row < len(es) else None

    def show_entry(self, _row: int) -> None:
        e = self.current()
        self.detail.setPlainText(e.text() if e else "")
        self.hint.setText(e.hint if e else "")
        self.hint.setVisible(bool(e and e.hint))

    def copy(self, text: str, what: str) -> None:
        QGuiApplication.clipboard().setText(text)
        self.flash(f"copied {what} to the clipboard")

    def copy_one(self) -> None:
        e = self.current()
        if e:
            self.copy(self.log.report([e]), "this error")

    def save(self) -> None:
        default = str(Path.home() / f"wjtest-errors-{time.strftime('%Y%m%d-%H%M%S')}.txt")
        path, _ = QFileDialog.getSaveFileName(self, "Save the error report", default, "Text files (*.txt);;All files (*)")
        if not path:
            return
        try:
            Path(path).write_text(self.log.report())
            self.flash(f"saved {path}")
        except OSError as e:
            self.flash(f"could not save: {e}")

    def clear(self) -> None:
        self.log.clear()
        self.reload()

    def flash(self, text: str) -> None:
        self.status.setText(text)
        QTimer.singleShot(4000, lambda: self.status.setText(""))

    def present(self) -> None:
        self.reload()
        self.show()
        self.raise_()
        self.activateWindow()
