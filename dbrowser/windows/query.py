"""Query window: a small Postman-like HTTP client (opened from Tools > Query)."""
import base64
import json
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urlunsplit

from PyQt6.QtCore import QByteArray, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QKeySequence
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkRequest
from PyQt6.QtCore import QUrl
from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QFileDialog,
                             QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
                             QListWidgetItem, QMainWindow, QPlainTextEdit, QPushButton, QSpinBox,
                             QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout,
                             QWidget)

from dbrowser import __version__
from dbrowser.utils.formatters import human, ms
from dbrowser.utils.fonts import mono
from dbrowser.utils.types import cb64, cint, txt
from dbrowser.constants.query import METHODS, BODY_TYPES, AUTH_TYPES

class KVTable(QTableWidget):
    """Editable key/value rows with an enable checkbox. A blank row is always kept at the end."""
    changed = pyqtSignal()

    def __init__(self, key_label="Key", value_label="Value"):
        super().__init__(0, 3)
        self._busy = False
        self.setHorizontalHeaderLabels(["", key_label, value_label])
        self.verticalHeader().setVisible(False)
        h = self.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.setColumnWidth(0, 28)
        self.setAlternatingRowColors(True)
        self.itemChanged.connect(self._on_item)
        self.set_rows([])

    def _add_row(self, on=True, k="", v=""):
        r = self.rowCount()
        self.insertRow(r)
        chk = QTableWidgetItem()
        chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
        chk.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.setItem(r, 0, chk)
        self.setItem(r, 1, QTableWidgetItem(k))
        self.setItem(r, 2, QTableWidgetItem(v))

    def _on_item(self, _):
        if self._busy:
            return
        last = self.rowCount() - 1
        if last < 0 or self.item(last, 1).text() or self.item(last, 2).text():
            self._busy = True
            self._add_row()
            self._busy = False
        self.changed.emit()

    def set_rows(self, rows):
        self._busy = True
        self.setRowCount(0)
        for r in rows or []:
            try:
                on, k, v = r
                self._add_row(bool(on), str(k), str(v))
            except (TypeError, ValueError):
                continue
        self._add_row()
        self._busy = False

    def rows(self):
        """All non-empty rows as [enabled, key, value] (for saving)."""
        out = []
        for r in range(self.rowCount()):
            k, v = self.item(r, 1).text(), self.item(r, 2).text()
            if k or v:
                out.append([self.item(r, 0).checkState() == Qt.CheckState.Checked, k, v])
        return out

    def pairs(self):
        """Enabled rows with a key, as (key, value) tuples (for sending)."""
        return [(k.strip(), v) for on, k, v in self.rows() if on and k.strip()]

    def keyPressEvent(self, e):
        if (e.key() == Qt.Key.Key_Delete and self.state() != QAbstractItemView.State.EditingState
                and 0 <= self.currentRow() < self.rowCount() - 1):
            self.removeRow(self.currentRow())
            self.changed.emit()
            return
        super().keyPressEvent(e)

class QueryWindow(QMainWindow):
    closed = pyqtSignal()

    def __init__(self, cfg, prefs, parent=None):
        super().__init__(parent)
        self.cfg, self.prefs = cfg, prefs
        self.setWindowTitle("Query — DevBrowser")
        self.nam = QNetworkAccessManager(self)
        self.reply = None
        self.t0 = 0.0
        self.last_body = b""
        self.history = []
        self._loading = False
        st = cfg.get("theme.status", {}) or {}
        self.c_good = st.get("good", "#3fb950")
        self.c_warn = st.get("warn", "#d29922")
        self.c_bad = st.get("bad", "#f85149")

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(self.prefs.save)

        self._build()
        self._wire()
        self._restore()

    # ---------------------------------------------------------------- prefs
    def remember(self, key, value):
        self.prefs.set(key, value)
        self._save_timer.start()

    def _changed(self, *_):
        if not self._loading:
            self.remember("query_state", self.snapshot())

    def snapshot(self):
        """Current request as plain data. Passwords / tokens are never included."""
        basic = self.auth_type.currentIndex() == 2
        return {
            "method": self.method.currentText(),
            "url": self.url.text(),
            "params": self.params.rows(),
            "headers": self.headers.rows(),
            "body_type": self.body_type.currentIndex(),
            "body": self.body.toPlainText(),
            "auth_type": self.auth_type.currentIndex(),
            "auth_user": self.auth_a.text() if basic else "",
            "follow": self.follow.isChecked(),
            "timeout": self.timeout.value(),
        }

    def load(self, s):
        s = s if isinstance(s, dict) else {}
        self._loading = True
        self.method.setCurrentIndex(max(self.method.findText(str(s.get("method", "GET"))), 0))
        self.url.setText(str(s.get("url", "")))
        self.params.set_rows(s.get("params"))
        self.headers.set_rows(s.get("headers"))
        self.body_type.setCurrentIndex(min(max(cint(s.get("body_type"), 0), 0), len(BODY_TYPES) - 1))
        self.body.setPlainText(str(s.get("body", "")))
        self.auth_type.setCurrentIndex(min(max(cint(s.get("auth_type"), 0), 0), len(AUTH_TYPES) - 1))
        self.auth_a.setText(str(s.get("auth_user", "")))
        self.auth_b.clear()
        self.follow.setChecked(bool(s.get("follow", True)))
        self.timeout.setValue(cint(s.get("timeout"), int(self.cfg.get("query.timeout_s", 30))))
        self._loading = False
        self._on_body_type()
        self._on_auth_type()
        self._changed()

    # --------------------------------------------------------------- layout
    def _build(self):
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)

        bar = QHBoxLayout()
        self.method = QComboBox()
        self.method.addItems(METHODS)
        self.url = QLineEdit()
        self.url.setPlaceholderText("https://api.example.com/items")
        self.send_btn = QPushButton("Send")
        self.send_btn.setMinimumWidth(90)
        bar.addWidget(self.method)
        bar.addWidget(self.url, 1)
        bar.addWidget(self.send_btn)
        root.addLayout(bar)

        # ---- request tabs
        self.req_tabs = QTabWidget()
        self.params = KVTable("Param", "Value")
        self.headers = KVTable("Header", "Value")
        self.req_tabs.addTab(self.params, "Params")
        self.req_tabs.addTab(self.headers, "Headers")

        body_page = QWidget()
        bl = QVBoxLayout(body_page)
        bl.setContentsMargins(6, 6, 6, 6)
        self.body_type = QComboBox()
        self.body_type.addItems(BODY_TYPES)
        self.body = QPlainTextEdit()
        self.body.setFont(mono(10))
        bl.addWidget(self.body_type)
        bl.addWidget(self.body, 1)
        self.req_tabs.addTab(body_page, "Body")

        auth_page = QWidget()
        al = QVBoxLayout(auth_page)
        al.setContentsMargins(6, 6, 6, 6)
        self.auth_type = QComboBox()
        self.auth_type.addItems(AUTH_TYPES)
        self.auth_a = QLineEdit()
        self.auth_b = QLineEdit()
        self.auth_b.setEchoMode(QLineEdit.EchoMode.Password)
        note = QLabel("Passwords and tokens are kept in memory only — they are never saved to disk.")
        note.setWordWrap(True)
        for w in (self.auth_type, self.auth_a, self.auth_b, note):
            al.addWidget(w)
        al.addStretch(1)
        self.req_tabs.addTab(auth_page, "Auth")

        opt_page = QWidget()
        ol = QVBoxLayout(opt_page)
        ol.setContentsMargins(6, 6, 6, 6)
        self.follow = QCheckBox("Follow redirects")
        self.follow.setChecked(True)
        row = QHBoxLayout()
        self.timeout = QSpinBox()
        self.timeout.setRange(1, 600)
        self.timeout.setSuffix(" s")
        self.timeout.setValue(int(self.cfg.get("query.timeout_s", 30)))
        row.addWidget(QLabel("Timeout"))
        row.addWidget(self.timeout)
        row.addStretch(1)
        ol.addWidget(self.follow)
        ol.addLayout(row)
        ol.addStretch(1)
        self.req_tabs.addTab(opt_page, "Options")

        # ---- response
        resp = QWidget()
        rl = QVBoxLayout(resp)
        rl.setContentsMargins(0, 4, 0, 0)
        info = QHBoxLayout()
        self.status_lbl = QLabel("No request sent yet")
        self.time_lbl = QLabel("")
        self.size_lbl = QLabel("")
        self.copy_btn = QPushButton("Copy body")
        self.save_btn = QPushButton("Save body")
        info.addWidget(self.status_lbl)
        info.addSpacing(12)
        info.addWidget(self.time_lbl)
        info.addSpacing(12)
        info.addWidget(self.size_lbl)
        info.addStretch(1)
        info.addWidget(self.copy_btn)
        info.addWidget(self.save_btn)
        rl.addLayout(info)
        self.resp_tabs = QTabWidget()
        self.body_view = QPlainTextEdit()
        self.body_view.setReadOnly(True)
        self.body_view.setFont(mono(10))
        self.head_view = QPlainTextEdit()
        self.head_view.setReadOnly(True)
        self.head_view.setFont(mono(10))
        self.resp_tabs.addTab(self.body_view, "Body")
        self.resp_tabs.addTab(self.head_view, "Headers")
        rl.addWidget(self.resp_tabs, 1)

        self.vsplit = QSplitter(Qt.Orientation.Vertical)
        self.vsplit.addWidget(self.req_tabs)
        self.vsplit.addWidget(resp)
        self.vsplit.setSizes([300, 380])

        # ---- history
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(QLabel("History"))
        self.hist_list = QListWidget()
        self.hist_list.setFont(mono(9))
        self.hist_list.setAlternatingRowColors(True)
        self.hist_clear = QPushButton("Clear history")
        ll.addWidget(self.hist_list, 1)
        ll.addWidget(self.hist_clear)

        self.hsplit = QSplitter(Qt.Orientation.Horizontal)
        self.hsplit.addWidget(left)
        self.hsplit.addWidget(self.vsplit)
        self.hsplit.setSizes([220, 880])
        root.addWidget(self.hsplit, 1)
        self.setCentralWidget(central)

        self.send_act = QAction(self)
        self.send_act.setShortcuts([QKeySequence("Ctrl+Return"), QKeySequence("Ctrl+Enter")])
        self.addAction(self.send_act)

    def _wire(self):
        self.send_btn.clicked.connect(self.toggle_send)
        self.url.returnPressed.connect(self.toggle_send)
        self.send_act.triggered.connect(self.toggle_send)
        self.copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(self.body_view.toPlainText()))
        self.save_btn.clicked.connect(self.save_body)
        self.hist_list.itemDoubleClicked.connect(lambda it: self.load(self.history[self.hist_list.row(it)]))
        self.hist_clear.clicked.connect(self.clear_history)
        self.body_type.currentIndexChanged.connect(self._on_body_type)
        self.auth_type.currentIndexChanged.connect(self._on_auth_type)

        self.method.currentIndexChanged.connect(self._changed)
        self.url.textChanged.connect(self._changed)
        self.params.changed.connect(self._changed)
        self.headers.changed.connect(self._changed)
        self.body.textChanged.connect(self._changed)
        self.body_type.currentIndexChanged.connect(self._changed)
        self.auth_type.currentIndexChanged.connect(self._changed)
        self.auth_a.textChanged.connect(self._changed)
        self.follow.toggled.connect(self._changed)
        self.timeout.valueChanged.connect(self._changed)
        self.req_tabs.currentChanged.connect(lambda i: self.remember("query_req_tab", i))
        self.resp_tabs.currentChanged.connect(lambda i: self.remember("query_resp_tab", i))

    def _restore(self):
        p = self.prefs
        geom = p.get("query_geometry")
        if geom:
            self.restoreGeometry(QByteArray.fromBase64(geom.encode()))
        else:
            self.resize(int(self.cfg.get("query.width", 1100)), int(self.cfg.get("query.height", 760)))
        for key, sp in (("query_split_h", self.hsplit), ("query_split_v", self.vsplit)):
            s = p.get(key)
            if s:
                sp.restoreState(QByteArray.fromBase64(s.encode()))
        for key, tabs in (("query_req_tab", self.req_tabs), ("query_resp_tab", self.resp_tabs)):
            i = cint(p.get(key), 0)
            if 0 <= i < tabs.count():
                tabs.setCurrentIndex(i)
        hist = p.get("query_history", [])
        self.history = [h for h in hist if isinstance(h, dict)] if isinstance(hist, list) else []
        self._refresh_history()
        self.load(p.get("query_state"))

    # --------------------------------------------------------------- slots
    def _on_body_type(self, *_):
        i = self.body_type.currentIndex()
        self.body.setEnabled(i > 0)
        self.body.setPlaceholderText({
            0: "This request has no body.",
            1: '{\n  "name": "value"\n}',
            2: "Plain text body",
            3: "name=Ada\nlang=python",
        }[i])

    def _on_auth_type(self, *_):
        i = self.auth_type.currentIndex()
        self.auth_a.setVisible(i > 0)
        self.auth_b.setVisible(i == 2)
        self.auth_a.setPlaceholderText("Token" if i == 1 else "Username")
        self.auth_b.setPlaceholderText("Password")

    def _status(self, text, color=None):
        self.status_lbl.setText(text)
        self.status_lbl.setStyleSheet(f"color:{color};font-weight:600;" if color else "")

    # ------------------------------------------------------------- sending
    def toggle_send(self):
        if self.reply is not None:
            r, self.reply = self.reply, None
            r.abort()
            self.send_btn.setText("Send")
            self._status("Cancelled", self.c_warn)
        else:
            self.send()

    def _build_request(self):
        raw = self.url.text().strip()
        if not raw:
            raise ValueError("Enter a URL first.")
        if "://" not in raw:
            prefixes = tuple(self.cfg.get("local_host_prefixes", ["localhost"]))
            scheme = "http" if raw.split("/")[0].startswith(prefixes) else "https"
            raw = f"{scheme}://{raw}"
        params = self.params.pairs()
        if params:
            sp = urlsplit(raw)
            q = sp.query + ("&" if sp.query else "") + urlencode(params)
            raw = urlunsplit((sp.scheme, sp.netloc, sp.path, q, sp.fragment))
        url = QUrl(raw)
        if not url.isValid() or not url.host():
            raise ValueError(f"Invalid URL: {raw}")

        headers = self.headers.pairs()
        have = {k.lower() for k, _ in headers}

        bt = self.body_type.currentIndex()
        text = self.body.toPlainText()
        data, ctype = QByteArray(), None
        if bt == 1:
            if text.strip():
                try:
                    json.loads(text)
                except ValueError as ex:
                    raise ValueError(f"Body is not valid JSON: {ex}")
            data, ctype = QByteArray(text.encode("utf-8")), "application/json"
        elif bt == 2:
            data, ctype = QByteArray(text.encode("utf-8")), "text/plain; charset=utf-8"
        elif bt == 3:
            pairs = []
            for line in text.splitlines():
                if line.strip():
                    k, _, v = line.partition("=")
                    pairs.append((k.strip(), v.strip()))
            data = QByteArray(urlencode(pairs).encode("ascii"))
            ctype = "application/x-www-form-urlencoded"
        if ctype and "content-type" not in have:
            headers.append(("Content-Type", ctype))

        at = self.auth_type.currentIndex()
        if at and "authorization" not in have:
            if at == 1 and self.auth_a.text().strip():
                headers.append(("Authorization", "Bearer " + self.auth_a.text().strip()))
            elif at == 2:
                cred = f"{self.auth_a.text()}:{self.auth_b.text()}".encode("utf-8")
                headers.append(("Authorization", "Basic " + base64.b64encode(cred).decode()))
        if "user-agent" not in have:
            headers.append(("User-Agent", f"DevBrowser-Query/{__version__}"))
        return self.method.currentText(), url, headers, data

    def send(self):
        try:
            method, url, headers, data = self._build_request()
        except ValueError as ex:
            self._status(str(ex), self.c_bad)
            return
        req = QNetworkRequest(url)
        req.setTransferTimeout(self.timeout.value() * 1000)
        policy = (QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy if self.follow.isChecked()
                  else QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        req.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute, policy)
        for k, v in headers:
            req.setRawHeader(QByteArray(k.encode("utf-8")), QByteArray(v.encode("utf-8")))
        self.t0 = time.perf_counter()
        r = self.nam.sendCustomRequest(req, QByteArray(method.encode("ascii")), data)
        self.reply = r
        r.finished.connect(lambda r=r: self._done(r))
        self.send_btn.setText("Cancel")
        self._status("Sending")
        self.time_lbl.setText("")
        self.size_lbl.setText("")
        self._push_history()

    def _done(self, r):
        if r is not self.reply:          # cancelled / superseded
            r.deleteLater()
            return
        self.reply = None
        self.send_btn.setText("Send")
        dt = (time.perf_counter() - self.t0) * 1000
        code = r.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        reason = txt(r.attribute(QNetworkRequest.Attribute.HttpReasonPhraseAttribute))
        data = bytes(r.readAll())
        hdrs = [(txt(k), txt(v)) for k, v in r.rawHeaderPairs()]
        err_text = r.errorString()
        final_url = r.url().toString()
        r.deleteLater()
        self.time_lbl.setText(ms(dt))
        self.last_body = data

        if code is None:
            self._status("Error", self.c_bad)
            self.body_view.setPlainText(err_text)
            self.head_view.clear()
            self.size_lbl.setText("")
            return

        code = int(code)
        color = self.c_good if code < 300 else (self.c_warn if code < 400 else self.c_bad)
        self._status(f"{code} {reason}".strip(), color)
        self.size_lbl.setText(human(len(data)))
        self.status_lbl.setToolTip(final_url)

        cap = int(self.cfg.get("query.max_display_bytes", 2000000))
        shown = data[:cap]
        if b"\x00" in shown[:2048]:
            text = f"[binary data, {human(len(data))}] — use “Save body” to write it to a file."
        else:
            text = shown.decode("utf-8", "replace")
            if len(data) <= cap and text.lstrip()[:1] in ("{", "["):
                try:
                    text = json.dumps(json.loads(text), indent=2, ensure_ascii=False)
                except ValueError:
                    pass
            if len(data) > cap:
                text += f"\n\n truncated: showing {human(cap)} of {human(len(data))}"
        self.body_view.setPlainText(text)
        self.head_view.setPlainText("\n".join(f"{k}: {v}" for k, v in hdrs))

    def save_body(self):
        if not self.last_body:
            return
        start = self.prefs.get("query_save_dir") or ""
        path, _ = QFileDialog.getSaveFileName(self, "Save response body", str(Path(start) / "response.txt")
                                              if start else "response.txt")
        if path:
            try:
                Path(path).write_bytes(self.last_body)
                self.remember("query_save_dir", str(Path(path).parent))
                self.statusBar().showMessage(f"Saved {path}", 4000)
            except OSError as ex:
                self.statusBar().showMessage(f"Could not save: {ex}", 6000)

    # ------------------------------------------------------------- history
    def _push_history(self):
        s = self.snapshot()
        s["body"] = s["body"][:20000]
        key = (s["method"], s["url"])
        self.history = [h for h in self.history if (h.get("method"), h.get("url")) != key]
        self.history.insert(0, s)
        del self.history[int(self.cfg.get("query.max_history", 30)):]
        self._refresh_history()
        self.remember("query_history", self.history)

    def _refresh_history(self):
        self.hist_list.clear()
        for h in self.history:
            it = QListWidgetItem(f"{str(h.get('method', 'GET')):<7}{h.get('url', '')}")
            it.setToolTip(str(h.get("url", "")))
            self.hist_list.addItem(it)

    def clear_history(self):
        self.history = []
        self._refresh_history()
        self.remember("query_history", [])

    # --------------------------------------------------------------- close
    def closeEvent(self, e):
        if self.reply is not None:
            r, self.reply = self.reply, None
            r.abort()
        p = self.prefs
        p.set("query_geometry", cb64(self.saveGeometry()))
        p.set("query_split_h", cb64(self.hsplit.saveState()))
        p.set("query_split_v", cb64(self.vsplit.saveState()))
        p.set("query_state", self.snapshot())
        p.save()
        self.closed.emit()
        super().closeEvent(e)