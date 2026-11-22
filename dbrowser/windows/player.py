"""Player window (Tools > Recorder / Player): plays back and inspects recordings.

The UI itself is web/html/replay.html + web/js/replayer.js, hosted in a QWebEngineView that uses its
own off-the-record profile (no interceptor, no cookies shared with the main browser). This module
handles the native parts: toolbar, opening / saving files, exports and passing data to the page.
"""
import datetime
import gzip
import json
from pathlib import Path

from PyQt6.QtCore import QByteArray, QUrl
from PyQt6.QtGui import QAction
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QFileDialog, QLabel, QMainWindow, QMessageBox, QToolBar

from dbrowser.paths import html, dirs
from dbrowser.utils.types import cb64
from .recorder import FORMAT, mmss
from dbrowser.constants.player import EXT, FILTER

class PlayerWindow(QMainWindow):
    def __init__(self, cfg, prefs, recorder, parent=None):
        super().__init__(parent)
        self.cfg, self.prefs, self.recorder = cfg, prefs, recorder
        self.setWindowTitle("Recorder and Player — DevBrowser")
        self.rec = None
        self._ready = False

        self.profile = QWebEngineProfile(self)           # off-the-record
        self.page = QWebEnginePage(self.profile, self)
        s = self.page.settings()
        s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True)   # replayed pages load http(s) assets
        s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
        self.view = QWebEngineView(self)
        self.view.setPage(self.page)
        self.setCentralWidget(self.view)
        self.page.loadFinished.connect(self._on_loaded)
        self.page.setHtml(
            html.REPLAY.read_text(encoding="utf-8"), 
            QUrl.fromLocalFile(str(dirs.ROOT) + "/")
        )

        self._build_toolbar()
        self.status = QLabel("No recording loaded")
        self.statusBar().addWidget(self.status, 1)
        recorder.changed.connect(self._sync_record)
        self._sync_record()

        geom = prefs.get("player_geometry")
        if geom:
            self.restoreGeometry(QByteArray.fromBase64(geom.encode()))
        else:
            self.resize(1360, 860)

    # ------------------------------------------------------------- toolbar
    def _build_toolbar(self):
        tb = QToolBar("Player")
        tb.setObjectName("tb_player")
        tb.setMovable(False)
        self.addToolBar(tb)
        self.act_rec = QAction("● Record", self)
        self.act_rec.setToolTip("Start / stop recording the main browser window (F9 there)")
        self.act_rec.triggered.connect(lambda _=False: self.recorder.toggle())
        tb.addAction(self.act_rec)
        tb.addSeparator()
        for text, tip, fn in (
                ("Open…", "Open a saved recording", self.open_file),
                ("Save…", "Save the loaded recording to a file", self.save_file),
                (None, None, None),
                ("Export DOM…", "Save the replayed page's HTML at the current time", self.export_dom),
                ("Export logs…", "Save console, errors, network and navigation as a text file", self.export_logs)):
            if text is None:
                tb.addSeparator()
                continue
            a = tb.addAction(text)
            a.setToolTip(tip)
            a.triggered.connect(lambda _=False, f=fn: f())

    def _sync_record(self):
        on = self.recorder.recording
        self.act_rec.setText("■ Stop" if on else "● Record")
        if on:
            self.status.setText("Recording the main window…")

    # ---------------------------------------------------------------- state
    def has_recording(self):
        return self.rec is not None

    def _on_loaded(self, ok):
        self._ready = ok
        if ok and self.rec is not None:
            self._push()

    def load_recording(self, rec):
        self.rec = rec
        if self._ready:
            self._push()

    def _push(self):
        data = json.dumps(self.rec, separators=(",", ":"))      # ASCII-only: safe to embed in a JS call
        js = ("(function(){try{return {ok:true,n:window.__rp.load(%s)}}"
              "catch(e){return {ok:false,error:String(e)}}})()" % data)
        self.page.runJavaScript(js, self._pushed)

    def _pushed(self, res):
        meta = (self.rec or {}).get("meta", {})
        if isinstance(res, dict) and res.get("ok"):
            self.status.setText(f"{meta.get('title') or meta.get('url') or 'Recording'} — "
                                f"{res.get('n', 0):,} events, {mmss(meta.get('duration_ms', 0))}")
        else:
            err = res.get("error") if isinstance(res, dict) else "the player page is not ready"
            self.status.setText(f"Could not load the recording: {err}")
            self.rec = None

    # ---------------------------------------------------------------- files
    def _dir(self):
        d = self.prefs.get("recording_dir") or ""
        return d if d and Path(d).is_dir() else str(Path.home())

    def _remember_dir(self, path):
        self.prefs.set("recording_dir", str(Path(path).parent))
        self.prefs.save()

    def _stamp(self):
        return datetime.datetime.now().strftime("%Y%m%d-%H%M%S")

    @staticmethod
    def _write_text(path, text):
        if str(path).endswith(".gz"):
            with gzip.open(path, "wt", encoding="utf-8") as f:
                f.write(text)
        else:
            Path(path).write_text(text, encoding="utf-8")

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open recording", self._dir(), FILTER)
        if not path:
            return
        try:
            raw = Path(path).read_bytes()
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            rec = json.loads(raw.decode("utf-8"))
            if not isinstance(rec, dict) or rec.get("format") != FORMAT or not isinstance(rec.get("events"), list):
                raise ValueError("this is not a DevBrowser recording")
        except (OSError, ValueError) as ex:
            QMessageBox.warning(self, "Open recording", f"Could not open {Path(path).name}:\n{ex}")
            return
        self._remember_dir(path)
        self.load_recording(rec)

    def save_file(self):
        if self.rec is None:
            self.statusBar().showMessage("Nothing to save yet — record something first.", 4000)
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save recording", str(Path(self._dir()) / f"recording-{self._stamp()}{EXT}"),
                                              "DevBrowser recording (*.dbrec);;Compressed recording (*.dbrec.gz)")
        if not path:
            return
        if not path.endswith((".dbrec", ".gz", ".json")):
            path += EXT

        def got(text):          # the page's copy also carries the bookmarks added while watching
            try:
                self._write_text(path, text if isinstance(text, str) and text else json.dumps(self.rec, separators=(",", ":")))
                self._remember_dir(path)
                self.statusBar().showMessage(f"Saved {path}", 5000)
            except OSError as ex:
                self.statusBar().showMessage(f"Could not save: {ex}", 8000)

        self.page.runJavaScript("(function(){var r=window.__rp&&__rp.getRecording();return r?JSON.stringify(r):null})()", got)

    def _export(self, title, default, filt, js):
        if self.rec is None:
            self.statusBar().showMessage("Load a recording first.", 4000)
            return
        path, _ = QFileDialog.getSaveFileName(self, title, str(Path(self._dir()) / default), filt)
        if not path:
            return

        def got(text):
            if not isinstance(text, str) or not text:
                self.statusBar().showMessage("Nothing to export at this time.", 4000)
                return
            try:
                Path(path).write_text(text, encoding="utf-8")
                self._remember_dir(path)
                self.statusBar().showMessage(f"Saved {path}", 5000)
            except OSError as ex:
                self.statusBar().showMessage(f"Could not save: {ex}", 8000)

        self.page.runJavaScript(js, got)

    def export_dom(self):
        self._export("Export DOM at current time", f"dom-{self._stamp()}.html", "HTML (*.html);;All files (*)",
                     "window.__rp ? __rp.exportHtml() : ''")

    def export_logs(self):
        self._export("Export logs", f"logs-{self._stamp()}.txt", "Text (*.txt);;All files (*)",
                     "window.__rp ? __rp.exportLog() : ''")

    # ---------------------------------------------------------------- close
    def closeEvent(self, e):
        self.prefs.set("player_geometry", cb64(self.saveGeometry()))
        self.prefs.save()
        super().closeEvent(e)
