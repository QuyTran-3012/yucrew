import hashlib
import json
import struct

import pytest

from aegisflow.design.browser import read_results
from aegisflow.design.errors import DesignRejected


def png(width=1, height=1):
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", width, height)
        + b"\x08\x02\x00\x00\x00"
        + b"\x00" * 4
    )


def result(data):
    return [
        {
            "key": "one",
            "status": "ok",
            "screenshot": {"file": "0.png", "sha256": hashlib.sha256(data).hexdigest()},
        }
    ]


def test_read_rejects_symlink(tmp_path):
    data = png()
    (tmp_path / "result.json").write_text(json.dumps(result(data)))
    (tmp_path / "source").write_bytes(data)
    (tmp_path / "0.png").symlink_to(tmp_path / "source")
    with pytest.raises(DesignRejected, match="browser_result_invalid"):
        read_results(tmp_path, ("one",))


def test_read_rejects_oversized_image(tmp_path):
    data = png() + b"x" * (8 * 1024 * 1024)
    (tmp_path / "result.json").write_text(json.dumps(result(data)))
    (tmp_path / "0.png").write_bytes(data)
    with pytest.raises(DesignRejected, match="browser_result_invalid"):
        read_results(tmp_path, ("one",))


def test_read_rejects_too_many_pixels(tmp_path):
    data = png(10000, 4001)
    (tmp_path / "result.json").write_text(json.dumps(result(data)))
    (tmp_path / "0.png").write_bytes(data)
    with pytest.raises(DesignRejected, match="browser_result_invalid"):
        read_results(tmp_path, ("one",))


def test_read_accepts_matching_image(tmp_path):
    data = png()
    (tmp_path / "result.json").write_text(json.dumps(result(data)))
    (tmp_path / "0.png").write_bytes(data)
    assert read_results(tmp_path, ("one",))[0][1] == data


def test_read_rejects_digest_mismatch(tmp_path):
    data = png()
    (tmp_path / "result.json").write_text(json.dumps(result(data)))
    (tmp_path / "0.png").write_bytes(data + b"x")
    with pytest.raises(DesignRejected, match="browser_result_invalid"):
        read_results(tmp_path, ("one",))


def test_read_rejects_unlisted_file(tmp_path):
    data = png()
    (tmp_path / "result.json").write_text(json.dumps(result(data)))
    (tmp_path / "0.png").write_bytes(data)
    (tmp_path / "extra.png").write_bytes(data)
    with pytest.raises(DesignRejected, match="browser_result_invalid"):
        read_results(tmp_path, ("one",))
