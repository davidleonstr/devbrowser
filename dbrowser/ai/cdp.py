"""Minimal thread-safe Chrome DevTools Protocol client for one page target."""
import itertools
import json
import threading
import time
import urllib.request
from collections import OrderedDict, deque

class CdpError(Exception):
    pass

class CdpClient:
    def __init__(self, port, target_id):
        self.port, self.target_id = port, target_id
        self.ws = None
        self._ids = itertools.count(1)
        self._pending = {}                      # id -> [Event, reply]
        self._lock = threading.Lock()
        self.seq = 0                            # sequence number of the last event
        self.events = deque(maxlen=3000)        # (seq, method, params)
        self.console = deque(maxlen=1000)
        self.requests = OrderedDict()           # requestId -> dict
        self.scripts = OrderedDict()            # scriptId -> url
        self.paused = None                      # params of Debugger.paused
        self.perf = None                        # last metrics sent by payload.js

    @property
    def connected(self):
        return self.ws is not None

    # ------------------------------------------------------------ connection
    def connect(self):
        if self.ws is not None:
            return
        from websockets.sync.client import connect     # lazy: the browser starts without it
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:%d/json/list" % self.port, timeout=5) as r:
            targets = json.load(r)
        url = next((t.get("webSocketDebuggerUrl") for t in targets if t.get("id") == self.target_id), None)
        if not url:
            raise CdpError("DevTools target of the page was not found")
        # no Origin header (Chromium would reject it) and never through an HTTP proxy
        self.ws = connect(url, max_size=None, proxy=None, open_timeout=5)
        self.scripts.clear()
        self.paused = None
        threading.Thread(target=self._read, args=(self.ws,), daemon=True, name="cdp-reader").start()
        self.call("Page.enable")
        self.call("Runtime.enable")
        self.call("Log.enable")
        self.call("Network.enable", {"maxTotalBufferSize": 50_000_000, "maxResourceBufferSize": 10_000_000})

    def close(self):
        ws, self.ws = self.ws, None
        if ws is not None:
            ws.close()

    def call(self, method, params=None, timeout=20, until_paused=False):
        """Send a command and wait for its reply.

        With ``until_paused`` the call also returns (None) as soon as the debugger pauses: input events and
        evaluations that hit a breakpoint are only answered after the page is resumed.
        """
        ws = self.ws
        if ws is None:
            raise CdpError("not connected")
        mid = next(self._ids)
        slot = [threading.Event(), None]
        with self._lock:
            self._pending[mid] = slot
        try:
            ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
            end = time.monotonic() + timeout
            while not slot[0].wait(0.05):
                if until_paused and self.paused:
                    return None
                if time.monotonic() > end:
                    raise CdpError("%s timed out after %ss" % (method, timeout))
        finally:
            with self._lock:
                self._pending.pop(mid, None)
        reply = slot[1]
        if reply is None:
            raise CdpError("DevTools connection closed")
        if "error" in reply:
            e = reply["error"]
            raise CdpError("%s: %s %s" % (method, e.get("message"), e.get("data", "")))
        return reply.get("result", {})

    # ------------------------------------------------------------ events
    def _read(self, ws):
        try:
            for raw in ws:
                msg = json.loads(raw)
                if "id" in msg:
                    with self._lock:
                        slot = self._pending.get(msg["id"])
                    if slot:
                        slot[1] = msg
                        slot[0].set()
                else:
                    self._event(msg.get("method", ""), msg.get("params", {}))
        except Exception:
            pass
        finally:
            if self.ws is ws:
                self.ws = None
            with self._lock:
                for slot in self._pending.values():
                    slot[0].set()

    def events_since(self, seq, prefix=""):
        with self._lock:
            return [e for e in self.events if e[0] > seq and e[1].startswith(prefix)]

    def _event(self, method, p):
        with self._lock:
            if method == "Runtime.consoleAPICalled":
                args = p.get("args", [])
                text = " ".join(str(a.get("value", a.get("description", a.get("type", "")))) for a in args)
                if text.startswith("__DT__"):           # DevBrowser's own page <-> app bridge
                    if '"t":"perf"' in text:
                        try:
                            self.perf = json.loads(text[6:])
                        except ValueError:
                            pass
                    return
                self.console.append({"level": p.get("type"), "text": text[:4000]})
            elif method == "Runtime.exceptionThrown":
                d = p.get("exceptionDetails", {})
                self.console.append({"level": "exception", "url": d.get("url"), "line": d.get("lineNumber", 0) + 1,
                                     "text": (d.get("exception", {}).get("description") or d.get("text", ""))[:4000]})
            elif method == "Log.entryAdded":
                e = p.get("entry", {})
                self.console.append({"level": e.get("level"), "text": e.get("text", "")[:4000], "url": e.get("url")})
            elif method == "Network.requestWillBeSent":
                r = p["request"]
                self.requests[p["requestId"]] = {
                    "id": p["requestId"], "method": r.get("method"), "url": r.get("url"), "type": p.get("type"),
                    "request_headers": r.get("headers"), "post_data": r.get("postData"), "status": None}
                while len(self.requests) > 1000:
                    self.requests.popitem(last=False)
            elif method == "Network.responseReceived" and p["requestId"] in self.requests:
                r = p["response"]
                self.requests[p["requestId"]].update(status=r.get("status"), mime=r.get("mimeType"),
                                                     response_headers=r.get("headers"))
            elif method == "Network.loadingFinished" and p["requestId"] in self.requests:
                self.requests[p["requestId"]]["bytes"] = p.get("encodedDataLength")
            elif method == "Network.loadingFailed" and p["requestId"] in self.requests:
                self.requests[p["requestId"]]["error"] = p.get("errorText")
            elif method == "Debugger.scriptParsed":
                self.scripts[p["scriptId"]] = p.get("url", "")
                while len(self.scripts) > 2000:
                    self.scripts.popitem(last=False)
                return
            elif method == "Debugger.paused":
                self.paused = p
            elif method == "Debugger.resumed":
                self.paused = None
            self.seq += 1
            self.events.append((self.seq, method, p))
