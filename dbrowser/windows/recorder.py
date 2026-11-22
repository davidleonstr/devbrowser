import datetime
import json
import time

from PyQt6.QtCore import QEvent, QObject, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QKeySequence
from PyQt6.QtWebEngineCore import QWebEngineScript
from PyQt6.QtWidgets import QLabel, QToolBar

from dbrowser.paths import js
from dbrowser.utils.formatters import mmss
from dbrowser.constants.recorder import SCRIPT_NAME, FORMAT

class Recorder(QObject):
    """Owns the recording state. Events arrive through the page's console bridge (``DevPage.bus``)."""
    changed = pyqtSignal()
    finished = pyqtSignal(dict)

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        user = win.cfg.get("recorder", {})
        self.cfg = {**(user if isinstance(user, dict) else {})}
        self.recording = False
        self.collecting = False
        self.events = []
        self.parts = {}
        self.capped = False
        self.t0 = self.t_stop = 0
        self.meta = {}
        self.last = None            # last finished recording (dict)
        self._finalized = True
        self._src = js.RECORDER.read_text(encoding="utf-8")
        self._install_script(None)
        win.page.bus.connect(self.on_bus)
        win.view.loadFinished.connect(self._on_load_finished)

    # --------------------------------------------------------------- script
    def _source(self, start_ms):
        cfg = {k: v for k, v in self.cfg.items() if k != "open_player_on_stop"}
        if start_ms:
            cfg["record_start"] = int(start_ms)     # new documents resume recording on their own
        return self._src.replace("/*__REC_CONFIG__*/ {}", json.dumps(cfg))

    def _install_script(self, start_ms):
        scripts = self.win.page.scripts()
        for s in scripts.find(SCRIPT_NAME):
            scripts.remove(s)
        s = QWebEngineScript()
        s.setName(SCRIPT_NAME)
        s.setSourceCode(self._source(start_ms))
        s.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        s.setRunsOnSubFrames(False)
        s.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld.value)   # same world as window.__dt
        scripts.insert(s)

    # ------------------------------------------------------------- control
    def elapsed_ms(self):
        return int(time.time() * 1000) - self.t0 if self.recording else 0

    def start(self):
        if self.recording:
            return
        w = self.win
        dev = w.devices.get(w.dev_key, {})
        self.events, self.parts, self.capped = [], {}, False
        self.t0 = int(time.time() * 1000)
        url = "about:demo" if w._is_demo(w.view.url()) else w.view.url().toString()
        self.meta = {
            "app": "DevBrowser",
            "started": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "url": url,
            "title": w.view.title(),
            "user_agent": w.profile.httpUserAgent(),
            "device": {"key": w.dev_key, "label": dev.get("label", "Custom"), "w": w.dev_w, "h": w.dev_h},
        }
        self.recording = self.collecting = True
        self._finalized = False
        self._install_script(self.t0)
        w.page.runJavaScript("window.__dtrec ? (__dtrec.start(%d, 'start'), true) : false" % self.t0, self._started)
        self.changed.emit()

    def _started(self, ok):
        if not ok and self.recording:
            self.win.statusBar().showMessage(
                "The recorder is not active on this page yet — reload it (or navigate) and recording will begin.", 8000)

    def stop(self):
        if not self.recording:
            return
        self.recording = False
        self.t_stop = int(time.time() * 1000)
        self._install_script(None)
        self.win.page.runJavaScript("window.__dtrec && __dtrec.stop()", lambda _r: QTimer.singleShot(350, self._finalize))
        QTimer.singleShot(2500, self._finalize)       # safety net if the page never answers
        self.changed.emit()

    def toggle(self):
        self.stop() if self.recording else self.start()

    def _finalize(self):
        if self._finalized:
            return
        self._finalized = True
        self.collecting = False
        evs = [e for e in self.events if isinstance(e, dict) and "t" in e]
        evs.sort(key=lambda e: e["t"])
        dur = max(self.t_stop - self.t0, evs[-1]["t"] if evs else 0, 1)
        meta = dict(self.meta, duration_ms=dur, events=len(evs), capped=self.capped)
        self.last = {"format": FORMAT, "version": 1, "meta": meta, "events": evs}
        self.events, self.parts = [], {}
        self.changed.emit()
        self.finished.emit(self.last)

    # ----------------------------------------------------------- page events
    def on_bus(self, d):
        t = d.get("t")
        if t not in ("rec", "rec_part", "rec_cap") or not self.collecting:
            return
        if t == "rec":
            ev = d.get("ev")
            if isinstance(ev, list):
                self.events.extend(ev)
        elif t == "rec_part":
            try:
                pid, n, i = int(d["id"]), int(d["n"]), int(d["i"])
            except (KeyError, TypeError, ValueError):
                return
            entry = self.parts.setdefault(pid, {})
            entry[i] = d.get("d", "")
            if len(entry) == n:
                del self.parts[pid]
                try:
                    obj = json.loads("".join(entry[k] for k in range(n)))
                    self.events.extend(obj.get("ev", []))
                except (KeyError, ValueError):
                    pass
        elif t == "rec_cap":
            self.capped = True
            self.win.statusBar().showMessage("Recording reached the event limit; later events are dropped.", 8000)
        self.changed.emit()

    def _on_load_finished(self, _ok):
        if self.recording:    # a fresh keyframe after every load makes seeking inside this page cheap
            self.win.page.runJavaScript("window.__dtrec && __dtrec.snapshot('load')")

class RecorderUI(QObject):
    """Menu entries, toolbar buttons, status-bar indicator and the (lazily created) player window."""

    def __init__(self, win, rec):
        super().__init__(win)
        self.win, self.rec = win, rec
        self._player = None

        self.act_rec = QAction("● Record", win)
        self.act_rec.setCheckable(True)
        self.act_rec.setShortcut(QKeySequence("F9"))
        self.act_rec.setToolTip("Start / stop recording the page: interactions, DOM changes, console, network (F9)")
        self.act_rec.triggered.connect(lambda _=False: rec.toggle())

        self.act_player = QAction("Recorder and Player", win)
        self.act_player.setShortcut(QKeySequence("Ctrl+Shift+P"))
        self.act_player.setToolTip("Open the window that plays back and inspects recordings")
        self.act_player.triggered.connect(lambda _=False: self.show_player())

        menu = self._tools_menu()
        menu.addSeparator()
        menu.addAction(self.act_rec)
        menu.addAction(self.act_player)

        tb = win.findChild(QToolBar, "tb_tools")
        if tb is not None:
            tb.addSeparator()
            tb.addAction(self.act_rec)
            self.act_player_tb = tb.addAction("▶ Player")
            self.act_player_tb.setToolTip(self.act_player.toolTip())
            self.act_player_tb.triggered.connect(lambda _=False: self.show_player())

        self.lbl = QLabel()
        self.lbl.setStyleSheet("color:#f85149;font-weight:600;")
        win.statusBar().addPermanentWidget(self.lbl)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self._tick)

        rec.changed.connect(self._sync)
        rec.finished.connect(self._on_finished)
        win.installEventFilter(self)          # close the player together with the main window

    def _tools_menu(self):
        for a in self.win.menuBar().actions():
            if a.menu() is not None and a.text().replace("&", "") == "Tools":
                return a.menu()
        return self.win.menuBar().addMenu("&Tools")

    def player(self):
        if self._player is None:
            from .player import PlayerWindow
            self._player = PlayerWindow(self.win.cfg, self.win.prefs, self.rec)
        return self._player

    def show_player(self):
        p = self.player()
        if self.rec.last is not None and not p.has_recording():
            p.load_recording(self.rec.last)
        p.show()
        p.raise_()
        p.activateWindow()

    def _sync(self):
        on = self.rec.recording
        self.act_rec.blockSignals(True)
        self.act_rec.setChecked(on)
        self.act_rec.blockSignals(False)
        self.act_rec.setText("■ Stop recording" if on else "● Record")
        if on and not self.timer.isActive():
            self.timer.start()
        elif not on:
            self.timer.stop()
        self._tick()

    def _tick(self):
        r = self.rec
        if r.recording:
            self.lbl.setText(f"● REC {mmss(r.elapsed_ms())} · {len(r.events):,} events   ")
        else:
            self.lbl.setText("")

    def _on_finished(self, recording):
        n = recording["meta"]["events"]
        self.win.statusBar().showMessage(f"Recording stopped: {n:,} events, {mmss(recording['meta']['duration_ms'])}.", 6000)
        if self.rec.cfg.get("open_player_on_stop", True):
            p = self.player()
            p.load_recording(recording)
            p.show()
            p.raise_()
            p.activateWindow()
        elif self._player is not None:
            self._player.load_recording(recording)

    def eventFilter(self, obj, ev):
        if obj is self.win and ev.type() == QEvent.Type.Close and self._player is not None:
            self._player.close()
        return super().eventFilter(obj, ev)

def install_recorder(win):
    """Create the recorder and its UI on the given MainWindow. Returns the Recorder."""
    rec = Recorder(win)
    win.recorder_ui = RecorderUI(win, rec)
    return rec
