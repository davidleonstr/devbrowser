"""Chromium plumbing: request interceptor, page with console/bus bridge, resize-aware view."""
import json

from PyQt6.QtCore import QSize, pyqtSignal
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineUrlRequestInterceptor
from PyQt6.QtWebEngineWidgets import QWebEngineView

class Interceptor(QWebEngineUrlRequestInterceptor):
    seen = pyqtSignal(str, str, str)

    def interceptRequest(self, info):
        try:
            rt = info.resourceType()
            name = getattr(rt, "name", str(rt)).replace("ResourceType", "")
            method = bytes(info.requestMethod()).decode(errors="ignore")
            self.seen.emit(method, name, info.requestUrl().toString())
        except Exception:
            pass

class DevPage(QWebEnginePage):
    console = pyqtSignal(int, str, int, str)
    bus = pyqtSignal(dict)
    dialog_handler = None      # set while the AI agent runs: (kind, message) -> (accept, prompt text)

    def javaScriptAlert(self, origin, message):
        if self.dialog_handler is None:
            return super().javaScriptAlert(origin, message)
        self.dialog_handler("alert", message)

    def javaScriptConfirm(self, origin, message):
        if self.dialog_handler is None:
            return super().javaScriptConfirm(origin, message)
        return self.dialog_handler("confirm", message)[0]

    def javaScriptPrompt(self, origin, message, default):
        if self.dialog_handler is None:
            return super().javaScriptPrompt(origin, message, default)
        ok, text = self.dialog_handler("prompt", message)
        return ok, text or default

    def javaScriptConsoleMessage(self, level, message, line, source):
        if message.startswith("__DT__"):
            try:
                self.bus.emit(json.loads(message[6:]))
            except Exception:
                pass
            return
        self.console.emit(int(level.value), message, line, source)

    def createWindow(self, window_type):
        # open target=_blank / window.open in the same view
        tmp = QWebEnginePage(self.profile(), self)
        tmp.urlChanged.connect(lambda u, t=tmp: (self.setUrl(u), t.deleteLater()))
        return tmp

class DevView(QWebEngineView):
    resized = pyqtSignal(QSize)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.resized.emit(e.size())
