"""Starts the proxy before the QApplication exists and tells Chromium to use it.

Chromium reads its flags only at start-up, so the proxy must be listening (and its port known) before
QApplication is created. This is called from app.main(). If anything fails the browser simply starts
without the proxy feature.
"""
import os
import sys

from dbrowser.constants.proxy import CA_DIR_NAME, PERSISTED
from dbrowser.paths import dirs

from .certs import CertAuthority
from .core import ProxyCore

core = None     # ProxyCore or None
ca = None       # CertAuthority or None

def setup(cfg, prefs):
    global core, ca
    user = cfg.get("proxy", {})
    s = {**(user if isinstance(user, dict) else {})}
    for key in PERSISTED:
        v = prefs.get("proxy_" + key)
        if v is not None:
            s[key] = v
    if not s.get("enabled", True):
        return None
    try:
        ca = CertAuthority(dirs.user() / CA_DIR_NAME) if s.get("mitm", True) else None
        c = ProxyCore(s, ca)
        c.bind()
    except Exception as e:
        print("[devbrowser] proxy disabled: %s" % e, file=sys.stderr)
        return None

    host = s.get("host", "127.0.0.1")
    if host in ("0.0.0.0", ""):
        host = "127.0.0.1"
    flags = ["--proxy-server=http://%s:%d" % (host, c.port)]
    if s.get("intercept_localhost", True):
        flags.append("--proxy-bypass-list=<-loopback>")
    if c.mitm_ok:
        flags.append("--ignore-certificate-errors-spki-list=%s" % ca.spki)
    old = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "").strip()
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = (old + " " + " ".join(flags)).strip()

    c.start()
    core = c
    return c