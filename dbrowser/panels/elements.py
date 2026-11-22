"""Elements tab: box model, properties tree, live editing."""
import html as _html
import json

from PyQt6.QtCore import QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
                             QPushButton, QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                             QWidget)

from dbrowser.utils.fonts import mono
from dbrowser.utils.formatters import n1

class BoxModelWidget(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(170)
        self.m = self.b = self.p = (0, 0, 0, 0)
        self.cw = self.ch = 0

    def set_values(self, m, b, p, cw, ch):
        self.m, self.b, self.p, self.cw, self.ch = m, b, p, cw, ch
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        f = p.font()
        f.setPointSize(8)
        p.setFont(f)
        rect = QRectF(8, 4, self.width() - 16, self.height() - 8)
        pad = max(16.0, min(28.0, (min(rect.width(), rect.height()) - 30) / 6))
        layers = [("margin", QColor("#f6b26b"), self.m), ("border", QColor("#ffe599"), self.b),
                  ("padding", QColor("#93c47d"), self.p)]
        r = rect
        A = Qt.AlignmentFlag
        for name, col, (t, rt, bt, l) in layers:
            p.setPen(QPen(QColor(0, 0, 0, 90), 1, Qt.PenStyle.DashLine))
            p.setBrush(col)
            p.drawRect(r)
            p.setPen(QColor("#222"))
            p.drawText(r.adjusted(5, 1, 0, 0), A.AlignTop | A.AlignLeft, name)
            p.drawText(QRectF(r.left(), r.top(), r.width(), pad), A.AlignCenter, n1(t))
            p.drawText(QRectF(r.left(), r.bottom() - pad, r.width(), pad), A.AlignCenter, n1(bt))
            p.drawText(QRectF(r.left(), r.top(), pad, r.height()), A.AlignCenter, n1(l))
            p.drawText(QRectF(r.right() - pad, r.top(), pad, r.height()), A.AlignCenter, n1(rt))
            r = r.adjusted(pad, pad, -pad, -pad)
        p.setPen(QPen(QColor(0, 0, 0, 90), 1, Qt.PenStyle.DashLine))
        p.setBrush(QColor("#6fa8dc"))
        p.drawRect(r)
        p.setPen(QColor("#10243a"))
        p.drawText(r, A.AlignCenter, f"{n1(self.cw) if self.cw else '0'} × {n1(self.ch) if self.ch else '0'}")

class ElementsPanel(QWidget):
    js = pyqtSignal(str)

    def __init__(self, cfg):
        super().__init__()
        self.cur = None
        self._loading = False
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)

        bar = QHBoxLayout()
        self.sel_edit = QLineEdit()
        self.sel_edit.setPlaceholderText("Select by CSS selector (Enter)")
        self.sel_edit.returnPressed.connect(
            lambda: self.js.emit(f"window.__dt&&__dt.selectBySelector({json.dumps(self.sel_edit.text())})"))
        bar.addWidget(self.sel_edit, 1)
        for label, code in [("↑ Parent", "selectParent()"), ("↓ Child", "selectChild()"),
                            ("← Prev", "selectSibling(-1)"), ("→ Next", "selectSibling(1)"),
                            ("Scroll to", "reveal()"), ("Hide/Show", "toggleHide()"),
                            ("Delete", "remove()"), ("Deselect", "clear()")]:
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, c=code: self.js.emit("window.__dt&&__dt." + c))
            bar.addWidget(b)
        cp = QPushButton("Copy selector")
        cp.clicked.connect(lambda: self.cur and QApplication.clipboard().setText(self.cur["selector"]))
        bar.addWidget(cp)
        root.addLayout(bar)

        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel("Nothing selected — turn on Inspect and click an element")
        self.title.setFont(mono(10))
        self.title.setTextFormat(Qt.TextFormat.RichText)
        self.box = BoxModelWidget()
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Property", "Value"])
        self.tree.setAlternatingRowColors(True)
        self.tree.setColumnWidth(0, 180)
        self.tree.header().setStretchLastSection(True)
        ll.addWidget(self.title)
        ll.addWidget(self.box)
        split.addWidget(left)
        split.addWidget(self.tree)

        right = QWidget()
        form = QVBoxLayout(right)
        form.setContentsMargins(0, 0, 0, 0)
        self.id_edit, self.cls_edit, self.text_edit = QLineEdit(), QLineEdit(), QLineEdit()
        for lab, w in (("id", self.id_edit), ("class", self.cls_edit), ("text (leaf nodes)", self.text_edit)):
            row = QHBoxLayout()
            l = QLabel(lab)
            l.setFixedWidth(100)
            row.addWidget(l)
            row.addWidget(w)
            form.addLayout(row)
            w.returnPressed.connect(self.apply_attrs)
        form.addWidget(QLabel("inline style (applies live)"))
        self.style_edit = QPlainTextEdit()
        self.style_edit.setFont(mono(10))
        self.style_edit.setPlaceholderText("color: tomato; margin: 12px; padding: 8px 16px;")
        self.style_edit.setFixedHeight(64)
        form.addWidget(self.style_edit)
        ab = QPushButton("Apply id / class / text / style")
        ab.clicked.connect(self.apply_attrs)
        form.addWidget(ab)
        form.addWidget(QLabel("outerHTML"))
        self.html_edit = QPlainTextEdit()
        self.html_edit.setFont(mono(9))
        form.addWidget(self.html_edit, 1)
        hb = QPushButton("Apply HTML")
        hb.clicked.connect(lambda: self.cur and self.js.emit(
            f"window.__dt&&__dt.applyHtml({json.dumps(self.html_edit.toPlainText())})"))
        form.addWidget(hb)
        split.addWidget(right)
        split.setSizes([330, 420, 380])
        self.split = split
        root.addWidget(split, 1)

        self._style_timer = QTimer(self)
        self._style_timer.setSingleShot(True)
        self._style_timer.setInterval(int(cfg.get("inspector.style_apply_delay_ms", 250)))
        self._style_timer.timeout.connect(self._apply_style)
        self.style_edit.textChanged.connect(lambda: (not self._loading) and self._style_timer.start())

    def _apply_style(self):
        if self.cur:
            self.js.emit(f"window.__dt&&__dt.apply({json.dumps({'style': self.style_edit.toPlainText().strip()})})")

    def apply_attrs(self):
        if not self.cur:
            return
        o = {"id": self.id_edit.text().strip(), "cls": self.cls_edit.text().strip(),
             "style": self.style_edit.toPlainText().strip()}
        if self.cur.get("children", 1) == 0:
            o["text"] = self.text_edit.text()
        self.js.emit(f"window.__dt&&__dt.apply({json.dumps(o)})")

    @staticmethod
    def _set(widget, text):
        if widget.hasFocus():
            return
        if isinstance(widget, QLineEdit):
            widget.setText(text)
        else:
            widget.setPlainText(text)

    def clear(self):
        self.cur = None
        self.title.setText("Nothing selected — turn on Inspect and click an element")
        self.tree.clear()
        self.box.set_values((0,) * 4, (0,) * 4, (0,) * 4, 0, 0)
        self._loading = True
        for w in (self.id_edit, self.cls_edit, self.text_edit):
            w.clear()
        self.style_edit.clear()
        self.html_edit.clear()
        self._loading = False

    def update_info(self, d):
        self.cur = d
        esc = _html.escape
        self.title.setText(
            f'&lt;<b style="color:#e06c75">{esc(d["tag"])}</b>'
            f'<span style="color:#d19a66">{"#" + esc(d["id"]) if d["id"] else ""}</span>'
            f'<span style="color:#98c379">{"".join("." + esc(c) for c in d["cls"])}</span>&gt;'
            f'&nbsp;<span style="color:#888">{d["rect"]["w"]:.0f} × {d["rect"]["h"]:.0f}</span>')
        self.box.set_values(d["m"], d["b"], d["p"], d["cw"], d["ch"])
        self._loading = True
        self._set(self.id_edit, d["id"])
        self._set(self.cls_edit, " ".join(d["cls"]))
        self._set(self.text_edit, d["text"])
        self._set(self.style_edit, d["style"])
        self._set(self.html_edit, d["html"])
        self.text_edit.setEnabled(d["children"] == 0)
        self._loading = False
        self._fill_tree(d)

    def _fill_tree(self, d):
        self.tree.clear()
        bold = QFont()
        bold.setBold(True)

        def section(name, rows, expand=True):
            top = QTreeWidgetItem([name])
            top.setFont(0, bold)
            self.tree.addTopLevelItem(top)
            for k, v in rows:
                it = QTreeWidgetItem([k, v])
                it.setToolTip(1, v)
                top.addChild(it)
            top.setExpanded(expand)
            return top

        r = d["rect"]
        section("Element", [
            ("tag", d["tag"]), ("id", d["id"] or "—"), ("classes", " ".join(d["cls"]) or "—"),
            ("selector", d["selector"]), ("position (page)", f"{r['x']:.1f}, {r['y']:.1f}"),
            ("size", f"{r['w']:.1f} × {r['h']:.1f}"),
            ("margin  T R B L", " ".join(n1(v) for v in d["m"])),
            ("border  T R B L", " ".join(n1(v) for v in d["b"])),
            ("padding T R B L", " ".join(n1(v) for v in d["p"])),
            ("children", str(d["children"])), ("role", d["role"] or "—")])
        lis = d["listeners"]
        top = QTreeWidgetItem([f"Event listeners ({len(lis)})"])
        top.setFont(0, bold)
        self.tree.addTopLevelItem(top)
        for l in lis:
            flags = " ".join(x for x, on in (("capture", l["capture"]), ("once", l["once"]),
                                             ("passive", l["passive"])) if on)
            it = QTreeWidgetItem([l["type"], f'{l["kind"]} {flags}'.strip()])
            sub = QTreeWidgetItem(["handler", l["src"]])
            sub.setToolTip(1, l["src"])
            it.addChild(sub)
            top.addChild(it)
        top.setExpanded(True)
        section("Attributes", list(d["attrs"].items()), True)
        section("Computed", [(k, v) for k, v in d["computed"].items() if v], False)
