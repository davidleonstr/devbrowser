#!/usr/bin/env python3
import sys

# QtWebEngineWidgets must be imported before QApplication is created
from PyQt6 import QtWebEngineWidgets  # noqa: F401

from dbrowser.app import main

if __name__ == "__main__":
    sys.exit(main())
