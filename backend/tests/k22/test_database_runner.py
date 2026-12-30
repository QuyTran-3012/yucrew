"""Mẫu database dùng socket riêng và database mới cho mỗi lượt."""

import importlib
from pathlib import Path
from uuid import uuid4

import pytest


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools/library"))
    return importlib.import_module("sample_runner")


def test_database_profile(runner):
    assert runner.case_tool("sqlalchemy") == "pytest"
    assert runner.DATABASE_PROFILES == {
        **{profile: "postgresql" for profile in ("sqlalchemy", "prisma", "typeorm", "drizzle")},
        "mysql": "mysql",
        "mongodb": "mongodb",
        "redis": "redis",
    }
    assert runner.PROFILES["sqlalchemy"]["psycopg-binary"] == "3.3.11"


@pytest.fixture
def docker(runner, monkeypatch):
    clients = []
    original = runner.Docker.__init__

    def track(client, install_id):
        original(client, install_id)
        clients.append(client)

    monkeypatch.setattr(runner.Docker, "__init__", track)
    client = runner.Docker("library-database-" + uuid4().hex)
    try:
        yield client
    finally:
        runner.cleanup(client)
    for owned in clients:
        assert owned.owned("container") == owned.owned("volume") == owned.owned("network") == ()


def test_python_database(runner, docker, tmp_path):
    body = """import os
import psycopg
import pytest
from sqlalchemy.ext.asyncio import create_async_engine

def test_sync():
    with psycopg.connect(os.environ['DATABASE_URL']) as c:
        assert c.execute('SHOW max_connections').fetchone() == ('30',)
        assert c.execute('SHOW fsync').fetchone() == ('off',)
        assert c.execute('SHOW listen_addresses').fetchone() == ('',)
        flags = c.execute("SELECT rolsuper, rolcreatedb, rolcreaterole FROM pg_roles "
                          "WHERE rolname=current_user")
        assert flags.fetchone() == (False, False, False)
        c.execute('CREATE TABLE example (value integer)')
        c.execute('INSERT INTO example VALUES (42)')
        assert c.execute('SELECT value FROM example').fetchone() == (42,)
        for sql in ["SELECT pg_read_file('PG_VERSION')", "COPY example TO PROGRAM 'true'"]:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with c.transaction(): c.execute(sql)
    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(os.environ['DATABASE_URL'].replace('sample@', 'postgres@'))

@pytest.fixture
def anyio_backend(): return 'asyncio'
@pytest.mark.anyio
async def test_async():
    engine = create_async_engine(os.environ['DATABASE_URL'].replace('postgresql://', 'postgresql+psycopg://'))
    from sqlalchemy import text
    async with engine.begin() as c:
        assert (await c.execute(text('SELECT 42'))).scalar() == 42
    await engine.dispose()
"""
    result = runner.execute(
        docker, tmp_path, "sqlalchemy", {"test_db.py": body}, "test_db.py", "pytest", None
    )
    assert result["accepted"], result["code"]


def run_python(runner, docker, tmp_path, body, **kwargs):
    return runner.execute(
        docker, tmp_path, "sqlalchemy", {"test_db.py": body}, "test_db.py", "pytest", None, **kwargs
    )


def test_reset_all_state(runner, docker, tmp_path):
    from contextlib import ExitStack

    first = """import os, psycopg

def test_dirty():
    c = psycopg.connect(os.environ['DATABASE_URL'], autocommit=True)
    c.execute('CREATE SCHEMA leftover')
    c.execute("ALTER ROLE sample SET search_path TO leftover")
    c.execute('CREATE TABLE leftover.value (n integer)')
    c.execute("SELECT pg_advisory_lock(42)")
    c.execute('BEGIN')
    c.execute('INSERT INTO leftover.value VALUES (1)')
"""
    second = """import os, psycopg

def test_clean():
    with psycopg.connect(os.environ['DATABASE_URL']) as c:
        assert c.execute("SELECT count(*) FROM pg_namespace WHERE nspname='leftover'").fetchone() == (0,)
        assert c.execute('SHOW search_path').fetchone() == ('"$user", public',)
        assert c.execute('SELECT pg_try_advisory_lock(42)').fetchone() == (True,)
        assert c.execute('SELECT pg_try_advisory_lock(99)').fetchone() == (True,)
        rows = c.execute("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()")
        assert rows.fetchone() == (1,)
"""
    with ExitStack() as resources:
        database = {}
        shared = resources.enter_context(runner.shared_tools(docker, tmp_path))
        for body in (first, second):
            result = run_python(
                runner, docker, tmp_path, body, resources=resources, database=database, shared=shared
            )
            assert result["accepted"], result["code"]
            if body == first:
                docker.run(
                    "exec",
                    "-d",
                    database["server"],
                    *runner.CONFIG["psql"],
                    "-c",
                    "SELECT pg_advisory_lock(99); SELECT pg_sleep(120)",
                )
                for _ in range(100):
                    observed = docker.run(
                        "exec",
                        database["server"],
                        "psql",
                        "-X",
                        "-U",
                        "postgres",
                        "-d",
                        "postgres",
                        "-Atc",
                        "SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND objid=99",
                    )
                    if observed.stdout.strip() == b"1":
                        break
                else:
                    pytest.fail("leftover connection not observed")


def test_lock_order(runner, docker, tmp_path):
    body = """import os, threading, psycopg

def test_lock():
    url = os.environ['DATABASE_URL']
    a = psycopg.connect(url, autocommit=True)
    b = psycopg.connect(url, autocommit=True)
    a.execute('CREATE TABLE value (n integer)')
    a.execute('INSERT INTO value VALUES (0)')
    a.execute('BEGIN')
    a.execute('UPDATE value SET n=1')
    order = ['a_locked']
    errors = []
    def contender():
        try:
            b.execute('UPDATE value SET n=n+1')
            order.append('b_committed')
        except BaseException as e: errors.append(type(e).__name__)
    thread = threading.Thread(target=contender)
    thread.start()
    for _ in range(10000):
        blocked = a.execute('SELECT pg_blocking_pids(%s)', (b.info.backend_pid,)).fetchone()[0]
        if a.info.backend_pid in blocked: break
    else: raise AssertionError('lock not observed')
    assert order == ['a_locked']
    order.append('a_commit')
    a.execute('COMMIT')
    thread.join(5)
    assert not thread.is_alive() and not errors
    assert order == ['a_locked', 'a_commit', 'b_committed']
    assert a.execute('SELECT n FROM value').fetchone() == (2,)
    a.close()
    b.close()
"""
    result = run_python(runner, docker, tmp_path, body)
    assert result["accepted"], result["code"]


@pytest.mark.parametrize(
    "setup,code",
    [("SELECT 1;", "passed"), ("SELECT missing_name;", "setup_failed"), ("\\echo x", "sample_config")],
)
def test_setup(runner, docker, tmp_path, setup, code):
    result = runner.execute(
        docker,
        tmp_path,
        "sqlalchemy",
        {"setup.sql": setup, "test_db.py": "def test_ok(): assert True"},
        "test_db.py",
        "pytest",
        None,
    )
    assert result["code"] == code
    assert result["accepted"] is (code == "passed")


def test_timeout_cleanup(runner, docker, tmp_path):
    result = run_python(runner, docker, tmp_path, "def test_loop():\n while True: pass", timeout=1)
    assert not result["accepted"] and result["code"] == "timeout"


def test_exception_cleanup(runner, docker, tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("injected")

    monkeypatch.setattr(runner.Sandbox, "run", broken)
    with pytest.raises(RuntimeError, match="injected"):
        run_python(runner, docker, tmp_path, "def test_ok(): assert True")


def test_dead_server_not_expected_failure(runner, docker, tmp_path, monkeypatch):
    from contextlib import ExitStack

    with ExitStack() as resources:
        database = {}
        first = run_python(
            runner, docker, tmp_path, "def test_ok(): assert True", resources=resources, database=database
        )
        assert first["accepted"]
        docker.run("stop", database["server"])
        result = runner.execute(
            docker,
            tmp_path,
            "sqlalchemy",
            {"test_db.py": "def test_expected(): assert False"},
            "test_db.py",
            "pytest",
            "test_db.py::test_expected",
            resources=resources,
            database=database,
        )
        assert not result["accepted"] and result["code"] == "database_failed"


def test_network_none(runner, docker, tmp_path, monkeypatch):
    original = runner.Docker.run
    observed = []

    def inspect(client, *args, **kwargs):
        out = original(client, *args, **kwargs)
        if args[0] == "start" and args[1].startswith(("library-pg-", "library-box-")):
            import json

            info = json.loads(original(client, "inspect", args[1]).stdout)[0]
            assert info["HostConfig"]["NetworkMode"] == "none"
            observed.append(args[1].split("-")[1])
            if args[1].startswith("library-pg-"):
                assert info["HostConfig"]["Memory"] == 512 * 1024**2
        return out

    monkeypatch.setattr(runner.Docker, "run", inspect)
    result = run_python(runner, docker, tmp_path, "def test_ok(): assert True")
    assert result["accepted"] and sorted(observed) == ["box", "pg"]


def test_database_pins(runner, monkeypatch):
    monkeypatch.setattr(runner.servers, "image_id", lambda *_: "sha256:" + "1" * 64)
    first = runner.database_facts(None, "sandbox", "config")
    monkeypatch.setattr(runner.servers, "image_id", lambda *_: "sha256:" + "2" * 64)
    assert runner.database_facts(None, "sandbox", "config")[0] != first[0]
    assert runner.database_facts(None, "sandbox", "config")[1] == first[1]


def test_checks_have_no_database(runner):
    for tool in ("ruff", "tsc", "eslint"):
        assert not runner.database_sample("sqlalchemy", tool)


def test_operation_error_is_metadata(runner, monkeypatch):
    def broken(*args, **kwargs):
        raise runner.DockerError("docker_failed")

    monkeypatch.setattr(runner, "runtime_import_tree", broken)
    with pytest.raises(runner.DockerError, match="docker_failed:import_tree"):
        runner.import_tree(None)


def test_node_database(runner, docker, tmp_path, monkeypatch):
    import json

    source = runner.LIBRARY_TOOLS
    metadata = source / "pg/package.json"
    if not metadata.is_file():
        pytest.skip("pg chưa có trong cây npm ngoại tuyến")
    monkeypatch.setattr(runner, "DATABASE_PROFILES", {"node": "postgresql"})
    monkeypatch.setitem(runner.PROFILES, "node", {"pg": json.loads(metadata.read_bytes())["version"]})
    body = """const {test}=require('node:test');
const assert=require('node:assert/strict');
const {Client}=require('pg');
test('database',async()=>{
 const c=new Client({connectionString:process.env.DATABASE_URL});
 await c.connect();
 try {
  await c.query('CREATE TABLE example (n integer)');
  await c.query('INSERT INTO example VALUES (42)');
  assert.equal((await c.query('SELECT n FROM example')).rows[0].n,42);
 } finally {await c.end();}
});
"""
    result = runner.execute(
        docker, tmp_path, "node", {"test-db.cjs": body}, "test-db.cjs", "node", None, tools=source
    )
    assert result["accepted"], result["code"]


@pytest.mark.parametrize("layer", ["authentication", "reset"])
def test_broken_layer_is_red(runner, docker, tmp_path, monkeypatch, layer):
    from contextlib import ExitStack

    if layer == "authentication":
        monkeypatch.setattr(runner.servers, "DATABASE_HBA", "local all all trust\n")
        body = """import os, psycopg, pytest

def test_denied():
    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(os.environ['DATABASE_URL'].replace('sample@', 'postgres@'))
"""
        result = run_python(runner, docker, tmp_path, body)
        assert not result["accepted"]
        assert result["code"] == "assertion_failed" and result["seen"]["failed"] == 1
    else:
        with ExitStack() as resources:
            database = {}
            first = run_python(
                runner,
                docker,
                tmp_path,
                "import os, psycopg\ndef test_dirty():\n"
                " with psycopg.connect(os.environ['DATABASE_URL'], autocommit=True) as c:\n"
                "  c.execute('CREATE SCHEMA leftover')",
                resources=resources,
                database=database,
            )
            assert first["accepted"]
            monkeypatch.setattr(runner, "reset_database", lambda *_: None)
            second = run_python(
                runner,
                docker,
                tmp_path,
                "import os, psycopg\ndef test_clean():\n"
                " with psycopg.connect(os.environ['DATABASE_URL']) as c:\n"
                "  rows=c.execute(\"SELECT count(*) FROM pg_namespace WHERE nspname='leftover'\")\n"
                "  assert rows.fetchone() == (0,)",
                resources=resources,
                database=database,
            )
            assert not second["accepted"]
            assert second["code"] == "assertion_failed" and second["seen"]["failed"] == 1


def test_server_stops_during_sample(runner, docker, tmp_path, monkeypatch):
    import threading
    from contextlib import ExitStack

    original = runner.Sandbox.run
    with ExitStack() as resources:
        database = {}
        first = run_python(
            runner, docker, tmp_path, "def test_ok(): assert True", resources=resources, database=database
        )
        assert first["accepted"]
        observed = threading.Event()
        errors = []

        def stop():
            try:
                for _ in range(1000):
                    out = docker.run(
                        "exec",
                        database["server"],
                        "psql",
                        "-X",
                        "-U",
                        "postgres",
                        "-d",
                        "postgres",
                        "-Atc",
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE application_name='sample-stop' AND wait_event='PgSleep'",
                    )
                    if out.stdout.strip() == b"1":
                        observed.set()
                        docker.run("stop", "-t", "0", database["server"])
                        return
                errors.append("not_observed")
            except runner.DockerError:
                errors.append("stop_failed")

        def run(box, argv, *args, **kwargs):
            if "/skills/python-harness.py" not in argv:
                return original(box, argv, *args, **kwargs)
            thread = threading.Thread(target=stop)
            thread.start()
            try:
                return original(box, argv, *args, **kwargs)
            finally:
                thread.join(40)
                assert not thread.is_alive()

        monkeypatch.setattr(runner.Sandbox, "run", run)
        result = run_python(
            runner,
            docker,
            tmp_path,
            "import os, psycopg\ndef test_stop():\n"
            " with psycopg.connect(os.environ['DATABASE_URL'], application_name='sample-stop') as c:\n"
            "  c.execute('SELECT pg_sleep(60)')",
            resources=resources,
            database=database,
        )
        assert observed.is_set() and not errors
        assert not result["accepted"] and result["code"] == "database_failed"


def test_parallel_runs_keep_their_resources(runner, docker, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack

    other = runner.Docker("library-parallel-" + uuid4().hex)
    body = """import os, psycopg
def test_ok():
 with psycopg.connect(os.environ['DATABASE_URL']) as c:
  c.execute('CREATE TABLE same_name (n integer)')
  assert c.execute('SELECT 42').fetchone() == (42,)
"""
    with ExitStack() as first, ExitStack() as second:
        databases = [{}, {}]

        def run(index):
            return run_python(
                runner,
                (docker, other)[index],
                tmp_path,
                body,
                resources=(first, second)[index],
                database=databases[index],
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run, (0, 1)))
        assert all(result["accepted"] for result in results)
        assert databases[0]["server"] != databases[1]["server"]
        first.close()
        runner.cleanup(docker)
        runner.database_ready(other, databases[1]["server"])
    runner.cleanup(other)


def test_alembic_files_and_ordered_setup(runner, docker, tmp_path):
    files = {
        "setup.sql": "CREATE TABLE legacy (value integer);",
        "setup/1.sql": "INSERT INTO legacy VALUES (42);",
        "alembic.ini": "[alembic]\nscript_location = %(here)s/migrations\n",
        "migrations/env.py": """import os
from alembic import context
from sqlalchemy import create_engine
engine = create_engine(os.environ['DATABASE_URL'].replace('postgresql://', 'postgresql+psycopg://'))
with engine.connect() as connection:
    context.configure(connection=connection)
    with context.begin_transaction(): context.run_migrations()
""",
        "migrations/versions/001.py": """from alembic import op
revision = '001'
down_revision = None
branch_labels = None
depends_on = None
def upgrade(): op.execute('ALTER TABLE legacy RENAME COLUMN value TO answer')
def downgrade(): op.execute('ALTER TABLE legacy RENAME COLUMN answer TO value')
""",
        "test_db.py": """import os, shutil, psycopg
from pathlib import Path
from alembic import command
from alembic.config import Config

def test_upgrade(tmp_path):
    shutil.copy('/workspace/alembic.ini', tmp_path / 'alembic.ini')
    shutil.copytree('/workspace/migrations', tmp_path / 'migrations')
    command.upgrade(Config(str(tmp_path / 'alembic.ini')), 'head')
    with psycopg.connect(os.environ['DATABASE_URL']) as c:
        assert c.execute('SELECT answer FROM legacy').fetchone() == (42,)
""",
    }
    result = runner.execute(docker, tmp_path, "sqlalchemy", files, "test_db.py", "pytest", None)
    assert result["accepted"], result["code"]


def test_node_protocol_database(runner, docker, tmp_path, monkeypatch):
    # Kiểm tra giao thức thật không cần tải pg vào môi trường ngoại tuyến.
    monkeypatch.setattr(runner, "DATABASE_PROFILES", {"node": "postgresql"})
    body = r"""const {test}=require('node:test');
const assert=require('node:assert/strict');
const net=require('node:net');
test('postgres protocol',async()=>{
 const url=new URL(process.env.DATABASE_URL);
 const values=await new Promise((resolve,reject)=>{
  const socket=net.createConnection(url.searchParams.get('host')+'/.s.PGSQL.5432');
  let input=Buffer.alloc(0), queried=false, rows=[];
  socket.on('error',reject);
  socket.on('end',()=>{if(!queried)reject(Error('closed'));});
  socket.on('connect',()=>{
   const fields=Buffer.from('user\0'+url.username+'\0database\0'+url.pathname.slice(1)+'\0\0');
   const header=Buffer.alloc(8);header.writeInt32BE(8+fields.length);header.writeInt32BE(196608,4);
   socket.write(Buffer.concat([header,fields]));
  });
  socket.on('data',data=>{
   input=Buffer.concat([input,data]);
   while(input.length>=5){
    const size=input.readInt32BE(1);
    if(input.length<1+size)return;
    const type=String.fromCharCode(input[0]), payload=input.subarray(5,size+1);
    input=input.subarray(size+1);
    if(type==='E'){socket.destroy();reject(Error('database_error'));return;}
    if(type==='R')assert.equal(payload.readInt32BE(0),0);
    if(type==='D'){
     assert.equal(payload.readInt16BE(0),1);
     rows.push(payload.subarray(6,6+payload.readInt32BE(2)).toString());
    }
    if(type==='Z'){
     if(queried){socket.end();resolve(rows);return;}
     queried=true;
     const sql=Buffer.from('CREATE TABLE protocol_sample(n integer);'+
      'INSERT INTO protocol_sample VALUES (42);SELECT n FROM protocol_sample;\0');
     const header=Buffer.alloc(5);header[0]=81;header.writeInt32BE(sql.length+4,1);
     socket.write(Buffer.concat([header,sql]));
    }
   }
  });
 });
 assert.deepEqual(values,['42']);
});
"""
    result = runner.execute(docker, tmp_path, "node", {"test-db.cjs": body}, "test-db.cjs", "node", None)
    assert result["accepted"], result["code"]


def test_sibling_setup_selection(runner, monkeypatch):
    from subprocess import CompletedProcess

    seen = []

    class Client:
        def run(self, *args, stdin, **kwargs):
            seen.append(stdin)
            return CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(runner.servers, "database_ready", lambda *_: None)
    runner.setup_database(
        Client(),
        "server",
        {
            "setup.sql": "SELECT 0;",
            "nested/setup.sql": "SELECT 1;",
            "nested/setup/1.sql": "SELECT 2;",
            "nested/unrelated.sql": "SELECT 3;",
        },
        "nested/test_db.py",
    )
    assert seen == [b"SELECT 1;", b"SELECT 2;"]


def test_static_check_does_not_start_server(runner, docker, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("database started for static check")

    monkeypatch.setattr(runner.servers, "server", forbidden)
    result = runner.execute(
        docker,
        tmp_path,
        "sqlalchemy",
        {"value.py": "def f(value=[]): pass"},
        "value.py",
        "ruff",
        "B006",
        check_id="python-check-mutable-default",
    )
    assert result["accepted"], result["code"]


def test_cli_failure_exposes_operation_only(runner, tmp_path, monkeypatch, capsys):
    import json
    import sys

    monkeypatch.setattr(sys, "argv", ["sample_runner", "case", "fastapi", "--library", str(tmp_path)])
    monkeypatch.setattr(
        runner,
        "run_library",
        lambda *_: [
            {"accepted": False, "samples": [{"accepted": False, "code": "docker_failed:import_tree"}]},
        ],
    )
    monkeypatch.setattr(runner, "cleanup", lambda *_: None)
    assert runner.main() == 1
    assert json.loads(capsys.readouterr().out) == [
        {"accepted": False, "samples": 1, "code": "docker_failed:import_tree"},
    ]


def test_image_probe_failure_names_operation(runner):
    class Broken:
        def run(self, *args, **kwargs):
            raise runner.DockerError("docker_failed")

        def owned(self, *args, **kwargs):
            return ()

    with pytest.raises(runner.DockerError, match="docker_failed:image_version"):
        runner.image_version(Broken(), "image")
