from aegisflow.context.source_tree import SourceTree
from aegisflow.context.stack import declared_packages, detect_stack


def test_new_declarations_and_broken_manifests(repo):
    root, _, commit = repo
    sha = commit(
        {
            "web/package.json": (
                b'{"scripts":{"vue":"x"},"dependencies":{"@nestjs/core":"^11","vue":"^3",'
                b'"mongodb":"4","mongoose":"8","redis":"5","ioredis":"4","mysql":"2","mysql2":"3"}}'
            ),
            "api/pyproject.toml": (
                b'[project]\ndependencies=["pymongo>=4", "motor>=3", "pymysql>=1", '
                b'"mysqlclient>=2", "aiomysql>=1", "mysql-connector-python>=9"]\n'
            ),
            "bad/Cargo.toml": b"[package\n",
            "rust/Cargo.toml": (
                b'[package]\nname="app"\nedition="2021"\nrust-version="1.80"\n[dependencies]\n'
                b'redis="0.25"\nmongodb="3"\nmysql="25"\nsqlx={version="0.8",features=["postgres","mysql"]}\n'
            ),
            "ignore/package.json": b'{"scripts":{"vue":"mongodb"}}',
        }
    )
    stack = detect_stack(SourceTree(root, sha))
    assert {f.name: f.version for f in stack.framework}.items() >= {"nestjs": "^11", "vue": "^3"}.items()
    assert {"mongodb", "redis", "mysql", "postgres"} <= set(stack.db)
    assert "rust" in stack.lang
    assert {"pymongo", "motor", "mysql-connector-python", "redis", "mongodb", "sqlx"} <= declared_packages(
        stack
    )
    assert any(
        s.source == "bad/Cargo.toml" and s.evidence == "unreadable: parse_error" for s in stack.signals
    )
    assert any(s.source == "rust/Cargo.toml" and s.evidence == "line 3: edition=2021" for s in stack.signals)
    assert not any(s.source == "ignore/package.json" for s in stack.signals)


def test_cargo_workspace_inheritance_and_folder_scope(repo):
    root, _, commit = repo
    sha = commit(
        {
            "Cargo.toml": (
                b'[workspace]\nmembers=["service"]\n[workspace.package]\nedition="2021"\n'
                b'[workspace.dependencies]\nredis="0.27"\nmysql="25"\n'
            ),
            "service/Cargo.toml": (
                b'[package]\nname="service"\nedition.workspace=true\n[dependencies]\nredis.workspace=true\n'
            ),
            "service/src/main.rs": b"fn main() {}",
            "web/package.json": b'{"dependencies":{"vue":"^3"}}',
            "web/src/app.ts": b"export {}",
        }
    )
    tree = SourceTree(root, sha)
    service = detect_stack(tree, ("service/**",))
    assert "redis" in service.db and "mysql" not in service.db
    assert any(s.evidence == "line 3: edition=2021" for s in service.signals)
    assert "vue" not in {f.name for f in service.framework}
    web = detect_stack(tree, ("web/**",))
    assert {f.name for f in web.framework} == {"vue"}
    assert "redis" not in web.db


def test_names_outside_declarations_are_ignored(repo):
    root, _, commit = repo
    sha = commit(
        {
            "package.json": b'{"scripts":{"vue":"redis mysql mongodb @nestjs/core"}}',
            "Cargo.toml": b'[package]\nname="app"\n# redis="1"\n[package.metadata]\nmongodb="2"\n',
            "package-lock.json": b'{"packages":{"node_modules/vue":{"version":"3"}}}',
        }
    )
    stack = detect_stack(SourceTree(root, sha))
    assert not stack.framework
    assert not stack.db
    assert not declared_packages(stack)


def test_each_new_package_is_recognised(repo):
    root, _, commit = repo
    packages = (
        "mongodb",
        "mongoose",
        "pymongo",
        "motor",
        "redis",
        "ioredis",
        "mysql2",
        "mysql",
        "pymysql",
        "mysqlclient",
        "aiomysql",
        "mysql-connector-python",
    )
    sha = commit({f"{name}/requirements.txt": f"{name}>=1\n".encode() for name in packages})
    stack = detect_stack(SourceTree(root, sha))
    assert set(packages) <= declared_packages(stack)
    assert all(
        any(
            s.source == f"{name}/requirements.txt" and s.evidence == f"line 1: {name}=>=1"
            for s in stack.signals
        )
        for name in packages
    )
    assert all(
        any(s.source == f"{name}/requirements.txt" and s.evidence == f"line 1: {name}" for s in stack.signals)
        for name in packages
    )


def test_cargo_sqlx_features_and_aliases(repo):
    root, _, commit = repo
    sha = commit(
        {
            "Cargo.toml": (
                b'[package]\nname="x"\nrust-version="1.80"\n[dependencies]\n'
                b'db={package="sqlx",version="0.8",features=["mysql"]}\n'
            )
        }
    )
    stack = detect_stack(SourceTree(root, sha))
    assert "mysql" in stack.db and "postgres" not in stack.db
    assert any(s.evidence == "line 3: rust-version=1.80" for s in stack.signals)
    assert any(s.evidence == "line 5: sqlx-mysql" for s in stack.signals)


def test_declared_versions_are_preserved_with_source_and_line(repo):
    root, _, commit = repo
    sha = commit(
        {
            "web/package.json": (
                b'{"dependencies":{\n"@nestjs/core":"^11",\n"vue":"~3.5",\n'
                b'"mongodb":"^6",\n"ioredis":"5",\n"mysql2":"3"}}'
            ),
            "web/package-lock.json": (
                b'{"packages":{"node_modules/vue":{"version":"3.9"},'
                b'"node_modules/@nestjs/core":{"version":"11.9"}}}'
            ),
            "api/requirements.txt": b"pymongo>=4\nmotor==3\npymysql>=1\n",
            "rust/Cargo.toml": (
                b'[package]\nname="a"\nedition="2024"\nrust-version="1.85"\n'
                b'[dependencies]\nredis="0.27"\nmongodb="3"\nmysql="25"\n'
                b'sqlx={version="0.8",features=["postgres"]}\n'
            ),
        }
    )
    stack = detect_stack(SourceTree(root, sha))
    assert {f.name: f.version for f in stack.framework} == {"nestjs": "^11", "vue": "~3.5"}
    signals = {(s.source, s.evidence) for s in stack.signals}
    assert {
        ("web/package.json", "line 4: mongodb=^6"),
        ("web/package.json", "line 5: ioredis=5"),
        ("web/package.json", "line 6: mysql2=3"),
        ("api/requirements.txt", "line 1: pymongo=>=4"),
        ("api/requirements.txt", "line 2: motor===3"),
        ("api/requirements.txt", "line 3: pymysql=>=1"),
        ("rust/Cargo.toml", "line 3: edition=2024"),
        ("rust/Cargo.toml", "line 4: rust-version=1.85"),
        ("rust/Cargo.toml", "line 6: redis=0.27"),
        ("rust/Cargo.toml", "line 7: mongodb=3"),
        ("rust/Cargo.toml", "line 8: mysql=25"),
        ("rust/Cargo.toml", "line 9: sqlx=0.8"),
        ("rust/Cargo.toml", "line 9: sqlx-postgres"),
    } <= signals


def test_cargo_workspace_versions_features_and_table_declaration(repo):
    root, _, commit = repo
    sha = commit(
        {
            "Cargo.toml": (
                b'[workspace]\nmembers=["apps/*"]\n[workspace.package]\nedition="2021"\n'
                b'rust-version="1.75"\n[workspace.dependencies]\n'
                b'sqlx={version="0.8",features=["postgres"]}\nmysql="25"\n'
            ),
            "apps/app/Cargo.toml": (
                b'[package]\nname="app"\nedition.workspace=true\nrust-version.workspace=true\n'
                b'[dependencies]\nsqlx={workspace=true,features=["mysql"]}\n'
                b'[dependencies.redis]\nversion="0.27"\n'
            ),
            "apps/app/src/main.rs": b"fn main() {}",
        }
    )
    stack = detect_stack(SourceTree(root, sha), ("apps/app/**",))
    assert {"postgres", "mysql", "redis"} <= set(stack.db)
    signals = {s.evidence for s in stack.signals if s.source == "apps/app/Cargo.toml"}
    assert {
        "line 3: edition=2021",
        "line 4: rust-version=1.75",
        "line 6: sqlx=0.8",
        "line 6: sqlx-postgres",
        "line 6: sqlx-mysql",
        "line 7: redis=0.27",
    } <= signals
    assert "line 6: mysql" not in signals


def test_bad_cargo_does_not_leave_partial_results(repo):
    root, _, commit = repo
    sha = commit(
        {
            "bad/Cargo.toml": b'[package]\nname="bad"\n[dependencies]\nredis="1"\nsqlx=12\n',
            "good/package.json": b'{"dependencies":{"vue":"^3"}}',
        }
    )
    stack = detect_stack(SourceTree(root, sha))
    assert not stack.db and "rust" not in stack.lang
    assert [(s.source, s.evidence) for s in stack.signals if s.source == "bad/Cargo.toml"] == [
        ("bad/Cargo.toml", "unreadable: parse_error")
    ]
    assert {f.name for f in stack.framework} == {"vue"}


def test_cargo_target_dependencies_keep_evidence_line(repo):
    root, _, commit = repo
    sha = commit(
        {
            "Cargo.toml": (
                b"[package]\nname=\"app\"\n[target.'cfg(unix)'.dependencies]\n"
                b'redis="0.27"\n[target.\'cfg(windows)\'.dependencies.mysql]\nversion="25"\n'
            ),
        }
    )
    stack = detect_stack(SourceTree(root, sha))
    assert {"redis", "mysql"} <= set(stack.db)
    assert {"line 4: redis=0.27", "line 5: mysql=25"} <= {s.evidence for s in stack.signals}
