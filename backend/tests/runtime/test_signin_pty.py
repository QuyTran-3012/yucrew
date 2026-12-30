import errno
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest

from aegisflow.runtime.signin_pty import (
    SigninPTY,
    SigninRejected,
    checked_link,
    clean_text,
    device_code,
    paste_prompt,
)


def eventually(check, seconds=8):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if check():
            return
        time.sleep(0.02)
    assert check()


def fake(tmp_path, body):
    path = tmp_path / ("fake-" + uuid4().hex)
    path.write_text("#!" + sys.executable + "\n" + body)
    path.chmod(0o700)
    return path


def test_wrapped_coloured_link_and_separate_parsers():
    text = clean_text(
        "\x1b[32mhttps://claude.com/cai/oauth/author\r\nize?client_id=test&redirect_uri="
        "http%3A%2F%2Flocalhost%3A1234%2Fcallback\x1b[0m\nPaste code here if prompted\n"
    )
    assert (
        checked_link(text, "claude")
        == "https://claude.com/cai/oauth/authorize?client_id=test&redirect_uri=http%3A%2F%2Flocalhost%3A1234%2Fcallback"
    )
    assert paste_prompt(text)
    codex = clean_text("https://auth.openai.com/codex/device\nABCD-12345\n")
    assert checked_link(codex, "codex") == "https://auth.openai.com/codex/device"
    assert device_code(codex) == "ABCD-12345"
    assert device_code("https://auth.openai.com/codex/device\nABCD-12345\n") == "ABCD-12345"
    token = "sk-ant-" + "oat01-" + uuid4().hex * 2
    assert device_code("instructions\n" + token + "\n") is None
    assert device_code(token + "\nwrong ending\n") is None
    assert device_code(token + "\n" + token + "x\n") is None


@pytest.mark.parametrize(
    "link",
    [
        "https://evil.example/oauth",
        "https://claude.ai.evil.example/oauth",
        "https://claude.ai:443/oauth",
        "https://user@claude.ai/oauth",
        "http://claude.ai/oauth",
        "https://auth.openai.com:443/codex/device",
        "https://claude.ai\\@evil.example/",
        "https://claude.ai/" + "a" * 4096,
    ],
)
def test_reject_link(link):
    with pytest.raises(SigninRejected, match="link_invalid"):
        checked_link(link, "codex" if "openai" in link else "claude")


@pytest.mark.parametrize(
    ("local", "valid"),
    [
        ("http://localhost:1455", True),
        ("http://localhost:1456", False),
        ("http://localhost:1455/path", False),
        ("https://localhost:1455", False),
    ],
)
def test_codex_browser_local_server_link(local, valid):
    text = f"Starting local login server on {local}\nhttps://auth.openai.com/oauth/authorize?client_id=test"
    if valid:
        assert (
            checked_link(text, "codex", "browser") == "https://auth.openai.com/oauth/authorize?client_id=test"
        )
    else:
        with pytest.raises(SigninRejected, match="link_invalid"):
            checked_link(text, "codex", "browser")


def test_codex_browser_rejects_foreign_link_after_authorization():
    text = "https://auth.openai.com/oauth/authorize\nhttps://evil.example/"
    with pytest.raises(SigninRejected, match="link_invalid"):
        checked_link(text, "codex", "browser")


def test_codex_local_server_only_in_browser_server_line():
    server = "Starting local login server on http://localhost:1455."
    link = "https://auth.openai.com/oauth/authorize"
    assert checked_link(server + "\n" + link, "codex", "browser") == link
    with pytest.raises(SigninRejected, match="link_invalid"):
        checked_link(server + "\n" + link, "codex", "device")
    with pytest.raises(SigninRejected, match="link_invalid"):
        checked_link("unexpected http://localhost:1455\n" + link, "codex", "browser")


@pytest.mark.parametrize(
    "method,link,valid",
    [
        (
            "browser",
            "https://claude.com/cai/oauth/authorize?redirect_uri=http%3A%2F%2Flocalhost%3A1234%2Fcallback",
            True,
        ),
        (
            "browser",
            "https://claude.ai/cai/oauth/authorize?redirect_uri=http%3A%2F%2Flocalhost%3A1234%2Fcallback",
            False,
        ),
        (
            "browser",
            "http://claude.com/cai/oauth/authorize?redirect_uri=http%3A%2F%2Flocalhost%3A1234%2Fcallback",
            False,
        ),
        (
            "browser",
            "https://claude.com/cai/oauth/authorize?redirect_uri=http%3A%2F%2Fevil.example%2Fcallback",
            False,
        ),
        (
            "browser",
            "https://claude.com/cai/oauth/authorize?redirect_uri=http%3A%2F%2Fevil.example%3A1234%2Fcallback",
            False,
        ),
        (
            "browser",
            "https://claude.com/cai/oauth/authorize?redirect_uri=http%3A%2F%2Fa%40localhost%3A1234%2Fcallback",
            False,
        ),
        (
            "paste",
            "https://claude.ai/oauth/authorize?redirect_uri=https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode%2Fcallback",
            True,
        ),
        (
            "paste",
            "https://claude.ai/oauth/authorize?redirect_uri=https%3A%2F%2Fevil.example%2Fcallback",
            False,
        ),
        (
            "paste",
            "https://claude.com/oauth/authorize?redirect_uri=https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode%2Fcallback",
            False,
        ),
    ],
)
def test_claude_login_links(method, link, valid):
    if valid:
        assert checked_link(link, "claude", method) == link
    else:
        with pytest.raises(SigninRejected, match="link_invalid"):
            checked_link(link, "claude", method)


@pytest.mark.parametrize(
    "cli,method,args",
    [
        ("codex", "browser", ["login"]),
        ("claude", "browser", ["auth", "login"]),
        ("claude", "paste", ["auth", "login"]),
    ],
)
def test_signin_method_arguments(tmp_path, cli, method, args):
    binary = fake(
        tmp_path,
        f"""import os, sys
from pathlib import Path
assert sys.argv[1:] == {args!r}
assert 'DISPLAY' not in os.environ
if {cli!r} == 'claude':
 assert Path(os.environ['CLAUDE_CONFIG_DIR']) == Path(os.environ['HOME']) / 'config'
 assert Path(os.environ['CLAUDE_SECURESTORAGE_CONFIG_DIR']) == Path(os.environ['HOME']) / 'login'
 assert Path(os.environ['CLAUDE_CONFIG_DIR']).stat().st_mode & 0o777 == 0o700
 assert Path(os.environ['CLAUDE_SECURESTORAGE_CONFIG_DIR']).stat().st_mode & 0o777 == 0o700
 assert ('BROWSER' in os.environ) == ({method!r} == 'browser')
""",
    )
    with SigninPTY(binary, cli, tmp_path / "session", method=method) as child:
        eventually(lambda: child.read() is not None and child.exit_code is not None)
        assert child.exit_code == 0


def test_testing_fake_claude_paste_link(tmp_path):
    from aegisflow.testing.signin import fake_clis

    binary = fake_clis(tmp_path)["claude"]
    with SigninPTY(binary, "claude", tmp_path / "session", method="paste") as child:
        eventually(lambda: "Paste code here if prompted" in child.read())
        assert checked_link(child.read(), "claude", "paste") is not None


def test_testing_fake_claude_browser_callback(tmp_path):
    import socket
    from urllib.parse import parse_qs, urlsplit

    from aegisflow.testing.signin import fake_clis

    binary = fake_clis(tmp_path)["claude"]
    with SigninPTY(binary, "claude", tmp_path / "session", method="browser") as child:
        path = child.folder / "browser-link"
        eventually(lambda: path.exists() and path.stat().st_size > 0)
        assert path.stat().st_mode & 0o777 == 0o600
        link = checked_link(path.read_text(), "claude", "browser")
        assert link is not None
        redirect = parse_qs(urlsplit(link).query)["redirect_uri"][0]
        with socket.create_connection(("127.0.0.1", urlsplit(redirect).port), timeout=2):
            pass
        eventually(lambda: child.read() is not None and child.exit_code is not None)
        assert child.exit_code == 0
        assert (child.folder / "login/.credentials.json").stat().st_mode & 0o777 == 0o600


def test_browser_helper_publishes_link_after_writing(tmp_path, monkeypatch):
    import runpy

    binary = fake(tmp_path, "import time\ntime.sleep(5)\n")
    with SigninPTY(binary, "claude", tmp_path / "session", method="browser") as child:
        target = child.folder / "browser-link"
        write = os.write

        def checked_write(fd, content):
            assert not target.exists()
            return write(fd, content)

        monkeypatch.setattr(os, "write", checked_write)
        monkeypatch.setattr(sys, "argv", [str(child.folder / "browser-helper"), "https://example.test/"])
        runpy.run_path(str(child.folder / "browser-helper"), run_name="__main__")
        assert target.read_text() == "https://example.test/"
        assert target.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "error,code",
    [(PermissionError(), "login_failed"), (OSError(errno.EADDRINUSE, "busy"), "signin_port_busy")],
)
def test_port_probe_distinguishes_permission_error(monkeypatch, error, code):
    import socket

    from aegisflow.runtime.account_cycle import _check_codex_port

    monkeypatch.setattr(socket, "socket", lambda: (_ for _ in ()).throw(error))
    with pytest.raises(SigninRejected, match=code):
        _check_codex_port()


def test_output_limit_and_empty_environment(tmp_path):
    binary = fake(
        tmp_path, "import os\nassert 'UNRELATED_SECRET' not in os.environ\nprint('x' * 270000, flush=True)\n"
    )
    folder = tmp_path / "session"
    os.environ["UNRELATED_SECRET"] = "test"
    try:
        with SigninPTY(binary, "claude", folder) as child:
            with pytest.raises(SigninRejected, match="output_limit"):
                eventually(lambda: child.read() is None and False)
            assert len(child.output) <= 256 * 1024
    finally:
        os.environ.pop("UNRELATED_SECRET")
    assert not folder.exists()


@pytest.mark.parametrize("mode", ["close", "kill"])
def test_tree_and_folder_removed_even_detached_grandchild(tmp_path, mode):
    folder = tmp_path / "session"
    pidfile = tmp_path / "pids"
    binary = fake(
        tmp_path,
        f"""import os, time
with open({str(pidfile)!r}, 'w') as f:
    f.write(str(os.getpid()) + '\\n'); f.flush()
    if os.fork() == 0:
        os.setsid()
        f.write(str(os.getpid()) + '\\n'); f.flush()
        while True: time.sleep(1)
while True: time.sleep(1)
""",
    )
    if mode == "close":
        child = SigninPTY(binary, "claude", folder)
        eventually(lambda: pidfile.exists() and len(pidfile.read_text().splitlines()) == 2)
        child.close()
    else:
        script = (
            "from pathlib import Path; import time; "
            "from aegisflow.runtime.signin_pty import SigninPTY; "
            f'p = SigninPTY(Path({str(binary)!r}), "claude", Path({str(folder)!r})); '
            "time.sleep(30)"
        )
        worker = subprocess.Popen([sys.executable, "-c", script])
        try:
            eventually(lambda: pidfile.exists() and len(pidfile.read_text().splitlines()) == 2)
        finally:
            worker.kill()
            worker.wait(timeout=5)
    pids = [int(x) for x in pidfile.read_text().splitlines()]
    eventually(lambda: not folder.exists())
    eventually(lambda: all(not Path(f"/proc/{pid}").exists() for pid in pids))


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_private_wide_pty_and_pinned_arguments(tmp_path, cli):
    args = ["auth", "login"] if cli == "claude" else ["login", "--device-auth"]
    binary = fake(
        tmp_path,
        f"""import os, sys, struct, termios, fcntl
assert sys.argv[1:] == {args!r}
assert all(os.isatty(fd) for fd in (0, 1, 2))
assert struct.unpack('HHHH', fcntl.ioctl(0, termios.TIOCGWINSZ, bytes(8)))[1] >= 4096
assert os.environ['HOME'] == os.environ['CODEX_HOME']
assert os.environ['CLAUDE_CONFIG_DIR'] == os.environ['HOME'] + ('/config' if {cli!r} == 'claude' else '')
assert os.stat(os.environ['HOME']).st_mode & 0o777 == 0o700
print('ready', flush=True)
""",
    )
    with SigninPTY(binary, cli, tmp_path / "session") as child:
        eventually(lambda: bool(child.read()) and child.exit_code is not None)
        assert child.exit_code == 0


def test_recorded_legacy_screen_prompt_and_rejected_link():
    screens = json.loads((Path(__file__).parent / "claude_signin_screen.json").read_text())
    text = clean_text(screens[0])
    assert paste_prompt(text)
    with pytest.raises(SigninRejected, match="link_invalid"):
        checked_link(text, "claude")


def test_legacy_token_output_is_not_a_device_code():
    token = "sk-ant-" + "oat01-" + uuid4().hex * 2
    text = (
        "Long-lived authentication token created\nYour OAuth token (valid for 1 year):\n"
        + token
        + "\nStore this token securely.\nUse this token by setting: export CLAUDE_CODE_OAUTH_TOKEN="
        + token
        + "\n"
    )
    assert device_code(text) is None


def test_submit_uses_carriage_return_in_raw_mode(tmp_path):
    binary = fake(
        tmp_path,
        "import os, tty\ntty.setraw(0)\nprint('ready', flush=True)\n"
        "value = b''\nwhile not value.endswith(b'\\r'):\n"
        "    value += os.read(0, 1)\nprint('accepted', flush=True)\n",
    )
    with SigninPTY(binary, "claude", tmp_path / "session") as child:
        eventually(lambda: "ready" in child.read())
        child.submit(b"test")
        eventually(lambda: "accepted" in child.read())


def test_checked_link_newest_and_rejects_earlier_bad_link():
    first = "https://claude.com/cai/oauth/authorize?redirect_uri=http%3A%2F%2Flocalhost%3A1234%2Fcallback&state=first"
    second = first.replace("first", "second")
    good = first + "\n" + second + "\n"
    assert checked_link(good, "claude") == second
    with pytest.raises(SigninRejected, match="link_invalid"):
        checked_link("https://evil.example/\n" + good, "claude")


def test_legacy_token_values_are_not_device_codes():
    token = "sk-ant-" + "oat01-" + uuid4().hex * 2
    other = "sk-ant-" + "oat01-" + uuid4().hex * 2
    assert device_code(token + "\n" + token) is None
    for text in ("none", "export TOKEN=" + token, token + "\n" + other):
        assert device_code(text) is None
