def bin2text(raw):
    """Bytes -> (text, encoding). Falls back to latin-1, which round-trips any byte string."""
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("latin-1"), "latin-1"

def text2bin(text, enc):
    try:
        return text.encode(enc)
    except UnicodeEncodeError:
        return text.encode("utf-8")