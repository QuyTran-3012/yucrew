"""Giao thức tạo kho và seed, không tin dữ liệu GitHub trả về."""

import base64
import binascii
import re
from urllib.parse import quote

from pydantic import Field

from aegisflow.bootstrap.binding import Target
from aegisflow.contracts.base import Contract
from aegisflow.delivery.github_api import SHA, GitHubClient, GitHubFailed


class Repository(Contract):
    id: int = Field(gt=0)
    full_name: str
    default_branch: str
    visibility: str
    description: str | None


def login(client: GitHubClient) -> str:
    data = client._request("GET", f"{client.base}/user")
    try:
        value = data["login"]
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", value):
            raise ValueError
        return value
    except (KeyError, TypeError, ValueError):
        raise GitHubFailed("unknown_outcome") from None


def _repository(data) -> Repository:
    try:
        result = Repository.model_validate({key: data[key] for key in Repository.model_fields}, strict=True)
        Target.safe_branch(result.default_branch)
        return result
    except (KeyError, TypeError, ValueError):
        raise GitHubFailed("unknown_outcome") from None


def repository(client: GitHubClient, target: Target, ident: int | None = None) -> Repository:
    path = f"repositories/{ident}" if ident is not None else f"repos/{target.owner}/{target.name}"
    return _repository(client._request("GET", f"{client.base}/{path}"))


def create_repository(client: GitHubClient, target: Target, marker: str, signed_in: str) -> Repository:
    path = "user/repos" if signed_in.lower() == target.owner.lower() else f"orgs/{target.owner}/repos"
    return _repository(
        client._request(
            "POST",
            f"{client.base}/{path}",
            payload={
                "name": target.name,
                "private": target.visibility == "private",
                "visibility": target.visibility,
                "auto_init": False,
                "description": marker,
            },
        )
    )


def _root(client: GitHubClient, target: Target) -> str:
    return f"{client.base}/repos/{target.owner}/{target.name}"


def commits(client: GitHubClient, target: Target) -> tuple[str, ...]:
    try:
        data = client._request(
            "GET", f"{_root(client, target)}/commits", params={"sha": target.branch, "per_page": "2"}
        )
    except GitHubFailed as error:
        if error.code == "head_changed":
            return ()
        raise
    try:
        if not isinstance(data, list):
            raise ValueError
        return tuple(_sha(item["sha"]) for item in data)
    except (KeyError, TypeError, ValueError):
        raise GitHubFailed("unknown_outcome") from None


def _sha(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(SHA, value):
        raise GitHubFailed("unknown_outcome")
    return value


def file_bytes(client: GitHubClient, target: Target, path: str) -> bytes | None:
    try:
        data = client._request(
            "GET", f"{_root(client, target)}/contents/{quote(path, safe='/')}", params={"ref": target.branch}
        )
    except GitHubFailed as error:
        if error.code == "not_found":
            return None
        raise
    try:
        if data["encoding"] != "base64" or not isinstance(data["content"], str):
            raise ValueError
        return base64.b64decode(data["content"].replace("\n", ""), validate=True)
    except (KeyError, TypeError, ValueError, binascii.Error):
        raise GitHubFailed("unknown_outcome") from None


def create_seed(client: GitHubClient, target: Target, path: str, content: bytes) -> str:
    data = client._request(
        "PUT",
        f"{_root(client, target)}/contents/{quote(path, safe='/')}",
        payload={
            "message": "Initialize project",
            "branch": target.branch,
            "content": base64.b64encode(content).decode("ascii"),
        },
    )
    try:
        return _sha(data["commit"]["sha"])
    except (KeyError, TypeError):
        raise GitHubFailed("unknown_outcome") from None
