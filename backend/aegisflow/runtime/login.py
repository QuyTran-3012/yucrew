"""Khóa và mượn đăng nhập CLI riêng của worker."""

import base64
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import stat
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import Engine, select

from aegisflow.db.tables import runtime_attempt
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.process import bounded_run


class LoginRejected(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def read_login(path: Path) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise ValueError
            raw = file.read(65537)
        if len(raw) > 65536:
            raise ValueError
        data = json.loads(raw)
        tokens = data["tokens"]
        if (
            data["auth_mode"] != "chatgpt"
            or data["OPENAI_API_KEY"] is not None
            or any(
                not isinstance(tokens[k], str) or not tokens[k]
                for k in ("id_token", "access_token", "refresh_token", "account_id")
            )
        ):
            raise ValueError
        return raw
    except (OSError, ValueError, KeyError, TypeError, UnicodeError):
        raise LoginRejected("login_invalid") from None


def login_identity(raw: bytes) -> str | None:
    """Băm định danh ổn định từ đăng nhập CLI; thiếu thì không refresh."""
    try:
        tokens = json.loads(raw)["tokens"]
        part = tokens["id_token"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        subject, account = claims["sub"], tokens["account_id"]
        if not all(isinstance(v, str) and v and len(v) <= 1024 for v in (subject, account)):
            return None
        return hashlib.sha256(json.dumps((subject, account), separators=(",", ":")).encode()).hexdigest()
    except (ValueError, KeyError, TypeError, IndexError, UnicodeError):
        return None


def run_alive(engine: Engine, docker: Docker | None, run_id: str) -> bool:
    """Còn container hoặc chưa đối soát được thì chưa cho sửa đăng nhập."""
    with engine.connect() as conn:
        if (
            conn.scalar(
                select(runtime_attempt.c.attempt_id).where(
                    runtime_attempt.c.container_name == run_id,
                    runtime_attempt.c.closed_at.is_(None),
                )
            )
            is not None
        ):
            return True
    if docker is None:
        return False
    try:
        result = bounded_run(
            docker,
            "ps",
            "-aq",
            "--filter",
            f"label=aegisflow.install={docker.install_id}",
            "--format",
            '{{.Label "aegisflow.attempt"}}',
            timeout=5,
        )
        return any(
            hashlib.sha256(attempt).hexdigest()[:16] == run_id for attempt in result.stdout.splitlines()
        )
    except DockerError:
        return True


def _account(data_dir: Path, account_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", account_id):
        raise LoginRejected("login_invalid")
    return data_dir / "runtime" / "accounts" / account_id


def claude_login_present(directory: Path) -> bool:
    """Chỉ kiểm metadata; nội dung đăng nhập chỉ CLI được đọc."""
    try:
        folder = directory.lstat()
        info = (directory / ".credentials.json").lstat()
        return (
            stat.S_ISDIR(folder.st_mode)
            and folder.st_uid == os.getuid()
            and stat.S_IMODE(folder.st_mode) == 0o700
            and stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_size > 0
        )
    except OSError:
        return False


def remove_entry(path: Path) -> None:
    """Xóa mục, không đi theo symlink."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISDIR(info.st_mode):
        shutil.rmtree(path)
    else:
        path.unlink()


def has_login(data_dir: Path, account_id: str, kind: str = "chatgpt") -> bool:
    try:
        if kind == "claude_login":
            return claude_login_present(_account(data_dir, account_id) / "login")
        read_login(codex_login_path(_account(data_dir, account_id)))
        return True
    except LoginRejected:
        return False


def _write(path: Path, data: bytes) -> None:
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".login-")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def codex_login_path(account: Path) -> Path:
    if (account / "login").is_symlink():
        raise LoginRejected("login_invalid")
    target = account / "login/auth.json"
    return target if os.path.lexists(target) else account / "auth.json"


def codex_login_fresh(account: Path) -> bool:
    try:
        data = json.loads(read_login(codex_login_path(account)))
        part = data["tokens"]["access_token"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        expiry = claims["exp"]
        refreshed = datetime.fromisoformat(data["last_refresh"].replace("Z", "+00:00"))
        now = datetime.now(UTC)
        return (
            type(expiry) in (int, float)
            and math.isfinite(expiry)
            and expiry > now.timestamp() + 4500
            and timedelta(0) <= now - refreshed < timedelta(days=7)
        )
    except (LoginRejected, ValueError, KeyError, TypeError, IndexError, UnicodeError, OverflowError):
        return False


def _sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def migrate_codex_login(account: Path, checkpoint: Callable[[str], None] = lambda _: None) -> None:
    """Gọi dưới khóa độc quyền; rename không có khoảng trống mất file."""
    target = account / "login"
    target.mkdir(mode=0o700, exist_ok=True)
    if target.is_symlink():
        raise LoginRejected("login_invalid")
    _sync_directory(account)
    checkpoint("directory")
    old = account / "auth.json"
    if os.path.lexists(old):
        os.replace(old, target / "auth.json")
    checkpoint("rename")
    _sync_directory(target)
    checkpoint("target_synced")
    _sync_directory(account)
    checkpoint("account_synced")


def _recover_legacy(data_dir: Path, account: Path, kind: str, alive: Callable[[str], bool]) -> None:
    marker = account / "login.run"
    try:
        previous = marker.read_text(encoding="ascii")
    except FileNotFoundError:
        return
    if not re.fullmatch(r"[0-9a-f]{16}", previous):
        raise LoginRejected("login_invalid")
    if alive(previous):
        raise LoginRejected("login_busy")
    if kind == "chatgpt":
        copy = data_dir / "runtime" / previous / "home/codex/auth.json"
        try:
            raw = read_login(copy)
        except LoginRejected:
            raw = None
        if raw is not None:
            stored = read_login(codex_login_path(account))
            if json.loads(raw)["tokens"]["account_id"] == json.loads(stored)["tokens"]["account_id"]:
                _write(codex_login_path(account), raw)
            copy.unlink()
    marker.unlink()
    _sync_directory(account)


def _mark(path: Path, value: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as file:
        file.write(value)
        file.flush()
        os.fsync(file.fileno())
    _sync_directory(path.parent)


class LoginLoan:
    def __init__(self, account: Path, run_id: str, kind: str, fd: int, *, exclusive: bool):
        self.kind = kind
        self.login_dir = account / "login"
        self.account = account
        self.run_id = run_id
        self.fd = fd
        self.exclusive = exclusive
        self.used = False
        self.marker = account / "login.runs" / run_id

    def started(self) -> None:
        self.used = True

    def model_answered(self) -> None:
        if self.kind == "claude_login" and not self.exclusive:
            _mark(self.marker, b"shared")
            fcntl.flock(self.fd, fcntl.LOCK_SH)

    def finished(self) -> None:
        self.marker.unlink(missing_ok=True)


def retire_run(data_dir: Path, run_id: str) -> None:
    """Chỉ gọi sau khi xác nhận lượt đã tắt; không đụng định dạng đăng nhập cũ."""
    root = data_dir / "runtime/accounts"
    if not re.fullmatch(r"[0-9a-f]{16}", run_id) or root.is_symlink() or not root.is_dir():
        return
    for account in root.iterdir():
        if not re.fullmatch(r"[0-9a-f]{32}", account.name) or account.is_symlink() or not account.is_dir():
            continue
        runs = account / "login.runs"
        marker = runs / run_id
        if runs.is_symlink() or marker.is_symlink() or not marker.is_file():
            continue
        fd = os.open(account / "login.lock", os.O_RDONLY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            marker.unlink(missing_ok=True)
        finally:
            os.close(fd)


def _live_runs(account: Path, alive: Callable[[str], bool]) -> tuple[Path, ...]:
    runs = account / "login.runs"
    runs.mkdir(mode=0o700, exist_ok=True)
    if runs.is_symlink():
        raise LoginRejected("login_invalid")
    live = []
    for marker in runs.iterdir():
        if not re.fullmatch(r"[0-9a-f]{16}", marker.name) or marker.is_symlink():
            raise LoginRejected("login_invalid")
        if alive(marker.name):
            live.append(marker)
        else:
            marker.unlink(missing_ok=True)
    return tuple(live)


@contextmanager
def borrow_login(
    data_dir: Path,
    account_id: str,
    run_id: str,
    *,
    stop: Callable[[], bool],
    wait_s: float,
    alive: Callable[[str], bool],
    kind: str = "chatgpt",
    exclusive: bool = False,
) -> Iterator[LoginLoan]:
    if kind not in ("chatgpt", "claude_login") or not re.fullmatch(r"[0-9a-f]{16}", run_id):
        raise LoginRejected("login_invalid")
    account = _account(data_dir, account_id)
    fd = os.open(account / "login.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        deadline = time.monotonic() + wait_s
        while True:
            if stop():
                raise LoginRejected("login_busy")
            try:
                shared = (
                    not exclusive
                    and kind == "chatgpt"
                    and codex_login_fresh(account)
                    and not os.path.lexists(account / "auth.json")
                    and not os.path.lexists(account / "login.run")
                )
                mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
                try:
                    fcntl.flock(fd, mode | fcntl.LOCK_NB)
                except BlockingIOError:
                    if exclusive or kind != "claude_login":
                        raise
                    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    shared = True
                if shared:
                    # Đọc lại sau khóa: lượt trước có thể vừa đổi đăng nhập.
                    if kind == "chatgpt" and not codex_login_fresh(account):
                        raise BlockingIOError
                else:
                    _recover_legacy(data_dir, account, kind, alive)
                live = _live_runs(account, alive)
                if live and not shared:
                    if (
                        not exclusive
                        and kind == "claude_login"
                        and all(p.read_bytes() == b"shared" for p in live)
                    ):
                        fcntl.flock(fd, fcntl.LOCK_SH)
                        shared = True
                    else:
                        raise BlockingIOError
                if not shared and kind == "chatgpt":
                    migrate_codex_login(account)
                    read_login(account / "login/auth.json")
                    if not exclusive and codex_login_fresh(account):
                        fcntl.flock(fd, fcntl.LOCK_SH)
                        shared = True
                if kind == "claude_login":
                    if not claude_login_present(account / "login") or any(
                        os.path.lexists(account / name) for name in ("token", "auth.json")
                    ):
                        raise LoginRejected("login_invalid")
                    if not shared and not live:
                        for name in (".oauth_refresh.lock", ".oauth_refresh.lock.owner"):
                            remove_entry(account / "login" / name)
                loan = LoginLoan(account, run_id, kind, fd, exclusive=exclusive)
                _mark(loan.marker, b"shared" if shared else b"exclusive")
                break
            except BlockingIOError:
                fcntl.flock(fd, fcntl.LOCK_UN)
                if time.monotonic() >= deadline:
                    raise LoginRejected("login_busy") from None
                time.sleep(min(0.05, max(0, deadline - time.monotonic())))
        try:
            yield loan
        finally:
            if not loan.used:
                loan.finished()
    finally:
        os.close(fd)
