"""Opens Chromium's DevTools Protocol (CDP) port for the agent.

Chromium reads this only at start-up, so setup() must run BEFORE QApplication is created.
The port is random, bound to 127.0.0.1 and only opened when ``ai.enabled`` is true. Left alone, QtWebEngine
adds ``--remote-allow-origins=*``; we pin it to an unusable origin so web pages are refused (our client sends
no Origin header). Other programs running on this computer could still connect. Set ``ai.enabled`` to false
to keep the port closed.
"""
import os
import socket

port = 0        # 0 = agent disabled

def setup(cfg):
    global port
    if not cfg.get("ai.enabled", True):
        return
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    os.environ["QTWEBENGINE_REMOTE_DEBUGGING"] = "127.0.0.1:%d" % port
    old = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
    if "--remote-allow-origins" not in old:
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = (old + " --remote-allow-origins=http://devbrowser.invalid").strip()
