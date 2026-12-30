"""Tạo pull request skill và đối soát nhánh sau gián đoạn."""

import base64
import hashlib
import re
from collections.abc import Callable
from urllib.parse import quote

from aegisflow.delivery.github_api import SHA, GitHubClient, GitHubFailed
from aegisflow.delivery.transport import Remote, _ref
from aegisflow.skills_import.links import ImportFailure
from aegisflow.skills_import.repository import destination_files
from aegisflow.skills_import.unpack import SourceFile


def check_tree(folder: str, skill_id: str, files: tuple[SourceFile, ...], tree: tuple[dict, ...]):
    paths = tuple(item["path"] for item in tree)
    result = destination_files(folder, skill_id, files, paths)
    for file in result:
        parts = file.path.split("/")
        parents = {"/".join(parts[:i]) for i in range(1, len(parts))}
        folded_parents = {path.casefold() for path in parents}
        for item in tree:
            if item["path"].casefold() in folded_parents:
                if item["path"] not in parents or item.get("type") != "tree" or item.get("mode") == "120000":
                    raise ImportFailure("unsafe_archive")
    return result


def _sha(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(SHA, value):
        raise GitHubFailed("unknown_outcome")
    return value


def _blob(data: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()  # noqa: S324


def deliver(
    github: GitHubClient,
    remote: Remote,
    base: str,
    folder: str,
    skill_id: str,
    digest: str,
    files: tuple[SourceFile, ...],
    valid: Callable[[], bool],
) -> str:
    return deliver_many(github, remote, base, folder, skill_id, digest, ((skill_id, files),), valid)


def deliver_many(
    github: GitHubClient,
    remote: Remote,
    base: str,
    folder: str,
    skill_id: str,
    digest: str,
    skills: tuple[tuple[str, tuple[SourceFile, ...]], ...],
    valid: Callable[[], bool],
) -> str:
    if not _ref(base) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", skill_id):
        raise ImportFailure("unsafe_archive")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ImportFailure("unsafe_archive")
    branch = f"aegisflow/skill-{skill_id}-{digest[:8]}"
    root = f"{github.base}/repos/{remote.owner}/{remote.name}"

    def request(method: str, path: str, **kwargs):
        if not valid():
            raise ImportFailure("cancelled")
        return github._request(method, root + path, **kwargs)

    def ref(name: str) -> str | None:
        try:
            return _sha(request("GET", "/git/ref/heads/" + quote(name, safe="/"))["object"]["sha"])
        except GitHubFailed as error:
            if error.code == "not_found":
                return None
            raise
        except (KeyError, TypeError):
            raise GitHubFailed("unknown_outcome") from None

    def tree(commit: str) -> tuple[dict, ...]:
        try:
            tree_sha = _sha(request("GET", "/git/commits/" + commit)["tree"]["sha"])
        except (KeyError, TypeError):
            raise GitHubFailed("unknown_outcome") from None
        data = request("GET", "/git/trees/" + tree_sha, params={"recursive": "1"})
        if (
            not isinstance(data, dict)
            or data.get("truncated") is not False
            or not isinstance(data.get("tree"), list)
        ):
            raise GitHubFailed("unknown_outcome")
        entries = data["tree"]
        if any(not isinstance(item, dict) or not isinstance(item.get("path"), str) for item in entries):
            raise GitHubFailed("unknown_outcome")
        return tuple(entries)

    head = ref(base)
    if head is None:
        raise GitHubFailed("not_found")
    current = tree(head)
    for name, files in skills:
        check_tree(folder, name, files, current)
    existing_head = ref(branch)
    if existing_head is None:
        additions = tuple(file for name, files in skills for file in check_tree(folder, name, files, current))
        entries = []
        for file in additions:
            blob = request(
                "POST",
                "/git/blobs",
                payload={"content": base64.b64encode(file.data).decode(), "encoding": "base64"},
            )
            sha = _sha(blob.get("sha"))
            if sha != _blob(file.data):
                raise GitHubFailed("unknown_outcome")
            entries.append({"path": file.path, "mode": "100644", "type": "blob", "sha": sha})
        base_tree = _sha(request("GET", "/git/commits/" + head)["tree"]["sha"])
        new_tree = request("POST", "/git/trees", payload={"base_tree": base_tree, "tree": entries})
        commit = request(
            "POST",
            "/git/commits",
            payload={
                "message": "Add skill " + skill_id,
                "tree": _sha(new_tree.get("sha")),
                "parents": [head],
            },
        )
        existing_head = _sha(commit.get("sha"))
        request("POST", "/git/refs", payload={"ref": "refs/heads/" + branch, "sha": existing_head})
    else:
        commit = request("GET", "/git/commits/" + existing_head)
        try:
            parents = commit["parents"]
            if len(parents) != 1:
                raise ValueError
            parent = _sha(parents[0]["sha"])
        except (KeyError, TypeError, ValueError):
            raise GitHubFailed("unknown_outcome") from None
        if parent != head:
            comparison = request("GET", "/compare/" + parent + "..." + head)
            if not isinstance(comparison, dict) or comparison.get("status") not in ("ahead", "identical"):
                raise ImportFailure("same_name")
        before = tree(parent)
        additions = tuple(file for name, files in skills for file in check_tree(folder, name, files, before))
        after = tree(existing_head)
        old = {
            item["path"]: (item.get("mode"), item.get("sha")) for item in before if item.get("type") != "tree"
        }
        new = {
            item["path"]: (item.get("mode"), item.get("sha")) for item in after if item.get("type") != "tree"
        }
        expected = old | {item.path: ("100644", _blob(item.data)) for item in additions}
        if new != expected:
            raise ImportFailure("same_name")
    if not valid():
        raise ImportFailure("cancelled")
    pulls = github.find_pulls(remote, branch)
    if pulls:
        matches = [
            p
            for p in pulls
            if p.head_sha == existing_head and p.base_ref == base and p.state == "open" and p.draft
        ]
        if len(matches) != 1:
            raise ImportFailure("same_name")
        return matches[0].url
    if not valid():
        raise ImportFailure("cancelled")
    pull = github.create_draft(
        remote, title="Add skill " + skill_id, body="Add skill files.", head=branch, base=base
    )
    if (
        pull.head_sha != existing_head
        or pull.head_ref != branch
        or pull.base_ref != base
        or pull.state != "open"
        or not pull.draft
    ):
        raise GitHubFailed("unknown_outcome")
    return pull.url
