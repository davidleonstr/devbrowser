import datetime
import shlex
import shutil
import threading
from pathlib import Path
from urllib.parse import urlsplit

from PyQt6.QtCore import QByteArray, QEvent, QObject, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QDesktopServices, QKeySequence
from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QFileDialog,
                             QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMenu,
                             QPlainTextEdit, QPushButton, QSpinBox, QSplitter, QTableWidget,
                             QTableWidgetItem, QTabWidget, QToolBar, QTreeWidget, QTreeWidgetItem,
                             QVBoxLayout, QWidget)

from dbrowser.constants.proxy import RULE_TARGETS
from dbrowser.proxy import runtime
from dbrowser.proxy.http import display_text, hget
from dbrowser.utils.transformers import text2bin, bin2text
from dbrowser.utils.fonts import mono
from dbrowser.utils.formatters import human, rn2n
from dbrowser.utils.types import cb64, cint

SORT = Qt.ItemDataRole.UserRole + 1
FID = Qt.ItemDataRole.UserRole
HELD = ("held-req", "held-resp")

def curl(fl):
    parts = ["curl", "-i", "-X", fl.method, shlex.quote(fl.url)]
    for k, v in fl.req_headers:
        if k.lower() not in ("host", "content-length"):
            parts += ["-H", shlex.quote("%s: %s" % (k, v))]
    if hget(fl.req_headers, "accept-encoding"):
        parts.append("--compressed")
    if fl.req_body:
        try:
            parts += ["--data-binary", shlex.quote(fl.req_body.decode("utf-8"))]
        except UnicodeDecodeError:
            pass
    return " ".join(parts)

class Row(QTreeWidgetItem):
    """Tree row that sorts numerically where a SORT value is set."""

    def __lt__(self, other):
        tw = self.treeWidget()
        c = tw.sortColumn() if tw else 0
        a, b = self.data(c, SORT), other.data(c, SORT)
        if a is not None and b is not None:
            return a < b
        return self.text(c).lower() < other.text(c).lower()

class Bridge(QObject):
    """Moves proxy-thread events to the GUI thread (queued automatically)."""
    event = pyqtSignal(str, int)

    def push(self, kind, fl):
        self.event.emit(kind, fl.id)

# =========================================================================== Intercept tab
class Entry:
    def __init__(self, fl, stage, raw):
        self.fid, self.stage = fl.id, stage
        text, self.enc = bin2text(raw)
        self.orig = rn2n(text)
        self.text = self.orig
        self.target = "%s://%s:%d" % (fl.scheme, fl.host, fl.port)

class InterceptTab(QWidget):
    def __init__(self, ui):
        super().__init__()
        self.ui, self.core = ui, ui.core
        self.entries, self.items, self.cur = {}, {}, None
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)

        bar = QHBoxLayout()
        self.state = QLabel()
        self.fwd = QPushButton("Forward")
        self.drop = QPushButton("Drop")
        self.fwd_all = QPushButton("Forward all")
        self.to_rep = QPushButton("Send to Repeater")
        self.resp_chk = QCheckBox("Intercept responses")
        self.resp_chk.setChecked(bool(self.core.s.get("intercept_responses")))
        self.resp_chk.toggled.connect(lambda v: ui.setting("intercept_responses", bool(v)))
        for w in (self.fwd, self.drop, self.fwd_all, self.to_rep):
            bar.addWidget(w)
        bar.addSpacing(12)
        bar.addWidget(self.resp_chk)
        bar.addStretch(1)
        bar.addWidget(self.state)
        root.addLayout(bar)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["#", "Stage", "Method", "URL"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.header().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        self.info = QLabel("Nothing is held. Turn Intercept on and browse.")
        self.editor = QPlainTextEdit()
        self.editor.setFont(mono(10))
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        rl.addWidget(self.info)
        rl.addWidget(self.editor, 1)
        split.addWidget(self.tree)
        split.addWidget(right)
        split.setSizes([360, 760])
        self.split = split
        root.addWidget(split, 1)

        self.tree.currentItemChanged.connect(self._changed)
        self.fwd.clicked.connect(lambda: self._act("forward"))
        self.drop.clicked.connect(lambda: self._act("drop"))
        self.fwd_all.clicked.connect(self._forward_all)
        self.to_rep.clicked.connect(self._to_repeater)
        ui.act_int.toggled.connect(lambda _=False: self.refresh_state())
        self.refresh_state()

    def refresh_state(self):
        on = self.ui.act_int.isChecked()
        self.state.setText("Intercept is <b style='color:%s'>%s</b> · %d held" % (
            "#f85149" if on else "#8b8f96", "ON" if on else "OFF", len(self.entries)))
        has = self.cur is not None
        for b in (self.fwd, self.drop, self.to_rep):
            b.setEnabled(has)
        self.fwd_all.setEnabled(bool(self.entries))
        self.editor.setEnabled(has)

    # ---- queue
    def sync(self, fid):
        fl = self.core.flows.get(fid)
        held = fl is not None and fl.state in HELD
        if held:
            stage = "request" if fl.state == "held-req" else "response"
            e = self.entries.get(fid)
            if e is not None and e.stage == stage:
                return
            if e is not None:
                self._remove(fid)
            raw = fl.raw_request() if stage == "request" else fl.raw_response()
            e = Entry(fl, stage, raw)
            self.entries[fid] = e
            it = Row(self.tree)
            it.setData(0, FID, fid)
            for c, v in enumerate((str(fid), stage, fl.method, fl.url)):
                it.setText(c, v)
            it.setData(0, SORT, fid)
            self.items[fid] = it
            if self.tree.currentItem() is None:
                self.tree.setCurrentItem(it)
        elif fid in self.entries:
            self._remove(fid)
        self.refresh_state()

    def _remove(self, fid):
        self.entries.pop(fid, None)
        it = self.items.pop(fid, None)
        if it is not None:
            if self.tree.currentItem() is it:
                self.cur = None
            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(it))
        if self.tree.currentItem() is None:
            self.cur = None
            self.editor.clear()
            self.info.setText("Nothing is held. Turn Intercept on and browse.")
        self.refresh_state()

    def _changed(self, cur, prev):
        if prev is not None and self.cur is not None:
            e = self.entries.get(prev.data(0, FID))
            if e is not None:
                e.text = self.editor.toPlainText()
        if cur is None:
            self.cur = None
            self.refresh_state()
            return
        e = self.entries.get(cur.data(0, FID))
        if e is None:
            return
        self.cur = e
        self.editor.setPlainText(e.text)
        self.info.setText("%s · %s  (editing the target host is done in Repeater)" % (e.stage.upper(), e.target))
        self.refresh_state()

    def _raw_for(self, e):
        text = self.editor.toPlainText() if e is self.cur else e.text
        return None if text == e.orig else text2bin(text, e.enc)

    def _act(self, action):
        e = self.cur
        if e is None:
            return
        raw = self._raw_for(e) if action == "forward" else None
        self.core.release(e.fid, action, raw)
        self._remove(e.fid)

    def _forward_all(self):
        self.core.release_all("forward")
        for fid in list(self.entries):
            self._remove(fid)

    def _to_repeater(self):
        e = self.cur
        if e is not None:
            text = self.editor.toPlainText()
            self.ui.window().send_to_repeater(e.target, text, e.enc)

    def on_closed_queue(self):
        for fid in list(self.entries):
            self._remove(fid)

# =========================================================================== History tab
class HistoryTab(QWidget):
    COLS = ["#", "Time", "Method", "Host", "Path", "Status", "Length", "ms", "MIME", "State"]

    def __init__(self, ui, window):
        super().__init__()
        self.ui, self.core, self.win = ui, ui.core, window
        st = ui.cfg.get("theme.status", {}) or {}
        self.c_good, self.c_warn, self.c_bad = (QColor(st.get("good", "#3fb950")), QColor(st.get("warn", "#d29922")),
                                                QColor(st.get("bad", "#f85149")))
        self.items = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        bar = QHBoxLayout()
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter by URL / method / status / MIME")
        self.scope_chk = QCheckBox("In scope only")
        self.static_chk = QCheckBox("Hide static")
        self.count = QLabel("0 requests")
        clear = QPushButton("Clear")
        bar.addWidget(self.filter, 1)
        bar.addWidget(self.scope_chk)
        bar.addWidget(self.static_chk)
        bar.addWidget(self.count)
        bar.addWidget(clear)
        root.addLayout(bar)

        self.vsplit = QSplitter(Qt.Orientation.Vertical)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(self.COLS)
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        h = self.tree.header()
        h.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        for i in (0, 1, 2, 5, 6, 7, 9):
            h.setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        self.hsplit = QSplitter(Qt.Orientation.Horizontal)
        self.req_view, self.resp_view = QPlainTextEdit(), QPlainTextEdit()
        for title, v in (("Request", self.req_view), ("Response", self.resp_view)):
            v.setReadOnly(True)
            v.setFont(mono(10))
            v.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            box = QGroupBox(title)
            bl = QVBoxLayout(box)
            bl.setContentsMargins(4, 4, 4, 4)
            bl.addWidget(v)
            self.hsplit.addWidget(box)
        self.vsplit.addWidget(self.tree)
        self.vsplit.addWidget(self.hsplit)
        self.vsplit.setSizes([300, 320])
        root.addWidget(self.vsplit, 1)

        self.filter.textChanged.connect(self.refilter)
        self.scope_chk.toggled.connect(self.refilter)
        self.static_chk.toggled.connect(self.refilter)
        clear.clicked.connect(self.clear)
        self.tree.currentItemChanged.connect(lambda *_: self.show_current())
        self.tree.itemDoubleClicked.connect(lambda *_: self._repeat())
        self.tree.customContextMenuRequested.connect(self._menu)
        for fl in self.core.snapshot():
            self.upsert(fl.id)

    # ---- rows
    def _visible(self, fl):
        if self.scope_chk.isChecked() and not self.core.in_scope(fl):
            return False
        if self.static_chk.isChecked() and self.core.is_static(fl):
            return False
        s = self.filter.text().strip().lower()
        if s:
            return s in ("%s %s %s %s" % (fl.method, fl.url, fl.status, fl.mime)).lower()
        return True

    def _fill(self, it, fl):
        vals = [str(fl.id), datetime.datetime.fromtimestamp(fl.t).strftime("%H:%M:%S"), fl.method, fl.host,
                fl.target or "(tunnel)", str(fl.status) if fl.status else "",
                human(len(fl.resp_body)) if fl.resp_body else "", str(fl.ms) if fl.ms else "", fl.mime,
                {"held-req": "HELD request", "held-resp": "HELD response", "tunnel": "tunnel",
                 "error": "error", "dropped": "dropped"}.get(fl.state, fl.note or "")]
        for c, v in enumerate(vals):
            it.setText(c, v)
        it.setData(0, SORT, fl.id)
        it.setData(1, SORT, fl.t)
        it.setData(5, SORT, fl.status)
        it.setData(6, SORT, len(fl.resp_body))
        it.setData(7, SORT, fl.ms)
        col = (self.c_bad if fl.state in ("error", "dropped") or fl.status >= 400 else
               self.c_warn if fl.state in HELD or 300 <= fl.status < 400 else None)
        for c in range(len(vals)):
            it.setForeground(c, col or QApplication.palette().text())
        it.setHidden(not self._visible(fl))

    def upsert(self, fid):
        fl = self.core.flows.get(fid)
        if fl is None:
            return
        it = self.items.get(fid)
        if it is None:
            it = Row(self.tree)
            it.setData(0, FID, fid)
            self.items[fid] = it
            self._trim()
        self._fill(it, fl)
        cur = self.tree.currentItem()
        if cur is not None and cur.data(0, FID) == fid:
            self.show_current()
        self.count.setText("%d requests" % len(self.items))

    def _trim(self):
        keep = int(self.core.s.get("max_history", 2000))
        while len(self.items) > keep:
            fid = min(self.items)
            it = self.items.pop(fid)
            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(it))

    def refilter(self, *_):
        for fid, it in self.items.items():
            fl = self.core.flows.get(fid)
            if fl is not None:
                it.setHidden(not self._visible(fl))

    def clear(self):
        self.core.clear()
        self.tree.clear()
        self.items.clear()
        self.req_view.clear()
        self.resp_view.clear()
        self.count.setText("0 requests")
        for fl in self.core.snapshot():              # held flows survive a clear
            self.upsert(fl.id)

    def _selected_flows(self):
        out = []
        for it in self.tree.selectedItems():
            fl = self.core.flows.get(it.data(0, FID))
            if fl is not None:
                out.append(fl)
        return out

    def show_current(self):
        it = self.tree.currentItem()
        fl = self.core.flows.get(it.data(0, FID)) if it is not None else None
        if fl is None:
            return
        self.req_view.setPlainText(display_text(fl.raw_request()) if fl.method != "CONNECT" else
                                   "CONNECT %s:%d\n(HTTPS tunnel, not decrypted)" % (fl.host, fl.port))
        if fl.status:
            note = "\n\n[body larger than the stored limit: not shown]" if fl.truncated else ""
            self.resp_view.setPlainText(display_text(fl.raw_response()) + note)
        else:
            self.resp_view.setPlainText(fl.error or ("(%s)" % fl.state))

    # ---- actions
    def _repeat(self):
        fls = self._selected_flows()
        if fls and fls[0].method != "CONNECT":
            fl = fls[0]
            text, enc = bin2text(fl.raw_request())
            self.win.send_to_repeater("%s://%s:%d" % (fl.scheme, fl.host, fl.port), text, enc)

    def _menu(self, pos):
        fls = self._selected_flows()
        if not fls:
            return
        m = QMenu(self)
        a_rep = m.addAction("Send to Repeater")
        a_url = m.addAction("Copy URL")
        a_curl = m.addAction("Copy as cURL")
        a_scope = m.addAction("Add host to scope")
        m.addSeparator()
        a_del = m.addAction("Remove from list")
        r = m.exec(self.tree.viewport().mapToGlobal(pos))
        cb = QApplication.clipboard()
        if r is a_rep:
            self._repeat()
        elif r is a_url:
            cb.setText("\n".join(f.url for f in fls))
        elif r is a_curl:
            cb.setText("\n".join(curl(f) for f in fls))
        elif r is a_scope:
            for f in fls:
                self.win.add_scope(r"^%s://%s(:\d+)?/" % (f.scheme, f.host.replace(".", r"\.")))
        elif r is a_del:
            for f in fls:
                it = self.items.pop(f.id, None)
                if it is not None:
                    self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(it))
                if f.id not in self.core.held:
                    self.core.flows.pop(f.id, None)
            self.count.setText("%d requests" % len(self.items))

# =========================================================================== Repeater
class RepeaterPane(QWidget):
    done = pyqtSignal(object)
    changed = pyqtSignal()

    def __init__(self, core, target="", text="", enc="utf-8"):
        super().__init__()
        self.core = core
        self.enc = enc
        self.orig = rn2n(text)
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        bar = QHBoxLayout()
        self.target = QLineEdit(target)
        self.target.setPlaceholderText("https://host:443")
        self.send_btn = QPushButton("Send")
        self.send_btn.setMinimumWidth(90)
        self.status = QLabel("")
        bar.addWidget(QLabel("Target"))
        bar.addWidget(self.target, 1)
        bar.addWidget(self.send_btn)
        bar.addWidget(self.status)
        root.addLayout(bar)
        split = QSplitter(Qt.Orientation.Horizontal)
        self.req = QPlainTextEdit()
        self.resp = QPlainTextEdit()
        self.resp.setReadOnly(True)
        for title, v in (("Request", self.req), ("Response", self.resp)):
            v.setFont(mono(10))
            v.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            box = QGroupBox(title)
            bl = QVBoxLayout(box)
            bl.setContentsMargins(4, 4, 4, 4)
            bl.addWidget(v)
            split.addWidget(box)
        self.split = split
        root.addWidget(split, 1)
        self.req.setPlainText(self.orig)
        self.send_btn.clicked.connect(self.send)
        self.done.connect(self._done)
        self.req.textChanged.connect(self.changed.emit)
        self.target.textChanged.connect(self.changed.emit)

    def _parse_target(self):
        t = self.target.text().strip()
        if "://" not in t:
            t = "https://" + t
        u = urlsplit(t)
        if not u.hostname:
            raise ValueError("Enter a target like https://example.com")
        scheme = u.scheme.lower()
        return scheme, u.hostname, u.port or (443 if scheme == "https" else 80)

    def send(self):
        try:
            scheme, host, port = self._parse_target()
        except ValueError as e:
            self.status.setText(str(e))
            return
        text = self.req.toPlainText()
        raw = text2bin(text, self.enc)
        self.send_btn.setEnabled(False)
        self.status.setText("Sending…")

        def run():
            self.done.emit(self.core.send_raw(scheme, host, port, raw))

        threading.Thread(target=run, daemon=True, name="repeater").start()

    def _done(self, r):
        self.send_btn.setEnabled(True)
        if r["error"]:
            self.resp.setPlainText(r["error"])
            self.status.setText("Error · %d ms" % r["ms"])
            return
        self.resp.setPlainText(display_text(r["raw"], 1000000))
        self.status.setText("%d · %d ms · %s%s" % (r["status"], r["ms"], human(len(r["raw"])),
                                                   " · decoded" if r["decoded"] else ""))

    def state(self):
        return {"target": self.target.text(), "request": self.req.toPlainText(), "enc": self.enc}

class RepeaterTab(QWidget):
    changed = pyqtSignal()

    def __init__(self, ui):
        super().__init__()
        self.ui, self.core = ui, ui.core
        self.n = 0
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.tabCloseRequested.connect(self._close)
        new = QPushButton("＋ New")
        new.clicked.connect(lambda: self.add("", "GET / HTTP/1.1\nHost: example.com\n\n"))
        self.tabs.setCornerWidget(new)
        root.addWidget(self.tabs)
        for s in ui.prefs.get("proxy_repeater", []) or []:
            if isinstance(s, dict):
                self.add(str(s.get("target", "")), str(s.get("request", "")), str(s.get("enc", "utf-8")), False)
        if not self.tabs.count():
            self.add("", "GET / HTTP/1.1\nHost: example.com\n\n", "utf-8", False)

    def add(self, target, text, enc="utf-8", focus=True):
        self.n += 1
        p = RepeaterPane(self.core, target, text, enc)
        p.changed.connect(self.changed.emit)
        i = self.tabs.addTab(p, str(self.n))
        if focus:
            self.tabs.setCurrentIndex(i)
        self.changed.emit()
        return p

    def _close(self, i):
        w = self.tabs.widget(i)
        self.tabs.removeTab(i)
        w.deleteLater()
        if not self.tabs.count():
            self.add("", "GET / HTTP/1.1\nHost: example.com\n\n")
        self.changed.emit()

    def states(self):
        return [self.tabs.widget(i).state() for i in range(self.tabs.count())]

# =========================================================================== Options
class RulesTable(QTableWidget):
    changed = pyqtSignal()

    def __init__(self):
        super().__init__(0, 5)
        self._busy = False
        self.setHorizontalHeaderLabels(["On", "Applies to", "Match", "Replace", "Regex"])
        self.verticalHeader().setVisible(False)
        h = self.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.setAlternatingRowColors(True)
        self.itemChanged.connect(self._on_item)
        self.set_rules([])

    def _check(self, on):
        it = QTableWidgetItem()
        it.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
        it.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        return it

    def _add(self, on=True, target=RULE_TARGETS[0], match="", repl="", rx=False):
        r = self.rowCount()
        self.insertRow(r)
        self.setItem(r, 0, self._check(on))
        combo = QComboBox()
        combo.addItems(RULE_TARGETS)
        combo.setCurrentIndex(max(combo.findText(target), 0))
        combo.currentIndexChanged.connect(lambda *_: self._emit())
        self.setCellWidget(r, 1, combo)
        self.setItem(r, 2, QTableWidgetItem(match))
        self.setItem(r, 3, QTableWidgetItem(repl))
        self.setItem(r, 4, self._check(rx))

    def _emit(self):
        if not self._busy:
            self.changed.emit()

    def _on_item(self, _):
        if self._busy:
            return
        last = self.rowCount() - 1
        if last < 0 or self.item(last, 2).text():
            self._busy = True
            self._add()
            self._busy = False
        self.changed.emit()

    def set_rules(self, rules):
        self._busy = True
        self.setRowCount(0)
        for r in rules or []:
            if isinstance(r, dict):
                self._add(bool(r.get("enabled", True)), str(r.get("target", RULE_TARGETS[0])),
                          str(r.get("match", "")), str(r.get("replace", "")), bool(r.get("regex", False)))
        self._add()
        self._busy = False

    def rules(self):
        out = []
        for r in range(self.rowCount()):
            m = self.item(r, 2).text()
            if not m:
                continue
            out.append({"enabled": self.item(r, 0).checkState() == Qt.CheckState.Checked,
                        "target": self.cellWidget(r, 1).currentText(), "match": m,
                        "replace": self.item(r, 3).text(),
                        "regex": self.item(r, 4).checkState() == Qt.CheckState.Checked})
        return out

    def keyPressEvent(self, e):
        if (e.key() == Qt.Key.Key_Delete and self.state() != QAbstractItemView.State.EditingState
                and 0 <= self.currentRow() < self.rowCount() - 1):
            self.removeRow(self.currentRow())
            self.changed.emit()
            return
        super().keyPressEvent(e)

class OptionsTab(QWidget):
    def __init__(self, ui):
        super().__init__()
        self.ui, self.core = ui, ui.core
        s = self.core.s
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)

        # listener
        g1 = QGroupBox("Listener (port, HTTPS and localhost need a restart)")
        l1 = QVBoxLayout(g1)
        self.listen = QLabel("Listening on %s:%d — Chromium is configured to use it." % (s.get("host", "127.0.0.1"),
                                                                                       self.core.port))
        row = QHBoxLayout()
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(cint(s.get("port"), 8080))
        self.port.setKeyboardTracking(False)
        self.port.valueChanged.connect(lambda v: ui.setting("port", int(v)))
        row.addWidget(QLabel("Preferred port"))
        row.addWidget(self.port)
        row.addStretch(1)
        self.mitm = QCheckBox("Decrypt HTTPS (MITM)")
        self.mitm.setChecked(bool(s.get("mitm", True)))
        self.mitm.toggled.connect(lambda v: ui.setting("mitm", bool(v)))
        ca = runtime.ca
        if ca is None or not ca.ready:
            why = ca.error if ca is not None else "HTTPS decryption was off when the browser started."
            self.ca_note = QLabel("HTTPS is only tunnelled (not visible). " + why)
            self.ca_note.setStyleSheet("color:#d29922;")
        else:
            self.ca_note = QLabel("HTTPS is decrypted with a local CA. Only certificates signed by it are "
                                  "accepted by this browser; your system trust store is untouched.")
        self.ca_note.setWordWrap(True)
        self.lb = QCheckBox("Also intercept localhost / 127.x")
        self.lb.setChecked(bool(s.get("intercept_localhost", True)))
        self.lb.toggled.connect(lambda v: ui.setting("intercept_localhost", bool(v)))
        brow = QHBoxLayout()
        exp = QPushButton("Export CA certificate…")
        exp.setEnabled(bool(ca and ca.ready))
        exp.clicked.connect(ui.export_ca)
        opn = QPushButton("Open certificate folder")
        opn.setEnabled(bool(ca and ca.ready))
        opn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(ca.dir))))
        brow.addWidget(exp)
        brow.addWidget(opn)
        brow.addStretch(1)
        for w in (self.listen,):
            l1.addWidget(w)
        l1.addLayout(row)
        l1.addWidget(self.mitm)
        l1.addWidget(self.lb)
        l1.addWidget(self.ca_note)
        l1.addLayout(brow)
        root.addWidget(g1)

        # interception
        g2 = QGroupBox("Interception")
        l2 = QVBoxLayout(g2)
        for key, text in (("scope_only", "Only hold requests that are in scope"),
                          ("skip_static", "Never hold static files (images, CSS, fonts…)"),
                          ("auto_content_length", "Update Content-Length automatically after edits"),
                          ("verify_upstream", "Verify the real server's TLS certificate"),
                          ("open_on_hold", "Open this window when something is held")):
            c = QCheckBox(text)
            c.setChecked(bool(s.get(key, True)))
            c.toggled.connect(lambda v, k=key: ui.setting(k, bool(v)))
            l2.addWidget(c)
        root.addWidget(g2)

        # scope + rules
        low = QSplitter(Qt.Orientation.Horizontal)
        g3 = QGroupBox("Scope (one regular expression per line, tested against the full URL; empty = everything)")
        l3 = QVBoxLayout(g3)
        self.scope = QPlainTextEdit()
        self.scope.setFont(mono(10))
        self.scope.setPlainText("\n".join(s.get("scope") or []))
        self.scope.setPlaceholderText(r"^https://example\.com/")
        self.scope.textChanged.connect(lambda: ui.setting(
            "scope", [x.strip() for x in self.scope.toPlainText().splitlines() if x.strip()]))
        l3.addWidget(self.scope)
        g4 = QGroupBox("Match and replace (applied automatically; Delete removes a row)")
        l4 = QVBoxLayout(g4)
        self.rules = RulesTable()
        self.rules.set_rules(s.get("rules"))
        self.rules.changed.connect(lambda: ui.setting("rules", self.rules.rules()))
        l4.addWidget(self.rules)
        low.addWidget(g3)
        low.addWidget(g4)
        low.setSizes([380, 740])
        self.low = low
        root.addWidget(low, 1)

    def add_scope(self, pattern):
        t = self.scope.toPlainText().rstrip()
        if pattern not in t.splitlines():
            self.scope.setPlainText((t + "\n" if t else "") + pattern)

# =========================================================================== window
class ProxyWindow(QMainWindow):
    closed = pyqtSignal()

    def __init__(self, ui, cfg, prefs):
        super().__init__()
        self.ui, self.cfg, self.prefs, self.core = ui, cfg, prefs, ui.core
        self.setWindowTitle("Proxy — DevBrowser")

        tb = QToolBar("Proxy")
        tb.setObjectName("tb_proxy")
        tb.setMovable(False)
        self.addToolBar(tb)
        tb.addAction(ui.act_int)
        tb.addSeparator()
        tb.addWidget(QLabel("  Listening on %s:%d  " % (self.core.s.get("host", "127.0.0.1"), self.core.port)))

        self.tabs = QTabWidget()
        self.intercept = InterceptTab(ui)
        self.history = HistoryTab(ui, self)
        self.repeater = RepeaterTab(ui)
        self.options = OptionsTab(ui)
        for w, name in ((self.intercept, "Intercept"), (self.history, "HTTP history"),
                        (self.repeater, "Repeater"), (self.options, "Options")):
            self.tabs.addTab(w, name)
        self.setCentralWidget(self.tabs)

        self.repeater.changed.connect(self._save_repeater_later)
        self._rt = QTimer(self)
        self._rt.setSingleShot(True)
        self._rt.setInterval(800)
        self._rt.timeout.connect(self._save_repeater)
        self.tabs.currentChanged.connect(lambda i: ui.remember("proxy_tab", i))

        for fl in self.core.snapshot():
            self.intercept.sync(fl.id)
        self._restore()

    def _restore(self):
        p = self.prefs
        geom = p.get("proxy_geometry")
        if geom:
            self.restoreGeometry(QByteArray.fromBase64(geom.encode()))
        else:
            self.resize(1180, 780)
        for key, sp in (("proxy_split_hist_v", self.history.vsplit), ("proxy_split_hist_h", self.history.hsplit),
                        ("proxy_split_int", self.intercept.split), ("proxy_split_opt", self.options.low)):
            s = p.get(key)
            if s:
                sp.restoreState(QByteArray.fromBase64(s.encode()))
        i = cint(p.get("proxy_tab"), 0)
        if 0 <= i < self.tabs.count():
            self.tabs.setCurrentIndex(i)

    # ---- called by the UI / tabs
    def on_event(self, kind, fid):
        self.history.upsert(fid)
        self.intercept.sync(fid)

    def send_to_repeater(self, target, text, enc="utf-8"):
        self.repeater.add(target, text, enc)
        self.tabs.setCurrentWidget(self.repeater)

    def add_scope(self, pattern):
        self.options.add_scope(pattern)

    def _save_repeater_later(self):
        self._rt.start()

    def _save_repeater(self):
        self.ui.remember("proxy_repeater", self.repeater.states())

    def closeEvent(self, e):
        p = self.prefs
        p.set("proxy_geometry", cb64(self.saveGeometry()))
        for key, sp in (("proxy_split_hist_v", self.history.vsplit), ("proxy_split_hist_h", self.history.hsplit),
                        ("proxy_split_int", self.intercept.split), ("proxy_split_opt", self.options.low)):
            p.set(key, cb64(sp.saveState()))
        p.set("proxy_repeater", self.repeater.states())
        p.save()
        self.closed.emit()
        super().closeEvent(e)

# =========================================================================== main-window glue
class ProxyUI(QObject):
    """Intercept switch (like the Record button), Tools menu entry, status indicator, lazy window."""

    def __init__(self, win, core):
        super().__init__(win)
        self.win, self.core = win, core
        self.cfg, self.prefs = win.cfg, win.prefs
        self._win = None
        self._closing_app = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.prefs.save)

        self.bridge = Bridge(self)
        self.bridge.event.connect(self._on_event)
        core.hook = self.bridge.push

        self.act_int = QAction("⚡ Intercept: OFF", win) # Cool emoji
        self.act_int.setCheckable(True)
        self.act_int.setShortcut(QKeySequence("F8"))
        self.act_int.setToolTip("Hold requests until you forward or drop them (F8). Open Tools > Proxy to edit them.")
        self.act_int.setChecked(bool(core.s.get("intercept", False)))
        self.act_int.toggled.connect(self.set_intercept)
        self._sync_text()

        self.act_win = QAction("Proxy", win)
        self.act_win.setShortcut(QKeySequence("Ctrl+Shift+B"))
        self.act_win.setToolTip("Open the Intercept / History / Repeater window")
        self.act_win.triggered.connect(lambda _=False: self.show_window())

        menu = self._tools_menu()
        menu.addSeparator()
        menu.addAction(self.act_int)
        menu.addAction(self.act_win)
        from PyQt6.QtWidgets import QToolBar
        tb = win.findChild(QToolBar, "tb_tools")
        if tb is not None:
            tb.addSeparator()
            tb.addAction(self.act_int)
            tb.addAction("◈ Proxy").triggered.connect(lambda _=False: self.show_window())

        self.lbl = QLabel()
        self.lbl.setStyleSheet("color:#f85149;font-weight:600;")
        win.statusBar().addPermanentWidget(self.lbl)
        win.installEventFilter(self)
        self._sync_label()
        if self.prefs.get("proxy_open", False):
            QTimer.singleShot(0, self.show_window)

    def _tools_menu(self):
        for a in self.win.menuBar().actions():
            if a.menu() is not None and a.text().replace("&", "") == "Tools":
                return a.menu()
        return self.win.menuBar().addMenu("&Tools")

    # ---- settings shared by the window
    def remember(self, key, value):
        self.prefs.set(key, value)
        self._timer.start()

    def setting(self, key, value):
        self.core.s[key] = value
        self.remember("proxy_" + key, value)

    def window(self):
        return self._win

    # ---- intercept switch
    def _sync_text(self):
        on = self.act_int.isChecked()
        self.act_int.setText("■ Intercept: ON" if on else "⚡ Intercept: OFF") # Yes, cool emoji

    def set_intercept(self, on):
        self.core.s["intercept"] = bool(on)
        self._sync_text()
        if not on:
            self.core.release_all("forward")        # never leave the page hanging
        self._sync_label()

    def _sync_label(self):
        n = len(self.core.held)
        if self.act_int.isChecked() or n:
            self.lbl.setText("⚡ INTERCEPT %s · %d held   " % ("ON" if self.act_int.isChecked() else "OFF", n))
        else:
            self.lbl.setText("")

    def _on_event(self, kind, fid):
        self._sync_label()
        if kind == "hold" and self.core.s.get("open_on_hold", True) and (self._win is None or not self._win.isVisible()):
            self.show_window()
            self._win.tabs.setCurrentWidget(self._win.intercept)
        if self._win is not None:
            self._win.on_event(kind, fid)
            if kind == "hold":
                QApplication.alert(self._win)

    # ---- window
    def show_window(self):
        if self._win is None:
            self._win = ProxyWindow(self, self.cfg, self.prefs)
            self._win.closed.connect(self._on_closed)
        self.remember("proxy_open", True)
        self._win.show()
        self._win.raise_()
        self._win.activateWindow()

    def _on_closed(self):
        if not self._closing_app:
            self.remember("proxy_open", False)

    def export_ca(self):
        ca = runtime.ca
        if ca is None or not ca.ready:
            return
        start = self.prefs.get("proxy_export_dir") or str(Path.home())
        path, _ = QFileDialog.getSaveFileName(self._win or self.win, "Export CA certificate",
                                              str(Path(start) / "devbrowser-proxy-ca.pem"),
                                              "PEM certificate (*.pem *.crt)")
        if path:
            try:
                shutil.copyfile(ca.ca_cert_path, path)
                self.remember("proxy_export_dir", str(Path(path).parent))
                self.win.statusBar().showMessage("Saved %s" % path, 5000)
            except OSError as e:
                self.win.statusBar().showMessage("Could not save: %s" % e, 8000)

    def eventFilter(self, obj, ev):
        if obj is self.win and ev.type() == QEvent.Type.Close:
            self._closing_app = True
            self.prefs.set("proxy_open", bool(self._win is not None and self._win.isVisible()))
            self.core.stop()
            if self._win is not None:
                self._win.close()
        return super().eventFilter(obj, ev)

def install_proxy(win):
    """Create the Intercept switch + Proxy window glue on the MainWindow. Returns the ProxyUI (or None)."""
    core = runtime.core
    if core is None:
        return None
    ui = ProxyUI(win, core)
    win.proxy_ui = ui
    return ui