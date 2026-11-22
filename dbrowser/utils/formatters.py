def n1(v):
    return "–" if not v else ("%g" % round(v, 1))

def ms(v):
    return "—" if not v else (f"{v:.0f} ms" if v < 10000 else f"{v / 1000:.1f} s")

def human(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024

def mmss(ms):
    s = int(ms // 1000)
    return f"{s // 60:02d}:{s % 60:02d}"

def rn2n(text):
    return text.replace("\r\n", "\n")