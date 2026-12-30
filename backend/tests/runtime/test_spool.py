import hashlib
import os
import signal
import subprocess
import sys
import time

import pytest

from aegisflow.runtime.spool import SpoolConflict, SpoolCorrupt, SpoolHeader, SpoolWriter, replay


def header():
    return SpoolHeader("attempt", 1, 2, "controller")


def frame(seq, kind, payload):
    digest = hashlib.sha256(payload).hexdigest()
    return f"AF1 {seq} {kind} {len(payload)} {digest}\n".encode() + payload + b"\n"


def make(path):
    writer = SpoolWriter(path, header(), max_bytes=100000)
    for i in range(2, 9):
        writer.append("stdout", str(i).encode())
    return writer


def test_every_torn_offset_and_reopen(tmp_path):
    path = tmp_path / "spool"
    make(path)
    data = path.read_bytes()
    last = frame(8, "stdout", b"8")
    start = len(data) - len(last)
    for end in range(start + 1, len(data)):
        path.write_bytes(data[:end])
        batch = replay(path, 5)
        assert [f.seq for f in batch.frames] == [6, 7]
        assert batch.torn
    path.write_bytes(data)
    assert [f.seq for f in replay(path, 5).frames] == [6, 7, 8]
    path.write_bytes(data[:-1])
    writer = SpoolWriter(path, header(), max_bytes=100000)
    assert writer.append("stdout", b"replacement") == 8
    assert not replay(path, 0).torn


def test_duplicates_gaps_and_corruption(tmp_path):
    path = tmp_path / "spool"
    SpoolWriter(path, header(), max_bytes=10000)
    original = path.read_bytes()
    two = frame(2, "stdout", b"hello")
    path.write_bytes(original + two + two + frame(3, "exit", b"ok"))
    assert [f.seq for f in replay(path, 0).frames] == [1, 2, 3]
    path.write_bytes(original + two + frame(2, "stdout", b"other"))
    with pytest.raises(SpoolConflict):
        replay(path, 0)
    path.write_bytes(original + frame(3, "stdout", b"gap"))
    with pytest.raises(SpoolCorrupt):
        replay(path, 0)
    damaged = two.replace(b"hello", b"jello")
    for suffix in (b"", frame(3, "exit", b"ok")):
        path.write_bytes(original + damaged + suffix)
        with pytest.raises(SpoolCorrupt):
            replay(path, 0)
    with pytest.raises(SpoolCorrupt):
        replay(path, 9)


def test_binary_and_limits(tmp_path):
    path = tmp_path / "spool"
    writer = SpoolWriter(path, header(), max_bytes=500)
    payload = b"\x00\xff\nAF1 9 stdout 1 fake\n"
    assert writer.append("stdout", payload) == 2
    assert replay(path, 0).frames[-1].payload == payload
    assert writer.append("stdout", b"x" * 500) is None
    assert writer.append("stderr", b"x" * 500) is None
    assert writer.append("receipt", b"receipt") == 4
    assert writer.append("exit", b"exit") == 5
    assert [f.payload for f in replay(path, 0).frames].count(b"[spool truncated]") == 1


def test_fsync_header_and_symlink(tmp_path, monkeypatch):
    path = tmp_path / "spool"
    writer = SpoolWriter(path, header(), max_bytes=10000)
    calls = []
    real = os.fsync

    def sync(fd):
        calls.append(fd)
        real(fd)

    monkeypatch.setattr(os, "fsync", sync)
    writer.append("stdout", b"data")
    assert calls
    with pytest.raises(SpoolConflict):
        SpoolWriter(path, SpoolHeader("other", 1, 2, "controller"), max_bytes=10000)
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(OSError):
        SpoolWriter(link, header(), max_bytes=10000)


def test_killed_writer_leaves_prefix(tmp_path):
    script = (
        "import sys\n"
        "from aegisflow.runtime.spool import SpoolHeader, SpoolWriter\n"
        'w=SpoolWriter(sys.argv[1], SpoolHeader("attempt",1,2,"controller"), max_bytes=10000000)\n'
        'while True: w.append_many("stdout", (b"x" * 1024,) * 3)\n'
    )
    for i in range(10):
        path = tmp_path / str(i)
        proc = subprocess.Popen([sys.executable, "-c", script, str(path)])
        try:
            deadline = time.monotonic() + 10
            while (not path.exists() or path.stat().st_size < 2000) and time.monotonic() < deadline:
                assert proc.poll() is None
                time.sleep(0.005)
            assert path.exists() and path.stat().st_size >= 2000
            os.kill(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
            batch = replay(path, 0)
            assert [f.seq for f in batch.frames] == list(range(1, batch.next_seq))
            assert all(f.payload == b"x" * 1024 for f in batch.frames[1:])
            writer = SpoolWriter(path, header(), max_bytes=10000000)
            assert writer.append("exit", b"done") == batch.next_seq
            assert replay(path, 0).frames[-1].kind == "exit"
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)


def test_batch_every_torn_byte_keeps_whole_frames(tmp_path):
    path = tmp_path / "batch"
    writer = SpoolWriter(path, header(), max_bytes=100000)
    prefix = path.read_bytes()
    payloads = (b"first\n", b"second\n", b"third\n")
    assert writer.append_many("stdout", payloads) == (2, 3, 4)
    data = path.read_bytes()
    ends = [len(prefix)]
    for seq, payload in enumerate(payloads, 2):
        ends.append(ends[-1] + len(frame(seq, "stdout", payload)))
    for cut in range(len(prefix), len(data) + 1):
        path.write_bytes(data[:cut])
        count = sum(end <= cut for end in ends[1:])
        writer = SpoolWriter(path, header(), max_bytes=100000)
        assert path.read_bytes() == data[: ends[count]]
        assert writer.append("stderr", b"next") == 2 + count
        batch = replay(path, 0)
        assert not batch.torn
        assert tuple(f.payload for f in batch.frames[1:-1]) == payloads[:count]


def test_batch_one_write_sync_and_replay_sync(tmp_path, monkeypatch):
    path = tmp_path / "batch"
    writer = SpoolWriter(path, header(), max_bytes=100000)
    real_sync, real_open, real_fdopen = os.fsync, os.open, os.fdopen
    syncs, opens, writes = [], [], []

    def sync(fd):
        assert writer.next_seq == 2
        assert path.read_bytes().endswith(frame(4, "stdout", b"c"))
        real_sync(fd)
        syncs.append(fd)

    class File:
        def __init__(self, file):
            self.file = file

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.file.__exit__(*args)

        def __getattr__(self, name):
            return getattr(self.file, name)

        def write(self, data):
            writes.append(len(data))
            return self.file.write(data)

    def opened(*args, **kwargs):
        opens.append(1)
        return real_open(*args, **kwargs)

    monkeypatch.setattr(os, "open", opened)
    monkeypatch.setattr(os, "fdopen", lambda *a, **kw: File(real_fdopen(*a, **kw)))
    monkeypatch.setattr(os, "fsync", sync)
    assert writer.append_many("stdout", (b"a", b"b", b"c")) == (2, 3, 4)
    assert len(syncs) == len(opens) == len(writes) == 1
    monkeypatch.setattr(os, "fsync", lambda fd: (syncs.append(fd), real_sync(fd))[-1])
    assert len(replay(path, 0).frames) == 4
    assert len(syncs) == 2


def test_batch_limit_keeps_prefix_and_reserve(tmp_path):
    path = tmp_path / "batch"
    writer = SpoolWriter(path, header(), max_bytes=100000)
    writer.max_bytes = path.stat().st_size + len(frame(2, "stdout", b"first"))
    assert writer.append_many("stdout", (b"first", b"second", b"third")) == (2, None, None)
    assert writer.append_many("stderr", (b"dropped",)) == (None,)
    assert writer.append("receipt", b"receipt") == 4
    assert writer.append("exit", b"exit") == 5
    assert tuple(f.payload for f in replay(path, 0).frames[1:]) == (
        b"first",
        b"[spool truncated]",
        b"receipt",
        b"exit",
    )


@pytest.mark.parametrize("failure", ["sync", "write", "short", "rollback", "truncate"])
def test_batch_error_rolls_back_or_requires_reopen(tmp_path, monkeypatch, failure):
    path = tmp_path / "batch"
    writer = SpoolWriter(path, header(), max_bytes=100000)
    before = path.read_bytes()
    real_sync, real_fdopen = os.fsync, os.fdopen
    calls = 0

    def sync(fd):
        nonlocal calls
        calls += 1
        if calls == 1 or failure == "rollback":
            raise OSError("injected sync failure")
        real_sync(fd)

    class BrokenFile:
        def __init__(self, file):
            self.file = file

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.file.__exit__(*args)

        def __getattr__(self, name):
            return getattr(self.file, name)

        def truncate(self, size):
            if failure == "truncate":
                raise OSError("injected rollback failure")
            return self.file.truncate(size)

        def write(self, data):
            self.file.write(data[: len(frame(2, "stdout", b"first")) + 5])
            self.file.flush()
            if failure == "short":
                return len(frame(2, "stdout", b"first")) + 5
            raise OSError("injected partial write")

    with monkeypatch.context() as patch:
        if failure in {"write", "short", "truncate"}:
            patch.setattr(os, "fdopen", lambda *a, **kw: BrokenFile(real_fdopen(*a, **kw)))
        else:
            patch.setattr(os, "fsync", sync)
        with pytest.raises(OSError):
            writer.append_many("stdout", (b"first", b"second", b"third"))
    assert writer.next_seq == 2
    if failure in {"rollback", "truncate"}:
        with pytest.raises(OSError):
            writer.append("stdout", b"different")
        writer = SpoolWriter(path, header(), max_bytes=100000)
    else:
        assert path.read_bytes() == before
    start = 3 if failure == "truncate" else 2
    assert writer.append_many("stdout", (b"different", b"retry")) == (start, start + 1)
    expected = (b"first", b"different", b"retry") if failure == "truncate" else (b"different", b"retry")
    assert tuple(f.payload for f in replay(path, 0).frames[1:]) == expected


def test_limit_marker_sync_failure_can_retry(tmp_path, monkeypatch):
    path = tmp_path / "batch"
    writer = SpoolWriter(path, header(), max_bytes=100000)
    writer.max_bytes = path.stat().st_size + len(frame(2, "stdout", b"first"))
    real = os.fsync
    calls = 0

    def sync(fd):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("injected sync failure")
        real(fd)

    monkeypatch.setattr(os, "fsync", sync)
    with pytest.raises(OSError):
        writer.append_many("stdout", (b"first", b"overflow"))
    assert not writer.truncated
    assert writer.next_seq == 2
    assert writer.append_many("stdout", (b"first", b"overflow")) == (2, None)
    assert tuple(f.payload for f in replay(path, 0).frames[1:]) == (b"first", b"[spool truncated]")


def test_reopen_syncs_complete_prefix_before_advancing(tmp_path, monkeypatch):
    path = tmp_path / "batch"
    writer = SpoolWriter(path, header(), max_bytes=100000)
    writer.append_many("stdout", (b"first", b"second", b"third"))

    def sync(fd):
        raise OSError("injected sync failure")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", sync)
        with pytest.raises(OSError):
            SpoolWriter(path, header(), max_bytes=100000)
    reopened = SpoolWriter(path, header(), max_bytes=100000)
    assert reopened.append("exit", b"done") == 5
