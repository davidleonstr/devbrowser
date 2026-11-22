"""Minimal HTTP/1.x helpers for the intercepting proxy (standard library only)."""
import gzip
import zlib
from dbrowser.utils.checkers import is_binary

try:                                  # optional: lets the proxy decode "Content-Encoding: br"
    import brotli as _brotli
except ImportError:                   # pragma: no cover
    _brotli = None

# hop-by-hop headers that are never forwarded
REQ_DROP = frozenset(("connection", "proxy-connection", "keep-alive", "transfer-encoding",
                      "proxy-authorization", "te", "trailer", "upgrade"))
RESP_DROP = frozenset(("connection", "proxy-connection", "keep-alive", "transfer-encoding",
                       "content-length", "trailer", "upgrade", "proxy-authenticate"))

class HttpError(Exception):
    pass

def accept_encoding():
    return "gzip, deflate" + (", br" if _brotli else "")

# ----------------------------------------------------------------- headers
def hget(headers, name, default=None):
    n = name.lower()
    for k, v in headers:
        if k.lower() == n:
            return v
    return default

def hdel(headers, name):
    n = name.lower()
    return [(k, v) for k, v in headers if k.lower() != n]

def hset(headers, name, value):
    """Replace the first occurrence (dropping duplicates) or append."""
    n, out, done = name.lower(), [], False
    for k, v in headers:
        if k.lower() == n:
            if not done:
                out.append((k, value))
                done = True
        else:
            out.append((k, v))
    if not done:
        out.append((name, value))
    return out

def build_head(first, headers):
    lines = [first] + ["%s: %s" % (k, v) for k, v in headers]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", "replace")

# ----------------------------------------------------------------- reading
def read_head(rfile, limit=262144):
    """Read a start line + headers. Returns (first_line, [(name, value)]) or None on a clean EOF."""
    line = rfile.readline(65537)
    while line in (b"\r\n", b"\n"):
        line = rfile.readline(65537)
    if not line:
        return None
    first = line.decode("latin-1").rstrip("\r\n")
    headers, total = [], len(line)
    while True:
        l = rfile.readline(65537)
        if not l:
            raise HttpError("connection closed while reading headers")
        total += len(l)
        if total > limit:
            raise HttpError("headers too large")
        if l in (b"\r\n", b"\n"):
            break
        s = l.decode("latin-1").rstrip("\r\n")
        if s[:1] in (" ", "\t") and headers:
            k, v = headers[-1]
            headers[-1] = (k, v + " " + s.strip())
            continue
        k, sep, v = s.partition(":")
        if sep and k.strip():
            headers.append((k.strip(), v.strip()))
    return first, headers

def _read_exact(rfile, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = rfile.read(n - len(buf))
        if not chunk:
            raise HttpError("connection closed before the whole body arrived")
        buf += chunk
    return bytes(buf)

def _read_chunked(rfile):
    body = bytearray()
    while True:
        line = rfile.readline(1024)
        if not line:
            raise HttpError("connection closed inside a chunked body")
        try:
            size = int(line.split(b";")[0].strip() or b"0", 16)
        except ValueError:
            raise HttpError("bad chunk size")
        if size == 0:
            while True:                               # trailers
                t = rfile.readline(65537)
                if t in (b"\r\n", b"\n", b""):
                    break
            break
        body += _read_exact(rfile, size)
        rfile.readline(16)                            # CRLF after the chunk
    return bytes(body)

def read_body(rfile, headers, is_request, method="", status=0):
    if "chunked" in (hget(headers, "transfer-encoding") or "").lower():
        return _read_chunked(rfile)
    cl = hget(headers, "content-length")
    if cl is not None:
        try:
            n = int(cl.split(",")[0].strip())
        except ValueError:
            raise HttpError("bad Content-Length")
        return _read_exact(rfile, n) if n > 0 else b""
    if is_request:
        return b""
    if method == "HEAD" or status in (204, 304) or 100 <= status < 200:
        return b""
    return rfile.read()                                # until the server closes

def decode_body(headers, body):
    """Undo Content-Encoding. Returns (data, was_decoded)."""
    enc = (hget(headers, "content-encoding") or "").lower().replace(" ", "")
    if not enc or enc == "identity" or not body:
        return body, False
    data = body
    try:
        for e in reversed(enc.split(",")):
            if e in ("gzip", "x-gzip"):
                data = gzip.decompress(data)
            elif e == "deflate":
                try:
                    data = zlib.decompress(data)
                except zlib.error:
                    data = zlib.decompress(data, -15)
            elif e == "br" and _brotli:
                data = _brotli.decompress(data)
            elif e == "identity":
                pass
            else:
                return body, False
    except Exception:
        return body, False
    return data, True

# ----------------------------------------------------------------- raw messages
def split_head(raw):
    """Split a raw message into (head bytes, body bytes). Accepts CRLF or bare LF separators."""
    i1, i2 = raw.find(b"\r\n\r\n"), raw.find(b"\n\n")
    c = [(i, n) for i, n in ((i1, 4), (i2, 2)) if i >= 0]
    if not c:
        return raw, b""
    i, n = min(c)
    return raw[:i], raw[i + n:]

def parse_message(raw):
    """raw bytes -> (start line, [(name, value)], body). The head is read as latin-1."""
    head, body = split_head(raw)
    lines = head.decode("latin-1").replace("\r\n", "\n").lstrip("\n").split("\n")
    first, headers = lines[0], []
    for s in lines[1:]:
        k, sep, v = s.partition(":")
        if sep and k.strip():
            headers.append((k.strip(), v.strip()))
    return first, headers, body

def split_request_line(first, default_version="HTTP/1.1"):
    parts = first.strip().split(" ")
    method = parts[0].upper() if parts and parts[0] else "GET"
    if len(parts) >= 3 and parts[-1].upper().startswith("HTTP/"):
        return method, " ".join(parts[1:-1]), parts[-1]
    return method, " ".join(parts[1:]) or "/", default_version

def display_text(raw, limit=200000):
    """Readable version of a raw message for read-only viewers (binary bodies are summarised)."""
    head, body = split_head(raw)
    text = head.decode("latin-1").replace("\r\n", "\n")
    if not body:
        return text + "\n\n"
    if is_binary(body):
        return text + "\n\n[binary body, %d bytes]" % len(body)
    s = body[:limit].decode("utf-8", "replace")
    if len(body) > limit:
        s += "\n\n[truncated: showing %d of %d bytes]" % (limit, len(body))
    return text + "\n\n" + s