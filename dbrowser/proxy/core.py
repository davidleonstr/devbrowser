"""Intercepting HTTP/HTTPS proxy: the engine behind Tools > Proxy.

Chromium is pointed at this proxy (see runtime.py). Every request becomes a Flow. When interception is on,
the request (and optionally the response) is parked until the UI calls release(): forward (optionally with an
edited raw message) or drop. HTTPS is decrypted with certificates from certs.CertAuthority when available,
otherwise it is only tunnelled.
"""
import collections
import os
import re
import select
import socket
import ssl
import sys
import threading
import time
from urllib.parse import urlsplit

from .http import (REQ_DROP, RESP_DROP, HttpError, accept_encoding, build_head, decode_body, hdel, hget,
                   hset, parse_message, read_body, read_head, split_request_line)

Response = collections.namedtuple("Response", "status reason headers body decoded")

class Hold:
    __slots__ = ("ev", "action", "raw")

    def __init__(self):
        self.ev = threading.Event()
        self.action = "forward"
        self.raw = None

class Flow:
    """One request/response pair. states: pending, held-req, sent, held-resp, done, dropped, error, tunnel"""

    def __init__(self, fid, scheme, host, port, method, target, headers, body, version):
        self.id = fid
        self.t = time.time()
        self.scheme, self.host, self.port = scheme, host, port
        self.method, self.target, self.version = method, target, version
        self.req_headers, self.req_body = headers, body
        self.status, self.reason = 0, ""
        self.resp_headers, self.resp_body = [], b""
        self.truncated = False
        self.state = "pending"
        self.error = ""
        self.note = ""
        self.ms = 0
        self.hold = None

    @property
    def url(self):
        dp = 443 if self.scheme == "https" else 80
        h = "[%s]" % self.host if ":" in self.host else self.host
        return "%s://%s%s%s" % (self.scheme, h, "" if self.port == dp else ":%d" % self.port, self.target)

    @property
    def mime(self):
        return (hget(self.resp_headers, "content-type") or "").split(";")[0].strip()

    @property
    def ext(self):
        return os.path.splitext(self.target.split("?")[0])[1].lstrip(".").lower()

    def raw_request(self):
        return build_head("%s %s %s" % (self.method, self.target, self.version), self.req_headers) + self.req_body

    def raw_response(self):
        first = ("HTTP/1.1 %d %s" % (self.status, self.reason)).rstrip()
        return build_head(first, self.resp_headers) + self.resp_body

# ---------------------------------------------------------------------- upstream
def _open_upstream(scheme, host, port, timeout, verify):
    s = socket.create_connection((host, port), timeout=timeout)
    if scheme == "https":
        ctx = ssl.create_default_context()
        if not verify:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        ctx.set_alpn_protocols(["http/1.1"])
        try:
            s = ctx.wrap_socket(s, server_hostname=host)
        except Exception:
            s.close()
            raise
    return s

def fetch(scheme, host, port, method, target, headers, body, version, timeout=30, verify=True):
    """Perform one request against the real server (new connection, Connection: close)."""
    h = [(k, v) for k, v in headers if k.lower() not in REQ_DROP]
    if hget(h, "accept-encoding") is not None:        # only ask for what we can decode
        h = hset(h, "Accept-Encoding", accept_encoding())
    h = hdel(h, "content-length")
    if body or method in ("POST", "PUT", "PATCH"):
        h.append(("Content-Length", str(len(body))))
    if hget(h, "host") is None:
        dp = 443 if scheme == "https" else 80
        h.insert(0, ("Host", host if port == dp else "%s:%d" % (host, port)))
    h.append(("Connection", "close"))
    s = _open_upstream(scheme, host, port, timeout, verify)
    try:
        s.sendall(build_head("%s %s %s" % (method, target, version), h) + body)
        rf = s.makefile("rb")
        while True:
            head = read_head(rf)
            if head is None:
                raise HttpError("the server closed the connection without answering")
            first, rh = head
            parts = first.split(" ", 2)
            if len(parts) < 2 or not parts[0].upper().startswith("HTTP/") or not parts[1].isdigit():
                raise HttpError("bad status line: %r" % first[:80])
            status = int(parts[1])
            if 100 <= status < 200 and status != 101:
                continue
            break
        reason = parts[2] if len(parts) > 2 else ""
        raw = read_body(rf, rh, is_request=False, method=method, status=status)
    finally:
        s.close()
    data, decoded = decode_body(rh, raw)
    if decoded:
        rh = hdel(rh, "content-encoding")
    if decoded or hget(rh, "content-length") is not None:
        rh = hset(hdel(rh, "transfer-encoding"), "Content-Length", str(len(data)))
    return Response(status, reason, rh, data, decoded)

def _pending(s):
    return s.pending() if isinstance(s, ssl.SSLSocket) else 0

def _relay(a, b):
    """Copy bytes both ways until one side closes (tunnels and WebSockets)."""
    socks = [a, b]
    try:
        while True:
            ready = [s for s in socks if _pending(s)] or select.select(socks, [], [])[0]
            for s in ready:
                data = s.recv(65536)
                if not data:
                    return
                while _pending(s):
                    data += s.recv(_pending(s))
                (b if s is a else a).sendall(data)
    except (OSError, ValueError):
        return

class ProxyCore:
    def __init__(self, settings, ca=None):
        self.s = settings
        self.ca = ca
        self.hook = None                 # callable(kind, flow); kinds: add, update, hold
        self.flows = {}                  # id -> Flow, insertion ordered
        self.held = {}                   # id -> Flow
        self._lock = threading.RLock()
        self._next = 1
        self.sock = None
        self.port = 0
        self.running = False
        self._scope_key, self._scope_res = None, []

    @property
    def timeout(self):
        return float(self.s.get("timeout_s", 30))

    @property
    def mitm_ok(self):
        return bool(self.s.get("mitm", True) and self.ca is not None and self.ca.ready)

    # ------------------------------------------------------------------ lifecycle
    def bind(self):
        host = self.s.get("host", "127.0.0.1")
        err = None
        for port in (int(self.s.get("port", 8080)), 0):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if sys.platform != "win32":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
            except OSError as e:
                err = e
                sock.close()
                continue
            sock.listen(128)
            self.sock = sock
            self.port = sock.getsockname()[1]
            return self.port
        raise err or OSError("cannot bind the proxy port")

    def start(self):
        self.running = True
        threading.Thread(target=self._accept, daemon=True, name="proxy-accept").start()

    def stop(self):
        self.running = False
        self.release_all("drop")
        try:
            self.sock.close()
        except (OSError, AttributeError):
            pass

    def _accept(self):
        while self.running:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                break
            threading.Thread(target=self._client, args=(conn,), daemon=True, name="proxy-conn").start()

    # ------------------------------------------------------------------ flows
    def _emit(self, kind, fl):
        h = self.hook
        if h:
            try:
                h(kind, fl)
            except Exception:
                pass

    def _new_flow(self, scheme, host, port, method, target, headers, body, version):
        with self._lock:
            fid = self._next
            self._next += 1
            fl = Flow(fid, scheme, host, port, method, target, list(headers), body, version)
            self.flows[fid] = fl
            extra = len(self.flows) - int(self.s.get("max_history", 2000))
            if extra > 0:
                for old in list(self.flows)[:extra]:
                    if old not in self.held:
                        del self.flows[old]
        self._emit("add", fl)
        return fl

    def clear(self):
        with self._lock:
            for fid in [f for f in self.flows if f not in self.held]:
                del self.flows[fid]

    def snapshot(self):
        with self._lock:
            return list(self.flows.values())

    # ------------------------------------------------------------------ scope / filters
    def in_scope(self, fl):
        pats = tuple(self.s.get("scope") or ())
        if not pats:
            return True
        if pats != self._scope_key:
            res = []
            for p in pats:
                try:
                    res.append(re.compile(p))
                except re.error:
                    res.append(re.compile(re.escape(p)))
            self._scope_key, self._scope_res = pats, res
        return any(r.search(fl.url) for r in self._scope_res)

    def is_static(self, fl):
        return fl.ext in (self.s.get("skip_ext") or ())

    def _should_hold(self, fl, stage):
        s = self.s
        if not s.get("intercept"):
            return False
        if stage == "resp" and not s.get("intercept_responses"):
            return False
        if s.get("scope_only") and not self.in_scope(fl):
            return False
        if s.get("skip_static") and self.is_static(fl):
            return False
        return True

    # ------------------------------------------------------------------ holding
    def _hold(self, fl, state):
        h = Hold()
        with self._lock:
            fl.hold, fl.state = h, state
            self.held[fl.id] = fl
        self._emit("hold", fl)
        h.ev.wait()
        with self._lock:
            self.held.pop(fl.id, None)
            fl.hold = None
        return h.action, h.raw

    def release(self, fid, action="forward", raw=None):
        with self._lock:
            fl = self.held.get(fid)
            h = fl.hold if fl else None
        if h is not None:
            h.action, h.raw = action, raw
            h.ev.set()

    def release_all(self, action="forward"):
        with self._lock:
            hs = [f.hold for f in self.held.values() if f.hold]
        for h in hs:
            h.action, h.raw = action, None
            h.ev.set()

    # ------------------------------------------------------------------ match & replace
    def _rules(self, target):
        return [r for r in (self.s.get("rules") or [])
                if r.get("enabled", True) and r.get("target") == target and r.get("match")]

    @staticmethod
    def _sub(rule, text, as_bytes_text):
        m, rep = rule["match"], rule.get("replace", "")
        if as_bytes_text:                                 # text is a latin-1 view of utf-8 bytes
            m, rep = m.encode("utf-8").decode("latin-1"), rep.encode("utf-8").decode("latin-1")
        if rule.get("regex"):
            try:
                return re.sub(m, rep, text, flags=re.M)
            except (re.error, IndexError):
                return text
        return text.replace(m, rep)

    def _fix_req_cl(self, fl):
        if self.s.get("auto_content_length", True):
            h = hdel(fl.req_headers, "transfer-encoding")
            if fl.req_body or hget(h, "content-length") is not None:
                h = hset(h, "Content-Length", str(len(fl.req_body)))
            fl.req_headers = h

    def _fix_resp_cl(self, fl, n):
        if self.s.get("auto_content_length", True):
            h = hdel(fl.resp_headers, "transfer-encoding")
            if hget(h, "content-length") is not None:
                h = hset(h, "Content-Length", str(n))
            fl.resp_headers = h

    def _set_request_line(self, fl, first):
        fl.method, fl.target, fl.version = split_request_line(first, fl.version)

    def _rules_request(self, fl):
        hr, br = self._rules("Request header"), self._rules("Request body")
        if hr:
            head = build_head("%s %s %s" % (fl.method, fl.target, fl.version), fl.req_headers).decode("latin-1")
            for r in hr:
                head = self._sub(r, head, True)
            first, headers, _ = parse_message(head.encode("latin-1", "replace"))
            self._set_request_line(fl, first)
            fl.req_headers = headers
        if br and fl.req_body:
            try:
                text = fl.req_body.decode("utf-8")
            except UnicodeDecodeError:
                text = None
            if text is not None:
                for r in br:
                    text = self._sub(r, text, False)
                fl.req_body = text.encode("utf-8")
        if hr or br:
            self._fix_req_cl(fl)

    def _rules_response(self, fl):
        hr, br = self._rules("Response header"), self._rules("Response body")
        if hr:
            head = build_head(("HTTP/1.1 %d %s" % (fl.status, fl.reason)).rstrip(), fl.resp_headers).decode("latin-1")
            for r in hr:
                head = self._sub(r, head, True)
            self._apply_status_line_and_headers(fl, head.encode("latin-1", "replace"))
        if br and fl.resp_body and not fl.truncated:
            try:
                text = fl.resp_body.decode("utf-8")
            except UnicodeDecodeError:
                text = None
            if text is not None:
                for r in br:
                    text = self._sub(r, text, False)
                fl.resp_body = text.encode("utf-8")
        if hr or br:
            self._fix_resp_cl(fl, len(fl.resp_body))

    def _apply_status_line_and_headers(self, fl, raw):
        first, headers, _ = parse_message(raw)
        parts = first.split(" ", 2)
        if len(parts) >= 2 and parts[1].isdigit():
            fl.status = int(parts[1])
            fl.reason = parts[2] if len(parts) > 2 else ""
        fl.resp_headers = headers

    # ------------------------------------------------------------------ edits from the UI
    def _edit_request(self, fl, raw):
        first, headers, body = parse_message(raw)
        self._set_request_line(fl, first)
        fl.req_headers, fl.req_body = headers, body
        self._fix_req_cl(fl)

    def _edit_response(self, fl, raw):
        first, headers, body = parse_message(raw)
        self._apply_status_line_and_headers(fl, raw)
        fl.resp_body = body
        self._fix_resp_cl(fl, len(body))

    # ------------------------------------------------------------------ connections
    def _plain(self, sock, status, text):
        body = text.encode("utf-8")
        try:
            sock.sendall(build_head("HTTP/1.1 %d %s" % (status, "OK" if status == 200 else "Error"),
                                    [("Content-Type", "text/plain; charset=utf-8"),
                                     ("Content-Length", str(len(body))), ("Connection", "close")]) + body)
        except OSError:
            pass

    def _client(self, conn):
        try:
            conn.settimeout(self.timeout)
            self._loop(conn, conn.makefile("rb"), None)
        except (OSError, HttpError, ValueError):
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _loop(self, sock, rfile, ctx):
        while self.running:
            head = read_head(rfile)
            if head is None:
                return
            first, headers = head
            if len(first.split(" ")) < 2:
                self._plain(sock, 400, "Bad request")
                return
            method, target, version = split_request_line(first)
            if method == "CONNECT" and ctx is None:
                self._connect(sock, target)
                return
            if (hget(headers, "expect") or "").lower() == "100-continue":
                sock.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
            body = read_body(rfile, headers, is_request=True)
            dest = self._resolve(target, headers, ctx)
            if dest is None:
                self._plain(sock, 400, "Cannot work out the destination of this request")
                return
            scheme, host, port, path = dest
            if host in ("127.0.0.1", "localhost", "::1") and port == self.port:
                self._plain(sock, 200, "DevBrowser proxy is running.")
                return
            if not self._serve(sock, method, scheme, host, port, path, headers, body, version):
                return

    @staticmethod
    def _resolve(target, headers, ctx):
        if ctx:
            return ctx[0], ctx[1], ctx[2], target
        if "://" in target[:12]:
            u = urlsplit(target)
            if not u.hostname:
                return None
            scheme = u.scheme.lower()
            port = u.port or (443 if scheme == "https" else 80)
            return scheme, u.hostname, port, (u.path or "/") + ("?" + u.query if u.query else "")
        h = hget(headers, "host")
        if not h:
            return None
        host, _, p = h.rpartition(":") if h.count(":") == 1 else (h, "", "")
        host = (host or h).strip("[]")
        return "http", host, int(p) if p.isdigit() else 80, target

    def _connect(self, sock, target):
        host, _, p = target.rpartition(":")
        host = host.strip("[]")
        try:
            port = int(p)
        except ValueError:
            self._plain(sock, 400, "Bad CONNECT target")
            return
        passthrough = any(re.search(x, host) for x in (self.s.get("tls_passthrough") or ()) if x)
        if not self.mitm_ok or passthrough:
            self._tunnel(sock, host, port)
            return
        try:
            sock.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            tls = self.ca.server_context(host).wrap_socket(sock, server_side=True)
        except (ssl.SSLError, OSError):
            return
        try:
            tls.settimeout(self.timeout)
            self._loop(tls, tls.makefile("rb"), ("https", host, port))
        finally:
            try:
                tls.close()
            except OSError:
                pass

    def _tunnel(self, sock, host, port):
        fl = self._new_flow("https", host, port, "CONNECT", "", [], b"", "HTTP/1.1")
        try:
            up = socket.create_connection((host, port), timeout=self.timeout)
        except OSError as e:
            fl.state, fl.error = "error", str(e)
            self._emit("update", fl)
            self._plain(sock, 502, "Cannot reach %s:%d: %s" % (host, port, e))
            return
        fl.state, fl.note = "tunnel", "not decrypted"
        self._emit("update", fl)
        try:
            sock.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            sock.settimeout(None)
            up.settimeout(None)
            _relay(sock, up)
        finally:
            up.close()

    # ------------------------------------------------------------------ one request
    @staticmethod
    def _wants_close(headers, version):
        c = (hget(headers, "connection") or "").lower()
        return "close" in c or (version.upper() == "HTTP/1.0" and "keep-alive" not in c)

    def _serve(self, sock, method, scheme, host, port, path, headers, body, version):
        """Handle one request. Returns True if the client connection can be reused."""
        close = self._wants_close(headers, version)
        fl = self._new_flow(scheme, host, port, method, path, headers, body, version)
        try:
            self._rules_request(fl)
            if self._should_hold(fl, "req"):
                act, raw = self._hold(fl, "held-req")
                if act == "drop":
                    fl.state = "dropped"
                    self._emit("update", fl)
                    return False
                if raw is not None:
                    self._edit_request(fl, raw)
            fl.state = "sent"
            self._emit("update", fl)

            if (hget(fl.req_headers, "upgrade") or "").lower() == "websocket":
                return self._websocket(sock, fl)

            t0 = time.perf_counter()
            try:
                r = fetch(fl.scheme, fl.host, fl.port, fl.method, fl.target, fl.req_headers, fl.req_body,
                          fl.version, self.timeout, bool(self.s.get("verify_upstream", True)))
            except (OSError, HttpError, ValueError) as e:
                fl.ms = int((time.perf_counter() - t0) * 1000)
                fl.state, fl.error = "error", "%s: %s" % (type(e).__name__, e)
                self._emit("update", fl)
                self._plain(sock, 502, "DevBrowser proxy could not complete the request:\n%s" % fl.error)
                return False
            fl.ms = int((time.perf_counter() - t0) * 1000)

            big = len(r.body) > int(self.s.get("max_body_bytes", 10000000))
            fl.status, fl.reason, fl.resp_headers = r.status, r.reason, list(r.headers)
            if big:
                fl.resp_body, fl.truncated = r.body[:int(self.s.get("max_body_bytes", 10000000))], True
            else:
                fl.resp_body = r.body
                self._rules_response(fl)
                if self._should_hold(fl, "resp"):
                    self._emit("update", fl)
                    act, raw = self._hold(fl, "held-resp")
                    if act == "drop":
                        fl.state = "dropped"
                        self._emit("update", fl)
                        return False
                    if raw is not None:
                        self._edit_response(fl, raw)
            payload = r.body if big else fl.resp_body
            fl.state = "done"
            self._emit("update", fl)
            return self._send_response(sock, fl, payload, close)
        except Exception as e:                           # client went away, or a bug: never kill the thread
            if fl.state not in ("done", "dropped"):
                fl.state, fl.error = "error", "%s: %s" % (type(e).__name__, e)
                self._emit("update", fl)
            return False

    def _send_response(self, sock, fl, payload, close):
        status = fl.status
        h = [(k, v) for k, v in fl.resp_headers if k.lower() not in RESP_DROP]
        nobody = fl.method == "HEAD" or status in (204, 304) or 100 <= status < 200
        if nobody:
            cl = hget(fl.resp_headers, "content-length")
            if cl is not None and fl.method == "HEAD":
                h.append(("Content-Length", cl))
            payload = b""
        else:
            h.append(("Content-Length", str(len(payload))))
        h.append(("Connection", "close" if close else "keep-alive"))
        first = ("HTTP/1.1 %d %s" % (status, fl.reason)).rstrip()
        sock.sendall(build_head(first, h) + payload)
        return not close

    def _websocket(self, sock, fl):
        up = _open_upstream(fl.scheme, fl.host, fl.port, self.timeout, bool(self.s.get("verify_upstream", True)))
        try:
            up.sendall(build_head("%s %s %s" % (fl.method, fl.target, fl.version), fl.req_headers))
            fl.status, fl.state = 101, "done"
            fl.note = "WebSocket (tunnelled, frames not inspected)"
            self._emit("update", fl)
            sock.settimeout(None)
            up.settimeout(None)
            _relay(sock, up)
        finally:
            up.close()
        return False

    # ------------------------------------------------------------------ Repeater
    def send_raw(self, scheme, host, port, raw, verify=None):
        """Send an arbitrary raw request (Repeater). Returns dict(raw, status, ms, error, decoded)."""
        first, headers, body = parse_message(raw)
        method, target, version = split_request_line(first)
        t0 = time.perf_counter()
        try:
            r = fetch(scheme, host, port, method, target, headers, body, version, self.timeout,
                      bool(self.s.get("verify_upstream", True)) if verify is None else verify)
        except (OSError, HttpError, ValueError) as e:
            return {"raw": b"", "status": 0, "ms": int((time.perf_counter() - t0) * 1000),
                    "error": "%s: %s" % (type(e).__name__, e), "decoded": False}
        resp = build_head(("HTTP/1.1 %d %s" % (r.status, r.reason)).rstrip(), r.headers) + r.body
        return {"raw": resp, "status": r.status, "ms": int((time.perf_counter() - t0) * 1000),
                "error": "", "decoded": r.decoded}