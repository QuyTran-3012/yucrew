from typing import cast

import pytest

from aegisflow.delivery.github_api import GitHubClient
from aegisflow.skills_import.links import ImportFailure
from aegisflow.skills_import.repository import destination_files
from aegisflow.skills_import.unpack import SourceFile


def test_destination_rejects_escaping_paths_and_existing_folder():
    files = (SourceFile(path="SKILL.md", data=b"example"),)
    assert destination_files("apps/web", "sample", files, ()) == (
        SourceFile(path="apps/web/.claude/skills/sample/SKILL.md", data=b"example"),
    )
    for folder in ("../outside", "/absolute", "apps/../outside"):
        with pytest.raises(ImportFailure):
            destination_files(folder, "sample", files, ())
    with pytest.raises(ImportFailure, match="same_name"):
        destination_files("apps/web", "sample", files, ("apps/web/.claude/skills/sample/old.txt",))
    with pytest.raises(ImportFailure, match="same_name"):
        destination_files("apps/web", "sample", files, ("apps/web/.claude/skills/SAMPLE/old.txt",))


def test_pull_request_rejects_symlink_in_destination():
    from aegisflow.skills_import.pull_request import check_tree

    files = (SourceFile(path="SKILL.md", data=b"example"),)
    with pytest.raises(ImportFailure, match="unsafe_archive"):
        check_tree("apps/web", "sample", files, ({"path": "apps", "mode": "120000", "type": "blob"},))


def test_pull_request_rejects_existing_name_on_base():
    from aegisflow.delivery.transport import Remote
    from aegisflow.skills_import.pull_request import deliver

    class Github:
        base = "https://api.github.com"

        def _request(self, method, path, **kwargs):
            if "/git/ref/heads/" in path:
                return {"object": {"sha": "a" * 40}}
            if "/git/commits/" in path:
                return {"tree": {"sha": "b" * 40}}
            return {
                "truncated": False,
                "tree": [{"path": ".claude/skills/sample", "mode": "040000", "type": "tree"}],
            }

    with pytest.raises(ImportFailure, match="same_name"):
        deliver(
            cast(GitHubClient, Github()),
            Remote(owner="team", name="repo"),
            "main",
            "",
            "sample",
            "c" * 64,
            (SourceFile(path="SKILL.md", data=b"example"),),
            lambda: True,
        )


def test_recovery_after_branch_creation():
    from types import SimpleNamespace

    from aegisflow.delivery.github_api import GitHubFailed
    from aegisflow.delivery.transport import Remote
    from aegisflow.skills_import.pull_request import _blob, deliver

    class Github:
        base = "https://api.github.com"
        head = "a" * 40
        created = "b" * 40
        tree = "c" * 40
        new_tree = "d" * 40
        branch = None
        pulls = []
        bad = False

        def _request(self, method, path, *, params=None, payload=None):
            path = path.split("/repos/team/repo", 1)[1]
            if method == "GET" and path == "/git/ref/heads/main":
                return {"object": {"sha": self.head}}
            if method == "GET" and path.startswith("/git/ref/heads/aegisflow/"):
                if self.branch is None:
                    raise GitHubFailed("not_found")
                return {"object": {"sha": self.branch}}
            if method == "GET" and path == "/git/commits/" + self.head:
                return {"tree": {"sha": self.tree}}
            if method == "GET" and path == "/git/commits/" + self.created:
                return {"tree": {"sha": self.new_tree}, "parents": [{"sha": self.head}]}
            if method == "GET" and path == "/git/trees/" + self.tree:
                return {"truncated": False, "tree": []}
            if method == "GET" and path == "/git/trees/" + self.new_tree:
                return {
                    "truncated": False,
                    "tree": [
                        {
                            "path": ".claude/skills/sample/SKILL.md",
                            "mode": "100644",
                            "type": "blob",
                            "sha": _blob(b"other" if self.bad else b"example"),
                        }
                    ],
                }
            if method == "POST" and path == "/git/blobs":
                return {"sha": _blob(b"example")}
            if method == "POST" and path == "/git/trees":
                return {"sha": self.new_tree}
            if method == "POST" and path == "/git/commits":
                return {"sha": self.created}
            if method == "POST" and path == "/git/refs":
                assert payload is not None
                self.branch = payload["sha"]
                raise GitHubFailed("unknown_outcome")
            raise AssertionError(path)

        def find_pulls(self, remote, branch):
            return self.pulls

        def create_draft(self, remote, *, title, body, head, base):
            pull = SimpleNamespace(
                url="https://github.com/team/repo/pull/1",
                head_sha=self.created,
                head_ref=head,
                base_ref=base,
                state="open",
                draft=True,
            )
            self.pulls.append(pull)
            return pull

    github = Github()
    args = (
        cast(GitHubClient, github),
        Remote(owner="team", name="repo"),
        "main",
        "",
        "sample",
        "e" * 64,
        (SourceFile(path="SKILL.md", data=b"example"),),
        lambda: True,
    )
    with pytest.raises(GitHubFailed, match="unknown_outcome"):
        deliver(*args)
    assert deliver(*args) == "https://github.com/team/repo/pull/1"
    assert deliver(*args) == "https://github.com/team/repo/pull/1"
    assert len(github.pulls) == 1
    github.bad = True
    with pytest.raises(ImportFailure, match="same_name"):
        deliver(*args)


def test_destination_rejects_skill_id_with_slash():
    with pytest.raises(ImportFailure, match="unsafe_archive"):
        destination_files("", "nested/skill", (SourceFile(path="SKILL.md", data=b"x"),), ())


@pytest.mark.parametrize(
    "scenario",
    ("truncated", "blob", "ancestor", "parents", "head", "base", "draft", "created_draft", "cancelled"),
)
def test_pull_request_rejects_untrusted_github_results(scenario):
    from types import SimpleNamespace

    from aegisflow.delivery.github_api import GitHubFailed
    from aegisflow.delivery.transport import Remote
    from aegisflow.skills_import.pull_request import _blob, deliver

    class Github:
        base = "https://api.github.com"
        writes = []
        branch = scenario in ("ancestor", "parents", "head", "base", "draft")

        def _request(self, method, path, **kwargs):
            path = path.split("/repos/team/repo", 1)[1]
            if method == "POST":
                self.writes.append(path)
            if path == "/git/ref/heads/main":
                return {"object": {"sha": "a" * 40}}
            if path.startswith("/git/ref/heads/"):
                if not self.branch:
                    raise GitHubFailed("not_found")
                return {"object": {"sha": "b" * 40}}
            if path == "/git/commits/" + "a" * 40:
                return {"tree": {"sha": "c" * 40}}
            if path == "/git/commits/" + "b" * 40:
                parents = [{"sha": ("e" if scenario == "ancestor" else "a") * 40}]
                if scenario == "parents":
                    parents.append({"sha": "e" * 40})
                return {"tree": {"sha": "d" * 40}, "parents": parents}
            if path.startswith("/compare/"):
                return {"status": "diverged"}
            if path == "/git/trees/" + "c" * 40:
                return {"truncated": scenario == "truncated", "tree": []}
            if path == "/git/trees/" + "d" * 40:
                return {
                    "truncated": False,
                    "tree": [
                        {
                            "path": ".claude/skills/sample/SKILL.md",
                            "mode": "100644",
                            "type": "blob",
                            "sha": _blob(b"example"),
                        }
                    ],
                }
            if path == "/git/blobs":
                return {"sha": ("f" * 40 if scenario == "blob" else _blob(b"example"))}
            if path == "/git/trees":
                return {"sha": "d" * 40}
            if path == "/git/commits":
                return {"sha": "b" * 40}
            if path == "/git/refs":
                return {}
            raise AssertionError(path)

        def find_pulls(self, remote, branch):
            if scenario not in ("head", "base", "draft"):
                return []
            return [
                SimpleNamespace(
                    url="https://github.com/team/repo/pull/1",
                    head_sha=("f" if scenario == "head" else "b") * 40,
                    base_ref="other" if scenario == "base" else "main",
                    state="open",
                    draft=scenario != "draft",
                )
            ]

        def create_draft(self, remote, *, title, body, head, base):
            self.writes.append("pull")
            return SimpleNamespace(
                url="https://github.com/team/repo/pull/1",
                head_sha="b" * 40,
                head_ref=head,
                base_ref=base,
                state="open",
                draft=scenario != "created_draft",
            )

    github = Github()
    checks = 0

    def valid():
        nonlocal checks
        checks += 1
        return not (scenario == "cancelled" and checks > 10)

    expected = {
        "ancestor": "same_name",
        "parents": "unknown_outcome",
        "head": "same_name",
        "base": "same_name",
        "draft": "same_name",
        "cancelled": "cancelled",
    }.get(scenario, "unknown_outcome")
    with pytest.raises((ImportFailure, GitHubFailed), match=expected):
        deliver(
            cast(GitHubClient, github),
            Remote(owner="team", name="repo"),
            "main",
            "",
            "sample",
            "e" * 64,
            (SourceFile(path="SKILL.md", data=b"example"),),
            valid,
        )
    if scenario == "cancelled":
        assert "pull" not in github.writes
