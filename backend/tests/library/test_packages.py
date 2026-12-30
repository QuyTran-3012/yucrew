import pytest

from aegisflow.library.packages import manifest_packages


@pytest.mark.parametrize(
    ("path", "content", "expected"),
    [
        ("package.json", b'{"dependencies":{"react":"1"},"devDependencies":{"vite":"2"}}', {"react", "vite"}),
        (
            "pyproject.toml",
            b'[project]\nname="sample"\nversion="1"\ndependencies=["httpx>=1"]\n[project.optional-dependencies]\ntest=["pytest>=1"]',
            {"httpx", "pytest"},
        ),
        ("requirements.txt", b"httpx>=1\npytest==2\n", {"httpx", "pytest"}),
        (
            "Cargo.toml",
            b'[package]\nname="sample"\nversion="1"\n[dependencies]\nserde="1"\n[dev-dependencies]\ntokio="1"',
            {"serde", "tokio"},
        ),
    ],
)
def test_manifest_packages_includes_development_dependencies(path, content, expected):
    assert manifest_packages(path, {path: content}) == expected


def test_new_packages_ignore_version_changes_and_allow_known_and_declared():
    from aegisflow.library.packages import undeclared_packages

    before = {"package.json": b'{"dependencies":{"old":"1"}}'}
    after = {"package.json": b'{"dependencies":{"old":"2","known":"1","declared":"1","new":"1"}}'}
    assert undeclared_packages(before, after, {("npm", "known")}, {("npm", "declared")}) == (
        ("new", "package.json"),
    )


@pytest.mark.parametrize(
    ("path", "base", "result", "ecosystem"),
    [
        (
            "package.json",
            b'{"dependencies":{"old":"1"}}',
            b'{"dependencies":{"old":"2"},"devDependencies":{"new":"1"}}',
            "npm",
        ),
        (
            "pyproject.toml",
            b'[project]\nname="x"\nversion="1"\ndependencies=["old==1"]',
            b'[project]\nname="x"\nversion="1"\ndependencies=["old==2"]\n[project.optional-dependencies]\ntest=["new"]',
            "pypi",
        ),
        ("requirements.txt", b"old==1\n", b"old==2\nnew==1\n", "pypi"),
        (
            "Cargo.toml",
            b'[dependencies]\nold="1"',
            b'[dependencies]\nold="2"\n[dev-dependencies]\nnew="1"',
            "cargo",
        ),
    ],
)
def test_new_packages_across_manifest_types(path, base, result, ecosystem):
    from aegisflow.library.packages import undeclared_packages

    before, after = {path: base}, {path: result}
    assert undeclared_packages(before, after, set(), set()) == (("new", path),)
    assert undeclared_packages(before, after, {(ecosystem, "new")}, set()) == ()
    assert undeclared_packages(before, after, set(), {(ecosystem, "new")}) == ()


def test_known_packages_include_profile_detection_and_supports():
    from types import SimpleNamespace
    from typing import cast

    from aegisflow.contracts.library import LibraryStack
    from aegisflow.library.packages import known_packages

    stack = cast(
        LibraryStack, SimpleNamespace(id="react", detect_packages=("detector",), supports={"react": "19"})
    )
    assert {("npm", "detector"), ("npm", "react"), ("npm", "react-dom")} <= known_packages((stack,))


@pytest.mark.parametrize(
    ("ecosystem", "left", "right"),
    [
        ("npm", "Socket.IO", "socket.io"),
        ("npm", "@Scope/Lodash.Debounce", "@scope/lodash.debounce"),
        ("pypi", "Some_Package.Name", "some-package-name"),
        ("cargo", "serde_json", "serde-json"),
    ],
)
def test_ecosystem_normalization(ecosystem, left, right):
    from aegisflow.library.packages import normal

    assert normal(ecosystem, left) == right


def test_requirements_variants_and_project_wide_existing():
    from aegisflow.library.packages import undeclared_packages

    before = {
        "requirements-dev.txt": b"Some_Package==1\n",
        "package.json": b'{"dependencies":{"socket.io":"1"}}',
    }
    after = {
        "requirements-test.txt": b"some-package==2\n",
        "app/package.json": b'{"devDependencies":{"socket.io":"2"}}',
    }
    assert undeclared_packages(before, after, set(), set()) == ()
    after["requirements-test.txt"] += b"new==1\n"
    assert undeclared_packages(before, after, set(), set()) == (("new", "requirements-test.txt"),)


def test_bad_base_is_ignored_but_changed_bad_manifest_is_named():
    from aegisflow.library.packages import undeclared_packages

    before = {"package.json": b"{broken"}
    assert undeclared_packages(before, before, set(), set()) == ()
    assert undeclared_packages(before, {"package.json": b"{}"}, set(), set()) == ()
    from aegisflow.library.packages import PackageRejected

    with pytest.raises(PackageRejected, match="manifest_invalid") as caught:
        undeclared_packages({}, before, set(), set())
    assert caught.value.paths == ("package.json",)


def test_known_packages_keep_ecosystems_and_exclude_runtimes():
    from types import SimpleNamespace
    from typing import cast

    from aegisflow.contracts.library import LibraryStack
    from aegisflow.library.packages import PROMPT_LIMIT, known_packages, prompt_lines

    stacks = tuple(
        cast(LibraryStack, SimpleNamespace(id=id, detect_packages=detect, supports=supports))
        for id, detect, supports in (
            ("react", ("socket.io", "lodash.debounce"), {"react": "19", "node": "22"}),
            ("rust", (), {"rust": "1.100"}),
            ("python", ("some_package.name",), {"python": "3.12"}),
            ("nestjs", (), {"nestjs": "11"}),
            ("playwright", (), {"playwright": "1.64"}),
            ("postgresql", ("pg", "psycopg", "asyncpg"), {"postgresql": "17"}),
        )
    )
    known = known_packages(stacks)
    assert {
        ("npm", "socket.io"),
        ("npm", "lodash.debounce"),
        ("cargo", "serde-json"),
        ("pypi", "some-package-name"),
        ("npm", "@nestjs/core"),
        ("pypi", "psycopg"),
        ("npm", "pg"),
    } <= known
    assert not any(name in {"node", "python", "rust", "postgresql", "nestjs"} for _, name in known)
    assert ("npm", "some-package-name") not in known
    assert ("npm", "socket-io") not in known
    assert ("npm", "playwright") in known and ("npm", "@playwright/test") in known
    text = "\n".join(prompt_lines(stacks, {("npm", f"package-{i:05}") for i in range(5000)}))
    assert len(text) <= PROMPT_LIMIT
    assert "react=19" in text and "serde-json 1.0.157" in text and "omitted entries=" in text
    assert "No pinned Library" in "\n".join(prompt_lines((), set()))


def test_cargo_target_and_workspace_dependencies_are_packages():
    from aegisflow.library.packages import undeclared_packages

    after = {
        "Cargo.toml": b'[workspace.dependencies]\nserde_json="1"\n[target.cfg.dependencies]\ntokio="1"\n'
    }
    assert undeclared_packages({}, after, set(), set()) == (
        ("serde-json", "Cargo.toml"),
        ("tokio", "Cargo.toml"),
    )


def test_manifest_names_cannot_inject_prompt_lines():
    from aegisflow.library.packages import PackageRejected, existing_packages, undeclared_packages

    blobs = {"package.json": b'{"dependencies":{"bad\\nname":"1"}}'}
    assert existing_packages(blobs) == set()
    with pytest.raises(PackageRejected, match="manifest_invalid") as caught:
        undeclared_packages({}, blobs, set(), set())
    assert caught.value.paths == ("package.json",)


def test_cargo_normalization_does_not_use_pypi_dot_rule():
    blobs = {"Cargo.toml": b'[dependencies]\n"foo.bar"="1"\nserde_json="1"'}
    assert manifest_packages("Cargo.toml", blobs) == {"foo.bar", "serde-json"}


@pytest.mark.parametrize(
    ("path", "content", "allowed"),
    [
        ("apps/a/package.json", '{"dependencies":{"local":"workspace:*"}}', True),
        ("apps/a/package.json", '{"dependencies":{"local":"workspace:../../lib"}}', True),
        ("apps/a/package.json", '{"dependencies":{"local":"workspace:../../../other"}}', False),
        ("apps/a/package.json", '{"dependencies":{"local":"file:../../lib"}}', True),
        ("apps/a/package.json", '{"dependencies":{"local":"link:../../lib"}}', True),
        ("apps/a/package.json", '{"dependencies":{"local":"file:../../../other"}}', False),
        ("apps/a/package.json", '{"dependencies":{"local":"link:/other"}}', False),
        ("apps/a/package.json", '{"dependencies":{"local":"git+https://example.invalid/repo"}}', False),
        ("apps/a/Cargo.toml", '[dependencies]\nlocal={path="../../lib"}', True),
        ("apps/a/Cargo.toml", '[dev-dependencies]\nlocal={path="../../../other"}', False),
        ("apps/a/Cargo.toml", '[dependencies]\nlocal={git="https://example.invalid/repo"}', False),
        (
            "apps/a/pyproject.toml",
            '[project]\ndependencies=["local"]\n[tool.uv.sources]\nlocal={path="../../lib"}',
            True,
        ),
        (
            "apps/a/pyproject.toml",
            '[project]\ndependencies=["local"]\n[tool.uv.sources]\nlocal={workspace=true}',
            True,
        ),
        (
            "apps/a/pyproject.toml",
            '[project]\ndependencies=["local"]\n[tool.uv.sources]\nlocal={path="../../../other"}',
            False,
        ),
        (
            "apps/a/pyproject.toml",
            '[project]\ndependencies=["local"]\n[tool.uv.sources]\nlocal={url="https://example.invalid/pkg"}',
            False,
        ),
        ("apps/a/pyproject.toml", '[tool.poetry.dependencies]\nlocal={path="../../lib"}', True),
        (
            "apps/a/pyproject.toml",
            '[tool.poetry.group.dev.dependencies]\nlocal={path="../../../other"}',
            False,
        ),
    ],
)
def test_local_repository_dependencies(path, content, allowed):
    from aegisflow.library.packages import undeclared_packages

    result = undeclared_packages({}, {path: content.encode()}, set(), set())
    assert result == (() if allowed else (("local", path),))


def test_local_declarations_do_not_hide_external_sources():
    from aegisflow.library.packages import undeclared_packages

    npm = {
        "package.json": b'{"dependencies":{"local":"workspace:*"},"devDependencies":{"local":"git+https://example.invalid/pkg"}}'
    }
    python = {
        "pyproject.toml": b'[project]\ndependencies=["local @ https://example.invalid/pkg"]\n[tool.uv.sources]\nlocal={workspace=true}'
    }
    assert undeclared_packages({}, npm, set(), set()) == (("local", "package.json"),)
    assert undeclared_packages({}, python, set(), set()) == (("local", "pyproject.toml"),)


def test_cargo_inherited_path_is_relative_to_workspace_root():
    from aegisflow.library.packages import undeclared_packages

    inside = {
        "Cargo.toml": b'[workspace.dependencies]\nlocal={path="libs/local"}',
        "apps/a/Cargo.toml": b"[dependencies]\nlocal={workspace=true}",
    }
    outside = {**inside, "Cargo.toml": b'[workspace.dependencies]\nlocal={path="../outside"}'}
    assert undeclared_packages({}, inside, set(), set()) == ()
    assert undeclared_packages({}, outside, set(), set()) == (
        ("local", "Cargo.toml"),
        ("local", "apps/a/Cargo.toml"),
    )


def test_workspace_parent_is_not_a_version():
    from aegisflow.library.packages import undeclared_packages

    blobs = {"package.json": b'{"dependencies":{"local":"workspace:.."}}'}
    assert undeclared_packages({}, blobs, set(), set()) == (("local", "package.json"),)


def test_existing_local_package_stays_known_as_existing():
    from aegisflow.library.packages import existing_packages

    before = {"package.json": b'{"dependencies":{"local":"workspace:*"}}'}
    assert existing_packages(before) == {("npm", "local")}
