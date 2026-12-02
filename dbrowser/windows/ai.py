"""AI agent dock: settings, transcript, worker thread and GUI-thread bridge."""
import html
import json
import threading

from PyQt6.QtCore import QEvent, QObject, Qt, pyqtSignal, pyqtSlot
from PyQt6.QtGui import (QColor, QKeySequence, QTextCharFormat, QTextCursor, QTextDocument,
                         QTextDocumentFragment)
from PyQt6.QtWidgets import (QCheckBox, QDockWidget, QFormLayout, QHBoxLayout, QLineEdit, QMessageBox,
                             QPushButton, QTextEdit, QToolBar, QVBoxLayout, QWidget)

from dbrowser.ai import runtime
from dbrowser.ai.tools import SENSITIVE, Toolbox, schemas
from dbrowser.utils.fonts import mono

class Invoker(QObject):
    """Runs callables on the GUI thread for the worker and waits for the result."""
    posted = pyqtSignal(object)

    def __init__(self, parent):
        super().__init__(parent)
        self.posted.connect(self._run)
        self.closed = threading.Event()

    @pyqtSlot(object)
    def _run(self, job):
        fn, box, done = job
        try:
            box["value"] = fn()
        except Exception as e:
            box["error"] = e
        done.set()

    def __call__(self, fn, timeout=30):
        box, done = {}, threading.Event()
        self.posted.emit((fn, box, done))
        waited = 0.0
        while not done.wait(0.1):
            waited += 0.1
            if self.closed.is_set() or (timeout and waited > timeout):
                raise RuntimeError("the browser window did not respond")
        if "error" in box:
            raise box["error"]
        return box.get("value")

class AgentPanel(QWidget):
    COLORS = {"user": "#9cdcfe", "assistant": "#e6e6e6", "tool": "#c586c0", "result": "#7b7f87",
              "error": "#ff6b6b", "info": "#f5c542"}
    PREFIX = {"user": "› ", "tool": "⚙ ", "result": "  ", "error": "✖ "}
    log_line = pyqtSignal(str, str)
    done = pyqtSignal()

    def __init__(self, win):
        super().__init__()
        self.win, self.cfg, self.prefs = win, win.cfg, win.prefs
        self.cancel = threading.Event()
        self.thread = None
        self.cdp = None
        self.backend, self.backend_key = None, None
        self.invoke = Invoker(self)
        self.dialog_log = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        form = QFormLayout()
        self.model = QLineEdit(self._setting("model", "gpt-6.2-sol"))
        self.base_url = QLineEdit(self._setting("base_url", ""))
        self.base_url.setPlaceholderText("empty = OpenAI · e.g. http://localhost:11434/v1")
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText("empty = OPENAI_API_KEY · never saved")
        form.addRow("Model", self.model)
        form.addRow("Base URL", self.base_url)
        form.addRow("API key", self.key)
        lay.addLayout(form)
        self.ask = QCheckBox("Ask before sensitive actions")
        self.ask.setChecked(bool(self.prefs.get("ai_ask", self.cfg.get("ai.confirm_actions", False))))
        self.ask.toggled.connect(lambda v: win.remember("ai_ask", bool(v)))
        lay.addWidget(self.ask)
        self.out = QTextEdit()
        self.out.setReadOnly(True)
        self.out.setFont(mono(10))
        lay.addWidget(self.out, 1)
        self.input = QLineEdit()
        self.input.setPlaceholderText("Tell the agent what to do…")
        lay.addWidget(self.input)
        bar = QHBoxLayout()
        self.send_btn = QPushButton("Send")
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setEnabled(False)
        self.new_btn = QPushButton("New chat")
        for b in (self.send_btn, self.stop_btn, self.new_btn):
            bar.addWidget(b)
        lay.addLayout(bar)

        self.input.returnPressed.connect(self.send)
        self.send_btn.clicked.connect(self.send)
        self.stop_btn.clicked.connect(self.stop)
        self.new_btn.clicked.connect(self.new_chat)
        self.log_line.connect(self.append)
        self.done.connect(self._finished)

    def _setting(self, key, default):
        v = self.prefs.get("ai_" + key)
        return v if v is not None else (self.cfg.get("ai." + key) or default)

    @property
    def busy(self):
        return self.thread is not None and self.thread.is_alive()

    def append(self, kind, text):
        color = self.COLORS.get(kind, "#ddd")
        if kind == "assistant":
            self._append_markdown(text, color)
            return
        self.out.append('<div style="white-space:pre-wrap;color:%s">%s%s</div>' % (
            color, self.PREFIX.get(kind, ""), html.escape(text)))

    def _append_markdown(self, text, color):
        """Render markdown with Qt's own parser and insert it at the end of the transcript."""
        doc = QTextDocument()
        doc.setDefaultFont(self.out.font())
        doc.setMarkdown(text)                      # headings, lists, code blocks, tables, bold/italic, links
        cur = QTextCursor(doc)
        cur.select(QTextCursor.SelectionType.Document)
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(color))           # keep the dark-theme text colour
        cur.mergeCharFormat(fmt)
        end = self.out.textCursor()
        end.movePosition(QTextCursor.MoveOperation.End)
        if not self.out.document().isEmpty():
            end.insertBlock()
        end.insertFragment(QTextDocumentFragment(doc))
        self.out.moveCursor(QTextCursor.MoveOperation.End)
        self.out.ensureCursorVisible()

    def new_chat(self):
        if not self.busy:
            self.backend = None
            self.out.clear()

    def stop(self):
        self.cancel.set()
        self.stop_btn.setEnabled(False)
        self.append("info", "Stopping…")

    def send(self):
        prompt = self.input.text().strip()
        if not prompt or self.busy:
            return
        settings = {"model": self.model.text().strip(), "base_url": self.base_url.text().strip(),
                    "api_key": self.key.text().strip(), "api": self.cfg.get("ai.api", "auto"),
                    "reasoning_effort": self.cfg.get("ai.reasoning_effort"),
                    "timeout_s": self.cfg.get("ai.timeout_s", 120)}
        if not settings["model"]:
            self.append("error", "Set a model name.")
            return
        self.win.remember("ai_model", settings["model"])
        self.win.remember("ai_base_url", settings["base_url"])
        self.input.clear()
        self.append("user", prompt)
        self.cancel = threading.Event()
        target = self.win.page.devToolsId()
        if self.cdp is None or self.cdp.target_id != target:
            from dbrowser.ai.cdp import CdpClient
            self.cdp = CdpClient(runtime.port, target)
        ask = self.ask.isChecked()
        for w in (self.send_btn, self.new_btn, self.model, self.base_url, self.key, self.ask):
            w.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.win.page.dialog_handler = self._answer_dialog
        self.dialogs = {"accept": False, "prompt_text": "", "seen": self.dialog_log}
        self.thread = threading.Thread(target=self._work, args=(prompt, settings, ask), daemon=True, name="ai-agent")
        self.thread.start()

    def _answer_dialog(self, kind, message):
        self.dialog_log.append({"type": kind, "message": message[:500], "accepted": self.dialogs["accept"]})
        del self.dialog_log[:-20]
        return self.dialogs["accept"], self.dialogs["prompt_text"]

    def _confirm(self, name, args):
        if name not in SENSITIVE:
            return True

        def ask():
            return QMessageBox.question(
                self.win, "AI agent", "Allow this action?\n\n%s\n%s" % (name, json.dumps(args, indent=2)[:1500])
            ) == QMessageBox.StandardButton.Yes
        return self.invoke(ask, timeout=0)

    def _work(self, prompt, settings, ask):
        browser = None
        try:
            from dbrowser.ai.agent import SYSTEM, Agent
            from dbrowser.ai.browser import Browser
            from dbrowser.ai.llm import make_backend
            key = tuple(sorted((k, str(v)) for k, v in settings.items()))
            if self.backend is None or key != self.backend_key:
                self.backend, self.backend_key = make_backend(settings, SYSTEM, schemas), key
            self.cdp.connect()
            browser = Browser(self.cdp, self.cancel)
            agent = Agent(self.backend, Toolbox(self.win, browser, self.invoke, self.dialogs), self.cancel,
                          self.log_line.emit, self._confirm if ask else None,
                          int(self.cfg.get("ai.max_steps", 40)), int(self.cfg.get("ai.max_result_chars", 16000)))
            agent.run(prompt)
        except ImportError as e:
            self.log_line.emit("error", "Missing dependency: %s  (pip install -r requirements.txt)" % e)
        except Exception as e:
            self.backend = None        # the history may be half-written
            self.log_line.emit("error", "%s: %s\n(conversation was reset)" % (type(e).__name__, e))
        finally:
            if browser is not None:
                browser.release_debugger()
            self.done.emit()

    def _finished(self):
        self.win.page.dialog_handler = None
        for w in (self.send_btn, self.new_btn, self.model, self.base_url, self.key, self.ask):
            w.setEnabled(True)
        self.stop_btn.setEnabled(False)

    def shutdown(self):
        self.cancel.set()
        self.invoke.closed.set()
        if self.cdp is not None:
            self.cdp.close()

class AgentUI(QObject):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.panel = AgentPanel(win)
        self.dock = QDockWidget("AI Agent", win)
        self.dock.setObjectName("dock_ai")
        self.dock.setWidget(self.panel)
        win.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
        # full height on the right, beside DevTools rather than squeezed above it
        win.setCorner(Qt.Corner.BottomRightCorner, Qt.DockWidgetArea.RightDockWidgetArea)
        win.resizeDocks([self.dock], [360], Qt.Orientation.Horizontal)
        self.dock.hide()
        act = self.dock.toggleViewAction()
        act.setText("✦ AI Agent")
        act.setShortcut(QKeySequence("Ctrl+Shift+A"))
        tb = win.findChild(QToolBar, "tb_nav")      # next to the address bar: the tools bar is already full
        if tb is not None:
            tb.addAction(act)
        for a in win.menuBar().actions():
            if a.menu() is not None and a.text().replace("&", "") == "Tools":
                a.menu().addSeparator()
                a.menu().addAction(act)
        win.installEventFilter(self)

    def eventFilter(self, obj, ev):
        if obj is self.win and ev.type() == QEvent.Type.Close:
            self.panel.shutdown()
        return super().eventFilter(obj, ev)

def install_ai(win):
    """Add the AI Agent dock. Returns the AgentUI, or None when ``ai.enabled`` is false."""
    if not runtime.port:
        return None
    return AgentUI(win)
