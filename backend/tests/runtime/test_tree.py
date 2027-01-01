import io
import os
import tarfile
import time
from contextlib import contextmanager
from uuid import uuid4

import pytest

from aegisflow.runtime import tree
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.sandbox import Grant, Snapshot
from aegisflow.runtime.tree import MAX_DEPTH, TreeRejected, export_tree, import_tree


@pytest.fixture
def grant(docker):
    return Grant(
        install_id=docker.install_id,
        attempt_id=uuid4().hex,
        request_id=uuid4().hex,
        generation=1,
        policy_epoch=1,
        writable=True,
    )


def test_tree_round_trip(docker, tmp_path, grant):
    source = tmp_path / "source"
    source.mkdir()
    (source / "tên có dấu\n").write_bytes(b"example")
    (source / "empty").mkdir()
    executable = source / "run"
    executable.write_bytes(b"run")
    executable.chmod(0o755)
    snapshot = import_tree(docker, source, grant)
    target = tmp_path / "target"
    target.mkdir()
    assert export_tree(docker, snapshot, target, max_bytes=100, max_files=10) == snapshot.tree_digest
    assert (target / "tên có dấu\n").read_bytes() == b"example"
    assert (target / "empty").is_dir()
    assert (target / "run").stat().st_mode & 0o111


def test_late_helper_creation_is_removed(docker, tmp_path, grant, monkeypatch):
    import subprocess
    import threading

    from aegisflow.runtime import docker as module

    original = module.capture
    delayed = []

    def capture(argv, *args, **kwargs):
        if argv[1] == "create" and not delayed:
            delayed.append(
                threading.Thread(target=lambda: (time.sleep(0.3), original(argv, *args, **kwargs)))
            )
            delayed[0].start()
            return subprocess.CompletedProcess(argv, -9, b"", b""), False, True
        return original(argv, *args, **kwargs)

    monkeypatch.setattr(module, "capture", capture)
    source = tmp_path / "late-source"
    source.mkdir()
    (source / "file").write_text("x")
    with pytest.raises(DockerError, match="docker_timeout"):
        import_tree(docker, source, grant)
    delayed[0].join()
    assert docker.owned("container", role="tree-helper") == ()


def test_copy_is_independent(docker, tmp_path, grant):
    from aegisflow.runtime.sandbox import Limits, Sandbox, build_spec, ensure_image
    from aegisflow.runtime.tree import copy_snapshot

    source = tmp_path / "source"
    source.mkdir()
    (source / "file").write_text("before")
    original = import_tree(docker, source, grant)
    copied = copy_snapshot(docker, original, grant)
    sandbox = Sandbox.start(docker, build_spec(grant, copied, Limits(), image=ensure_image(docker)))
    try:
        assert sandbox.write_file("/workspace/file", "after").exit_code == 0
    finally:
        sandbox.close()
    target = tmp_path / "target"
    target.mkdir()
    assert export_tree(docker, original, target, max_bytes=100, max_files=10) == original.tree_digest
    assert (target / "file").read_text() == "before"


@pytest.mark.parametrize("kind", ["git-file", "git-dir", "fifo", "socket", "outside-link", "setuid"])
def test_import_refuses_entries(docker, tmp_path, kind, grant):
    import socket

    source = tmp_path / "source"
    source.mkdir()
    item = source / (".git" if kind.startswith("git") else "bad")
    sock = None
    if kind == "git-file":
        item.touch()
    elif kind == "git-dir":
        item.mkdir()
    elif kind == "fifo":
        os.mkfifo(item)
    elif kind == "socket":
        sock = socket.socket(socket.AF_UNIX)
        sock.bind(str(item))
    elif kind == "outside-link":
        item.symlink_to("../outside")
    else:
        item.touch()
        item.chmod(0o4755)
    try:
        with pytest.raises(TreeRejected):
            import_tree(docker, source, grant)
    finally:
        if sock:
            sock.close()


@pytest.mark.parametrize(
    "kind",
    [
        "absolute",
        "parent",
        "symlink",
        "hardlink",
        "device",
        "fifo",
        "duplicate",
        "under-file",
        "bytes",
        "files",
    ],
)
def test_export_rejects_and_cleans_target(tmp_path, monkeypatch, kind):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as tar:
        safe = tarfile.TarInfo("safe")
        safe.size = 3
        tar.addfile(safe, io.BytesIO(b"abc"))
        name = {
            "absolute": "/outside",
            "parent": "../outside",
            "duplicate": "safe",
            "under-file": "safe/child",
        }.get(kind, "other")
        member = tarfile.TarInfo(name)
        if kind == "symlink":
            member.type = tarfile.SYMTYPE
            member.linkname = "../outside"
        elif kind == "hardlink":
            member.type = tarfile.LNKTYPE
            member.linkname = "safe"
        elif kind == "device":
            member.type = tarfile.CHRTYPE
        elif kind == "fifo":
            member.type = tarfile.FIFOTYPE
        tar.addfile(member)

    @contextmanager
    def fake_helper(*args, **kwargs):
        yield io.BytesIO(data.getvalue())

    monkeypatch.setattr(tree, "_helper", fake_helper)
    target = tmp_path / "target"
    target.mkdir()
    with pytest.raises(TreeRejected):
        export_tree(
            Docker("test"),
            Snapshot(volume="volume", tree_digest="a" * 64),
            target,
            max_bytes=2 if kind == "bytes" else 100,
            max_files=1 if kind == "files" else 10,
        )
    assert list(target.iterdir()) == []


def test_import_preserves_contained_symlink(docker, tmp_path, grant):
    source = tmp_path / "source"
    source.mkdir()
    (source / "file").write_text("inside")
    (source / "link").symlink_to("file")
    snapshot = import_tree(docker, source, grant)
    with tree._helper(
        docker,
        ((snapshot.volume, "/workspace", True),),
        ("tar", "--hard-dereference", "-cf", "-", "-C", "/workspace", "."),
        stdout=True,
    ) as archive:
        assert archive is not None
        with tarfile.open(fileobj=archive, mode="r|") as tar:
            member = tar.getmember("./link")
            assert member.issym()
            assert member.linkname == "file"


def test_export_import_keeps_digest(docker, tmp_path, grant):
    source = tmp_path / "source"
    source.mkdir()
    (source / "file").write_bytes(b"same")
    original = import_tree(docker, source, grant)
    exported = tmp_path / "exported"
    exported.mkdir()
    assert export_tree(docker, original, exported, max_bytes=100, max_files=10) == original.tree_digest
    assert import_tree(docker, exported, grant).tree_digest == original.tree_digest


def test_owner_execute_only_controls_normalized_mode(docker, tmp_path, grant):
    source = tmp_path / "source"
    source.mkdir()
    file = source / "file"
    file.write_bytes(b"mode")
    file.chmod(0o610)
    snapshot = import_tree(docker, source, grant)
    target = tmp_path / "target"
    target.mkdir()
    export_tree(docker, snapshot, target, max_bytes=100, max_files=10)
    assert target.joinpath("file").stat().st_mode & 0o777 == 0o644


def test_import_rejects_file_changed_after_reader(monkeypatch, docker, tmp_path, grant):
    source = tmp_path / "source"
    source.mkdir()
    file = source / "file"
    file.write_bytes(b"changed")
    original = tree._DigestReader.read
    changed = False

    def read_and_change(reader, size=-1):
        nonlocal changed
        data = original(reader, size)
        if not changed:
            file.write_bytes(b"changed+")
            changed = True
        return data

    monkeypatch.setattr(tree._DigestReader, "read", read_and_change)

    @contextmanager
    def fake_helper(*args, **kwargs):
        yield io.BytesIO()

    monkeypatch.setattr(tree, "_helper", fake_helper)
    monkeypatch.setattr(tree, "_volume", lambda *args: "volume")
    monkeypatch.setattr(docker, "owned", lambda *args, **kwargs: ("volume",))
    monkeypatch.setattr(docker, "run", lambda *args, **kwargs: None)
    with pytest.raises(TreeRejected, match="^changed$"):
        import_tree(docker, source, grant)


def test_export_rejects_non_utf8_name(monkeypatch, tmp_path):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as tar:
        member = tarfile.TarInfo("ok")
        member.size = 1
        tar.addfile(member, io.BytesIO(b"x"))
        invalid = tarfile.TarInfo("bad\udcff")
        invalid.size = 1
        tar.addfile(invalid, io.BytesIO(b"x"))

    @contextmanager
    def fake_helper(*args, **kwargs):
        yield io.BytesIO(data.getvalue())

    monkeypatch.setattr(tree, "_helper", fake_helper)
    target = tmp_path / "target"
    target.mkdir()
    with pytest.raises(TreeRejected, match="^path$"):
        export_tree(
            Docker("test"),
            Snapshot(volume="volume", tree_digest="a" * 64),
            target,
            max_bytes=100,
            max_files=10,
        )
    assert list(target.iterdir()) == []


@pytest.fixture
def volume(docker, image, grant):
    """Volume do chính agent ghi, không qua import."""

    def fill(code):
        name = tree._volume(docker, grant)
        with tree._helper(
            docker, ((name, "/workspace", False),), ("python", "-c", "import os\n" + code), stdout=True
        ):
            pass
        return Snapshot(volume=name, tree_digest="a" * 64)

    return fill


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("os.symlink('/etc/passwd', '/workspace/bad')", "link"),
        ("os.mkfifo('/workspace/bad')", "type"),
        ("os.chdir('/workspace')\nfor _ in range(1500): os.mkdir('d'); os.chdir('d')", "path"),
        ("open(b'/workspace/bad\\xff', 'w').write('x')", "path"),
    ],
)
def test_export_refuses_what_an_agent_can_write(docker, tmp_path, volume, code, expected):
    snapshot = volume("open('/workspace/a', 'w').write('x')\n" + code)
    with pytest.raises(TreeRejected, match=f"^{expected}$"):
        export_tree(docker, snapshot, tmp_path, max_bytes=10**6, max_files=10**4)
    assert list(tmp_path.iterdir()) == []
    assert not docker.owned("container", role="tree-helper")


def test_export_reads_closed_directories_and_hard_links(docker, tmp_path, volume):
    snapshot = volume(
        "os.mkdir('/workspace/d')\nopen('/workspace/d/a', 'w').write('same')\n"
        "os.link('/workspace/d/a', '/workspace/b')\nos.chmod('/workspace/d', 0o600)"
    )
    export_tree(docker, snapshot, tmp_path, max_bytes=100, max_files=10)
    assert (tmp_path / "d/a").read_text() == (tmp_path / "b").read_text() == "same"
    assert (tmp_path / "b").stat().st_nlink == 1


def test_export_stops_at_the_limit_without_reading_the_rest(docker, tmp_path, volume):
    snapshot = volume("open('/workspace/big', 'wb').write(b'x' * 200_000_000)")
    start = time.monotonic()
    with pytest.raises(TreeRejected, match="^limit$"):
        export_tree(docker, snapshot, tmp_path, max_bytes=1000, max_files=10)
    assert time.monotonic() - start < 5
    assert not docker.owned("container", role="tree-helper")


def test_deadline_leaves_no_container_and_no_volume(docker, image, tmp_path, grant, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "file").write_bytes(b"x" * 1_000_000)
    target = tmp_path / "target"
    target.mkdir()
    snapshot = import_tree(docker, source, grant)
    volumes = docker.owned("volume")
    real = tree._helper

    def stuck(docker, volumes, command, **options):
        return real(docker, volumes, ("sleep", "30"), **options)

    monkeypatch.setattr(tree, "_helper", stuck)
    with pytest.raises(DockerError, match="^docker_timeout$"):
        import_tree(docker, source, grant, timeout=1)
    with pytest.raises(DockerError, match="^docker_timeout$"):
        export_tree(docker, snapshot, target, max_bytes=10**7, max_files=10, timeout=1)
    assert docker.owned("volume") == volumes
    assert not docker.owned("container", role="tree-helper")
    assert list(target.iterdir()) == []


def test_import_refuses_a_path_that_is_too_long(docker, image, tmp_path, grant):
    # Đường dẫn tuyệt đối dài quá PATH_MAX không mở thẳng được, nên đi vào từng cấp.
    before, here = docker.owned("volume"), os.getcwd()
    source = tmp_path / "source"
    source.mkdir()
    try:
        os.chdir(source)
        for _ in range(MAX_DEPTH + 1):
            os.mkdir("d")
            os.chdir("d")
    finally:
        os.chdir(here)
    with pytest.raises(TreeRejected, match="^path$"):
        import_tree(docker, source, grant)
    with pytest.raises(TreeRejected, match="^path$"):
        tree._name("a" * 4097)
    assert docker.owned("volume") == before


def test_import_refuses_a_file_that_shrinks(docker, image, tmp_path, grant, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    file = source / "file"
    file.write_bytes(b"x" * 100_000)
    before = docker.owned("volume")
    original = tree._DigestReader.read
    helpers = []

    def shrink(reader, size=-1):
        # Container chưa tạo xong mà bị ngắt thì lệnh dọn chạy trước nó và để sót volume.
        helpers.append(docker.owned("container", role="tree-helper"))
        file.write_bytes(b"x")
        return original(reader, size)

    monkeypatch.setattr(tree._DigestReader, "read", shrink)
    with pytest.raises(TreeRejected, match="^changed$"):
        import_tree(docker, source, grant)
    assert len(helpers[0]) == 1
    assert docker.owned("container", role="tree-helper") == ()
    assert docker.owned("volume") == before


def test_export_preserves_safe_link_without_following(docker, tmp_path, grant):
    source = tmp_path / "source"
    source.mkdir()
    (source / "file").write_bytes(b"inside")
    (source / "link").symlink_to("file")
    snapshot = import_tree(docker, source, grant)
    target = tmp_path / "target"
    target.mkdir()
    assert export_tree(docker, snapshot, target, max_bytes=100, max_files=10) == snapshot.tree_digest
    assert os.readlink(target / "link") == "file"


@pytest.mark.parametrize("kind", ["absolute", "escape", "chain", "parent", "replace", "setuid"])
def test_export_hostile_links_are_inert(tmp_path, monkeypatch, kind):
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        link = tarfile.TarInfo("link")
        link.type = tarfile.SYMTYPE
        link.linkname = {"absolute": "/outside", "escape": "../outside", "chain": "other"}.get(kind, "file")
        tar.addfile(link)
        if kind == "chain":
            other = tarfile.TarInfo("other")
            other.type, other.linkname = tarfile.SYMTYPE, "../outside"
            tar.addfile(other)
        if kind in ("parent", "replace", "setuid"):
            item = tarfile.TarInfo(
                "link/child" if kind == "parent" else "link" if kind == "replace" else "file"
            )
            item.mode = 0o4755 if kind == "setuid" else 0o644
            tar.addfile(item)

    @contextmanager
    def helper(*args, **kwargs):
        yield io.BytesIO(archive.getvalue())

    monkeypatch.setattr(tree, "_helper", helper)
    with pytest.raises(TreeRejected) as caught:
        export_tree(
            Docker("test"), Snapshot(volume="v", tree_digest="a" * 64), tmp_path, max_bytes=100, max_files=10
        )
    assert caught.value.code == (
        "path" if kind in ("parent", "replace") else "mode" if kind == "setuid" else "link"
    )
    assert not tuple(tmp_path.iterdir())


def test_export_collects_environment_link_as_data(docker, tmp_path, volume):
    snapshot = volume(
        "os.mkdir('/workspace/.venv')\n"
        "os.symlink('/outside', '/workspace/.venv/python')\n"
        "open('/workspace/code', 'w').write('paid work')"
    )
    links = {}
    export_tree(docker, snapshot, tmp_path, max_bytes=100, max_files=10, links=links)
    assert links == {".venv/python": "/outside"}
    assert not os.path.lexists(tmp_path / ".venv/python")
    assert (tmp_path / "code").read_text() == "paid work"


@pytest.mark.parametrize("kind", ["socket", "setuid-root"])
def test_export_rejects_special_entries_in_real_volume(docker, tmp_path, volume, kind):
    code = (
        "import socket\ns=socket.socket(socket.AF_UNIX)\ns.bind('/workspace/socket')"
        if kind == "socket"
        else "os.chmod('/workspace', 0o4755)"
    )
    snapshot = volume("open('/workspace/file', 'w').write('x')\n" + code)
    with pytest.raises(TreeRejected) as caught:
        export_tree(docker, snapshot, tmp_path, max_bytes=100, max_files=10, links={})
    assert caught.value.code == ("type" if kind == "socket" else "mode")
    assert not tuple(tmp_path.iterdir())


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("child_name", ["parent", "parent/child"])
def test_export_never_uses_a_link_as_parent_or_replaces_an_entry(tmp_path, monkeypatch, reverse, child_name):
    archive = io.BytesIO()
    link = tarfile.TarInfo("parent")
    link.type, link.linkname = tarfile.SYMTYPE, "../outside"
    child = tarfile.TarInfo(child_name)
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for member in (child, link) if reverse else (link, child):
            tar.addfile(member)

    @contextmanager
    def helper(*args, **kwargs):
        yield io.BytesIO(archive.getvalue())

    monkeypatch.setattr(tree, "_helper", helper)
    with pytest.raises(TreeRejected, match="path"):
        export_tree(
            Docker("test"),
            Snapshot(volume="v", tree_digest="a" * 64),
            tmp_path,
            max_bytes=100,
            max_files=10,
            links={},
        )
    assert not tuple(tmp_path.iterdir())


@pytest.mark.parametrize("target", ["file", "../outside", "/outside", "other"])
def test_import_validates_link_names_without_resolving_on_host(docker, tmp_path, grant, monkeypatch, target):
    from pathlib import Path

    source = tmp_path / "source"
    source.mkdir()
    (source / "file").write_text("inside")
    link = source / "link"
    link.symlink_to(target)
    if target == "other":
        (source / "other").symlink_to("../outside")
    original = Path.resolve

    def resolve(path, *args, **kwargs):
        if path == link or path == source / "other":
            pytest.fail("link_resolved_on_host")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    if target == "file":
        assert import_tree(docker, source, grant).tree_digest
    else:
        with pytest.raises(TreeRejected, match="link"):
            import_tree(docker, source, grant)


def test_import_rejects_escape_through_an_individually_contained_chain(docker, tmp_path, grant):
    source = tmp_path / "source"
    source.mkdir()
    (source / "nested").mkdir()
    (source / "link").symlink_to(".")
    (source / "nested/escape").symlink_to("../link/../outside")
    with pytest.raises(TreeRejected, match="link"):
        import_tree(docker, source, grant)


@pytest.mark.parametrize("max_bytes,max_files", [(3, 10), (100, 1)])
def test_omitted_links_still_consume_export_limits(docker, tmp_path, volume, max_bytes, max_files):
    snapshot = volume("os.mkdir('/workspace/.venv')\nos.symlink('/outside', '/workspace/.venv/python')")
    links = {}
    with pytest.raises(TreeRejected, match="limit"):
        export_tree(docker, snapshot, tmp_path, max_bytes=max_bytes, max_files=max_files, links=links)
    assert links == {}
    assert not tuple(tmp_path.iterdir())
