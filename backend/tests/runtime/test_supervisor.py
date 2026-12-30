import json
import os
import shutil
import socket
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

from aegisflow.runtime.control_image import ControlSpec, ensure_control_image
from aegisflow.runtime.spool import replay


def spec(tmp_path: Path, **changes) -> ControlSpec:
    values = dict(
        install_id="test",
        attempt_id="attempt",
        request_id="request",
        image="sha256:" + "a" * 64,
        network="none",
        uid=10001,
        gid=10001,
        stop_timeout=3,
        run_dir=tmp_path,
        state_dir=tmp_path,
        home_dir=tmp_path,
        cli_path=tmp_path,
        token_path=None,
    )
    values.update(changes)
    return ControlSpec.model_validate(values)


def test_control_spec_security(tmp_path: Path) -> None:
    args = spec(tmp_path).argv()
    assert "--read-only" in args
    assert "no-new-privileges" in args
    assert "10001:10001" in args
    assert "aegisflow.role=controller" in args
    with pytest.raises(ValueError):
        spec(tmp_path, uid=0)
    link = tmp_path / "link"
    link.symlink_to(tmp_path)
    with pytest.raises(ValueError):
        spec(tmp_path, cli_path=link).argv()


def test_tools_check() -> None:
    from aegisflow.runtime.supervisor import check_tools

    assert check_tools(b'{"type":"system","subtype":"init","tools":["b","a"]}', ("a", "b")) is True
    assert check_tools(b'{"type":"system","subtype":"init","tools":["a"]}', ("a", "b")) is False
    assert check_tools(b'{"type":"assistant"}', ("a",)) is False
    assert check_tools(b'{"type":"other"}', ("a",)) is None


def test_container_normal(controller, docker) -> None:
    prompt = "input-" + uuid4().hex
    case = controller(
        "import os,sys\n"
        'assert sys.stdin.read().startswith("input-")\n'
        'assert os.environ["TEST_SECRET"].startswith("credential-")\n'
        'print("ok", flush=True)\nprint("error", file=sys.stderr, flush=True)\nsys.exit(3)\n',
        prompt=prompt,
    )
    frames = finish(docker, case)
    assert {frame.kind for frame in frames} == {"open", "stdout", "stderr", "exit"}
    assert json.loads(frames[-1].payload)["exit_code"] == 3
    observed = (
        docker.run("inspect", case[0]).stdout
        + docker.run("logs", case[0]).stdout
        + (case[1] / "run.spool").read_bytes()
    )
    assert prompt.encode() not in observed and case[3].read_bytes().strip() not in observed


@pytest.fixture
def controller(docker, request):
    root = Path(tempfile.mkdtemp(prefix=".control-test-", dir=Path.cwd()))
    root.chmod(0o777)
    identifiers = []

    def cleanup():
        try:
            owned = set(docker.owned("container"))
            for identifier in identifiers:
                if identifier in owned:
                    docker.run("rm", "-f", identifier)
        finally:
            shutil.rmtree(root)

    request.addfinalizer(cleanup)
    image = ensure_control_image(docker)

    def create(script, **overrides):
        case = root / uuid4().hex
        case.mkdir(mode=0o777)
        case.chmod(0o777)
        run, state, home = (case / name for name in ("run", "state", "home"))
        for directory in (run, state, home):
            directory.mkdir(mode=0o777)
            directory.chmod(0o777)
        token = case / "token"
        token.write_text("credential-" + uuid4().hex + "\n")
        token.chmod(0o644)
        cli = case / "cli"
        cli.write_text("#!/usr/bin/env python3\n" + script)
        cli.chmod(0o755)
        config = dict(
            argv=["/opt/cli/cli"],
            env={"PATH": "/usr/local/bin:/usr/bin:/bin"},
            cwd="/home/agent",
            prompt="x",
            secret_env="TEST_SECRET",
            expected_tools=None,
            tool_check="claude_init",
            relay_port=9988,
            timeout_s=10,
            grace_s=1,
            header=dict(attempt_id="a", generation=1, policy_epoch=1, controller_id="c"),
            max_bytes=1048576,
        )
        config.update(overrides)
        (run / "session.json").write_text(json.dumps(config))
        args = spec(
            case,
            uid=os.getuid(),
            gid=os.getgid(),
            install_id=docker.install_id,
            image=image,
            run_dir=run,
            state_dir=state,
            home_dir=home,
            cli_path=cli,
            token_path=token,
        ).argv()
        identifier = docker.run("create", *args).stdout.decode().strip()
        identifiers.append(identifier)
        return identifier, state, home, token

    return create


def finish(docker, case):
    identifier, state, _, _ = case
    docker.run("start", "-a", identifier, timeout=25)
    return replay(state / "run.spool", 0).frames


def test_secret_only_redacted(controller, docker):
    case = controller(
        'import os,sys,time\ns=os.environ["TEST_SECRET"]\n'
        'print("x example", flush=True)\nprint(s, flush=True)\n'
        'os.write(1,s[:8].encode()); time.sleep(.05); os.write(1,s[8:].encode()+b"\\n")\n'
    )
    frames = finish(docker, case)
    output = b"".join(f.payload for f in frames if f.kind == "stdout")
    assert output == b"x example\n[redacted]\n[redacted]\n"
    assert case[3].read_bytes().strip() not in output
    assert output.count(b"[redacted]") == 2


def test_mismatch_kills_without_grace(controller, docker):
    case = controller(
        "import json,time,pathlib,signal\n"
        "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
        'print(json.dumps({"type":"assistant"}),flush=True)\n'
        'time.sleep(.5); pathlib.Path("/home/agent/marker").touch()\n',
        expected_tools=["tool"],
        grace_s=2,
    )
    frames = finish(docker, case)
    result = json.loads(frames[-1].payload)
    assert result["reason"] == "tools_mismatch"
    assert result["signal"] == 9
    assert not (case[2] / "marker").exists()


def test_tool_check_modes(controller, docker):
    script = (
        "import pathlib\n"
        """print('{"type":"assistant"}',flush=True)\n"""
        'pathlib.Path("/home/agent/ran").touch()\n'
    )
    cases = [controller(script, expected_tools=["tool"], tool_check=mode) for mode in ("none", None, "other")]
    with ThreadPoolExecutor(max_workers=3) as pool:
        frames = list(pool.map(lambda case: finish(docker, case), cases))
    assert [json.loads(f[-1].payload)["reason"] for f in frames] == [
        "exited",
        "tools_mismatch",
        "tools_mismatch",
    ]
    assert [(case[2] / "ran").exists() for case in cases] == [True, False, False]


def test_reaps_orphans_while_child_runs(controller, docker):
    case = controller(
        "import os,time,sys\n"
        "for i in range(300):\n"
        " p=os.fork()\n"
        " if p==0:\n"
        "  if os.fork()==0: time.sleep(.02); os._exit(0)\n"
        "  os._exit(0)\n"
        " os.waitpid(p,0)\n"
        " time.sleep(.004)\n"
        "time.sleep(.3)\n"
        "z=0\n"
        'for name in os.listdir("/proc"):\n'
        " if name.isdigit():\n"
        "  try:\n"
        '   stat=open("/proc/"+name+"/stat").read().rsplit(")",1)[1].split()\n'
        '   z += stat[0]=="Z" and stat[1]=="1"\n'
        "  except (OSError, IndexError): pass\n"
        "sys.exit(0 if z < 10 else 2)\n"
    )
    frames = finish(docker, case)
    assert json.loads(frames[-1].payload)["exit_code"] == 0


def test_control_mounts_and_invalid_paths(tmp_path):
    args = spec(tmp_path, token_path=tmp_path).argv()
    mounts = [args[i + 1] for i, value in enumerate(args) if value == "--mount"]
    assert all(
        ("readonly" not in mount) == (",dst=/state" in mount or ",dst=/home/agent" in mount)
        for mount in mounts
    )
    for path in (Path("relative"), tmp_path / "bad,name"):
        with pytest.raises(ValueError):
            spec(tmp_path, cli_path=path).argv()


def test_tools_cases(controller, docker):
    lines = [
        '{"type":"system","subtype":"init","tools":["b","a"]}',
        '{"type":"system","subtype":"init","tools":["a","b","c"]}',
        '{"type":"system","subtype":"init","tools":["a"]}',
        '{"type":"assistant"}',
    ]
    cases = [
        controller(f"import time\nprint({line!r},flush=True)\ntime.sleep(.3)\n", expected_tools=["a", "b"])
        for line in lines
    ]
    with ThreadPoolExecutor(max_workers=4) as pool:
        frames = list(pool.map(lambda case: finish(docker, case), cases))
    assert [json.loads(f[-1].payload)["reason"] for f in frames] == [
        "exited",
        "tools_mismatch",
        "tools_mismatch",
        "tools_mismatch",
    ]


def test_surviving_grandchild(controller, docker):
    case = controller(
        "import os,time\n"
        "if os.fork()==0:\n"
        " if os.fork()==0: time.sleep(20); os._exit(0)\n"
        " os._exit(0)\n"
        "os.wait()\ntime.sleep(.1)\n"
    )
    result = json.loads(finish(docker, case)[-1].payload)
    assert result["exit_code"] == 0
    assert result["survivors"][0] > 0 and result["survivors"][1] == 0


def test_stop_and_timeout(controller, docker):
    scripts = [
        "import signal,time,pathlib,sys\nsignal.signal(signal.SIGINT, lambda *_: sys.exit(42))\n",
        "import signal,time,pathlib\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\n",
    ]
    cases = [
        controller(script + 'pathlib.Path("/home/agent/ready").touch()\ntime.sleep(20)\n')
        for script in scripts
    ]
    timeout_case = controller("import time\ntime.sleep(20)\n", timeout_s=1)
    for case in (*cases, timeout_case):
        docker.run("start", case[0])
    deadline = time.monotonic() + 8
    while not all((case[2] / "ready").exists() for case in cases):
        assert time.monotonic() < deadline
        time.sleep(0.02)
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda case: docker.run("stop", "-t", "4", case[0]), cases))
    # Supervisor tự dừng quá 4 giây thì Docker giết nó và khung kết thúc dưới đây không có.
    assert time.monotonic() - start < 10
    docker.run("wait", timeout_case[0], timeout=10)
    results = [
        json.loads(replay(case[1] / "run.spool", 0).frames[-1].payload) for case in (*cases, timeout_case)
    ]
    assert results[0]["reason"] == "stopped" and results[0]["exit_code"] == 42
    assert results[1]["reason"] == "stopped" and results[1]["signal"] == 9
    assert results[2]["reason"] == "timeout"


def test_kill_replay_prefix(controller, docker):
    case = controller('import os,time\nwhile True: os.write(1,b"output\\n"); time.sleep(.002)\n')
    docker.run("start", case[0])
    deadline = time.monotonic() + 8
    while not (case[1] / "run.spool").exists() or (case[1] / "run.spool").stat().st_size < 500:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    docker.run("kill", "-s", "KILL", case[0])
    first = replay(case[1] / "run.spool", 0)
    assert first == replay(case[1] / "run.spool", 0)
    assert first.frames[0].kind == "open" and any(f.kind == "stdout" for f in first.frames)


def test_output_limits_and_long_line(controller, docker):
    large = controller('import os,sys\nfor _ in range(320): os.write(1,b"a"*65536)\nsys.exit(17)\n')
    line = controller(
        'import os\nfor _ in range(48): os.write(1,b"z"*65536)\nos.write(1,b"\\n")\n',
        max_bytes=5 * 1024 * 1024,
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda case: finish(docker, case), (large, line)))
    assert json.loads(first[-1].payload)["exit_code"] == 17
    assert sum(f.payload == b"[spool truncated]" for f in first) == 1
    assert b"".join(f.payload for f in second if f.kind == "stdout") == b"z" * (3 * 1024 * 1024) + b"\n"


def test_missing_executable(controller, docker):
    case = controller("", argv=["/missing"])
    assert json.loads(finish(docker, case)[-1].payload)["reason"] == "spawn_failed"


def test_relay_transfer_and_early_close(controller, docker):
    script = (
        'import socket,time,pathlib\ns=socket.create_connection(("127.0.0.1",9988))\n'
        's.sendall(b"u"*300000); s.shutdown(socket.SHUT_WR)\n'
        'data=b""\nwhile True:\n b=s.recv(65536)\n if not b: break\n data+=b\n'
        'pathlib.Path("/home/agent/result").write_text(str(len(data)))\n'
    )
    cases = [
        controller(script),
        controller(
            'import socket,time,pathlib\ns=socket.create_connection(("127.0.0.1",9988))\n'
            'try:\n s.sendall(b"u"*300000); s.recv(1)\nexcept OSError: pass\n'
            'time.sleep(.2); pathlib.Path("/home/agent/alive").touch()\n'
        ),
    ]
    received = []
    threads = []
    for index, case in enumerate(cases):
        run = case[1].parent / "run"
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(str((run / "broker.sock").relative_to(Path.cwd())))
        listener.listen()

        def serve(listener=listener, index=index):
            with listener, listener.accept()[0] as peer:
                if index == 1:
                    return
                data = b""
                while chunk := peer.recv(65536):
                    data += chunk
                received.append(len(data))
                peer.sendall(b"d" * 300000)

        thread = threading.Thread(target=serve)
        thread.start()
        threads.append(thread)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda case: finish(docker, case), cases))
    for thread in threads:
        thread.join(timeout=5)
        assert not thread.is_alive()
    assert received == [300000]
    assert (cases[0][2] / "result").read_text() == "300000"
    assert json.loads(results[1][-1].payload)["exit_code"] == 0
    assert (cases[1][2] / "alive").exists()


def test_login_tokens_reload_after_replace(tmp_path):
    from aegisflow.runtime.supervisor import LoginSecrets

    path = tmp_path / "auth.json"
    old = "old-" + uuid4().hex
    new = "new-" + uuid4().hex
    path.write_text(json.dumps({"tokens": {"access_token": old, "id_token": old}}))
    secrets = LoginSecrets(str(path))
    assert old.encode() in secrets.values()
    replacement = tmp_path / "replacement"
    replacement.write_text(json.dumps({"tokens": {"access_token": new, "refresh_token": new}}))
    replacement.replace(path)
    assert {old.encode(), new.encode()} <= set(secrets.values())


def run_pipe_reads(tmp_path, monkeypatch, stdout, stderr=(), *, secret=None, expected=None, before_read=None):
    import io
    from types import SimpleNamespace

    from aegisflow.runtime import supervisor
    from aegisflow.runtime.spool import SpoolWriter

    config = dict(
        header=dict(attempt_id="a", generation=1, policy_epoch=1, controller_id="c"),
        max_bytes=10000000,
        prompt="x",
        env={},
        secret_env="TEST" if secret else None,
        expected_tools=expected,
        tool_check="claude_init",
        relay_port=9988,
        argv=["fake"],
        cwd=str(tmp_path),
        timeout_s=5,
        grace_s=0,
    )
    (tmp_path / "session.json").write_text(json.dumps(config))
    if secret:
        (tmp_path / "token").write_bytes(secret)
    reads = {101: iter((*stdout, b"")), 102: iter((*stderr, b""))}
    barrier = threading.Barrier(2, timeout=5)
    finished = {fd: threading.Event() for fd in reads}
    first = set()
    killed_event = threading.Event()
    syncs, batches, killed = [], [], []
    real_sync = os.fsync

    def read(fd, size):
        assert size == 65536
        if fd not in first:
            first.add(fd)
            barrier.wait()
        if before_read is not None:
            before_read(fd, batches)
        chunk = next(reads[fd])
        assert len(chunk) <= size
        if not chunk:
            if fd == 101 and expected is not None:
                assert killed_event.wait(timeout=5)
            finished[fd].set()
        return chunk

    class Writer(SpoolWriter):
        def __init__(self, path, *args, **kwargs):
            super().__init__(tmp_path / Path(path).name, *args, **kwargs)

        def append_many(self, kind, payloads):
            before = len(syncs)
            result = super().append_many(kind, payloads)
            if kind in ("stdout", "stderr"):
                batches.append((kind, payloads, len(syncs) - before))
            return result

    child = SimpleNamespace(
        stdin=io.BytesIO(),
        stdout=SimpleNamespace(fileno=lambda: 101),
        stderr=SimpleNamespace(fileno=lambda: 102),
        pid=1234567,
        returncode=0,
        poll=lambda: 0 if all(e.is_set() for e in finished.values()) else None,
        wait=lambda **kw: 0,
    )

    def no_child(*args):
        raise ChildProcessError

    monkeypatch.setattr(supervisor, "Path", lambda path: tmp_path / Path(path).name)
    monkeypatch.setattr(supervisor, "SpoolWriter", Writer)
    monkeypatch.setattr(supervisor, "relay", lambda port: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(supervisor, "processes", lambda: [])
    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda *a, **kw: child)
    monkeypatch.setattr(supervisor.signal, "signal", lambda *a: None)
    monkeypatch.setattr(os, "read", read)
    monkeypatch.setattr(os, "waitid", lambda *a: None)
    monkeypatch.setattr(os, "waitpid", no_child)

    def kill(*args):
        killed.append(args)
        killed_event.set()

    monkeypatch.setattr(os, "killpg", kill)
    monkeypatch.setattr(os, "fsync", lambda fd: (real_sync(fd), syncs.append(fd))[-1])
    supervisor.main()
    return replay(tmp_path / "run.spool", 0).frames, batches, killed


def test_read_300_lines_one_sync_both_pipes_order_and_exit(tmp_path, monkeypatch):
    stdout = tuple(f"out-{i}\n".encode() for i in range(300))
    stderr = tuple(f"err-{i}\n".encode() for i in range(300))
    frames, batches, _ = run_pipe_reads(tmp_path, monkeypatch, (b"".join(stdout),), (b"".join(stderr),))
    for kind, expected in (("stdout", stdout), ("stderr", stderr)):
        assert tuple(f.payload for f in frames if f.kind == kind) == expected
        matching = [b for b in batches if b[0] == kind]
        assert len(matching) == 1
        assert matching[0][2] == 1
    assert [f.seq for f in frames] == list(range(1, len(frames) + 1))
    assert frames[-1].kind == "exit"


def test_read_secret_split_batch_end_and_unterminated_line(tmp_path, monkeypatch):
    secret = ("credential-" + uuid4().hex).encode()
    chunks = (b"first\n" + secret[:8], secret[8:] + b"\n" + secret + b"\n", b"last")
    frames, batches, _ = run_pipe_reads(tmp_path, monkeypatch, chunks, secret=secret)
    redacted = tuple(f.payload for f in frames if f.kind == "stdout") == (
        b"first\n",
        b"[redacted]\n",
        b"[redacted]\n",
        b"last",
    )
    clean = secret not in (tmp_path / "run.spool").read_bytes()
    assert clean
    assert redacted
    assert [b[2] for b in batches] == [1, 1, 1]
    assert frames[-1].kind == "exit"


def test_read_mismatch_kills_with_lines_durable(tmp_path, monkeypatch):
    from aegisflow.runtime import supervisor

    original = supervisor.check_tools
    checked = []

    def check(line, expected):
        checked.append(line)
        return original(line, expected)

    monkeypatch.setattr(supervisor, "check_tools", check)
    lines = (b"before\n", b'{"type":"system","subtype":"init","tools":["wrong"]}\n')
    frames, batches, killed = run_pipe_reads(tmp_path, monkeypatch, (b"".join(lines),), expected=["tool"])
    assert killed == [(1234567, 9)]
    assert checked == list(lines)
    assert tuple(f.payload for f in frames if f.kind == "stdout") == lines
    assert batches[0][2] == 1
    assert json.loads(frames[-1].payload)["reason"] == "tools_mismatch"


def test_read_flushes_before_next_read_without_timer(tmp_path, monkeypatch):
    observed = []

    def before_read(fd, batches):
        if fd == 101 and observed:
            assert batches == [("stdout", (b"quiet\n",), 1)]
            assert (tmp_path / "run.spool").read_bytes().endswith(b"quiet\n\n")
        if fd == 101:
            observed.append(fd)

    frames, _, _ = run_pipe_reads(tmp_path, monkeypatch, (b"quiet\n",), before_read=before_read)
    assert len(observed) == 2
    assert frames[-1].kind == "exit"


def test_read_secret_crosses_line_cap_without_changing_cut(tmp_path, monkeypatch):
    secret = ("credential-" + uuid4().hex).encode()
    prefix = b"x" * (1048576 - 8)
    raw = prefix + secret + b"\n"
    chunks = tuple(raw[i : i + 65536] for i in range(0, len(raw), 65536))
    frames, _, _ = run_pipe_reads(tmp_path, monkeypatch, chunks, secret=secret)
    redacted = tuple(f.payload for f in frames if f.kind == "stdout") == (prefix, b"[redacted]\n")
    assert redacted
    clean = secret not in (tmp_path / "run.spool").read_bytes()
    assert clean
    assert frames[-1].kind == "exit"
