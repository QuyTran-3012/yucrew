"""Lưu token GitHub trong thư mục riêng."""

import os
import re
import secrets
import stat
from hashlib import sha256
from pathlib import Path


class CredentialRejected(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _valid_token(token: object) -> bool:
    return (
        isinstance(token, str)
        and bool(re.fullmatch(r"(?:github_pat_|ghs_)[!-~]+", token, re.ASCII))
        and 20 <= len(token) <= 500
    )


def _directory(data_dir: Path, ref: str, *, create: bool) -> int:
    if not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,127}", ref, re.ASCII):
        raise CredentialRejected("invalid_ref")
    fd = -1
    try:
        fd = os.open(data_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for part in ("github", ref):
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise CredentialRejected("credential_rejected")
        return fd
    except OSError:
        if fd >= 0:
            os.close(fd)
        raise CredentialRejected("credential_rejected") from None
    except BaseException:
        if fd >= 0:
            os.close(fd)
        raise


def _open_token(fd: int) -> int:
    try:
        token_fd = os.open("token", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        info = os.fstat(token_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            os.close(token_fd)
            raise CredentialRejected("credential_rejected")
        return token_fd
    except OSError:
        raise CredentialRejected("credential_rejected") from None


def token_file(data_dir: Path, ref: str) -> Path:
    fd = _directory(data_dir, ref, create=False)
    try:
        token_fd = _open_token(fd)
        os.close(token_fd)
    finally:
        os.close(fd)
    return data_dir / "github" / ref / "token"


def read_token(data_dir: Path, ref: str) -> str:
    fd = _directory(data_dir, ref, create=False)
    try:
        token_fd = _open_token(fd)
        with os.fdopen(token_fd, "rb") as stream:
            value = stream.read(501)
        try:
            token = value.decode("ascii")
        except UnicodeDecodeError:
            raise CredentialRejected("credential_rejected") from None
        if not _valid_token(token):
            raise CredentialRejected("credential_rejected")
        return token
    finally:
        os.close(fd)


def save_token(data_dir: Path, ref: str, token: str) -> None:
    if not _valid_token(token):
        raise CredentialRejected("invalid_token")
    fd = _directory(data_dir, ref, create=True)
    name = ".token-" + secrets.token_hex(16)
    try:
        try:
            token_fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            with os.fdopen(token_fd, "wb") as stream:
                stream.write(token.encode("ascii"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, "token", src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
        except OSError:
            raise CredentialRejected("credential_rejected") from None
    finally:
        try:
            os.unlink(name, dir_fd=fd)
        except FileNotFoundError:
            pass
        os.close(fd)


def credential_ref(project_id: str, profile_ref: str) -> str:
    return sha256((project_id + "\0" + profile_ref).encode()).hexdigest()[:40]


def remove_token_file(data_dir: Path, ref: str) -> None:
    fd = _directory(data_dir, ref, create=True)
    try:
        try:
            os.unlink("token", dir_fd=fd)
        except FileNotFoundError:
            pass
        os.fsync(fd)
    except OSError:
        raise CredentialRejected("credential_rejected") from None
    finally:
        os.close(fd)


def token_modified_at(data_dir: Path, ref: str):
    from datetime import UTC, datetime

    try:
        directory = _directory(data_dir, ref, create=False)
        try:
            token = _open_token(directory)
            try:
                return datetime.fromtimestamp(os.fstat(token).st_mtime, UTC)
            finally:
                os.close(token)
        finally:
            os.close(directory)
    except CredentialRejected:
        return None
