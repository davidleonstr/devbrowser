import sys, os

def restart():
    os.execv(sys.executable, [sys.executable] + sys.argv)