import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.library import LibraryBinding, LibraryScope, LibraryStack
from aegisflow.library.scopes import matches_versions, propose_scopes, scopes_for_path


def test_version_conditions() -> None:
    assert matches_versions({"next": "16.4.6", "react": "19.3.1"}, {"next": "16.4", "react": "19.3"})
    assert not matches_versions({"next": "16.40.0"}, {"next": "16.4"})
    assert not matches_versions({"next": "16.4.0-rc.1"}, {"next": "16.4"})
    assert matches_versions({"next": "16.4.0-rc.1"}, {"next": "16.4.0-rc.1"})
    assert not matches_versions({}, {"next": "16"})


def tree(tmp_path: Path, files: dict[str, object]) -> SourceTree:
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}

    def git(*args: str) -> str:
        return (
            subprocess.check_output(
                ["git", "-c", "core.hooksPath=/dev/null", *args],
                cwd=tmp_path,
                env=env,
                timeout=10,
                stderr=subprocess.DEVNULL,
            )
            .decode()
            .strip()
        )

    tmp_path.mkdir(parents=True, exist_ok=True)
    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    for path, value in files.items():
        dest = tmp_path / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(value if isinstance(value, str) else json.dumps(value))
    git("add", ".")
    git("commit", "-qm", "test")
    return SourceTree(tmp_path, git("rev-parse", "HEAD"))


def stacks() -> tuple[LibraryStack, ...]:
    root = Path(__file__).resolve().parents[3] / "library/stacks"
    return tuple(
        LibraryStack.model_validate_json(path.read_text()) for path in sorted(root.glob("*/stack.yaml"))
    )


def test_two_apps_and_nested_resolution(tmp_path: Path) -> None:
    files: dict[str, object] = {}
    for folder, next_version, react_version in [
        ("apps/a", "15.0.0", "18.0.0"),
        ("apps/b", "16.4.6", "19.3.1"),
    ]:
        deps = {"next": "^" + next_version, "react": "^" + react_version, "typescript": "^5.9.0"}
        files[folder + "/package.json"] = {"dependencies": deps}
        files[folder + "/package-lock.json"] = {
            "lockfileVersion": 3,
            "packages": {
                "": {"dependencies": deps},
                **{
                    "node_modules/" + k: {"version": v}
                    for k, v in [("next", next_version), ("react", react_version), ("typescript", "5.9.3")]
                },
            },
        }
    proposal = propose_scopes(tree(tmp_path, files), stacks())
    assert [(e.path, e.stack_id) for e in proposal.entries] == [
        (p, s) for p in ("apps/a", "apps/b") for s in ("nextjs", "react", "typescript")
    ]
    assert [e.versions["next"] for e in proposal.entries if e.stack_id == "nextjs"] == ["15.0.0", "16.4.6"]
    assert [e.versions["react"] for e in proposal.entries if e.stack_id == "react"] == ["18.0.0", "19.3.1"]


def test_unknowns_and_manifest_error(tmp_path: Path) -> None:
    t = tree(
        tmp_path,
        {
            "a/package.json": {"dependencies": {"next": "^16"}},
            "a/package-lock.json": {
                "lockfileVersion": 3,
                "packages": {
                    "": {"dependencies": {"next": "^15"}},
                    "node_modules/next": {"version": "16.4.0"},
                },
            },
            "b/package.json": "{",
            "c/package.json": {"dependencies": {"pg": "^8"}},
            "d/package.json": {"dependencies": {"@nestjs/core": "^11"}},
        },
    )
    p = propose_scopes(t, stacks())
    assert (
        next(e for e in p.entries if e.path == "a" and e.stack_id == "nextjs").unknown["next"] == "stale_lock"
    )
    assert next(e for e in p.entries if e.path == "b").reason == "unreadable_manifest"
    assert next(e for e in p.entries if e.path == "c").unknown["postgresql"] == "server_version_unknown"
    assert (
        next(e for e in p.entries if e.path == "d" and e.stack_id == "nodejs").unknown["node"]
        == "node_version_unknown"
    )


def test_binding_deepest_and_prefix() -> None:
    binding = LibraryBinding(
        scopes=(
            LibraryScope(path="web", stack_id="react", versions={}),
            LibraryScope(path="web/app", stack_id="nextjs", versions={}),
        ),
        revision=1,
        confirmed_by="owner",
        confirmed_at=datetime.now(UTC),
    )
    assert [s.stack_id for s in scopes_for_path("web/app/x", binding)] == ["nextjs"]
    assert [s.stack_id for s in scopes_for_path("web/shared/x", binding)] == ["react"]
    assert scopes_for_path("web2/x", binding) == ()


def test_parent_lock_must_declare_workspace(tmp_path: Path) -> None:
    deps = {"next": "^16"}
    t = tree(
        tmp_path,
        {
            "package.json": {"workspaces": ["other/*"]},
            "apps/web/package.json": {"dependencies": deps},
            "package-lock.json": {
                "lockfileVersion": 3,
                "packages": {
                    "": {"workspaces": ["other/*"]},
                    "apps/web": {"dependencies": deps},
                    "node_modules/next": {"version": "16.4.0"},
                },
            },
        },
    )
    result = propose_scopes(t, stacks())
    assert next(e for e in result.entries if e.stack_id == "nextjs").unknown["next"] == "no_lock"


def test_workspace_hoisted_and_nested(tmp_path: Path) -> None:
    deps = {"next": "^16", "react": "^19"}
    t = tree(
        tmp_path,
        {
            "package.json": {"workspaces": ["apps/*"]},
            "apps/a/package.json": {"dependencies": deps},
            "apps/b/package.json": {"dependencies": deps},
            "package-lock.json": {
                "lockfileVersion": 3,
                "packages": {
                    "": {"workspaces": ["./apps/*"]},
                    "apps/a": {"dependencies": deps},
                    "apps/b": {"dependencies": deps},
                    "node_modules/next": {"version": "16.4.0"},
                    "node_modules/react": {"version": "19.3.1"},
                    "apps/b/node_modules/react": {"version": "19.4.0"},
                },
            },
        },
    )
    entries = propose_scopes(t, stacks()).entries
    assert [e.versions["react"] for e in entries if e.stack_id == "react"] == ["19.3.1", "19.4.0"]


def test_bad_lock_does_not_raise(tmp_path: Path) -> None:
    t = tree(
        tmp_path,
        {
            "package.json": {"dependencies": {"next": "^16"}},
            "package-lock.json": '{"lockfileVersion":3,"packages":' + "[" * 2000 + "0" + "]" * 2000 + "}",
        },
    )
    entry = next(e for e in propose_scopes(t, stacks()).entries if e.stack_id == "nextjs")
    assert entry.unknown["next"] == "unreadable_lock"


def test_peer_only_is_not_guessed(tmp_path: Path) -> None:
    t = tree(
        tmp_path,
        {
            "shared/package.json": {"peerDependencies": {"react": "^19"}},
            "shared/package-lock.json": {
                "lockfileVersion": 3,
                "packages": {
                    "": {"peerDependencies": {"react": "^19"}},
                    "node_modules/react": {"version": "19.3.1"},
                },
            },
        },
    )
    entry = next(e for e in propose_scopes(t, stacks()).entries if e.stack_id == "react")
    assert entry.unknown["react"] == "peer_version_ambiguous"


def test_known_versions_build_binding(tmp_path: Path) -> None:
    deps = {"react": "^19", "typescript": "^5"}
    t = tree(
        tmp_path,
        {
            "app/package.json": {"dependencies": deps},
            "app/.nvmrc": "22.1.0",
            "app/package-lock.json": {
                "lockfileVersion": 3,
                "packages": {
                    "": {"dependencies": deps},
                    "node_modules/react": {"version": "19.3.1"},
                    "node_modules/typescript": {"version": "5.9.3"},
                },
            },
        },
    )
    proposal = propose_scopes(t, stacks())
    assert all(not entry.unknown for entry in proposal.entries)
    binding = LibraryBinding(
        scopes=tuple(
            LibraryScope(path=e.path, stack_id=e.stack_id, versions=e.versions)
            for e in proposal.entries
            if e.stack_id is not None
        ),
        revision=1,
        confirmed_by="owner",
        confirmed_at=datetime.now(UTC),
    )
    assert len(binding.scopes) == 2


def next_app(entry: dict[str, Any], declared: str = "^16") -> dict[str, object]:
    deps = {"next": declared}
    return {
        "package.json": {"dependencies": deps},
        "package-lock.json": {
            "lockfileVersion": 3,
            "packages": {"": {"dependencies": deps}, "node_modules/next": entry},
        },
    }


def next_of(t: SourceTree):
    return next(e for e in propose_scopes(t, stacks()).entries if e.stack_id == "nextjs")


@pytest.mark.parametrize(
    ("entry", "version"),
    [
        ({"version": "16.4.6"}, "16.4.6"),
        ({"version": "16.4.0-canary.3"}, "16.4.0-canary.3"),
        ({"version": "16.4.6", "resolved": "https://npm.example.invalid/next/-/next-16.4.6.tgz"}, "16.4.6"),
    ],
)
def test_exact_version_from_root_lock(tmp_path: Path, entry: dict[str, Any], version: str) -> None:
    found = next_of(tree(tmp_path, next_app(entry)))
    assert found.path == "."
    assert found.versions["next"] == version


@pytest.mark.parametrize(
    ("entry", "declared", "reason"),
    [
        ({"version": "16.4.6"}, "workspace:*", "external_source"),
        ({"version": "16.4.6"}, "file:../next", "external_source"),
        ({"version": "16.4.6"}, "https://example.invalid/next.tgz", "external_source"),
        ({"link": True, "version": "16.4.6"}, "^16", "external_source"),
        ({"version": "16.4.6", "resolved": "git+ssh://x@example.invalid/n.git"}, "^16", "external_source"),
        ({"version": "16.4.6", "name": "other"}, "npm:other@16", "external_source"),
        ({"version": "1" * 101}, "^16", "invalid_version"),
        ({"version": "16.4.6\n"}, "^16", "invalid_version"),
        ({"version": 16}, "^16", "invalid_version"),
        ({"version": {"__proto__": 1}}, "^16", "invalid_version"),
    ],
)
def test_unknown_version_has_a_reason(
    tmp_path: Path, entry: dict[str, Any], declared: str, reason: str
) -> None:
    found = next_of(tree(tmp_path, next_app(entry, declared)))
    assert "next" not in found.versions
    assert found.unknown["next"] == reason


@pytest.mark.parametrize("name", ["pnpm-lock.yaml", "yarn.lock", "bun.lock"])
def test_other_lock_and_missing_package(tmp_path: Path, name: str) -> None:
    app = next_app({"version": "16.4.6"})
    del app["package-lock.json"]
    assert next_of(tree(tmp_path / "a", {**app, name: "x"})).unknown["next"] == "other_lock"
    assert next_of(tree(tmp_path / "b", app)).unknown["next"] == "no_lock"
    lock: Any = next_app({})["package-lock.json"]
    del lock["packages"]["node_modules/next"]
    # Bản nằm trong gói khác không được tính.
    lock["packages"]["node_modules/other/node_modules/next"] = {"version": "16.4.6"}
    found = next_of(tree(tmp_path / "c", {**app, "package-lock.json": lock}))
    assert found.unknown["next"] == "package_missing"


def test_stacks_of_one_folder(tmp_path: Path) -> None:
    def ids(folder: str, files: dict[str, object]) -> list[str | None]:
        return [e.stack_id for e in propose_scopes(tree(tmp_path / folder, files), stacks()).entries]

    both: dict[str, object] = {"package.json": {"dependencies": {"next": "1", "pg": "8"}}}
    assert ids("a", both) == ["nextjs", "postgresql", "react", "typescript"]
    python = {"pyproject.toml": '[project]\nname="x"\ndependencies=["psycopg[binary]>=3"]\n'}
    assert ids("b", both | python) == ["nextjs", "postgresql", "python", "react", "typescript"]
    assert ids("c", {"package.json": {"scripts": {"start": "node server.js"}}}) == ["nodejs"]
    assert ids("d", {"package.json": {"scripts": {"start": "vite"}}}) == []
    assert ids("e", {"package.json": {"dependencies": {"@nestjs/core": "11"}}}) == [
        "nestjs",
        "nodejs",
        "typescript",
    ]
    assert ids("g", {"package.json": {"devDependencies": {"@playwright/test": "1.64.1"}}}) == [
        "playwright",
        "typescript",
    ]
    assert ids("f", {"node_modules/x/package.json": both["package.json"]}) == []


def test_node_version_file(tmp_path: Path) -> None:
    app: dict[str, object] = {"api/package.json": {"bin": "x.js", "engines": {"node": "22.1.0"}}}
    for number, (extra, expected) in enumerate(
        [({}, None), ({".nvmrc": "v22.23.4\n"}, "22.23.4"), ({".node-version": "lts/*"}, None)]
    ):
        entry = propose_scopes(tree(tmp_path / str(number), app | extra), stacks()).entries[0]
        assert entry.versions.get("node") == expected


def test_secret_and_limit(tmp_path: Path) -> None:
    secret = "AKIA" + "IOSFODNN7EXAMPLE"
    hidden = propose_scopes(
        tree(tmp_path / "a", {"package.json": {"dependencies": {"next": "1"}, "k": secret}}), stacks()
    )
    assert [(e.stack_id, e.reason) for e in hidden.entries] == [(None, "unreadable_manifest")]
    assert secret not in hidden.model_dump_json()
    many: dict[str, object] = {f"apps/{n:03}/package.json": {} for n in range(210)}
    proposal = propose_scopes(tree(tmp_path / "b", many | next_app({"version": "16.4.6"})), stacks())
    assert proposal.omitted == 12
    assert next(e for e in proposal.entries if e.stack_id == "nextjs").versions["next"] == "16.4.6"


def test_root_binding_covers_files_without_a_deeper_scope() -> None:
    binding = LibraryBinding(
        scopes=(
            LibraryScope(path=".", stack_id="nextjs", versions={}),
            LibraryScope(path=".", stack_id="postgresql", versions={}),
            LibraryScope(path="web", stack_id="vue", versions={}),
        ),
        revision=1,
        confirmed_by="owner",
        confirmed_at=datetime.now(UTC),
    )
    assert [s.stack_id for s in scopes_for_path("lib/x.ts", binding)] == ["nextjs", "postgresql"]
    assert [s.stack_id for s in scopes_for_path("web/x.ts", binding)] == ["vue"]
    assert [s.stack_id for s in scopes_for_path("web2/x.ts", binding)] == ["nextjs", "postgresql"]
