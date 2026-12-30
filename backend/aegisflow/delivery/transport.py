"""Truyền Git qua kho tạm cách ly."""

import os
import re
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path

from pydantic import field_validator

from aegisflow.contracts.base import Contract
from aegisflow.delivery.git import GitFailed, _run


class TransportFailed(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class Remote(Contract):
    owner: str
    name: str

    @field_validator("owner")
    @classmethod
    def valid_owner(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", value, re.ASCII) or len(value) > 39:
            raise ValueError("remote_invalid")
        return value

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}", value, re.ASCII) or value.endswith(".git"):
            raise ValueError("remote_invalid")
        return value

    @classmethod
    def from_identity(cls, identity: str) -> "Remote":
        """Đọc `identity` của binding: API lưu URL đầy đủ, bản ghi cũ có thể là `owner/name`."""
        owner, _, name = identity.removeprefix("https://github.com/").partition("/")
        return cls(owner=owner, name=name)

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.name}"

    @property
    def url(self) -> str:
        return f"https://github.com/{self.owner}/{self.name}.git"


def _ref(value: str) -> bool:
    return bool(
        re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]*", value, re.ASCII)
        and ".." not in value
        and "//" not in value
        and "@{" not in value
        and not value.endswith((".", "/"))
        and all(not part.startswith(".") and not part.endswith(".lock") for part in value.split("/"))
    )


class Transport:
    def __init__(
        self,
        token_path: Path | None,
        *,
        allow_file: bool = False,
        url_for: Callable[[Remote], str] | None = None,
        git: str = "git",
    ):
        if url_for is not None and not allow_file:
            raise TransportFailed("remote_invalid")
        self.token_path, self.allow_file, self.url_for, self.git = token_path, allow_file, url_for, git

    def _url(self, remote: Remote) -> str:
        url = self.url_for(remote) if self.url_for else remote.url
        if url == remote.url:
            return url
        if (
            self.allow_file
            and isinstance(url, str)
            and (url.startswith("/") or url.startswith("file:///"))
            and "\n" not in url
            and "\r" not in url
        ):
            return url
        raise TransportFailed("remote_invalid")

    def _call(
        self,
        repo: Path,
        args: tuple[str, ...],
        *,
        local: bool = False,
        timeout: int = 60,
        network_read: bool = False,
    ) -> bytes:
        askpass = Path(__file__).with_name("askpass.sh").resolve()
        if not os.access(askpass, os.X_OK):
            raise TransportFailed("transport_failed")
        env = {
            "GIT_ALLOW_PROTOCOL": "file" if local else "https:file" if self.allow_file else "https",
            "GIT_ASKPASS": str(askpass),
        }
        if self.token_path is not None:
            env["YUCREW_TOKEN_FILE"] = str(self.token_path.resolve())
        config = (
            "-c",
            "http.followRedirects=false",
            "-c",
            "http.sslVerify=true",
            "-c",
            "protocol.ext.allow=never",
            "-c",
            "credential.helper=",
            "-c",
            f"core.askPass={askpass}",
            "-c",
            "http.lowSpeedLimit=1000",
            "-c",
            "http.lowSpeedTime=30",
        )
        try:
            return _run(repo, (*config, *args), None, None, timeout, 1024 * 1024, env, self.git, True)
        except GitFailed as exc:
            raise TransportFailed(
                exc.code
                if exc.code in {"remote_moved", "push_refused", "auth_failed", "not_found"}
                or (network_read and exc.code == "network_failed")
                else "transport_failed"
            ) from None

    def _init(self, path: Path, objects_of: Path | None = None) -> None:
        """Kho tạm có cấu hình trống; mượn object của clone nên không tải hay chép lại."""
        self._call(path, ("init", "--bare", "-q"))
        if objects_of is not None:
            (path / "objects/info/alternates").write_text(f"{(objects_of / 'objects').resolve()}\n")

    def ls_remote(self, repo: Path, remote: Remote, refs: tuple[str, ...]) -> Mapping[str, str]:
        url = self._url(remote)
        if not refs or any(not r.startswith("refs/") or not _ref(r) for r in refs):
            raise TransportFailed("remote_invalid")
        with tempfile.TemporaryDirectory() as d:
            temp = Path(d)
            self._init(temp)
            result = self._call(temp, ("ls-remote", "--refs", "--", url, *refs))
        try:
            pairs = [line.split("\t") for line in result.decode("ascii").splitlines()]
            if any(len(p) != 2 or not re.fullmatch(r"[0-9a-f]{40}", p[0]) or p[1] not in refs for p in pairs):
                raise ValueError
            if len({p[1] for p in pairs}) != len(pairs):
                raise ValueError
            return {p[1]: p[0] for p in pairs}
        except (ValueError, UnicodeError):
            raise TransportFailed("remote_invalid") from None

    def fetch(self, repo: Path, remote: Remote, branch: str, into: str, *, timeout: int = 1800) -> str:
        url = self._url(remote)
        if (
            not _ref(branch)
            or branch.startswith("-")
            or not into.startswith("refs/aegisflow/remote/")
            or not _ref(into)
        ):
            raise TransportFailed("remote_invalid")
        options = ("--no-tags", "--no-recurse-submodules", "--no-write-fetch-head", "--")
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            self._init(temp, repo)
            self._call(
                temp,
                ("-c", "fetch.fsckObjects=true", "fetch", *options, url, f"+refs/heads/{branch}:{into}"),
                timeout=timeout,
                network_read=True,
            )
            sha = self._call(temp, ("rev-parse", "--verify", into)).decode("ascii").strip()
            self._call(repo, ("fetch", *options, str(temp), f"+{into}:{into}"), local=True, timeout=1800)
            return sha

    def push(self, repo: Path, remote: Remote, sha: str, branch: str, expected: str | None) -> None:
        url = self._url(remote)
        if (
            not branch.startswith("aegisflow/")
            or not _ref(branch)
            or not re.fullmatch(r"[0-9a-f]{40}", sha)
            or (expected is not None and not re.fullmatch(r"[0-9a-f]{40}", expected))
        ):
            raise TransportFailed("remote_invalid")
        ref = f"refs/heads/{branch}"
        current = self.ls_remote(repo, remote, (ref,)).get(ref)
        if current != expected:
            raise TransportFailed("remote_moved")
        with tempfile.TemporaryDirectory() as d:
            temp = Path(d)
            self._init(temp, repo)
            self._call(
                temp,
                (
                    "push",
                    "--no-verify",
                    "--porcelain",
                    f"--force-with-lease={ref}:{expected or ''}",
                    "--",
                    url,
                    f"{sha}:{ref}",
                ),
                timeout=600,
            )
