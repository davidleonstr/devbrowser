"""Network tab: request log from the profile's URL interceptor."""
import time

from PyQt6.QtWidgets import (QCheckBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton,
                             QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

class NetworkPanel(QWidget):
    def __init__(self, cfg):
        super().__init__()
        self.max_rows = int(cfg.get("network.max_rows", 3000))
        self.t0 = time.perf_counter()
        self.n = 0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        bar = QHBoxLayout()
        clear = QPushButton("Clear")
        clear.clicked.connect(self.clear)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter by URL / type / method")
        self.filter.textChanged.connect(self.apply_filter)
        self.preserve = QCheckBox("Preserve log")
        self.count = QLabel("0 requests")
        bar.addWidget(clear)
        bar.addWidget(self.filter, 1)
        bar.addWidget(self.preserve)
        bar.addWidget(self.count)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["#", "Time", "Method", "Type", "URL"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        h = self.tree.header()
        h.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        for i in range(4):
            h.setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        lay.addLayout(bar)
        lay.addWidget(self.tree, 1)

    def clear(self):
        self.tree.clear()
        self.n = 0
        self.t0 = time.perf_counter()
        self.count.setText("0 requests")

    def add(self, method, rtype, url):
        if url.startswith(("devtools:", "qrc:", "chrome-devtools:")):
            return
        self.n += 1
        it = QTreeWidgetItem([str(self.n), f"+{time.perf_counter() - self.t0:.2f}s", method, rtype, url])
        it.setToolTip(4, url)
        self.tree.addTopLevelItem(it)
        self.count.setText(f"{self.n} requests")
        s = self.filter.text().lower()
        if s:
            it.setHidden(s not in (method + rtype + url).lower())
        if self.tree.topLevelItemCount() > self.max_rows:
            self.tree.takeTopLevelItem(0)

    def apply_filter(self):
        s = self.filter.text().lower()
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            it.setHidden(bool(s) and s not in " ".join(it.text(c) for c in range(2, 5)).lower())
