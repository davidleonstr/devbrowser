"""Console tab: log viewer + JavaScript input."""
import html as _html
import os

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QTextCursor
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLineEdit, QPlainTextEdit,
                             QPushButton, QTextEdit, QVBoxLayout, QWidget)

from dbrowser.utils.fonts import mono

class ConsoleInput(QPlainTextEdit):
    submitted = pyqtSignal(str)

    def __init__(self, font_size=10, height=60):
        super().__init__()
        self.setPlaceholderText("Run JavaScript…  Enter = run · Shift+Enter = newline · ↑/↓ = history · "
                                "$0 = selected element, $/$$ = querySelector(All)")
        self.setFixedHeight(height)
        self.setFont(mono(font_size))
        self.hist, self.hpos = [], 0

    def keyPressEvent(self, e):
        k = e.key()
        shift = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not shift:
            t = self.toPlainText().strip()
            if t:
                self.hist.append(t)
                self.hpos = len(self.hist)
                self.submitted.emit(t)
            self.clear()
            return
        if k == Qt.Key.Key_Up and self.textCursor().blockNumber() == 0 and self.hist:
            self.hpos = max(0, self.hpos - 1)
            self.setPlainText(self.hist[self.hpos])
            self.moveCursor(QTextCursor.MoveOperation.End)
            return
        if (k == Qt.Key.Key_Down and self.hist
                and self.textCursor().blockNumber() == self.document().blockCount() - 1):
            self.hpos = min(len(self.hist), self.hpos + 1)
            self.setPlainText(self.hist[self.hpos] if self.hpos < len(self.hist) else "")
            self.moveCursor(QTextCursor.MoveOperation.End)
            return
        super().keyPressEvent(e)

class ConsolePanel(QWidget):
    run_requested = pyqtSignal(str)
    PRE = {"in": "› ", "out": "← ", "err": "✖ ", "warn": "⚠ ", "error": "✖ "}

    def __init__(self, cfg):
        super().__init__()
        self.max_entries = int(cfg.get("console.max_entries", 5000))
        self.drop = int(cfg.get("console.trim_to_drop", 1000))
        self.colors = cfg.get("theme.console.colors", {}) or {}
        self.bgs = cfg.get("theme.console.backgrounds", {}) or {}
        self.src_color = cfg.get("theme.console.source_color", "#6a6f78")
        self.entries = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        bar = QHBoxLayout()
        clear = QPushButton("Clear")
        clear.clicked.connect(self.clear)
        self.filter = QComboBox()
        self.filter.addItems(["All", "Errors", "Warnings", "Logs & results"])
        self.filter.currentIndexChanged.connect(self.rerender)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter text")
        self.search.textChanged.connect(self.rerender)
        self.preserve = QCheckBox("Preserve log")
        for w in (clear, self.filter):
            bar.addWidget(w)
        bar.addWidget(self.search, 1)
        bar.addWidget(self.preserve)
        self.out = QTextEdit()
        self.out.setReadOnly(True)
        self.out.setFont(mono(int(cfg.get("console.font_size", 10))))
        self.out.document().setMaximumBlockCount(self.max_entries)
        self.out.setStyleSheet("QTextEdit{background:%s;border:1px solid %s;}" % (
            cfg.get("theme.console.background", "#1b1c1f"), cfg.get("theme.console.border", "#333")))
        self.input = ConsoleInput(int(cfg.get("console.font_size", 10)),
                                  int(cfg.get("console.input_height", 60)))
        self.input.submitted.connect(self.run_requested.emit)
        lay.addLayout(bar)
        lay.addWidget(self.out, 1)
        lay.addWidget(self.input)

    def _visible(self, e):
        lvl, text, _ = e
        f = self.filter.currentIndex()
        if f == 1 and lvl not in ("error", "err"):
            return False
        if f == 2 and lvl != "warn":
            return False
        if f == 3 and lvl not in ("log", "info", "in", "out"):
            return False
        s = self.search.text().lower()
        return not s or s in text.lower()

    def _html(self, e):
        lvl, text, src = e
        bg = f"background:{self.bgs[lvl]};" if lvl in self.bgs else ""
        s = (f'<div style="white-space:pre-wrap;color:{self.colors.get(lvl, "#ddd")};'
             f'{bg}">{self.PRE.get(lvl, "")}{_html.escape(text)}')
        if src:
            s += f' <span style="color:{self.src_color}">{_html.escape(src)}</span>'
        return s + "</div>"

    def add(self, lvl, text, src=""):
        e = (lvl, text, src)
        self.entries.append(e)
        if len(self.entries) > self.max_entries:
            del self.entries[:self.drop]
        if self._visible(e):
            self.out.append(self._html(e))

    def add_qt(self, level, message, line, source):
        lvl = {0: "log", 1: "warn", 2: "error"}.get(level, "log")
        src = ""
        if lvl != "log" and source:
            src = f"{os.path.basename(source) or source}:{line}"
        self.add(lvl, message, src)

    def rerender(self):
        self.out.clear()
        for e in self.entries:
            if self._visible(e):
                self.out.append(self._html(e))

    def clear(self):
        self.entries.clear()
        self.out.clear()
