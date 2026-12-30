"""Máy chủ ngoại tuyến: socket chung, bí mật riêng, kiểm tra độc lập với mẫu."""

from __future__ import annotations

import hashlib
import re
import secrets
import shutil
import time
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from aegisflow.contracts.base import Contract
from aegisflow.library.configuration import CONFIG
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.sandbox import Grant
from aegisflow.runtime.tree import import_tree

ROOT = Path(__file__).resolve().parents[2]
DATABASE_HBA = "local all postgres peer\nlocal all sample trust\n"


class Rejected(ValueError):
    pass


class ServerKind(Contract):
    tag: str
    user: str
    tmpfs: tuple[str, ...]
    arguments: tuple[str, ...]
    memory_mb: int
    ready: tuple[str, ...]
    main: str
    url: str
    reuse: bool
    reset: tuple[str, ...] = ()
    setup: tuple[str, ...] = ()
    hba: str | None = None


PG_ADMIN = ("psql", "-X", "-U", "postgres", "-d", "postgres", "-v", "ON_ERROR_STOP=1")
MYSQL_ADMIN = (
    "mysql",
    "--defaults-extra-file=/run/library/root.cnf",
    "--batch",
    "--skip-column-names",
)
MONGO = (
    "mongosh",
    "--quiet",
    "mongodb://%2Fsock%2Fmongodb-27017.sock/?directConnection=true",
    "--eval",
)
REDIS = ("redis-cli", "-s", "/sock/redis.sock")
KINDS = {
    "postgresql": ServerKind(
        tag="postgres:17",
        user="postgres",
        tmpfs=(
            "/var/lib/postgresql/data:rw,uid=999,gid=999,mode=0700",
            "/var/run/postgresql:rw,mode=1777",
            "/tmp:rw,mode=1777",
        ),
        arguments=(
            "postgres",
            "-c",
            "hba_file=/run/library/pg_hba.conf",
            "-c",
            "unix_socket_directories=/var/run/postgresql,/sock",
            "-c",
            "listen_addresses=",
            "-c",
            "max_connections=30",
            "-c",
            "fsync=off",
            "-c",
            "log_min_messages=panic",
            "-c",
            "log_min_error_statement=panic",
            "-c",
            "log_statement=none",
        ),
        memory_mb=512,
        main="postgres",
        ready=("pg_isready", "-U", "postgres", "-d", "aegisflow_test"),
        url="postgresql://sample@localhost/aegisflow_test?host=/run/library-db",
        reuse=True,
        reset=(
            "DROP DATABASE IF EXISTS aegisflow_test WITH (FORCE)",
            "ALTER ROLE sample RESET ALL",
            "CREATE DATABASE aegisflow_test OWNER sample",
        ),
        setup=tuple(CONFIG["psql"]),
        hba=DATABASE_HBA,
    ),
    "mysql": ServerKind(
        tag="mysql:8.4",
        user="mysql",
        tmpfs=(
            "/var/lib/mysql:rw,uid=999,gid=999,mode=0700",
            "/var/run/mysqld:rw,mode=1777",
            "/tmp:rw,mode=1777",
        ),
        arguments=(
            "mysqld",
            "--socket=/sock/mysqld.sock",
            "--skip-networking",
            "--mysqlx=OFF",
            "--innodb-flush-log-at-trx-commit=0",
            "--innodb-buffer-pool-size=64M",
            "--max-connections=30",
        ),
        memory_mb=1024,
        main="mysqld",
        ready=(*MYSQL_ADMIN, "-e", "SELECT 1"),
        url="mysql://sample@localhost/aegisflow_test?socketPath=/run/library-db/mysqld.sock",
        reuse=True,
        reset=(
            "DROP DATABASE IF EXISTS aegisflow_test",
            "DROP USER IF EXISTS 'sample'@'localhost'",
            "CREATE DATABASE aegisflow_test CHARACTER SET utf8mb4",
            "CREATE USER 'sample'@'localhost' IDENTIFIED BY ''",
            "GRANT ALL ON aegisflow_test.* TO 'sample'@'localhost'",
        ),
        setup=(
            "mysql",
            "--no-defaults",
            "--socket=/sock/mysqld.sock",
            "--user=sample",
            "--batch",
            "--binary-mode",
            "--local-infile=0",
            "--database=aegisflow_test",
        ),
    ),
    "mongodb": ServerKind(
        tag="mongo:8",
        user="mongodb",
        tmpfs=(
            "/data/db:rw,uid=999,gid=999,mode=0700",
            "/data/configdb:rw,uid=999,gid=999,mode=0700",
            "/tmp:rw,mode=1777",
        ),
        arguments=(
            "mongod",
            "--replSet",
            "rs0",
            "--bind_ip",
            "127.0.0.1",
            "--unixSocketPrefix",
            "/sock",
            "--filePermissions",
            "0777",
            "--wiredTigerCacheSizeGB",
            "0.25",
            "--quiet",
        ),
        memory_mb=768,
        main="mongod",
        ready=(*MONGO, "if(!db.adminCommand({ping:1}).ok)quit(1);print(1)"),
        url="mongodb://%2Frun%2Flibrary-db%2Fmongodb-27017.sock/aegisflow_test?directConnection=true",
        reuse=False,
    ),
    "redis": ServerKind(
        tag="redis:8-bookworm",
        user="redis",
        tmpfs=("/data:rw,uid=999,gid=999,mode=0700",),
        arguments=(
            "redis-server",
            "--port",
            "0",
            "--unixsocket",
            "/sock/redis.sock",
            "--unixsocketperm",
            "777",
            "--save",
            "",
            "--appendonly",
            "no",
            "--maxmemory",
            "64mb",
            "--maxmemory-policy",
            "noeviction",
        ),
        memory_mb=128,
        main="redis-server",
        ready=(*REDIS, "PING"),
        url="unix:///run/library-db/redis.sock",
        reuse=False,
    ),
}


class DatabaseDocker(Docker):
    def __init__(self, parent: Docker):
        super().__init__(parent.install_id + "-db-" + uuid4().hex)
        self.parent = parent

    def run(self, *args, **kwargs):
        return self.parent.run(*args, **kwargs)


def image_id(docker: Docker, kind: str | None = None) -> str:
    tag = (
        KINDS[kind].tag
        if kind
        else "aegisflow-sandbox:"
        + hashlib.sha256(
            (ROOT / "deploy/runtime/checks.Dockerfile").read_bytes()
        ).hexdigest()
    )
    out = docker.run("image", "inspect", "--format", "{{.Id}}", tag, check=False)
    image = out.stdout.decode().strip()
    if out.returncode or not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise Rejected("image_missing")
    return image


def cleanup(docker: Docker) -> None:
    for kind, command in (("container", ("rm", "-f")), ("volume", ("volume", "rm"))):
        for identifier in docker.owned(kind):
            docker.run(*command, identifier)


def _query(docker: Docker, server: str, kind: str, sql: str):
    return docker.run(
        "exec",
        "-i",
        server,
        *(MYSQL_ADMIN if kind == "mysql" else PG_ADMIN),
        stdin=sql.encode(),
        check=False,
        timeout=10,
    )


def database_ready(docker: Docker, server: str, kind: str = "postgresql") -> None:
    try:
        state = docker.run(
            "inspect",
            "--format",
            "{{.State.Running}} {{.State.OOMKilled}}",
            server,
            check=False,
            timeout=10,
        )
        if state.returncode or state.stdout.strip() != b"true false":
            raise Rejected("database_failed")
        if kind != "redis":
            space = docker.run(
                "exec",
                server,
                "df",
                "-Pk",
                KINDS[kind].tmpfs[0].split(":")[0],
                check=False,
                timeout=10,
            )
            rows = space.stdout.splitlines()
            available = (
                rows[-1].split()[3] if rows and len(rows[-1].split()) >= 4 else b""
            )
            if space.returncode or not available.isdigit() or int(available) == 0:
                raise Rejected("database_failed")
        if kind in ("mysql", "postgresql"):
            sql = (
                "SELECT 1; CREATE TEMP TABLE library_health(n int); INSERT INTO library_health VALUES(1);"
                if kind == "postgresql"
                else "SELECT 1; CREATE DATABASE IF NOT EXISTS library_health; "
                "CREATE TABLE IF NOT EXISTS library_health.probe(n int); "
                "INSERT INTO library_health.probe VALUES(1); DELETE FROM library_health.probe;"
            )
            result = _query(docker, server, kind, sql)
        elif kind == "mongodb":
            result = docker.run(
                "exec",
                server,
                *MONGO,
                "if(!db.hello().isWritablePrimary)quit(1);"
                "const c=db.getSiblingDB('library_health').getCollection('p'+new ObjectId().toHexString());"
                "if(!c.insertOne({n:1}).acknowledged)quit(1);c.drop();print(1)",
                check=False,
                timeout=10,
            )
        else:
            key = "library-health-" + uuid4().hex
            result = docker.run(
                "exec",
                server,
                *REDIS,
                "EVAL",
                "redis.call('SET',KEYS[1],'1');redis.call('DEL',KEYS[1]);return 1",
                "1",
                key,
                check=False,
                timeout=10,
            )
        if result.returncode or (
            kind in ("mongodb", "redis") and result.stdout.strip() != b"1"
        ):
            raise Rejected("database_failed")
    except DockerError:
        raise Rejected("database_failed") from None


def _end_mysql_sessions(docker: Docker, server: str) -> None:
    # Kết nối có thể tự đóng giữa lúc liệt kê và KILL, nên chỉ xét danh sách còn lại.
    for _ in range(50):
        sessions = _query(
            docker,
            server,
            "mysql",
            "SELECT ID FROM information_schema.PROCESSLIST WHERE USER='sample'",
        )
        identifiers = sessions.stdout.split()
        if sessions.returncode or not all(v.isdigit() for v in identifiers):
            break
        if not identifiers:
            return
        for identifier in identifiers:
            _query(docker, server, "mysql", "KILL " + identifier.decode())
        time.sleep(0.1)
    raise Rejected("database_failed")


def reset_database(docker: Docker, server: str, kind: str = "postgresql") -> None:
    database_ready(docker, server, kind)
    try:
        if kind == "mysql":
            _end_mysql_sessions(docker, server)
        for sql in KINDS[kind].reset:
            if _query(docker, server, kind, sql).returncode:
                raise Rejected("database_failed")
    except DockerError:
        raise Rejected("database_failed") from None


def setup_database(
    docker: Docker,
    server: str,
    files: Mapping[str, str],
    target: str,
    kind: str = "postgresql",
) -> None:
    parent = Path(target).parent.as_posix()
    prefix = "" if parent == "." else parent + "/"
    for name in sorted(files):
        sibling = name.removeprefix(prefix)
        if (
            not name.startswith(prefix)
            or name == target
            or not (
                sibling == "setup.sql" or re.fullmatch(r"setup/[0-9]+\.sql", sibling)
            )
        ):
            continue
        if not KINDS[kind].setup or "\\" in files[name]:
            raise Rejected("sample_config")
        out = docker.run(
            "exec",
            "-i",
            server,
            *KINDS[kind].setup,
            stdin=files[name].encode(),
            check=False,
        )
        database_ready(docker, server, kind)
        if out.returncode:
            raise Rejected("setup_failed")


@contextmanager
def server(docker: Docker, root: Path, image: str, grant: Grant, kind: str):
    spec = KINDS[kind]
    docker = DatabaseDocker(docker)
    grant = grant.model_copy(update={"install_id": docker.install_id})
    name = ("library-pg-" if kind == "postgresql" else "library-db-") + uuid4().hex
    socket = name + "-socket"
    secret = root / ("secret-" + uuid4().hex)
    secret.mkdir()
    password = secrets.token_urlsafe(32)
    (secret / "password").write_text(password)
    (secret / "pg_hba.conf").write_text(DATABASE_HBA)
    (secret / "root.cnf").write_text(
        "[client]\nuser=root\npassword=" + password + "\nsocket=/sock/mysqld.sock\n"
    )
    try:
        sandbox_image = image_id(docker)
        snapshot = import_tree(docker, secret, grant, image=sandbox_image)
        shutil.rmtree(secret)
        docker.run("volume", "create", *docker.labels(role="library-db"), socket)
        docker.run(
            "run",
            "--rm",
            "--name",
            name + "-prepare",
            *docker.labels(role="library-db"),
            "--network",
            "none",
            "--user",
            "0:0",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--read-only",
            "--cpus",
            "1",
            "--memory",
            "64m",
            "--memory-swap",
            "64m",
            "--pids-limit",
            "32",
            "--mount",
            f"type=volume,src={socket},dst=/sock",
            sandbox_image,
            "python",
            "-I",
            "-c",
            "import os;os.chmod('/sock',0o1777)",
        )
        env = (
            (
                "--env",
                "POSTGRES_PASSWORD_FILE=/run/library/password",
                "--env",
                "POSTGRES_DB=aegisflow_test",
            )
            if kind == "postgresql"
            else ("--env", "MYSQL_ROOT_PASSWORD_FILE=/run/library/password")
            if kind == "mysql"
            else ()
        )
        docker.run(
            "create",
            "--name",
            name,
            "--log-driver",
            "none",
            *docker.labels(role="library-db"),
            "--network",
            "none",
            "--read-only",
            *(v for path in spec.tmpfs for v in ("--tmpfs", path)),
            "--user",
            spec.user,
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--cpus",
            "1",
            "--memory",
            str(spec.memory_mb * 1024**2),
            "--memory-swap",
            str(spec.memory_mb * 1024**2),
            "--pids-limit",
            "256",
            "--mount",
            f"type=volume,src={snapshot.volume},dst=/run/library,readonly",
            "--mount",
            f"type=volume,src={socket},dst=/sock",
            *env,
            image,
            *spec.arguments,
        )
        docker.run("start", name)
        deadline = time.monotonic() + 30
        while True:
            remaining = max(0.01, deadline - time.monotonic())
            ready = docker.run(
                "exec", name, *spec.ready, check=False, timeout=remaining
            )
            main = docker.run(
                "exec",
                name,
                "cat",
                "/proc/1/comm",
                check=False,
                timeout=max(0.01, deadline - time.monotonic()),
            )
            if not ready.returncode and main.stdout.strip() == spec.main.encode():
                break
            if time.monotonic() >= deadline:
                raise Rejected("database_not_ready")
            time.sleep(0.1)
        if (
            kind == "postgresql"
            and _query(
                docker,
                name,
                kind,
                "CREATE ROLE sample LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE; "
                "REVOKE CONNECT ON DATABASE postgres, template1 FROM PUBLIC;",
            ).returncode
        ):
            raise Rejected("database_failed")
        if kind == "mongodb":
            docker.run(
                "exec",
                name,
                *MONGO,
                "if(!rs.initiate({_id:'rs0',members:[{_id:0,host:'127.0.0.1:27017'}]}).ok)quit(1)",
                timeout=max(0.01, deadline - time.monotonic()),
            )
            while True:
                ready = docker.run(
                    "exec",
                    name,
                    *MONGO,
                    "if(!db.hello().isWritablePrimary)quit(1);print(1)",
                    check=False,
                    timeout=max(0.01, deadline - time.monotonic()),
                )
                if not ready.returncode and ready.stdout.strip() == b"1":
                    break
                if time.monotonic() >= deadline:
                    raise Rejected("database_not_ready")
                time.sleep(0.1)
        yield name
    except DockerError:
        raise Rejected("database_failed") from None
    finally:
        try:
            cleanup(docker)
        finally:
            if secret.exists():
                shutil.rmtree(secret)


def postgres_server(docker: Docker, root: Path, image: str, grant: Grant, memory: int):
    return server(docker, root, image, grant, "postgresql")
