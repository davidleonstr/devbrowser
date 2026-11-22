"""Performance tab: sparklines + Web Vitals cards."""
from collections import deque

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from dbrowser.utils.formatters import human, ms

class Spark(QWidget):
    def __init__(self, title, color, unit="", maxlen=60, fixed_max=None):
        super().__init__()
        self.title, self.color, self.unit, self.fixed_max = title, QColor(color), unit, fixed_max
        self.data = deque(maxlen=maxlen)
        self.setMinimumSize(200, 80)

    def push(self, v):
        self.data.append(v)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#1e1f22"))
        p.setPen(QColor("#9aa0a6"))
        p.setFont(QFont(p.font().family(), 8))
        A = Qt.AlignmentFlag
        p.drawText(QRectF(8, 4, self.width() - 16, 16), A.AlignLeft | A.AlignVCenter, self.title)
        if not self.data:
            return
        p.setPen(self.color)
        p.drawText(QRectF(8, 4, self.width() - 16, 16), A.AlignRight | A.AlignVCenter,
                   f"{self.data[-1]:.1f} {self.unit}".strip())
        mx = self.fixed_max or max(max(self.data), 1) * 1.15
        top, bot = 24, self.height() - 6
        w = self.width() - 12
        n = self.data.maxlen
        path = QPainterPath()
        for i, v in enumerate(self.data):
            x = 6 + w * (i + (n - len(self.data))) / (n - 1)
            y = bot - (bot - top) * min(v / mx, 1.0)
            if i == 0:
                path.moveTo(QPointF(x, y))
            else:
                path.lineTo(QPointF(x, y))
        p.setPen(QPen(self.color, 1.6))
        p.drawPath(path)

class Card(QFrame):
    def __init__(self, title, theme):
        super().__init__()
        self.default = theme.get("value", "#ddd")
        self.setStyleSheet("Card{background:%s;border:1px solid %s;border-radius:6px;}" % (
            theme.get("background", "#1e1f22"), theme.get("border", "#333")))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(0)
        t = QLabel(title)
        t.setStyleSheet("color:%s;font-size:10px;" % theme.get("label", "#9aa0a6"))
        self.val = QLabel("—")
        self.set("—")
        lay.addWidget(t)
        lay.addWidget(self.val)

    def set(self, text, color=None):
        self.val.setText(text)
        self.val.setStyleSheet(f"color:{color or self.default};font-size:17px;font-weight:600;")

class PerfPanel(QWidget):
    def __init__(self, cfg):
        super().__init__()
        st = cfg.get("theme.status", {}) or {}
        self.good, self.warn, self.bad = st.get("good", "#3fb950"), st.get("warn", "#d29922"), st.get("bad", "#f85149")
        self.th = cfg.get("performance.thresholds", {}) or {}
        card_theme = cfg.get("theme.card", {}) or {}

        root = QHBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        left = QVBoxLayout()
        hist = int(cfg.get("performance.history", 60))
        self.fps = Spark("FPS (rAF)", self.good, "fps", maxlen=hist, fixed_max=cfg.get("performance.fps_max", 70))
        self.heap = Spark("JS heap", cfg.get("theme.heap_color", "#7cc4ff"), "MB", maxlen=hist)
        left.addWidget(self.fps)
        left.addWidget(self.heap)
        root.addLayout(left)
        grid = QGridLayout()
        names = ["Worst frame", "DOM nodes", "Event listeners", "Viewport", "Full load (Qt)", "TTFB",
                 "DOMContentLoaded", "Load event", "First Contentful Paint", "Largest Contentful Paint",
                 "Layout shift (CLS)", "Long tasks", "Requests", "Transferred"]
        self.cards = {n: Card(n, card_theme) for n in names}
        for i, n in enumerate(names):
            grid.addWidget(self.cards[n], i // 5, i % 5)
        root.addLayout(grid, 1)

    def rate(self, key, v, invert=False):
        good, ok = self.th.get(key, [float("inf"), float("inf")])
        if invert:
            return self.good if v >= good else (self.warn if v >= ok else self.bad)
        return self.good if v <= good else (self.warn if v <= ok else self.bad)

    def set_load_ms(self, v):
        self.cards["Full load (Qt)"].set(ms(v), self.rate("load", v))

    def update_metrics(self, d):
        c = self.cards
        self.fps.push(d["fps"])
        self.fps.color = QColor(self.rate("fps", d["fps"], invert=True))
        if d["heap"]:
            self.heap.push(d["heap"] / 1048576)
        c["Worst frame"].set(f'{d["worst"]} ms', self.rate("worst_frame", d["worst"]))
        c["DOM nodes"].set(f'{d["dom"]:,}', self.rate("dom_nodes", d["dom"]))
        c["Event listeners"].set(f'{d["listeners"]:,}')
        c["Viewport"].set(f'{d["vw"]}×{d["vh"]} @{d["dpr"]:.2f}x')
        c["TTFB"].set(ms(d["ttfb"]), self.rate("ttfb", d["ttfb"]) if d["ttfb"] else None)
        c["DOMContentLoaded"].set(ms(d["dcl"]))
        c["Load event"].set(ms(d["load"]))
        c["First Contentful Paint"].set(ms(d["fcp"]), self.rate("fcp", d["fcp"]) if d["fcp"] else None)
        c["Largest Contentful Paint"].set(ms(d["lcp"]), self.rate("lcp", d["lcp"]) if d["lcp"] else None)
        c["Layout shift (CLS)"].set(f'{d["cls"]:.3f}', self.rate("cls", d["cls"]))
        c["Long tasks"].set(f'{d["ltN"]} · {d["lt"]:.0f} ms', self.good if d["ltN"] == 0 else self.warn)
        c["Requests"].set(str(d["res"]))
        c["Transferred"].set(human(d["bytes"]))
