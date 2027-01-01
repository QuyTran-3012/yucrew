"""Bước quản trị trong image; không cần Python trên máy cài."""

import json
import logging
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

from aegisflow.admin import cli
from aegisflow.db.tables import runtime_profile, service_state
from aegisflow.runtime.profiles import binary_digest
from aegisflow.runtime.worker_container import launch_arguments, read_configuration
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError

log = logging.getLogger(__name__)


def environment():
    os.environ["YUCREW_DATABASE_URL"] = Path(os.environ["YUCREW_DATABASE_URL_FILE"]).read_text().strip()
    os.environ["YUCREW_RESTORE_DATABASE_URL"] = os.environ["YUCREW_DATABASE_URL"]


def override(home):
    values = read_configuration(home / "config")
    values |= {
        "YUCREW_DATA_DIR": str(home / "data"),
        "YUCREW_DATABASE_URL_FILE": str(home / "secrets/database-url"),
        "YUCREW_KEY_FILE": str(home / "secrets/key"),
    }
    args = launch_arguments(values, "unused", "preflight")
    mounts = []
    for index, argument in enumerate(args):
        if argument != "--mount":
            continue
        fields = dict(item.split("=", 1) for item in args[index + 1].split(",") if "=" in item)
        source = fields["src"]
        if source in {str(home / "data"), "/var/run/docker.sock"}:
            continue
        mounts.append({"type": "bind", "source": source, "target": source, "read_only": True})
    print(json.dumps({"services": {name: {"volumes": mounts} for name in ("worker", "preview")}}))


def reset(home, token):
    if token not in ("manual", "update-rollback") or home != Path(os.environ["YUCREW_DATA_DIR"]).parent:
        raise ValueError("restore_target_invalid")
    # Chỉ database riêng của bộ Compose; giữ bản thư mục cũ để chủ máy kiểm lại.
    engine = create_engine(os.environ["YUCREW_DATABASE_URL"])
    url = engine.url
    engine.dispose()
    if url.database not in ("aegisflow", "aegisflow_test") or url.host != "127.0.0.1":
        raise ValueError("restore_database_invalid")
    maintenance = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with maintenance.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
            connection.execute(text(f'CREATE DATABASE "{url.database}" OWNER aegisflow'))
    finally:
        maintenance.dispose()


def pause():
    engine = create_engine(os.environ["YUCREW_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            connection.execute(
                pg_insert(service_state).values(singleton=True, paused=False).on_conflict_do_nothing()
            )
            row = connection.execute(select(service_state).with_for_update()).one()
            resume = not row.paused or row.pause_reason == "updating"
            if resume:
                connection.execute(update(service_state).values(paused=True, pause_reason="updating"))
        print("resume" if resume else "paused")
    finally:
        engine.dispose()


def cleanup_conformance(client, install):
    label = f"label=aegisflow.install={install}"
    for kind, listing, removal in (
        ("container", ("ps", "-aq", "--no-trunc"), ("rm", "-f")),
        ("network", ("network", "ls", "-q", "--no-trunc"), ("network", "rm")),
        ("volume", ("volume", "ls", "-q"), ("volume", "rm")),
        ("image", ("image", "ls", "-q", "--no-trunc"), ("image", "rm", "-f")),
    ):
        try:
            result = client.run(*listing, "--filter", label, check=False)
            if result.returncode != 0:
                log.warning("certification cleanup listing %s failed", kind)
                continue
            identifiers = tuple(dict.fromkeys(result.stdout.decode("ascii").split()))
            patterns = {
                "container": r"[a-fA-F0-9]{12,64}",
                "network": r"[a-fA-F0-9]{12,64}",
                "volume": r"tree-[a-fA-F0-9]{32,64}",
                "image": r"sha256:[a-fA-F0-9]{64}",
            }
            if any(re.fullmatch(patterns[kind], value) is None for value in identifiers):
                log.warning("certification cleanup listing %s invalid", kind)
                continue
            if identifiers:
                removed = client.run(*removal, *identifiers, timeout=30, check=False)
                if removed.returncode != 0:
                    log.warning("certification cleanup removal %s failed", kind)
        except Exception as error:
            log.warning("certification cleanup %s %s", kind, type(error).__name__)


def doctor(home):
    values = read_configuration(home / "config")
    failed = False

    def check(name, ok, fix, *, required=True):
        nonlocal failed
        print(f"{name}: {'ok' if ok else 'blocked' if required else 'optional'}; {fix}")
        failed |= required and not ok

    for name in ("data", "secrets", "backups", "postgres", "caddy"):
        path = home / name
        check(
            name,
            path.is_dir() and path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o777 == 0o700,
            "chown chủ cài; chmod 700",
        )
    for name in ("db-password", "database-url", "key"):
        path = home / "secrets" / name
        check(
            name,
            path.is_file() and path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o777 == 0o600,
            "chmod 600",
        )
    engine = create_engine(os.environ["YUCREW_DATABASE_URL"])
    try:
        with engine.connect() as connection:
            profiles = {row["id"]: row for row in connection.execute(select(runtime_profile)).mappings()}
    finally:
        engine.dispose()
    simulated = values.get("YUCREW_EXECUTION", "simulated") == "simulated"
    for name in ("claude", "codex"):
        value = values.get(f"YUCREW_{name.upper()}_PATH")
        path = Path(value) if value else None
        exists = path is not None and path.is_file() and os.access(path, os.X_OK)
        row = profiles.get(name + "-linux")
        certified = (
            exists
            and row is not None
            and row["status"] == "certified"
            and binary_digest(path) == row["binary_sha256"]
        )
        check(
            name,
            exists,
            f"config: YUCREW_{name.upper()}_PATH; không bắt buộc khi simulated",
            required=not simulated,
        )
        check(
            name + "-certification",
            certified,
            f"./yucrew certify {name} sau khi đổi CLI",
            required=exists or not simulated,
        )
        if name == "codex":
            other = path.with_name("codex-code-mode-host") if path else None
            check(
                "codex-companion",
                (other is not None and other.is_file() and os.access(other, os.X_OK)),
                "đặt codex-code-mode-host cạnh codex",
                required=exists or not simulated,
            )
    for name in ("GITLEAKS_PATH", "SEMGREP_VENV"):
        value = values.get("YUCREW_" + name)
        check(
            name.lower(),
            bool(value and Path(value).exists()),
            "đặt đường dẫn trong config",
            required=not simulated,
        )
    # Các container của đúng bộ cài là bằng chứng cổng bận thuộc bộ này.
    install = os.environ["YUCREW_INSTALL"]
    result = subprocess.run(
        ("docker", "ps", "-q", "--filter", f"label=aegisflow.install={install}"),
        capture_output=True,
        check=True,
        text=True,
    )
    owned = set()
    if result.stdout.split():
        rows = json.loads(subprocess.check_output(("docker", "inspect", *result.stdout.split())))
        for row in rows:
            env = dict(item.split("=", 1) for item in row["Config"]["Env"] if "=" in item)
            service = row["Config"]["Labels"].get("com.docker.compose.service")
            if row["State"]["Running"] and service in (
                "api",
                "web",
                "proxy",
                "preview",
            ):
                fields = {
                    "api": ("YUCREW_BIND_PORT",),
                    "web": ("PORT",),
                    "proxy": ("YUCREW_CONSOLE_PORT", "YUCREW_PREVIEW_HTTPS_PORT"),
                    "preview": ("YUCREW_PREVIEW_PORT",),
                }[service]
                owned.update(int(env[key]) for key in fields if key in env)
            for entries in (row["NetworkSettings"].get("Ports") or {}).values():
                owned.update(int(entry["HostPort"]) for entry in entries or ())
    for key, value in read_configuration(home / "compose-vars").items():
        if not key.endswith("_PORT"):
            continue
        port = int(value)
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
                free = True
            except OSError:
                free = False
        check(key.lower(), free or port in owned, "chọn cổng khác trước install")
    return int(failed)


def main():
    mode, *args = sys.argv[1:]
    if mode == "--home-override":
        override(Path(args[0]))
        return 0
    if mode == "--certify":
        home, name = Path(args[0]), args[1]
        target = home / "data" / "certification" / name
        target.mkdir(parents=True, exist_ok=True)
        (target / "report.json").unlink(missing_ok=True)
        (target / "progress.json").unlink(missing_ok=True)
    environment()
    if mode == "--admin":
        if args == ["--home-pause"]:
            pause()
            return 0
        if args[:1] == ["--home-reset"]:
            reset(Path(args[1]), args[2])
            return 0
        return cli.main(args)
    if mode == "--doctor":
        return doctor(Path(args[0]))
    if mode == "--terms":
        from aegisflow.runtime.conformance import EXCEPTIONS

        print(
            "Agent chạy lệnh thật, dùng tài khoản và ngân sách của bạn. "
            "Bạn chấp nhận điều khoản nhà cung cấp và quyền Docker trên máy này."
        )
        for code, description in EXCEPTIONS.get(args[0] + "-linux", {}).items():
            print(f"{code}: {description}")
        return 0
    if mode == "--certify":
        home, name = Path(args[0]), args[1]
        target = home / "data" / "certification" / name
        from uuid import uuid4

        values = read_configuration(home / "config")
        path = values["YUCREW_" + name.upper() + "_PATH"]
        from aegisflow.runtime import conformance
        from aegisflow.runtime.docker import Docker

        certification_install = os.environ.get("YUCREW_CONFORMANCE_INSTALL")
        if not certification_install or not certification_install.startswith("p-certify-"):
            certification_install = "p-certify-" + uuid4().hex[:12]
        os.environ["YUCREW_CONFORMANCE_INSTALL"] = certification_install

        class CertificationDocker(Docker):
            def __init__(self, unused):
                super().__init__(certification_install)

        conformance.Docker = CertificationDocker
        sys.argv = [
            "conformance",
            "--cli",
            path,
            "--profile",
            name + "-linux",
            "--out",
            str(target),
        ]
        try:
            result = conformance.main()
        finally:
            client = Docker(certification_install)
            cleanup_conformance(client, certification_install)
        if result:
            return result
        return 0
    raise ValueError("home_mode_invalid")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (
        OSError,
        ValueError,
        KeyError,
        subprocess.SubprocessError,
        SQLAlchemyError,
    ) as error:
        code = (
            str(error)
            if isinstance(error, ValueError) and str(error).startswith("worker_")
            else f"home_admin_failed {type(error).__name__}"
        )
        print(code, file=sys.stderr)
        sys.exit(1)
