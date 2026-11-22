from PyQt6.QtGui import QFontDatabase

def mono(size=9):
    f = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    f.setPointSize(size)
    return f