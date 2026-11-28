"""Main window: toolbars, device emulation, dock, preferences wiring."""
import json
import time
from dbrowser.utils import application
from pathlib import Path
from dbrowser.utils import folder
from PyQt6 import sip

from PyQt6.QtCore import QByteArray, QEvent, QTimer, QUrl, Qt
from PyQt6.QtGui import QAction, QActionGroup, QDesktopServices, QKeySequence
from PyQt6.QtWebEngineCore import QWebEngineProfile, QWebEngineScript, QWebEngineSettings
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import (QApplication, QComboBox, QDockWidget, QFileDialog, QFrame,
                             QGridLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
                             QScrollArea, QSizePolicy, QSpinBox, QTabWidget, QToolBar,
                             QVBoxLayout, QWidget)

from dbrowser.paths import html
from dbrowser.paths import dirs
from dbrowser.constants.proxy import CA_DIR_NAME
from .recorder import install_recorder
from .proxy import install_proxy
from .ai import install_ai
from dbrowser.panels.console import ConsolePanel
from dbrowser.panels.elements import ElementsPanel
from dbrowser.panels.network import NetworkPanel
from dbrowser.panels.performance import PerfPanel
from .query import QueryWindow
from dbrowser.utils.payload import build
from dbrowser.utils.url import normalize
from dbrowser.utils.types import cb64
from dbrowser.web import DevPage, DevView, Interceptor

TOGGLES = ("inspect", "measure", "grid", "outline")

class MainWindow(QMainWindow):
    def __init__(self, cfg, prefs, start_url=None):
        super().__init__()
        self.cfg, self.prefs = cfg, prefs
        self.devices = cfg.devices
        self.setWindowTitle("DevBrowser")

        # preferences are written a moment after the last change, and again on close
        self._prefs_timer = QTimer(self)
        self._prefs_timer.setSingleShot(True)
        self._prefs_timer.setInterval(500)
        self._prefs_timer.timeout.connect(self.prefs.save)

        # initial size: from settings, clamped to the screen; centred
        geo = QApplication.primaryScreen().availableGeometry()
        fw, fh = cfg.get("window.screen_fraction", [0.92, 0.88])
        self.resize(min(int(cfg.get("window.width", 1360)), int(geo.width() * fw)),
                    min(int(cfg.get("window.height", 900)), int(geo.height() * fh)))
        self.move(geo.center() - self.rect().center())

        # engine
        self.profile = QWebEngineProfile.defaultProfile()
        self.default_ua = self.profile.httpUserAgent()
        self.interceptor = Interceptor()
        self.profile.setUrlRequestInterceptor(self.interceptor)
        self.page = DevPage(self.profile, self)
        script = QWebEngineScript()
        script.setName("devbrowser")
        script.setSourceCode(build(cfg))
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        script.setRunsOnSubFrames(False)
        # must be the page's main world, otherwise runJavaScript() can't see window.__dt
        script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld.value)
        self.page.scripts().insert(script)
        self.view = DevView()
        self.view.setPage(self.page)
        self.devview = None
        self.loading = False
        self.t_load = 0.0

        # device state
        self.dev_key, self.dev_w, self.dev_h = "desktop", 1280, 800
        self.bezel, self.radius = 0, 0

        # Tools > Query window (created on first use)
        self.query_win = None

        self._build_central()
        self._build_menu()
        self._build_toolbars()
        self._build_dock()
        self._wire()

        # Install recorder
        self.recorder = install_recorder(self)

        # Install proxy
        self.proxy = install_proxy(self)

        # Install AI agent (before restoring prefs, so its dock position is restored too)
        self.ai = install_ai(self)

        self._restore_prefs(start_url)

    # ---------------------------------------------------------------- prefs
    def remember(self, key, value):
        self.prefs.set(key, value)
        self._prefs_timer.start()

    def _restore_prefs(self, start_url):
        p = self.prefs
        geom, state = p.get("geometry"), p.get("window_state")
        if geom:
            self.restoreGeometry(QByteArray.fromBase64(geom.encode()))
        if state:
            self.restoreState(QByteArray.fromBase64(state.encode()))

        tab = p.get("dock_tab", 0)
        if isinstance(tab, int) and 0 <= tab < self.tabs.count():
            self.tabs.setCurrentIndex(tab)
        self.console.filter.setCurrentIndex(int(p.get("console_filter", 0)))
        self.console.preserve.setChecked(bool(p.get("console_preserve", False)))
        self.network.preserve.setChecked(bool(p.get("network_preserve", False)))
        zoom = p.get("zoom", "Fit")
        i = self.zoom_combo.findText(zoom)
        self.zoom_combo.blockSignals(True)
        self.zoom_combo.setCurrentIndex(max(i, 0))
        self.zoom_combo.blockSignals(False)
        for name in TOGGLES:
            a = getattr(self, "act_" + name)
            a.blockSignals(True)
            a.setChecked(bool(p.get(name, False)))
            a.blockSignals(False)

        key = p.get("device", "desktop")
        if key == "custom":
            self.set_device("desktop", first=True)
            self._enter_custom(int(p.get("custom_w", 800)), int(p.get("custom_h", 600)))
        else:
            self.set_device(key if key in self.devices else "desktop", first=True)

        if start_url:
            self.navigate(start_url)
        elif self.cfg.get("start.restore_last_url", True) and p.get("last_url"):
            self.navigate(p.get("last_url"))
        else:
            self.navigate(self.cfg.get("start.home", "about:demo"))

        # re-open the Query window if it was open last time
        if p.get("query_open", False):
            QTimer.singleShot(0, self.open_query)

    def _remember_device(self):
        self.remember("device", self.dev_key)
        self.remember("zoom", self.zoom_combo.currentText())
        if self.dev_key == "custom":
            self.remember("custom_w", self.dev_w)
            self.remember("custom_h", self.dev_h)

    def closeEvent(self, e):
        if self.query_win is not None:
            was_open = self.query_win.isVisible()
            self.query_win.close()            # lets it save its own geometry / request / history
            self.prefs.set("query_open", was_open)
        self.prefs.set("geometry", cb64(self.saveGeometry()))
        self.prefs.set("window_state", cb64(self.saveState()))
        self.prefs.save()
        super().closeEvent(e)

    # --------------------------------------------------------------- layout
    def _build_central(self):
        self.stage = QWidget()
        self.stage.setObjectName("stage")
        self.stage.setStyleSheet("#stage{background:%s;}" % self.cfg.get("theme.stage_background", "#2b2d31"))
        self.stage_layout = QGridLayout(self.stage)
        self.frame = QFrame()
        self.frame.setObjectName("deviceFrame")
        self.frame_layout = QVBoxLayout(self.frame)
        self.frame_layout.addWidget(self.view)
        self.stage_layout.addWidget(self.frame, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidget(self.stage)
        self.scroll.viewport().installEventFilter(self)
        self.setCentralWidget(self.scroll)
        self._relayout_timer = QTimer(self)
        self._relayout_timer.setSingleShot(True)
        self._relayout_timer.setInterval(60)
        self._relayout_timer.timeout.connect(self.relayout)

    def _build_menu(self):
        m = self.menuBar().addMenu("&Settings")
        for text, fn in (("Edit settings.json (overrides)", lambda: self._open_user_file("settings.json")),
                         ("Edit devices.json (overrides)", lambda: self._open_user_file("devices.json")),
                         ("Open config folder", self._open_user_dir),
                         (None, None),
                         ("Clear proxy folder", self._clear_proxys_folder),
                         ("Reset saved preferences", self._reset_prefs)):
            if text is None:
                m.addSeparator()
            else:
                a = QAction(text, self)
                a.triggered.connect(lambda _=False, f=fn: f())
                m.addAction(a)

        tools = self.menuBar().addMenu("&Tools")
        self.act_query = QAction("Query", self)
        self.act_query.setToolTip("Simple HTTP client (Postman-like) in its own window")
        self.act_query.setShortcut(QKeySequence("Ctrl+Shift+Q"))
        self.act_query.triggered.connect(self.open_query)
        tools.addAction(self.act_query)

    def open_query(self):
        if self.query_win is None:
            self.query_win = QueryWindow(self.cfg, self.prefs, None)
            self.query_win.closed.connect(lambda: self.remember("query_open", False))
        self.remember("query_open", True)
        self.query_win.show()
        self.query_win.raise_()
        self.query_win.activateWindow()

    def _open_user_file(self, name):
        self.cfg.ensure_user_files()
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.cfg.user_dir / name)))
        self.statusBar().showMessage("Edit and save the file, then restart DevBrowser to apply.", 6000)

    def _open_user_dir(self):
        self.cfg.ensure_user_files()
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.cfg.user_dir)))

    def _reset_prefs(self):
        if QMessageBox.question(self, "Reset preferences",
                                "Forget window layout, device, toggles, last URL and Query data?\n"
                                "(Settings files are not touched.) Takes effect on next start."
                                ) == QMessageBox.StandardButton.Yes:
            self._prefs_timer.stop()
            self.prefs.reset()
            self.closeEvent = lambda e: e.accept()  # don't re-save the old state on exit
            self.statusBar().showMessage("Preferences cleared — restart to see defaults.", 6000)

    def _clear_proxys_folder(self):
        if "intercept" in self.proxy.core.s and self.proxy.core.s["intercept"]:
            QMessageBox.warning(self,
                                "Proxy is intercepting",
                                "You can't continue because proxy is intercepting."
                                )
            return
        if QMessageBox.question(self, "Clear proxy folder",
                                "Delete *.key, *.pem, *.crt files?\n"
                                "Takes effect on next start."
                                ) == QMessageBox.StandardButton.Yes:
            try:
                proxys_folder = dirs.user() / CA_DIR_NAME
                folder.clear(proxys_folder)
                QMessageBox.information(self, "Application restart", "The application will restart.")
                application.restart()
            except Exception as e:
                QMessageBox.warning(self, "Something happened cleaning proxy folder", str(e))
            self.statusBar().showMessage("Proxy folder cleared.", 6000)

    def _build_toolbars(self):
        tb = QToolBar("Navigation")
        tb.setObjectName("tb_nav")
        tb.setMovable(False)
        self.addToolBar(tb)
        self.act_back = tb.addAction("◀")
        self.act_fwd = tb.addAction("▶")
        self.act_reload = tb.addAction("⟳")
        self.act_home = tb.addAction("⌂ Demo")
        self.act_back.setToolTip("Back")
        self.act_fwd.setToolTip("Forward")
        self.act_reload.setToolTip("Reload / Stop (Ctrl+R)")
        self.act_home.setToolTip("Open the built-in demo page")
        self.act_reload.setShortcut(QKeySequence("Ctrl+R"))
        self.url = QLineEdit()
        self.url.setPlaceholderText("Enter URL (about:demo for the test page)")
        self.url.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        tb.addWidget(self.url)
        focus = QAction(self)
        focus.setShortcut(QKeySequence("Ctrl+L"))
        focus.triggered.connect(lambda: (self.url.setFocus(), self.url.selectAll()))
        self.addAction(focus)

        self.addToolBarBreak()
        tb2 = QToolBar("Tools")
        tb2.setObjectName("tb_tools")
        tb2.setMovable(False)
        self.addToolBar(tb2)
        tb2.addWidget(QLabel(" Device: "))
        self.dev_group = QActionGroup(self)
        self.dev_group.setExclusionPolicy(QActionGroup.ExclusionPolicy.ExclusiveOptional)
        self.dev_actions = {}
        for key, d in self.devices.items():
            a = QAction(d.get("short") or d.get("label") or key, self)
            a.setCheckable(True)
            a.setToolTip(d.get("label", key))
            a.triggered.connect(lambda _=False, k=key: self.set_device(k))
            self.dev_group.addAction(a)
            tb2.addAction(a)
            self.dev_actions[key] = a
        self.w_spin, self.h_spin = QSpinBox(), QSpinBox()
        for s in (self.w_spin, self.h_spin):
            s.setRange(200, 5000)
            s.setSuffix(" px")
            s.setKeyboardTracking(False)
        tb2.addWidget(self.w_spin)
        tb2.addWidget(QLabel(" × "))
        tb2.addWidget(self.h_spin)
        self.act_rotate = tb2.addAction("⟲ Rotate")
        self.zoom_combo = QComboBox()
        self.zoom_combo.addItems(self.cfg.get("device_preview.zoom_options", ["Fit", "100%", "75%", "50%", "25%"]))
        self.zoom_combo.setToolTip("Preview zoom (layout viewport stays at the device size)")
        tb2.addWidget(self.zoom_combo)
        tb2.addSeparator()

        def toggle(text, tip, shortcut=None):
            a = QAction(text, self)
            a.setCheckable(True)
            a.setToolTip(tip)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            tb2.addAction(a)
            return a

        self.act_inspect = toggle("⌖ Inspect", "Pick elements (Ctrl+Shift+C). Esc to stop.", "Ctrl+Shift+C")
        self.act_measure = toggle("↔ Measure", "Show distances from the selected element to the hovered one "
                                               "(or just hold Alt while inspecting)")
        self.act_grid = toggle("⊞ Grid", "Overlay a pixel grid (size in settings.json → overlay.grid_size)")
        self.act_outline = toggle("▢ Outline all", "Outline every element to reveal the layout")
        tb2.addSeparator()
        self.act_shot = tb2.addAction("⛶ Screenshot")
        self.dock = QDockWidget("DevTools", self)
        self.dock.setObjectName("dock_devtools")
        self.act_dock = self.dock.toggleViewAction()
        self.act_dock.setText("</> DevTools")
        self.act_dock.setShortcut(QKeySequence("F12"))
        tb2.addAction(self.act_dock)

        self.dev_lbl = QLabel()
        self.load_lbl = QLabel()
        self.statusBar().addPermanentWidget(self.load_lbl)
        self.statusBar().addPermanentWidget(self.dev_lbl)

    def _build_dock(self):
        self.console = ConsolePanel(self.cfg)
        self.elements = ElementsPanel(self.cfg)
        self.perf = PerfPanel(self.cfg)
        self.network = NetworkPanel(self.cfg)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.console, "Console")
        self.tabs.addTab(self.elements, "Elements")
        self.tabs.addTab(self.perf, "Performance")
        self.tabs.addTab(self.network, "Network")
        self.chromium_tab = QWidget()
        QVBoxLayout(self.chromium_tab).setContentsMargins(0, 0, 0, 0)
        self.tabs.addTab(self.chromium_tab, "Chromium DevTools")
        self.dock.setWidget(self.tabs)
        self.dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetClosable |
                              QDockWidget.DockWidgetFeature.DockWidgetMovable |
                              QDockWidget.DockWidgetFeature.DockWidgetFloatable)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.dock)
        h = max(int(self.cfg.get("devtools.min_height", 220)),
                int(self.height() * float(self.cfg.get("devtools.height_fraction", 0.3))))
        self.resizeDocks([self.dock], [h], Qt.Orientation.Vertical)

    def _wire(self):
        self.url.returnPressed.connect(lambda: self.navigate(self.url.text()))
        self.act_back.triggered.connect(self.view.back)
        self.act_fwd.triggered.connect(self.view.forward)
        self.act_reload.triggered.connect(lambda: self.view.stop() if self.loading else self.view.reload())
        self.act_home.triggered.connect(self.load_demo)
        self.view.urlChanged.connect(self.on_url_changed)
        self.view.titleChanged.connect(
            lambda t: self.setWindowTitle(f"{t} — DevBrowser" if t else "DevBrowser")
            if not sip.isdeleted(self)
            else None
        )
        self.view.loadStarted.connect(self.on_load_started)
        self.view.loadFinished.connect(self.on_load_finished)
        self.view.resized.connect(self.on_view_resized)
        self.page.console.connect(self.console.add_qt)
        self.page.bus.connect(self.on_bus)
        self.interceptor.seen.connect(self.network.add)
        self.console.run_requested.connect(self.run_console)
        self.elements.js.connect(self.run_js)
        self.tabs.currentChanged.connect(self.on_tab_changed)
        self.w_spin.valueChanged.connect(self.on_custom_size)
        self.h_spin.valueChanged.connect(self.on_custom_size)
        self.act_rotate.triggered.connect(self.rotate)
        self.zoom_combo.currentIndexChanged.connect(self.relayout)
        for name in TOGGLES:
            a = getattr(self, "act_" + name)
            a.toggled.connect(self.sync_page)
            a.toggled.connect(lambda v, n=name: self.remember(n, bool(v)))
        self.act_shot.triggered.connect(self.screenshot)
        self.act_measure.toggled.connect(self.on_measure_toggled)
        self.console.filter.currentIndexChanged.connect(lambda i: self.remember("console_filter", i))
        self.console.preserve.toggled.connect(lambda v: self.remember("console_preserve", bool(v)))
        self.network.preserve.toggled.connect(lambda v: self.remember("network_preserve", bool(v)))

    def on_measure_toggled(self, on):
        if on:
            # measuring needs the hover picker, so switch it on too
            if not self.act_inspect.isChecked():
                self.act_inspect.setChecked(True)
            self.statusBar().showMessage(
                "Measure: click an element to set the anchor, then hover another to see the distances.", 8000)

    # ----------------------------------------------------------- navigation
    def load_demo(self):
        self.view.setUrl(QUrl.fromLocalFile(str(html.DEMO)))

    def navigate(self, text):
        t = text.strip()
        if t in ("about:demo", "demo"):
            self.load_demo()
        else:
            self.view.setUrl(normalize(t, self.cfg))

    def _is_demo(self, u):
        if not u.isLocalFile():
            return False
        try:
            return Path(u.toLocalFile()).resolve() == html.DEMO.resolve()
        except OSError:
            return False

    def on_url_changed(self, u):
        s = "about:demo" if self._is_demo(u) else u.toString()
        self.url.setText(s)
        self.url.setCursorPosition(0)
        if s and s != "about:blank":
            self.remember("last_url", s)
        h = self.view.history()
        self.act_back.setEnabled(h.canGoBack())
        self.act_fwd.setEnabled(h.canGoForward())

    def on_load_started(self):
        self.loading = True
        self.t_load = time.perf_counter()
        self.act_reload.setText("✕")
        if not self.console.preserve.isChecked():
            self.console.clear()
        if not self.network.preserve.isChecked():
            self.network.clear()
        self.elements.clear()
        self.statusBar().showMessage("Loading")

    def on_load_finished(self, ok):
        self.loading = False
        self.act_reload.setText("⟳")
        dt = (time.perf_counter() - self.t_load) * 1000
        self.perf.set_load_ms(dt)
        self.load_lbl.setText(f"{'Loaded' if ok else 'Failed'} in {dt:.0f} ms   ")
        self.statusBar().clearMessage()
        h = self.view.history()
        self.act_back.setEnabled(h.canGoBack())
        self.act_fwd.setEnabled(h.canGoForward())
        self.sync_page()

    # -------------------------------------------------------------- JS bridge
    def run_js(self, code):
        self.page.runJavaScript(code)

    def sync_page(self, *_):
        b = lambda a: str(a.isChecked()).lower()
        self.page.runJavaScript(
            "if(window.__dt){__dt.setMode(%s);__dt.setMeasure(%s);__dt.setGrid(%s);__dt.setOutline(%s);}" %
            (b(self.act_inspect), b(self.act_measure), b(self.act_grid), b(self.act_outline)))

    def run_console(self, code):
        self.console.add("in", code)
        js = ("(function(){if(!window.__dt)return false;window.__dt.evalCode(%s);return true;})()"
              % json.dumps(code))
        self.page.runJavaScript(js, lambda ok: ok or self.console.add(
            "err", "Console is unavailable on this page (no script injected)."))

    def on_bus(self, d):
        t = d.get("t")
        if t == "select":
            self.elements.update_info(d)
            if self.dock.isVisible() and self.tabs.currentIndex() in (0, 2):
                self.tabs.setCurrentIndex(1)
        elif t == "deselect":
            self.elements.clear()
        elif t == "eval":
            self.console.add("out" if d.get("ok") else "err", d.get("text", ""))
        elif t == "perf":
            self.perf.update_metrics(d)
        elif t == "mode":
            self.act_inspect.setChecked(bool(d.get("on")))

    def on_tab_changed(self, i):
        self.remember("dock_tab", i)
        if i == 4 and self.devview is None:
            self.devview = QWebEngineView()
            self.page.setDevToolsPage(self.devview.page())
            self.chromium_tab.layout().addWidget(self.devview)

    # ------------------------------------------------------ device emulation
    def _fluid(self):
        d = self.devices.get(self.dev_key)
        return bool(d) and not d.get("w")

    def set_device(self, key, first=False):
        d = self.devices[key]
        self.dev_key = key
        if d.get("w"):
            self.dev_w, self.dev_h = d["w"], d["h"]
        self.bezel, self.radius = d.get("bezel", 0), d.get("radius", 0)
        ua = d.get("ua") or self.default_ua
        changed = ua != self.profile.httpUserAgent()
        if changed:
            self.profile.setHttpUserAgent(ua)
        self.page.settings().setAttribute(QWebEngineSettings.WebAttribute.ShowScrollBars,
                                          bool(d.get("scrollbars", True)))
        for k, a in self.dev_actions.items():
            a.setChecked(k == key)
        self.sync_spins()
        self.relayout()
        if changed and not first:
            self.view.reload()

    def sync_spins(self):
        for s, v in ((self.w_spin, self.dev_w), (self.h_spin, self.dev_h)):
            s.blockSignals(True)
            s.setValue(int(v))
            s.blockSignals(False)

    def _enter_custom(self, w, h):
        if self._fluid():
            self.bezel = int(self.cfg.get("device_preview.custom_bezel", 10))
            self.radius = int(self.cfg.get("device_preview.custom_radius", 14))
        self.dev_w, self.dev_h = w, h
        self.dev_key = "custom"
        for a in self.dev_actions.values():
            a.setChecked(False)
        self.sync_spins()
        self.relayout()

    def on_custom_size(self):
        self._enter_custom(self.w_spin.value(), self.h_spin.value())

    def rotate(self):
        if self._fluid():
            return
        self.dev_w, self.dev_h = self.dev_h, self.dev_w
        self.sync_spins()
        self.relayout()

    def zoom_value(self):
        t = self.zoom_combo.currentText()
        if t != "Fit":
            return int(t.rstrip("%")) / 100
        m = int(self.cfg.get("device_preview.stage_margin", 16))
        vp = self.scroll.viewport().size()
        aw = vp.width() - 2 * m - 2 * self.bezel
        ah = vp.height() - 2 * m - 2 * self.bezel
        return max(float(self.cfg.get("device_preview.min_fit_zoom", 0.25)),
                   min(1.0, aw / self.dev_w, ah / self.dev_h))

    def relayout(self, *_):
        self.stage_layout.removeWidget(self.frame)
        if self._fluid():
            self.stage_layout.setContentsMargins(0, 0, 0, 0)
            self.stage_layout.addWidget(self.frame, 0, 0)
            self.frame_layout.setContentsMargins(0, 0, 0, 0)
            self.frame.setStyleSheet("#deviceFrame{background:transparent;}")
            self.view.setMinimumSize(0, 0)
            self.view.setMaximumSize(16777215, 16777215)
            self.view.setZoomFactor(1.0)
            self.dev_lbl.setText(f"Desktop · {self.view.width()}×{self.view.height()}")
        else:
            m = int(self.cfg.get("device_preview.stage_margin", 16))
            self.stage_layout.setContentsMargins(m, m, m, m)
            self.stage_layout.addWidget(self.frame, 0, 0, Qt.AlignmentFlag.AlignCenter)
            bz = self.bezel
            self.frame_layout.setContentsMargins(bz, bz, bz, bz)
            self.frame.setStyleSheet("#deviceFrame{background:%s;border-radius:%dpx;}" % (
                self.cfg.get("theme.device_frame_background", "#0b0b0d"), self.radius))
            z = self.zoom_value()
            self.view.setZoomFactor(z)
            self.view.setFixedSize(max(1, round(self.dev_w * z)), max(1, round(self.dev_h * z)))
            name = self.devices.get(self.dev_key, {}).get("label", "Custom")
            self.dev_lbl.setText(f"{name} · {self.dev_w}×{self.dev_h} @ {z * 100:.0f}%")
        self._remember_device()

    def on_view_resized(self, size):
        if self._fluid():
            self.dev_w, self.dev_h = size.width(), size.height()
            self.sync_spins()
            self.dev_lbl.setText(f"Desktop · {size.width()}×{size.height()}")

    def eventFilter(self, obj, ev):
        if (obj is self.scroll.viewport() and ev.type() == QEvent.Type.Resize
                and not self._fluid() and self.zoom_combo.currentText() == "Fit"):
            self._relayout_timer.start()
        return super().eventFilter(obj, ev)

    # ------------------------------------------------------------------ misc
    def screenshot(self):
        name = self.cfg.get("screenshot.filename", "screenshot-{timestamp}.png").replace(
            "{timestamp}", str(int(time.time())))
        start_dir = self.prefs.get("screenshot_dir") or self.cfg.get("screenshot.directory", "") or ""
        path, _ = QFileDialog.getSaveFileName(self, "Save screenshot",
                                              str(Path(start_dir) / name) if start_dir else name,
                                              "PNG image (*.png)")
        if path:
            self.view.grab().save(path)
            self.remember("screenshot_dir", str(Path(path).parent))
            self.statusBar().showMessage(f"Saved {path}", 4000)