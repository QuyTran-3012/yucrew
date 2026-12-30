from aegisflow.api.system_logs import mask_system_logs


def test_system_logs_mask_controls_and_secrets():
    secret = b"sk-" + b"a" * 48
    lines, cut = mask_system_logs(b"ok\x1b[31m red\x1b[0m\x00\n" + secret + b"\n")
    assert lines == ("ok red", "[line withheld]")
    assert not cut
    assert secret.decode() not in "\n".join(lines)


def test_system_logs_bound_lines_and_encoded_bytes():
    lines, cut = mask_system_logs(("é" * 400 + "\n").encode() * 1100)
    assert cut
    assert len(lines) <= 1000
    assert len("\n".join(lines).encode()) <= 512 * 1024
