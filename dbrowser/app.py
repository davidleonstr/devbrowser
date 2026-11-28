"""Application bootstrap."""
import sys

from PyQt6.QtCore import QCoreApplication, Qt
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QIcon

from .paths import assets
from .config import Config, Prefs
from .theme import apply
from .proxy import runtime as proxy_runtime
from .ai import runtime as ai_runtime

def main(argv=None):
    argv = list(sys.argv if argv is None else argv)

    cfg = Config()
    prefs = Prefs(cfg.user_dir / "preferences.json")
    # The intercepting proxy must be listening, and Chromium's flags set, BEFORE QApplication is created.
    proxy_runtime.setup(cfg, prefs)
    ai_runtime.setup(cfg)      # same rule: the DevTools port is read only at start-up

    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    app = QApplication(argv)
    app.setApplicationName("DevBrowser")
    app.setWindowIcon(QIcon(str(assets.ICON.resolve())))

    apply(app, cfg)

    from .windows.main import MainWindow  # imported after QApplication exists (QtWebEngine requirement)
    win = MainWindow(cfg, prefs, argv[1] if len(argv) > 1 else None)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())