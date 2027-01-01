"""Tiền kiểm adopt không được sửa nguồn hoặc đích."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def test_imported_configuration_keeps_supported_values_and_omits_secrets():
    from aegisflow.admin.adopt import imported_configuration

    values = {
        "YUCREW_DATABASE_URL": "private-value",
        "YUCREW_DATA_DIR": "/old/data",
        "YUCREW_KEY_FILE": "/old/key",
        "YUCREW_CLAUDE_PATH": "/opt/claude",
        "YUCREW_GITHUB": "simulated",
        "YUCREW_EXECUTION": "claude",
    }
    assert imported_configuration(values, "simulated") == (
        "YUCREW_CLAUDE_PATH=/opt/claude\nYUCREW_EXECUTION=simulated\nYUCREW_GITHUB=simulated\n"
    )


def test_imported_configuration_rejects_unsafe_values():
    import pytest

    from aegisflow.admin.adopt import AdoptError, imported_configuration

    with pytest.raises(AdoptError, match="^adopt_config_invalid$"):
        imported_configuration({"YUCREW_GITHUB": "invalid value"}, "simulated")


def test_adopt_config_file_validates_unknown_and_permissions(tmp_path):
    import pytest

    from aegisflow.admin.adopt import AdoptError, read_config

    path = tmp_path / "settings"
    path.write_text("AEGISFLOW_GITHUB=simulated\n")
    path.chmod(0o644)
    assert read_config(path) == {"YUCREW_GITHUB": "simulated"}
    path.write_text("YUCREW_X=value\n")
    with pytest.raises(AdoptError, match="^adopt_config_unknown: YUCREW_X$"):
        read_config(path)
    path.chmod(0o666)
    with pytest.raises(AdoptError, match="^adopt_config_invalid$"):
        read_config(path)


@pytest.mark.parametrize("case", ("symlink", "secret", "unsupported-browser", "duplicate", "private"))
def test_adopt_config_rejects_unsafe_file_or_value(tmp_path, case):
    from aegisflow.admin.adopt import AdoptError, read_config

    path = tmp_path / "settings"
    path.write_text("YUCREW_GITHUB=simulated\n")
    path.chmod(0o600)
    expected = "adopt_config_invalid"
    if case == "symlink":
        target = tmp_path / "target"
        path.rename(target)
        path.symlink_to(target)
    elif case == "secret":
        value = "gh" + "p_" + "Z" * 36
        path.write_text("YUCREW_CODEX_MODEL_CHEAP=" + value + "\n")
    elif case == "unsupported-browser":
        path.write_text("AEGISFLOW_BROWSER_X=on\n")
        expected = "adopt_config_unknown: YUCREW_BROWSER_X"
    elif case == "duplicate":
        path.write_text("YUCREW_GITHUB=real\nAEGISFLOW_GITHUB=simulated\n")
    else:
        assert read_config(path) == {"YUCREW_GITHUB": "simulated"}
        path.chmod(0o400)
    with pytest.raises(AdoptError, match="^" + expected + "$"):
        read_config(path)


def test_adopt_rejects_nonempty_home_before_writing(tmp_path):
    home = tmp_path / "new"
    home.mkdir(mode=0o700)
    (home / "existing").write_text("keep")
    old = tmp_path / "old"
    old.mkdir(mode=0o700)
    result = subprocess.run(
        (str(ROOT / "yucrew"), "adopt", str(old)),
        env=dict(os.environ, YUCREW_HOME=str(home)),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert result.stderr.strip() == "home_not_empty"
    assert sorted(p.name for p in home.iterdir()) == ["existing"]


def test_adopt_rejects_missing_old_parts_before_writing(tmp_path):
    home = tmp_path / "new"
    old = tmp_path / "old"
    old.mkdir(mode=0o700)
    result = subprocess.run(
        (str(ROOT / "yucrew"), "adopt", str(old)),
        env=dict(os.environ, YUCREW_HOME=str(home)),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert result.stderr.strip() == "adopt_source_invalid"
    assert not home.exists()
    assert list(old.iterdir()) == []


def test_snapshot_is_read_only_and_counts_all_tables(tmp_path):
    from sqlalchemy import create_engine

    from aegisflow.admin.adopt import dump_snapshot, table_counts

    engine = create_engine(os.environ["YUCREW_TEST_DATABASE_URL"])
    dump = tmp_path / "database.dump"
    try:
        with engine.connect() as connection:
            before = table_counts(connection)
        counts = dump_snapshot(engine, dump)
        with engine.connect() as connection:
            after = table_counts(connection)
        assert counts == before == after
        assert dump.stat().st_mode & 0o777 == 0o600
        listing = subprocess.run(
            ("pg_restore", "--list", str(dump)), capture_output=True, text=True, check=True
        )
        assert "TABLE DATA public" in listing.stdout
    finally:
        engine.dispose()


def test_blob_verification_detects_missing_and_corrupt_files(tmp_path):
    import hashlib

    import pytest

    from aegisflow.admin.adopt import AdoptError, verify_blobs

    payload = b"sample blob"
    digest = hashlib.sha256(payload).hexdigest()
    source, target = tmp_path / "source", tmp_path / "target"
    for root in (source, target):
        folder = root / "sha256" / digest[:2]
        folder.mkdir(parents=True)
        (folder / digest).write_bytes(payload)
    verify_blobs(source, target)
    blob = target / "sha256" / digest[:2] / digest
    blob.unlink()
    with pytest.raises(AdoptError, match="adopt_blobs_mismatch"):
        verify_blobs(source, target)
    blob.write_bytes(b"wrong")
    with pytest.raises(AdoptError, match="adopt_blob_corrupt"):
        verify_blobs(source, target)


def test_snapshot_never_overwrites_existing_file(tmp_path):
    import pytest
    from sqlalchemy import create_engine

    from aegisflow.admin.adopt import AdoptError, dump_snapshot

    dump = tmp_path / "database.dump"
    dump.write_bytes(b"keep")
    engine = create_engine(os.environ["YUCREW_TEST_DATABASE_URL"])
    try:
        with pytest.raises(AdoptError, match="adopt_dump_exists"):
            dump_snapshot(engine, dump)
        assert dump.read_bytes() == b"keep"
    finally:
        engine.dispose()


def test_adopt_rejects_unknown_options_before_writing(tmp_path):
    home = tmp_path / "new"
    old = tmp_path / "old"
    old.mkdir(mode=0o700)
    result = subprocess.run(
        (str(ROOT / "yucrew"), "adopt", str(old), "--unknown"),
        env=dict(os.environ, YUCREW_HOME=str(home)),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert result.stderr.strip() == "adopt_arguments"
    assert not home.exists()


def make_old_installation():
    import hashlib
    import secrets
    import shutil
    import tempfile
    import time

    from sqlalchemy import create_engine, text

    from aegisflow.db.migrate import migrate
    from aegisflow.delivery.github_token import binding as github_binding
    from aegisflow.delivery.github_token import create as create_token
    from aegisflow.runtime.sealed_box import WorkerBox
    from tests.conformance.test_home_compose import docker, free_ports
    from tests.conformance.test_home_install import Install

    temporary = Path(tempfile.mkdtemp(prefix="p-adopt-", dir="/tmp"))
    old = temporary / "old"
    old.mkdir(mode=0o700)
    install = Install(ROOT, temporary / "new")
    if name := os.environ.get("YUCREW_ADOPT_TEST_INSTALL"):
        install.name = name
        install.env["YUCREW_INSTALL"] = name
    source_name = install.name + "-source"
    volume = source_name + "-db"
    port = free_ports(1)[0]
    password = secrets.token_hex(24)
    source_url = f"postgresql+psycopg://aegisflow:{password}@127.0.0.1:{port}/aegisflow_test"
    engine = create_engine(source_url)
    try:
        for name in (
            "secrets",
            "data",
            "data/clones",
            "data/github",
            "data/runtime",
            "data/sha256",
            "data/tmp",
            "login",
            "certification",
            "backups",
        ):
            (old / name).mkdir(mode=0o700)
        for name, value in {
            "secrets/aegisflow.env": (
                f"AEGISFLOW_DATABASE_URL={source_url}\nAEGISFLOW_DATA_DIR={old}/data\n"
                f"AEGISFLOW_KEY_FILE={old}/secrets/key\n"
            ),
            "secrets/key": secrets.token_hex(32),
            "secrets/db-password": password,
            "secrets/owner-recovery": secrets.token_hex(24),
            "github-token": secrets.token_hex(24),
            "login/fake-account": "opaque login fixture",
        }.items():
            (old / name).write_text(value)
            (old / name).chmod(0o600)
        docker("volume", "create", "--label", f"aegisflow.install={source_name}", volume)
        docker(
            "run",
            "--detach",
            "--pull=never",
            "--name",
            source_name,
            "--label",
            f"aegisflow.install={source_name}",
            "--publish",
            f"127.0.0.1:{port}:5432",
            "--mount",
            f"type=volume,src={volume},dst=/var/lib/postgresql/data",
            "--mount",
            f"type=bind,src={old}/secrets/db-password,dst=/run/db-password,readonly",
            "-e",
            "POSTGRES_USER=aegisflow",
            "-e",
            "POSTGRES_DB=aegisflow_test",
            "-e",
            "POSTGRES_PASSWORD_FILE=/run/db-password",
            "postgres:17@sha256:b60e90042aa6b8dbecd58e224b3e36114dbf8ad754465264c2476ad58a86e45c",
        )
        deadline = time.monotonic() + 120
        while True:
            try:
                with engine.connect() as connection:
                    connection.execute(text("SELECT 1"))
                break
            except Exception:
                assert time.monotonic() < deadline, "source_database_timeout"
                time.sleep(0.2)
        with engine.begin() as connection:
            migrate(connection, "0027_base_refresh")
            connection.execute(text("INSERT INTO project(id,name) VALUES ('adopt-project','Adopt fixture')"))
            connection.execute(
                text("INSERT INTO repository_profile(project_id,ref) VALUES ('adopt-project','default')")
            )
            connection.execute(
                text(
                    "INSERT INTO repository_binding(project_id,id,url,identity,default_branch,profile_ref,"
                    "permissions,permission_revision,epoch,revision,status,clone_path) VALUES "
                    "('adopt-project','adopt-repo','https://github.com/example/adopt','example/adopt',"
                    "'main','default','{}',1,0,1,'ready',:path)"
                ),
                {"path": str(old / "data/clones/repository")},
            )
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO audit_log(actor_id,project_id,action,detail) "
                    "VALUES (NULL,NULL,'fixture',jsonb_build_object('path',CAST(:path AS text)))"
                ),
                {"path": str(old / "data/clones/repository")},
            )
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO runtime_account(id,provider,label,status,kind) VALUES "
                    "(:id,'anthropic','Fixture CLI account','active','claude_login')"
                ),
                {"id": "f" * 32},
            )
        login = old / "data/runtime/accounts" / ("f" * 32) / "login"
        for folder in (login.parent.parent, login.parent, login):
            folder.mkdir(mode=0o700)
        (login / ".credentials.json").write_text((old / "github-token").read_text())
        (login / ".credentials.json").chmod(0o600)
        box = WorkerBox(engine, old / "data")
        binding = github_binding("adopt-project", "default", "fixture", box.key_id)
        with engine.begin() as connection:
            create_token(
                connection,
                "adopt-project",
                "default",
                "fixture",
                (old / "github-token").read_text(),
                True,
                True,
                True,
            )
            encrypted = bytes(connection.scalar(text("SELECT ciphertext FROM github_token_draft")))
        (old / "data/runtime/install-id").write_text(source_name + "\n")
        for payload in (b"first blob", b"second blob"):
            digest = hashlib.sha256(payload).hexdigest()
            folder = old / "data/sha256" / digest[:2]
            folder.mkdir(mode=0o700)
            (folder / digest).write_bytes(payload)
            (folder / digest).chmod(0o600)

        # Bị giết trước checkpoint thì PostgreSQL phục hồi sequence lên tới 32 số: dump khác dù không ai ghi.
        docker("exec", source_name, "psql", "-U", "aegisflow", "-d", "aegisflow_test", "-c", "CHECKPOINT")

        yield old, install, engine, source_name, binding, encrypted, box, password
    finally:
        engine.dispose()
        for owner in (install.name, source_name):
            for kind, removal in (
                ("container", ("rm", "-f")),
                ("network", ("network", "rm")),
                ("volume", ("volume", "rm")),
                ("image", ("image", "rm", "-f")),
            ):
                options = ("--all",) if kind in {"container", "image"} else ()
                identifiers = docker(
                    kind, "ls", *options, "-q", "--filter", f"label=aegisflow.install={owner}"
                )
                for identifier in set(identifiers.split()):
                    docker(*removal, identifier)
        shutil.rmtree(temporary)


@pytest.fixture
def old_installation():
    yield from make_old_installation()


def test_adopt_retains_only_present_credentials(old_installation, capsys):
    from sqlalchemy import text

    from aegisflow.admin.adopt import retain_adopted_credentials
    from aegisflow.delivery.credentials import credential_ref

    old, _, engine, *_ = old_installation
    data = old / "data"
    with engine.begin() as conn:
        for identity, label in (("a" * 32, "Codex present"), ("b" * 32, "Codex missing")):
            conn.execute(
                text(
                    "INSERT INTO runtime_account(id,provider,label,status,kind) "
                    "VALUES (:id,'openai',:label,'active','chatgpt')"
                ),
                {"id": identity, "label": label},
            )
        conn.execute(
            text(
                "UPDATE repository_profile SET token_stored=true,token_result='ok', "
                "token_stored_at=now(),token_checked_at=now()"
            )
        )
        conn.execute(
            text(
                "INSERT INTO repository_profile(project_id,ref,token_stored,token_result) "
                "VALUES ('adopt-project','missing',true,'ok')"
            )
        )
    login = data / "runtime/accounts" / ("a" * 32) / "login"
    login.mkdir(parents=True, mode=0o700)
    login.parent.chmod(0o700)
    (login / "auth.json").write_text("fixture")
    (login / "auth.json").chmod(0o600)
    token = data / "github" / credential_ref("adopt-project", "default")
    token.mkdir(mode=0o700)
    (token / "token").write_text("fixture")
    (token / "token").chmod(0o600)
    with engine.begin() as conn:
        before_accounts = {row.id: row for row in conn.execute(text("SELECT * FROM runtime_account"))}
        before_profiles = {row.ref: row for row in conn.execute(text("SELECT * FROM repository_profile"))}
        retain_adopted_credentials(conn, data)
        rows = dict(conn.execute(text("SELECT label,needs_signin_code FROM runtime_account")).all())
        profiles = dict(conn.execute(text("SELECT ref,token_stored FROM repository_profile")).all())
        for row in conn.execute(text("SELECT * FROM runtime_account")):
            before = before_accounts[row.id]
            assert row.epoch == before.epoch + 1
            assert row.revision == before.revision + 1
            if row.id != "b" * 32:
                assert (row.needs_signin_at, row.needs_signin_code) == (
                    before.needs_signin_at,
                    before.needs_signin_code,
                )
        for row in conn.execute(text("SELECT * FROM repository_profile")):
            before = before_profiles[row.ref]
            assert row.revision == before.revision + 1
            fields = ("token_stored", "token_stored_at", "token_checked_at", "token_result")
            if row.ref == "default":
                assert tuple(getattr(row, key) for key in fields) == tuple(
                    getattr(before, key) for key in fields
                )
            else:
                assert tuple(getattr(row, key) for key in fields) == (False, None, None, None)
    assert rows["Fixture CLI account"] is None
    assert rows["Codex present"] is None
    assert rows["Codex missing"] == "restored"
    assert profiles == {"default": True, "missing": False}
    assert capsys.readouterr().out.splitlines() == [
        'signin.restored: "Codex missing"',
        'github.signin_required: "missing"',
    ]


def host_configuration(old, engine):
    from sqlalchemy import text

    from aegisflow.runtime.profiles import binary_digest

    tools = old.parent / "host-tools"
    tools.mkdir(mode=0o700)
    values = {
        "GITHUB": "simulated",
        "DEPENDENCIES": "on",
        "KNOWLEDGE": "on",
        "CODEX_MODEL_CHEAP": "fixture-cheap",
        "CODEX_MODEL_STRONG": "fixture-strong",
    }
    for key in (
        "CLAUDE_PATH",
        "CODEX_PATH",
        "GITLEAKS_PATH",
        "BROWSER_CHROME",
        "BROWSER_NODE",
        "BROWSER_AXE",
    ):
        path = tools / key.lower().replace("_", "-")
        path.write_text("#!/bin/sh\necho fixture\n")
        path.chmod(0o700)
        values[key] = str(path)
    companion = tools / "codex-code-mode-host"
    companion.write_text("#!/bin/sh\necho fixture\n")
    companion.chmod(0o700)
    for key in ("LIBRARY_TOOLS", "SEMGREP_VENV", "BROWSER_PLAYWRIGHT", "BROWSER_FONTS"):
        path = tools / key.lower().replace("_", "-")
        path.mkdir(mode=0o700)
        values[key] = str(path)
    with engine.begin() as conn:
        for cli in ("claude", "codex"):
            conn.execute(
                text(
                    "INSERT INTO runtime_profile(id,cli,cli_version,os,backend,binary_sha256,status,"
                    "report,report_digest,certified_at) VALUES (:id,:cli,'fixture','linux','docker',"
                    ":digest,'certified','{}',:digest,now())"
                ),
                {
                    "id": cli + "-linux",
                    "cli": cli,
                    "digest": binary_digest(Path(values[cli.upper() + "_PATH"])),
                },
            )
    config = tools / "settings"
    # Cấu hình ngoài vẫn đọc được tiền tố của bản trước khi đổi tên.
    config.write_text("".join(f"AEGISFLOW_{key}={value}\n" for key, value in values.items()))
    config.chmod(0o644)
    return config, {"YUCREW_" + key: value for key, value in values.items()}


@pytest.mark.parametrize(
    "active_registry", (False, True), ids=("counts-before-library", "keeps-active-registry")
)
def test_adopt_whole_command_preserves_source(old_installation, active_registry):
    import hashlib

    from sqlalchemy import create_engine, text

    from aegisflow.runtime.sealed_box import WorkerBox
    from tests.conformance.test_home_compose import docker

    old, install, engine, source_name, binding, encrypted, box, password = old_installation
    config, configuration = host_configuration(old, engine)
    from aegisflow.context import agent_versions
    from aegisflow.db import tables as t
    from aegisflow.evaluation.pointer import active_version, append
    from aegisflow.settings import Settings

    previous = agent_versions.installed_bundle(
        ROOT, Settings(database_url="postgresql://unused", data_dir=old / "data", library="off")
    )
    if active_registry:
        with engine.begin() as conn:
            agent_versions.save(conn, previous, "installed", previous.version)
            conn.execute(t.actor.insert().values(id="adopt-owner", kind="owner", name="fixture"))
            assert (
                append(
                    conn,
                    after=0,
                    action="activate",
                    subject_version=previous.version,
                    snapshot_version=previous.version,
                    subject=previous.subject.model_dump(mode="json"),
                    profile="fixture",
                    reason="fixture",
                    actor_id="adopt-owner",
                    command_key="fixture",
                )
                == 1
            )
    # Dữ liệu thật của bản host có setgid và quyền đọc theo nhóm.
    (old / "data/sha256").chmod(0o2750)
    for blob in (old / "data/sha256").rglob("*"):
        blob.chmod(0o750 if blob.is_dir() else 0o640)

    def tree_digest():
        result = {}
        for path in (old, *old.rglob("*")):
            info = path.lstat()
            content = (
                os.readlink(path)
                if path.is_symlink()
                else hashlib.sha256(path.read_bytes()).hexdigest()
                if path.is_file()
                else None
            )
            result[str(path.relative_to(old))] = (
                info.st_mode,
                info.st_uid,
                info.st_gid,
                info.st_mtime_ns,
                content,
            )
        return result

    before = tree_digest()
    dump_before = docker(
        "exec",
        source_name,
        "pg_dump",
        "-U",
        "aegisflow",
        "-d",
        "aegisflow_test",
        "--inserts",
    )
    import signal

    process = subprocess.Popen(
        (str(ROOT / "yucrew"), "adopt", str(old), "--execution", "claude", "--config", str(config)),
        env=install.env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=900)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGTERM)
        process.communicate(timeout=10)
        phase = (install.home / "adopt-state").read_text().strip()
        pytest.fail("adopt_timeout_phase_" + phase)
    result = subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)
    assert result.returncode == 0, result.stderr[-2000:]
    assert (install.home / "adopt-state").read_text().strip() == "done"
    assert "key.github_token_draft: yes" in result.stdout
    assert "paths.rewritten: repository_binding.clone_path" in result.stdout
    assert "paths.preserved: audit_log.detail" in result.stdout
    assert "Không chạy hai bản cùng lúc" in result.stdout
    assert "bản cũ cần đăng nhập lại" in result.stdout
    from aegisflow.runtime.worker_container import read_configuration

    assert read_configuration(install.home / "config") == configuration | {"YUCREW_EXECUTION": "claude"}
    import json

    revision = (install.home / "revision").read_text().strip()
    preview = subprocess.run(
        (
            "docker",
            "compose",
            "--env-file",
            str(install.home / "compose-vars"),
            "--project-name",
            install.name,
            "--file",
            str(install.home / "releases" / revision / "compose.home.yaml"),
            "--file",
            str(install.home / "tools.json"),
            "--profile",
            "preview",
            "up",
            "--detach",
            "--wait",
            "preview",
        ),
        env=install.env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert preview.returncode == 0, "configured_preview_did_not_start"
    identifiers = docker(
        "container", "ls", "--all", "--quiet", "--filter", f"label=aegisflow.install={install.name}"
    ).split()
    services = {
        row["Config"]["Labels"].get("com.docker.compose.service"): row
        for row in json.loads(docker("inspect", *identifiers))
    }
    for service in ("api", "worker", "preview"):
        environment = dict(item.split("=", 1) for item in services[service]["Config"]["Env"])
        assert {key: environment.get(key) for key in configuration} == configuration
        assert environment["YUCREW_LIBRARY"] == "bundled"
    overrides = json.loads((install.home / "tools.json").read_text())["services"]
    for service in ("worker", "preview"):
        mounts = {mount["source"] for mount in overrides[service]["volumes"]}
        assert (
            set(
                configuration[key]
                for key in configuration
                if key.endswith("_PATH")
                or key.startswith("YUCREW_BROWSER_")
                or key in {"YUCREW_LIBRARY_TOOLS", "YUCREW_SEMGREP_VENV"}
            )
            <= mounts
        )
    assert tree_digest() == before
    dump_after = docker(
        "exec",
        source_name,
        "pg_dump",
        "-U",
        "aegisflow",
        "-d",
        "aegisflow_test",
        "--inserts",
    )

    # PostgreSQL 17 tạo nonce restrict riêng cho mỗi dump.
    def stable_dump(value):
        return "\n".join(
            line for line in value.splitlines() if not line.startswith(("\\restrict", "\\unrestrict"))
        )

    assert stable_dump(dump_before) == stable_dump(dump_after)
    from aegisflow.admin.adopt import verify_blobs

    verify_blobs(old / "data", install.home / "data")
    target = create_engine((install.home / "secrets/database-url").read_text().strip())
    try:
        with target.connect() as connection:
            # Bước Compose nhập Library sau khi adopt đã kiểm đếm dữ liệu nguồn.
            assert connection.scalar(text("SELECT state FROM library_release")) == "approved"
            assert connection.scalar(text("SELECT count(*) FROM actor WHERE id='yucrew-installation'")) == 1
            if active_registry:
                assert active_version(connection) == previous.version
                assert connection.scalar(text("SELECT count(*) FROM evaluation_version")) == 1
                assert connection.scalar(text("SELECT count(*) FROM agent_snapshot")) == 2
            assert connection.scalar(text("SELECT clone_path FROM repository_binding")) == str(
                install.home / "data/clones/repository"
            )
            assert connection.execute(text("SELECT paused,pause_reason FROM service_state")).one() == (
                True,
                "restored",
            )
            assert connection.scalar(text("SELECT count(*) FROM project")) == 1
            assert connection.scalar(
                text("SELECT detail->>'path' FROM audit_log WHERE action='fixture'")
            ) == str(old / "data/clones/repository")
        restored_box = WorkerBox(target, install.home / "data")
        assert restored_box.open(binding, encrypted) == box.open(binding, encrypted)
    finally:
        target.dispose()
    assert (install.home / "login/fake-account").read_bytes() == (old / "login/fake-account").read_bytes()
    assert (install.home / "secrets/key").read_bytes() == (old / "secrets/key").read_bytes()
    assert (install.home / "secrets/db-password").read_text() != password


def test_key_proof_reports_corrupt_box_key_as_no(tmp_path, capsys):
    from unittest.mock import Mock

    import pytest

    from aegisflow.admin.adopt import AdoptError, prove_keys

    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets/key").write_bytes(os.urandom(32))
    (tmp_path / "data/runtime").mkdir(parents=True)
    (tmp_path / "data/runtime/box.key").write_bytes(b"invalid")
    with pytest.raises(AdoptError, match="^adopt_key_mismatch$"):
        prove_keys(Mock(), tmp_path)
    assert capsys.readouterr().out == "key.runtime_box_key: no\n"


def test_source_environment_rejects_shell_and_remote_urls(tmp_path):
    import pytest

    from aegisflow.admin.adopt import AdoptError, read_source

    (tmp_path / "secrets").mkdir()
    for url in ("postgresql://aegisflow@db/aegisflow_test", "$(touch sentinel)"):
        # Chỉ ghi file giả, không bao giờ chạy nội dung.
        (tmp_path / "secrets/aegisflow.env").write_text(
            f"YUCREW_DATABASE_URL={url}\nYUCREW_DATA_DIR={tmp_path}/data\n"
            f"YUCREW_KEY_FILE={tmp_path}/secrets/key\n"
        )
        with pytest.raises(AdoptError, match="^adopt_config_invalid$"):
            read_source(tmp_path)
    assert not (tmp_path / "sentinel").exists()


def test_again_refuses_unrelated_files_before_removal(tmp_path):
    home = tmp_path / "new"
    home.mkdir(mode=0o700)
    for name, value in (
        (".aegisflow-home", "p-adopt-test"),
        ("adopt-state", "preparing"),
        ("unrelated", "keep"),
    ):
        (home / name).write_text(value)
    result = subprocess.run(
        (str(ROOT / "yucrew"), "adopt", str(tmp_path / "old"), "--again"),
        env=dict(os.environ, YUCREW_HOME=str(home)),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.stderr.strip() == "adopt_again_invalid"
    assert (home / "unrelated").read_text() == "keep"
    assert (home / "adopt-state").read_text() == "preparing"


def test_again_refuses_overridden_install_identity_before_writing(tmp_path):
    home = tmp_path / "new"
    home.mkdir(mode=0o700)
    (home / ".aegisflow-home").write_text("p-original\n")
    (home / "adopt-state").write_text("copy\n")
    result = subprocess.run(
        (str(ROOT / "yucrew"), "adopt", str(tmp_path / "old"), "--again"),
        env=dict(os.environ, YUCREW_HOME=str(home), YUCREW_INSTALL="p-other"),
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode != 0
    assert result.stderr.strip() == "adopt_again_invalid"
    assert (home / ".aegisflow-home").read_text() == "p-original\n"
    assert (home / "adopt-state").read_text() == "copy\n"


@pytest.mark.parametrize("kind", ("worker", "stage", "sandbox", "runtime", "credential", "disk", "schema"))
def test_preflight_refusals_leave_target_empty(old_installation, monkeypatch, kind):
    from collections import namedtuple

    from sqlalchemy import text

    from aegisflow.admin.adopt import AdoptError, preflight
    from aegisflow.ops.store import WORKER_LOCK
    from aegisflow.orchestration.registry import load_registry

    old, install, engine, *_ = old_installation
    install.home.mkdir(mode=0o700)
    expected = {
        "worker": "adopt_old_running",
        "stage": "adopt_work_open",
        "sandbox": "adopt_work_open",
        "runtime": "adopt_work_open",
        "credential": "adopt_work_open",
        "disk": "adopt_disk",
        "schema": "adopt_schema_newer",
    }[kind]
    with engine.connect() as setup:
        if kind == "worker":
            setup.execute(text("SELECT pg_advisory_lock_shared(:key)"), {"key": WORKER_LOCK})
        elif kind == "disk":
            usage = namedtuple("Usage", "total used free")
            monkeypatch.setattr("shutil.disk_usage", lambda _path: usage(1, 1, 0))
        elif kind == "credential":
            setup.execute(
                text(
                    "UPDATE github_token_draft SET state='checking', worker_id='old-worker', "
                    "lease_expires_at=now()+interval '1 minute'"
                )
            )
            setup.commit()
        elif kind == "schema":
            setup.execute(text("UPDATE alembic_version SET version_num='future_schema'"))
            setup.commit()
        else:
            setup.execute(
                text(
                    "INSERT INTO request(project_id,id,key,title,workflow,status) "
                    "VALUES ('adopt-project','request','ADOPT-1','Fixture','simple','running')"
                )
            )
            stage = next(iter(load_registry(ROOT).stages))
            setup.execute(
                text(
                    "INSERT INTO stage_run(project_id,id,request_id,stage_id,scope,revision,status) "
                    "VALUES ('adopt-project','run','request',:stage,'request',1,:status)"
                ),
                {"stage": stage, "status": "running" if kind == "stage" else "succeeded"},
            )
            if kind == "sandbox":
                setup.execute(
                    text(
                        "INSERT INTO external_operation(project_id,id,request_id,kind,status) "
                        "VALUES ('adopt-project','external','request','sandbox','unknown')"
                    )
                )
            if kind == "runtime":
                setup.execute(
                    text(
                        "INSERT INTO runtime_profile(id,cli,cli_version,os,backend,binary_sha256) "
                        "VALUES ('fixture','claude','test','linux','docker',:digest)"
                    ),
                    {"digest": "a" * 64},
                )
                setup.execute(
                    text(
                        "INSERT INTO attempt(project_id,id,stage_run_id,request_id,generation,policy_epoch) "
                        "VALUES ('adopt-project','attempt','run','request',1,0)"
                    )
                )
                setup.execute(
                    text(
                        "INSERT INTO runtime_attempt(project_id,attempt_id,profile_id,container_name) "
                        "VALUES ('adopt-project','attempt','fixture','fixture')"
                    )
                )
            setup.commit()
        try:
            with engine.connect() as connection:
                connection.execute(text("SET TRANSACTION READ ONLY"))
                with pytest.raises(AdoptError, match=f"^{expected}$"):
                    preflight(connection, old, install.home)
            assert list(install.home.iterdir()) == []
        finally:
            if kind == "worker":
                setup.execute(text("SELECT pg_advisory_unlock_shared(:key)"), {"key": WORKER_LOCK})


def test_adopt_refuses_live_pid_before_writing(old_installation):
    old, install, *_ = old_installation
    (old / "run").mkdir(mode=0o700)
    (old / "run/worker.pid").write_text(str(os.getpid()))
    result = install.run("adopt", str(old), check=False)
    assert result.returncode != 0
    assert result.stderr.strip() == "adopt_old_running"
    assert not install.home.exists()


def test_adopt_refuses_wrong_source_rights_before_writing(old_installation):
    old, install, *_ = old_installation
    old.chmod(0o755)
    result = install.run("adopt", str(old), check=False)
    assert result.returncode != 0
    assert result.stderr.strip() == "adopt_source_invalid"
    assert not install.home.exists()


@pytest.mark.parametrize("name", ["login", "github-token"])
def test_adopt_refuses_optional_credential_symlinks(old_installation, name):
    old, install, *_ = old_installation
    path = old / name
    if path.is_dir():
        import shutil

        shutil.rmtree(path)
    else:
        path.unlink()
    path.symlink_to(old / "missing-target")
    result = install.run("adopt", str(old), check=False)
    assert result.returncode != 0
    assert result.stderr.strip() == "adopt_source_invalid"
    assert not install.home.exists()


@pytest.mark.parametrize("missing", [("login",), ("github-token",), ("login", "github-token")])
def test_copy_accepts_optional_old_credentials(tmp_path, missing):
    from aegisflow.admin.adopt import copy_files

    old, home = tmp_path / "old", tmp_path / "new"
    for root in (old, home):
        for name in ("data", "secrets", "backups", "login", "certification"):
            (root / name).mkdir(mode=0o700, parents=True)
    for name in ("clones", "github", "runtime", "sha256", "tmp"):
        (old / "data" / name).mkdir(mode=0o700)
    (old / "github-token").write_bytes(b"fixture")
    (old / "secrets/owner-recovery").write_bytes(b"fixture")
    (home / ".aegisflow-home").write_text("p-adopt-fixture")
    if "login" in missing:
        (old / "login").rmdir()
    if "github-token" in missing:
        (old / "github-token").unlink()
    copy_files(old, home)
    assert (home / "login").is_dir()
    assert (home / "github-token").exists() == ("github-token" not in missing)


def test_copy_repairs_git_locations_and_preserves_login(tmp_path):
    from aegisflow.admin.adopt import copy_files

    old, home = tmp_path / "old", tmp_path / "new"
    for root in (old, home):
        for name in ("data", "secrets", "backups", "login", "certification"):
            (root / name).mkdir(mode=0o700, parents=True)
    for name in ("clones", "github", "runtime", "sha256", "tmp"):
        (old / "data" / name).mkdir(mode=0o700)
    (old / "data/tmp/retained-file").write_text("temporary fixture")
    (old / "github-token").write_bytes(os.urandom(24))
    (old / "secrets/owner-recovery").write_bytes(os.urandom(24))
    (old / "login/opaque").write_bytes(b"not JSON, never parse")
    (old / "certification/report.json").write_text('{"result":"fixture"}')
    (home / ".aegisflow-home").write_text("p-adopt-fixture")
    config = old / "data/clones/repository/.git/config"
    config.parent.mkdir(parents=True)
    config.write_text(f"[core]\n\tworktree = {old}/data/clones/tree\n")
    alternates = config.parent / "objects/info/alternates"
    alternates.parent.mkdir(parents=True)
    alternates.write_text(f"{old}/data/clones/shared/objects\n")
    git_locations = {
        config.parent / "worktrees/fixture/gitdir": str(old / "data/clones/tree/.git"),
        config.parent / "worktrees/fixture/commondir": str(config.parent),
        old / "data/clones/tree/.git": "gitdir: " + str(config.parent / "worktrees/fixture"),
    }
    for path, value in git_locations.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
    ordinary = (
        old / "data/clones/repository/worktrees/fixture/gitdir",
        old / "data/clones/repository/objects/info/alternates",
    )
    for path in ordinary:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(old / "data/clones/tree"))
    (old / "data/clones/linked").symlink_to(old / "data/clones/repository", target_is_directory=True)
    copy_files(old, home)
    assert (home / "data/tmp/retained-file").read_text() == "temporary fixture"
    assert os.readlink(home / "data/clones/linked") == str(home / "data/clones/repository")
    assert os.readlink(old / "data/clones/linked") == str(old / "data/clones/repository")
    for path in ordinary:
        assert (home / path.relative_to(old)).read_text() == str(old / "data/clones/tree")
    for path, value in git_locations.items():
        assert (home / path.relative_to(old)).read_text() == value.replace(str(old), str(home))
    assert (home / config.relative_to(old)).read_text() == f"[core]\n\tworktree = {home}/data/clones/tree\n"
    assert (home / alternates.relative_to(old)).read_text() == f"{home}/data/clones/shared/objects\n"
    assert (home / "login/opaque").read_bytes() == b"not JSON, never parse"
    assert (home / "data/certification/report.json").read_text() == '{"result":"fixture"}'
    assert config.read_text() == f"[core]\n\tworktree = {old}/data/clones/tree\n"


def test_copy_blob_modes_are_private(tmp_path):
    import hashlib

    from aegisflow.admin.adopt import copy_files

    old, home = tmp_path / "old", tmp_path / "new"
    for root in (old, home):
        for name in ("data", "secrets", "backups", "login", "certification"):
            (root / name).mkdir(mode=0o700, parents=True)
    for name in ("clones", "github", "runtime", "sha256", "tmp"):
        (old / "data" / name).mkdir(mode=0o700)
    (old / "data/sha256").chmod(0o2750)
    digest = hashlib.sha256(b"blob").hexdigest()
    folder = old / "data/sha256" / digest[:2]
    folder.mkdir(mode=0o750)
    blob = folder / digest
    blob.write_bytes(b"blob")
    blob.chmod(0o640)
    (old / "github-token").write_bytes(b"fixture")
    (old / "secrets/owner-recovery").write_bytes(b"fixture")
    (home / ".aegisflow-home").write_text("p-adopt-fixture")
    copy_files(old, home)
    assert (home / "data/sha256").stat().st_mode & 0o7777 == 0o700
    assert (home / "data/sha256" / digest[:2]).stat().st_mode & 0o7777 == 0o700
    assert (home / "data/sha256" / digest[:2] / digest).stat().st_mode & 0o7777 == 0o600


def test_migration_counts_allow_only_documented_setup_token_audit(old_installation):
    from alembic import command
    from sqlalchemy import text

    from aegisflow.admin.adopt import migrated_counts, table_counts
    from aegisflow.db.migrate import alembic_config, migrate

    _, _, engine, *_ = old_installation
    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0025_github_token_draft")
        connection.execute(
            text(
                "INSERT INTO runtime_account(id,provider,label,status,kind) "
                "VALUES ('fixture-account','anthropic','Fixture account','active','setup_token')"
            )
        )
        counts = table_counts(connection)
        expected = migrated_counts(connection, counts)
        assert expected == dict(counts, audit_log=counts["audit_log"] + 1)
        migrate(connection)
        after = table_counts(connection)
        assert {name: after[name] for name in expected} == expected


@pytest.mark.parametrize("prefix", ("AEGISFLOW", "YUCREW"))
def test_adopt_detects_process_without_pid_file(old_installation, prefix):
    import sys

    old, install, *_ = old_installation
    process = subprocess.Popen(
        (sys.executable, "-c", "import time; time.sleep(30)", "aegisflow.api"),
        env=dict(os.environ, **{prefix + "_DATA_DIR": str(old / "data")}),
    )
    try:
        result = install.run("adopt", str(old), check=False)
        assert result.returncode != 0
        assert result.stderr.strip() == "adopt_old_running"
        assert not install.home.exists()
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_again_stops_orphan_adopter_before_reset(old_installation, tmp_path):
    import shutil

    from tests.conformance.test_home_compose import docker

    old, install, *_ = old_installation
    install.home.mkdir(mode=0o700)
    (install.home / ".aegisflow-home").write_text(install.name)
    (install.home / "adopt-state").write_text("copy\n")
    orphan = docker(
        "run",
        "--detach",
        "--pull=never",
        "--label",
        f"aegisflow.install={install.name}",
        "--label",
        "aegisflow.role=adopt",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--pids-limit=32",
        "--memory=64m",
        "--cpus=0.25",
        "--entrypoint=sleep",
        "postgres:17@sha256:b60e90042aa6b8dbecd58e224b3e36114dbf8ad754465264c2476ad58a86e45c",
        "60",
    ).strip()
    binary = shutil.which("docker")
    assert binary is not None
    wrapper = tmp_path / "bin"
    wrapper.mkdir()
    (wrapper / "docker").write_text(
        '#!/bin/sh\nif [ "$1" = info ]; then exit 1; fi\nexec ' + binary + ' "$@"\n'
    )
    (wrapper / "docker").chmod(0o700)
    install.env["PATH"] = str(wrapper) + os.pathsep + os.environ["PATH"]
    result = install.run("adopt", str(old), "--again", check=False)
    assert result.returncode != 0
    remaining = docker(
        "container",
        "ls",
        "--all",
        "--quiet",
        "--no-trunc",
        "--filter",
        f"label=aegisflow.install={install.name}",
    )
    assert orphan not in remaining.split()
    assert (install.home / "adopt-state").read_text().strip() == "preparing"


def test_install_still_refuses_host_folder(old_installation):
    old, install, *_ = old_installation
    result = subprocess.run(
        (str(ROOT / "yucrew"), "install"),
        env=dict(install.env, YUCREW_HOME=str(old)),
        text=True,
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert result.returncode != 0
    assert result.stderr.strip() == "home_not_empty"
    assert not (old / ".aegisflow-home").exists()


def test_path_discovery_batches_database_round_trips(old_installation):
    from sqlalchemy import event, text

    from aegisflow.admin.adopt import rewrite_paths

    old, install, engine, *_ = old_installation
    count = 0

    def executed(*_args):
        nonlocal count
        count += 1

    with engine.connect() as connection:
        event.listen(connection, "before_cursor_execute", executed)
        rewrite_paths(connection, old, install.home)
        event.remove(connection, "before_cursor_execute", executed)
        assert count <= 3, "path_discovery_n_plus_one"
        assert connection.scalar(text("SELECT clone_path FROM repository_binding")) == str(
            install.home / "data/clones/repository"
        )


def test_imported_configuration_rejects_disguised_secret():
    import secrets

    from aegisflow.admin.adopt import AdoptError, imported_configuration

    value = "gh" + "p_" + secrets.token_hex(18)
    with pytest.raises(AdoptError, match="^adopt_config_invalid$"):
        imported_configuration({"YUCREW_CLAUDE_MODEL_CHEAP": value}, "simulated")


def test_adopt_rejects_home_inside_source_with_dot_alias(old_installation, tmp_path):
    import shutil

    old, install, *_ = old_installation
    nested = old / "new"
    binary = shutil.which("docker")
    assert binary is not None
    wrapper = tmp_path / "bin"
    wrapper.mkdir()
    (wrapper / "docker").write_text(
        '#!/bin/sh\nif [ "$1" = info ]; then exit 1; fi\nexec ' + binary + ' "$@"\n'
    )
    (wrapper / "docker").chmod(0o700)
    result = subprocess.run(
        (str(ROOT / "yucrew"), "adopt", str(old) + "/."),
        env=dict(install.env, YUCREW_HOME=str(nested), PATH=str(wrapper) + os.pathsep + os.environ["PATH"]),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode != 0
    assert result.stderr.strip() == "adopt_source_invalid"
    assert not nested.exists()


@pytest.mark.parametrize("kind", ("worker", "schema"))
def test_command_database_refusal_does_not_create_home(old_installation, tmp_path, kind):
    from sqlalchemy import text

    from aegisflow.ops.store import WORKER_LOCK

    old, install, engine, *_ = old_installation
    import shutil

    binary = shutil.which("docker")
    assert binary is not None
    wrapper = tmp_path / "bin"
    wrapper.mkdir()
    (wrapper / "docker").write_text(
        '#!/bin/sh\nif [ "$1" = info ]; then exit 1; fi\nexec ' + binary + ' "$@"\n'
    )
    (wrapper / "docker").chmod(0o700)
    install.env["PATH"] = str(wrapper) + os.pathsep + os.environ["PATH"]
    with engine.connect() as connection:
        if kind == "worker":
            connection.execute(text("SELECT pg_advisory_lock_shared(:key)"), {"key": WORKER_LOCK})
        else:
            connection.execute(text("UPDATE alembic_version SET version_num='future_schema'"))
            connection.commit()
        try:
            result = install.run("adopt", str(old), check=False)
            assert not install.home.exists(), "preflight_wrote_new_home"
            assert result.returncode != 0
            assert result.stderr.strip() == (
                "adopt_old_running" if kind == "worker" else "adopt_schema_newer"
            )
        finally:
            if kind == "worker":
                connection.execute(text("SELECT pg_advisory_unlock_shared(:key)"), {"key": WORKER_LOCK})


def test_again_rejects_symlink_before_opening_command_lock(tmp_path):
    home = tmp_path / "new"
    home.mkdir(mode=0o700)
    (home / ".aegisflow-home").write_text("p-adopt-fixture")
    (home / "adopt-state").write_text("copy\n")
    outside = tmp_path / "keep"
    outside.write_text("unchanged")
    (home / "command.lock").symlink_to(outside)
    result = subprocess.run(
        (str(ROOT / "yucrew"), "adopt", str(tmp_path / "old"), "--again"),
        env=dict(os.environ, YUCREW_HOME=str(home), YUCREW_INSTALL="p-adopt-fixture"),
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.stderr.strip() == "adopt_again_invalid"
    assert outside.read_text() == "unchanged"


@pytest.mark.parametrize("bootstrap", ("absent", "empty", "lock", "state", "identity"))
def test_again_can_retry_before_install_identity_was_published(tmp_path, bootstrap):
    home = tmp_path / "new"
    if bootstrap != "absent":
        home.mkdir(mode=0o700)
    if bootstrap in {"lock", "state", "identity"}:
        (home / "command.lock").touch(mode=0o600)
    if bootstrap in {"state", "identity"}:
        (home / "adopt-state").write_text("preparing\n")
    if bootstrap == "identity":
        (home / ".aegisflow-home.tmp").write_text("p-adopt-bootstrap\n")
    result = subprocess.run(
        (str(ROOT / "yucrew"), "adopt", str(tmp_path / "old"), "--again"),
        env=dict(os.environ, YUCREW_HOME=str(home)),
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.stderr.strip() == "adopt_source_invalid"
    assert not (home / ".aegisflow-home").exists()


def test_preflight_reserves_doctor_disk_floor(old_installation, monkeypatch):
    from types import SimpleNamespace

    from aegisflow.admin.adopt import AdoptError, preflight

    old, install, engine, *_ = old_installation
    monkeypatch.setattr("shutil.disk_usage", lambda _path: SimpleNamespace(free=1024**3))
    with engine.connect() as connection:
        with pytest.raises(AdoptError, match="^adopt_disk$"):
            preflight(connection, old, install.home)
    assert not install.home.exists()


def test_again_can_restart_after_release_files_were_removed(old_installation, tmp_path):
    import shutil

    old, install, *_ = old_installation
    install.home.mkdir(mode=0o700)
    (install.home / ".aegisflow-home").write_text(install.name)
    (install.home / "adopt-state").write_text("copy\n")
    (install.home / "revision").write_text("interrupted-cleanup\n")
    binary = shutil.which("docker")
    assert binary is not None
    wrapper = tmp_path / "bin"
    wrapper.mkdir()
    (wrapper / "docker").write_text(
        '#!/bin/sh\nif [ "$1" = info ]; then exit 1; fi\nexec ' + binary + ' "$@"\n'
    )
    (wrapper / "docker").chmod(0o700)
    install.env["PATH"] = str(wrapper) + os.pathsep + os.environ["PATH"]
    result = install.run("adopt", str(old), "--again", check=False)
    assert result.returncode != 0
    assert (install.home / "adopt-state").read_text().strip() == "preparing"
    assert (install.home / ".aegisflow-home").read_text().strip() == install.name


def test_again_does_not_stop_containers_when_command_lock_is_held(old_installation):
    import fcntl
    import json

    from tests.conformance.test_home_compose import docker

    old, install, _, source_name, *_ = old_installation
    install.home.mkdir(mode=0o700)
    (install.home / ".aegisflow-home").write_text(install.name)
    (install.home / "adopt-state").write_text("copy\n")
    image = json.loads(docker("inspect", source_name))[0]["Config"]["Image"]
    helper = docker(
        "run",
        "--detach",
        "--pull=never",
        "--label",
        f"aegisflow.install={install.name}",
        "--label",
        "aegisflow.role=adopt",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--pids-limit=32",
        "--memory=64m",
        "--cpus=0.25",
        "--entrypoint=sleep",
        image,
        "60",
    ).strip()
    with (install.home / "command.lock").open("w") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = install.run("adopt", str(old), "--again", check=False)
        assert result.stderr.strip() == "command_already_running"
        remaining = docker(
            "container", "ls", "--no-trunc", "--quiet", "--filter", f"label=aegisflow.install={install.name}"
        ).split()
        assert helper in remaining, "active_adopt_was_stopped_before_lock"


def test_blob_rights_allow_other_execute_without_read_or_write(old_installation, tmp_path):
    from aegisflow.admin.adopt import preflight

    old, install, engine, *_ = old_installation
    (old / "data/sha256").chmod(0o2751)
    with engine.connect() as conn:
        preflight(conn, old, install.home)
    config = tmp_path / "settings"
    config.write_text("YUCREW_X=value\n")
    config.chmod(0o600)
    result = install.run("adopt", str(old), "--config", str(config), check=False)
    assert result.stderr.strip() == "adopt_config_unknown: YUCREW_X"
    assert not install.home.exists()


def test_fixture_cleanup_removes_stopped_containers(old_installation):
    import json

    from tests.conformance.test_home_compose import docker

    _, install, _, source, *_ = old_installation
    image = json.loads(docker("inspect", source))[0]["Config"]["Image"]
    helper = docker(
        "run",
        "--detach",
        "--pull=never",
        "--network=none",
        "--label",
        f"aegisflow.install={install.name}",
        "--entrypoint",
        "sleep",
        image,
        "0",
    ).strip()
    docker("wait", helper)
    install.cleanup()
    remaining = docker(
        "container",
        "ls",
        "--all",
        "--no-trunc",
        "--quiet",
        "--filter",
        f"label=aegisflow.install={install.name}",
    ).split()
    assert helper not in remaining, "stopped_test_container_leaked"
