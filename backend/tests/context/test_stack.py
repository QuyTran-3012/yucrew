import json
import time

from aegisflow.context.source_tree import SourceTree
from aegisflow.context.stack import detect_stack


def test_detect_stack_in_monorepo(repo):
    root, _, commit = repo
    sha = commit(
        {
            "web/package.json": b'{"dependencies":{"next":"^15","react":"^19","zod":"^3"},'
            b'"devDependencies":{"typescript":"^5","vitest":"^2","@playwright/test":"^1"}}',
            "backend/pyproject.toml": b'[project]\nname="app"\ndependencies=["fastapi>=1", '
            b'"sqlalchemy>=2"]\n[dependency-groups]\ndev=["pytest>=8"]\n',
            "backend/alembic.ini": b"[alembic]\n",
        }
    )
    stack = detect_stack(SourceTree(root, sha))
    assert {item.name for item in stack.framework} >= {"next", "react", "fastapi", "zod"}
    assert {"typescript", "python"} <= set(stack.lang)
    assert {"vitest", "playwright", "pytest"} <= set(stack.test)
    assert "sqlalchemy" in stack.db
    assert not {"tailwind", "shadcn", "prisma"} & (set(stack.ui) | set(stack.db))
    assert all(signal.evidence.startswith("line ") for signal in stack.signals)


def test_invalid_declarations_reported(repo):
    root, _, commit = repo
    sha = commit({"a/package.json": b"[]", "b/package.json": b"{", "pyproject.toml": b"["})
    stack = detect_stack(SourceTree(root, sha))
    assert {signal.source for signal in stack.signals if signal.evidence.startswith("unreadable:")} == {
        "a/package.json",
        "b/package.json",
        "pyproject.toml",
    }


def test_declaration_lines_and_versions(repo):
    root, _, commit = repo
    sha = commit(
        {
            "package.json": (
                b'{\n "scripts": {"react": "ignore"},\n "dependencies": {\n'
                b' "react-dom": "1",\n "react": "bad version",\n "next": "file:local"\n }\n}'
            )
        }
    )
    stack = detect_stack(SourceTree(root, sha))
    assert {f.name: f.version for f in stack.framework} == {"react": "unknown", "next": "url"}
    assert any(s.evidence == "line 5: react" for s in stack.signals)


def test_nearest_locks_and_nested_package(repo):
    root, _, commit = repo
    sha = commit(
        {
            "package-lock.json": b'{"packages":{"node_modules/react":{"version":"1"}}}',
            "web/package-lock.json": (
                b'{"packages":{"node_modules/react":{"version":"2"},'
                b'"node_modules/a/node_modules/react":{"version":"9"}}}'
            ),
            "web/app/package.json": b'{"dependencies":{"react":"*"}}',
            "uv.lock": b'[[package]]\nname="fastapi"\nversion="3"\n',
            "backend/pyproject.toml": b'[project]\ndependencies=["fastapi"]\n',
        }
    )
    stack = detect_stack(SourceTree(root, sha))
    assert {f.name: f.version for f in stack.framework} == {"react": "2", "fastapi": "3"}
    assert any("npm" in s.evidence for s in stack.signals)
    assert any("uv" in s.evidence for s in stack.signals)


def test_python_declarations_and_markers(repo):
    root, _, commit = repo
    url = "https://" + "user" + ":" + "pass" + "@host/x.whl"
    data = (
        b'[project]\ndependencies=["fastapi[standard]", '
        b'"psycopg[binary]>=3.2; python_version>\\"3.10\\""]\n'
        b'[project.optional-dependencies]\ntest=["pytest"]\n'
        b'[tool.poetry.group.dev.dependencies]\ndjango={version="^5"}\n'
        b'[tool.uv]\ndev-dependencies=["sqlalchemy"]\n'
    )
    sha = commit(
        {
            "pyproject.toml": data,
            "requirements.txt": ("zod @ " + url + "\n--index-url " + url + "\n-r other.txt\n").encode(),
            "next.config.js": b"",
            "alembic.ini": b"",
            "Dockerfile": b"",
            "tsconfig.json": b"{}",
        }
    )
    stack = detect_stack(SourceTree(root, sha))
    assert {f.name: f.version for f in stack.framework} == {
        "fastapi": "*",
        "django": "^5",
        "zod": "url",
        "next": "unknown",
    }
    assert set(stack.lang) == {"python", "typescript"}
    assert set(stack.db) >= {"sqlalchemy", "alembic"}
    assert "pytest" in stack.test
    assert all(url not in str(s) and "host" not in str(s) for s in stack.signals)


def test_framework_precedence_and_all_signals(repo):
    root, _, commit = repo
    sha = commit(
        {
            "z/package.json": b'{"dependencies":{"react":"3"}}',
            "a/package.json": b'{"dependencies":{"react":"2"}}',
            "package.json": b'{"dependencies":{"react":"1"}}',
        }
    )
    stack = detect_stack(SourceTree(root, sha))
    assert next(f.version for f in stack.framework if f.name == "react") == "1"
    assert sum(s.evidence.endswith(": react") for s in stack.signals) == 3


def test_limits_and_wrong_shapes(repo):
    root, _, commit = repo
    files = {f"p{i:03}/package.json": b'{"dependencies":{"react":"1"}}' for i in range(205)}
    files.update(
        {
            "bad/package.json": b'{"dependencies":[]}',
            "invalid/pyproject.toml": b'project="bad"',
            "tsconfig.json": b"[]",
        }
    )
    files.update({f"css/{i:04}.css": b"@theme {}" for i in range(5000)})
    sha = commit(files)
    stack = detect_stack(SourceTree(root, sha))
    assert len(stack.signals) <= 300
    assert any("unreadable:" in s.evidence for s in stack.signals)
    assert any("omitted" in s.evidence for s in stack.signals)


def test_markers_and_script_never_runs(repo):
    root, _, commit = repo
    sha = commit(
        {
            "package.json": (
                b'{"scripts":{"prepare":"touch ran","postinstall":"touch ran"},"dependencies":{"react":"1"}}'
            ),
            "pnpm-lock.yaml": b"",
            "yarn.lock": b"",
            "poetry.lock": b"",
            "Dockerfile": b"",
        }
    )
    stack = detect_stack(SourceTree(root, sha))
    assert not (root / "ran").exists()
    assert {s.evidence for s in stack.signals} >= {
        "line 1: pnpm",
        "line 1: yarn",
        "line 1: poetry",
        "line 1: docker",
    }


def test_nested_wrong_shapes_and_deep_json(repo):
    root, _, commit = repo
    sha = commit(
        {
            "a/package.json": ("[" * 1100 + "0" + "]" * 1100).encode(),
            "b/pyproject.toml": b"[tool.poetry]\ngroup=[]\n",
            "c/package-lock.json": b'{"packages":[]}',
            "requirements.txt": b"fastapi>=1\n",
        }
    )
    stack = detect_stack(SourceTree(root, sha))
    assert {s.source for s in stack.signals if s.evidence.startswith("unreadable:")} == {
        "a/package.json",
        "b/pyproject.toml",
        "c/package-lock.json",
    }
    assert "fastapi" in {f.name for f in stack.framework}


def test_clones_produce_equal_stack(repo, tmp_path):
    root, git, commit = repo
    sha = commit({"package.json": b'{"dependencies":{"next":"1"}}'})
    git("clone", "--no-local", str(root), str(tmp_path / "one"))
    git("clone", "--no-local", str(root), str(tmp_path / "two"))
    assert detect_stack(SourceTree(tmp_path / "one", sha)) == detect_stack(SourceTree(tmp_path / "two", sha))


def test_json_line_ignores_nested_section(repo):
    root, _, commit = repo
    sha = commit(
        {"package.json": b'{\n"other":{"dependencies":{"react":"0"}},\n"dependencies":{\n"react":"1"\n}}'}
    )
    stack = detect_stack(SourceTree(root, sha))
    assert any(s.evidence == "line 4: react" for s in stack.signals)


def test_css_read_limit(repo, monkeypatch):
    root, _, commit = repo
    sha = commit({f"css/{i:04}.css": b"@theme {}" for i in range(5000)})
    calls = []
    original = SourceTree.read_many

    def record(self, paths, max_bytes=1024 * 1024):
        calls.append((paths, max_bytes))
        return original(self, paths, max_bytes)

    monkeypatch.setattr(SourceTree, "read_many", record)
    stack = detect_stack(SourceTree(root, sha))
    css_calls = [(paths, limit) for paths, limit in calls if paths and paths[0].endswith(".css")]
    assert sum(len(paths) for paths, _ in css_calls) == 200
    assert all(limit == 256 * 1024 for _, limit in css_calls)
    assert any(s.evidence == "omitted: 4800" for s in stack.signals)


def test_stack_examples_table(repo):
    root, _, commit = repo
    web = (
        b'{"dependencies":{"next":"1","react":"1","zod":"1"},'
        b'"devDependencies":{"typescript":"1","vitest":"1","@playwright/test":"1"}}'
    )
    api = b'[project]\ndependencies=["fastapi", "sqlalchemy", "pytest"]\n'
    cases = [
        ({"package.json": web}, {"next", "react", "zod"}, {"typescript"}, set(), {"vitest", "playwright"}),
        (
            {"pyproject.toml": api, "alembic.ini": b""},
            {"fastapi"},
            {"python"},
            {"sqlalchemy", "alembic"},
            {"pytest"},
        ),
        (
            {"web/package.json": web, "backend/pyproject.toml": api, "backend/alembic.ini": b""},
            {"next", "react", "zod", "fastapi"},
            {"typescript", "python"},
            {"sqlalchemy", "alembic"},
            {"vitest", "playwright", "pytest"},
        ),
    ]
    # Mỗi trường hợp có cây riêng để không giữ file từ commit trước.
    for index, (files, frameworks, languages, databases, tests) in enumerate(cases):
        prefixed = {f"case{index}/{path}": content for path, content in files.items()}
        sha = commit(prefixed)
        tree = SourceTree(root, sha)
        original_paths = tree.paths()
        tree._entries = tuple(e for e in original_paths if e.path.startswith(f"case{index}/"))
        stack = detect_stack(tree)
        assert {item.name for item in stack.framework} == frameworks
        assert set(stack.lang) == languages
        assert set(stack.db) == databases
        assert set(stack.test) == tests
        assert stack.ui == ()


def test_git_reference_and_toml_entry_line(repo):
    root, _, commit = repo
    reference = "git" + "@" + "host" + ":team/repo"
    sha = commit(
        {
            "pyproject.toml": (
                '[tool.poetry.dependencies]\nreact-dom="1"\nreact="' + reference + '"\n'
            ).encode()
        }
    )
    stack = detect_stack(SourceTree(root, sha))
    assert next(f.version for f in stack.framework if f.name == "react") == "url"
    assert any(s.evidence == "line 3: react" for s in stack.signals)


def test_tsconfig_with_comments_and_huge_manifest(repo):
    root, _, commit = repo
    packages = {f"package-{index}": "1.0.0" for index in range(60_000)} | {"react": "19.0.0"}
    tree = SourceTree(
        root,
        commit(
            {
                "tsconfig.json": b"{ // comment\n}",
                "package.json": json.dumps({"dependencies": packages}, indent=1).encode(),
            }
        ),
    )
    start = time.monotonic()
    stack = detect_stack(tree)
    assert time.monotonic() - start < 5
    assert stack.lang == ("typescript",)
    assert [(item.name, item.version) for item in stack.framework] == [("react", "19.0.0")]
    assert not [signal for signal in stack.signals if "unreadable" in signal.evidence]


def test_declared_packages_recognizes_postgres_drivers():
    from aegisflow.context.stack import _PACKAGES, declared_packages
    from aegisflow.contracts.artifacts import Stack, StackSignal

    drivers = ("psycopg", "psycopg2", "asyncpg", "pg")
    stack = Stack(
        lang=(),
        framework=(),
        ui=(),
        db=(),
        test=(),
        signals=tuple(StackSignal(source="requirements.txt", evidence=f"line 1: {name}") for name in drivers)
        + (StackSignal(source="uv.lock", evidence="line 1: uv"),),
    )
    assert declared_packages(stack) == frozenset(drivers)
    assert all(_PACKAGES[name] == ("db", "postgres") for name in drivers)
