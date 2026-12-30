"""PTY đăng nhập; helper thu hồi cả hậu duệ đã đổi session."""

import ctypes
import errno
import fcntl
import os
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

LIMIT = 256 * 1024


class SigninRejected(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def clean_text(raw: str) -> str:
    text = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)", "", raw)
    text = re.sub(r"\x1b\[[0-9;]*[GC]", " ", text)
    text = re.sub(r"\x1b[78]", "", text)
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text).replace("\r\n", "\n")
    # Không nối dòng mã thiết bị hoặc token vào URL bị bẻ dòng.
    lines: list[str] = []
    for line in text.splitlines(keepends=True):
        part = line.strip()
        if (
            lines
            and lines[-1].lstrip().startswith(("https://", "http://"))
            and re.fullmatch(r"[A-Za-z0-9%?&=._~/#:+-]+", part)
            and not re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4,8}", part)
            and not part.startswith("sk-ant-")
        ):
            lines[-1] = lines[-1].rstrip("\n") + line
        else:
            lines.append(line)
    return "".join(lines)


def checked_link(text: str, cli: str, method: str | None = None) -> str | None:
    method = method or ("browser" if cli == "claude" else "device")
    if cli == "claude" and method not in ("browser", "paste"):
        raise SigninRejected("method_invalid")
    if cli == "codex" and method == "browser":
        text = re.sub(
            r"(?m)^Starting local login server on http://localhost:1455\.?\s*$",
            "",
            text,
        )
    links = re.findall(r"https?://[^\s]+", text)
    if not links:
        return None
    host = (
        "claude.com"
        if cli == "claude" and method == "browser"
        else {"claude": "claude.ai", "codex": "auth.openai.com"}.get(cli)
    )
    accepted: list[str] = []
    for link in links:
        try:
            parsed = urlsplit(link)
            if (
                len(link) > 4096
                or not link.isascii()
                or not link.isprintable()
                or parsed.scheme != "https"
                or parsed.netloc != host
                or "\\" in link
            ):
                raise ValueError
            if cli == "claude" and method in ("browser", "paste"):
                path = "/cai/oauth/authorize" if method == "browser" else "/oauth/authorize"
                redirects = parse_qs(parsed.query, keep_blank_values=True).get("redirect_uri", [])
                if parsed.path != path or len(redirects) != 1:
                    raise ValueError
                redirect = redirects[0]
                if method == "paste":
                    if redirect != "https://platform.claude.com/oauth/code/callback":
                        raise ValueError
                else:
                    target = urlsplit(redirect)
                    if (
                        target.scheme != "http"
                        or target.hostname != "localhost"
                        or target.port is None
                        or not 1 <= target.port <= 65535
                        or target.netloc != f"localhost:{target.port}"
                        or target.path != "/callback"
                        or target.query
                        or target.fragment
                    ):
                        raise ValueError
        except ValueError:
            raise SigninRejected("link_invalid") from None
        accepted.append(link)
    return accepted[-1] if accepted else None


def device_code(text: str) -> str | None:
    found = re.search(r"(?m)^\s*([A-Z0-9]{4}-[A-Z0-9]{4,8})\s*$", text)
    return found[1] if found else None


def paste_prompt(text: str) -> bool:
    return "Paste code here if prompted" in text


def _prctl(option: int, value: int) -> None:
    if ctypes.CDLL(None, use_errno=True).prctl(option, value, 0, 0, 0) != 0:
        raise SigninRejected("process_guard")


def _children() -> tuple[int, ...]:
    path = Path(f"/proc/self/task/{os.getpid()}/children")
    return tuple(int(pid) for pid in path.read_text().split())


def _helper(parent: int, slave: int, folder: Path, command: tuple[str, ...]) -> None:
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    _prctl(36, 1)  # PR_SET_CHILD_SUBREAPER
    _prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    if os.getppid() != parent:
        stopping = True
    child = None
    try:
        if not stopping:
            child = os.fork()
            if child == 0:
                try:
                    signal.signal(signal.SIGTERM, signal.SIG_DFL)
                    os.setsid()
                    _prctl(1, signal.SIGKILL)
                    if os.getppid() == 1:
                        os._exit(1)
                    fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
                    for fd in (0, 1, 2):
                        os.dup2(slave, fd)
                    os.closerange(3, 1024)
                    os.execve(command[0], command, dict(os.environ))
                except BaseException:
                    os._exit(1)
            os.close(slave)
        while not stopping:
            if child is not None:
                pid, status = os.waitpid(child, os.WNOHANG)
                if pid:
                    print(os.waitstatus_to_exitcode(status), flush=True)
                    child = None
            time.sleep(0.02)
    finally:
        # Giết con trực tiếp; subreaper nhận cháu rồi lặp tới khi không còn con.
        while True:
            for pid in _children():
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            try:
                os.waitpid(-1, 0)
            except ChildProcessError:
                break
        shutil.rmtree(folder, ignore_errors=True)


class SigninPTY:
    def __init__(self, binary: Path, cli: str, folder: Path, *, method: str | None = None):
        if cli not in ("claude", "codex") or not binary.is_absolute():
            raise SigninRejected("cli_invalid")
        method = method or ("browser" if cli == "claude" else "device")
        if method not in (("device", "browser") if cli == "codex" else ("browser", "paste")):
            raise SigninRejected("method_invalid")
        folder.mkdir(mode=0o700, parents=True, exist_ok=False)
        os.chmod(folder, 0o700)
        self.folder = folder
        self.output = bytearray()
        self.exit_code: int | None = None
        self.closed = False
        self.submit_at: float | None = None
        master, slave = os.openpty()
        self.master = master
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 8192, 0, 0))
        attrs = termios.tcgetattr(slave)
        attrs[3] &= ~termios.ECHO
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        args = (
            ("auth", "login")
            if cli == "claude"
            else (("login", "--device-auth") if method == "device" else ("login",))
        )
        env = {
            "HOME": str(folder),
            "CLAUDE_CONFIG_DIR": str(folder),
            "CODEX_HOME": str(folder),
            "XDG_CONFIG_HOME": str(folder),
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "TERM": "xterm",
            "LANG": "C.UTF-8",
        }
        if cli == "claude":
            config = folder / "config"
            login = folder / "login"
            config.mkdir(mode=0o700)
            login.mkdir(mode=0o700)
            env["CLAUDE_CONFIG_DIR"] = str(config)
            env["CLAUDE_SECURESTORAGE_CONFIG_DIR"] = str(login)
            if method == "browser":
                helper = folder / "browser-helper"
                helper.write_text(
                    f"#!{sys.executable}\nimport os, sys\n"
                    "if len(sys.argv) == 2 and len(sys.argv[1].encode()) <= 4096:\n"
                    f" fd = os.open({str(folder / 'browser-link.tmp')!r}, "
                    "os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)\n"
                    " os.fchmod(fd, 0o600)\n os.write(fd, sys.argv[1].encode())\n os.close(fd)\n"
                    f" os.replace({str(folder / 'browser-link.tmp')!r}, {str(folder / 'browser-link')!r})\n"
                )
                helper.chmod(0o700)
                env["BROWSER"] = str(helper)
        self.env = env
        try:
            self.process = subprocess.Popen(
                [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    str(os.getpid()),
                    str(slave),
                    str(folder),
                    str(binary),
                    *args,
                ],
                env=env,
                cwd=folder,
                pass_fds=(slave,),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            assert self.process.stdout is not None
            os.set_blocking(self.process.stdout.fileno(), False)
            os.set_blocking(master, False)
        except BaseException:
            os.close(master)
            shutil.rmtree(folder, ignore_errors=True)
            raise SigninRejected("spawn_failed") from None
        finally:
            os.close(slave)

    def _drain(self) -> None:
        while select.select((self.master,), (), (), 0)[0]:
            try:
                chunk = os.read(self.master, 8192)
            except OSError as error:
                if error.errno == errno.EIO:
                    break
                raise SigninRejected("pty_failed") from None
            if not chunk:
                break
            if len(self.output) + len(chunk) > LIMIT:
                raise SigninRejected("output_limit")
            self.output.extend(chunk)

    def read(self) -> str:
        if self.submit_at is not None and time.monotonic() >= self.submit_at:
            os.write(self.master, b"\r")
            self.submit_at = None
        self._drain()
        assert self.process.stdout is not None
        status = self.process.stdout.read()
        if status:
            self.exit_code = int(status)
            self._drain()
        elif self.process.poll() is not None:
            raise SigninRejected("helper_failed")
        return clean_text(self.output.decode("utf-8", errors="replace"))

    def submit(self, code: bytes) -> None:
        os.write(self.master, code)
        self.submit_at = time.monotonic() + 0.2

    def retry(self) -> None:
        os.write(self.master, b"\r")

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.process.terminate()
            self.process.wait(timeout=4)
            os.close(self.master)
            assert self.process.stdout is not None
            self.process.stdout.close()
            self.output.clear()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


if __name__ == "__main__":
    _helper(int(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3]), tuple(sys.argv[4:]))
