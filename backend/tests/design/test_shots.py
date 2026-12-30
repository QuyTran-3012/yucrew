import hashlib
import io
import tarfile

import pytest

from aegisflow.design.errors import DesignRejected
from aegisflow.design.shots import pack_shots, read_shot, unpack_shots


def test_deterministic_deduplication():
    data = pack_shots({"a": b"one", "b": b"one", "c": b"two"})
    assert data == pack_shots({"c": b"two", "b": b"one"})
    assert unpack_shots(data) == {hashlib.sha256(x).hexdigest(): x for x in (b"one", b"two")}


@pytest.mark.parametrize("kind", ["link", "parent", "duplicate", "hash", "large"])
def test_hostile_tar(kind):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        name = hashlib.sha256(b"x").hexdigest() + ".png"
        item = tarfile.TarInfo("../" + name if kind == "parent" else name)
        if kind == "link":
            item.type = tarfile.SYMTYPE
            item.linkname = "x"
            tar.addfile(item)
        elif kind == "large":
            item.size = 9 * 1024 * 1024
            out.write(item.tobuf())
        else:
            item.size = 1
            tar.addfile(item, io.BytesIO(b"y" if kind == "hash" else b"x"))
            if kind == "duplicate":
                tar.addfile(item, io.BytesIO(b"x"))
    with pytest.raises(DesignRejected):
        unpack_shots(out.getvalue())


def test_read_shot_one_of_many():
    images = {str(i): b"\x89PNG\r\n\x1a\n" + bytes([i]) for i in range(3)}
    target = images["1"]
    assert read_shot(io.BytesIO(pack_shots(images)), hashlib.sha256(target).hexdigest()) == target


@pytest.mark.parametrize("kind", ["link", "name", "large", "truncated"])
def test_read_shot_rejects_invalid_archive(kind):
    data = b"\x89PNG\r\n\x1a\n" + b"x"
    digest = hashlib.sha256(data).hexdigest()
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        item = tarfile.TarInfo("../bad" if kind == "name" else digest + ".png")
        if kind == "link":
            item.type = tarfile.SYMTYPE
            item.linkname = "x"
            tar.addfile(item)
        elif kind == "large":
            item.size = 9 * 1024 * 1024
            out.write(item.tobuf())
        else:
            item.size = len(data)
            tar.addfile(item, io.BytesIO(data))
    raw = out.getvalue()[:515] if kind == "truncated" else out.getvalue()
    with pytest.raises(DesignRejected):
        read_shot(io.BytesIO(raw), digest)
