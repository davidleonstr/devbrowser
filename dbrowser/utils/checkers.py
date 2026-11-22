def is_binary(body):
    if not body:
        return False
    sample = body[:4096]
    if b"\x00" in sample:
        return True
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError as e:
        return e.start < len(sample) - 4                # a cut multi-byte char at the end is fine
    return False