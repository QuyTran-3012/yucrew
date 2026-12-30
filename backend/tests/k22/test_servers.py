"""Máy chủ thật, cách ly socket và kiểm tra chống xanh giả."""

import importlib
import json
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

import pytest


@pytest.fixture(scope="module")
def tool_cache(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools/library"))
        module = importlib.import_module("sample_runner")
        client = module.Docker("library-server-tools-" + uuid4().hex)
        with module.shared_tools(client, tmp_path_factory.mktemp("server-tools")) as shared:
            yield shared
        assert client.owned("container") == client.owned("volume") == ()


@pytest.fixture
def runner(monkeypatch, tool_cache):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools/library"))
    module = importlib.import_module("sample_runner")
    original = module.execute

    def execute(*args, **kwargs):
        kwargs.setdefault("shared", tool_cache)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "execute", execute)
    return module


@pytest.mark.parametrize(
    "profile,package,version",
    [
        ("mysql", "mysql2", "3.27.0"),
        ("mongodb", "mongodb", "7.10.1"),
        ("redis", "redis", "6.4.0"),
    ],
)
def test_profiles(runner, profile, package, version):
    assert profile in runner.DATABASE_PROFILES
    assert runner.DATABASE_PROFILES[profile] == profile
    assert runner.PROFILES[profile][package] == version
    assert runner.case_tool(profile) == "node"
    assert runner.profile_tools(profile, None) == runner.SAMPLE_TOOLS / "servers/node_modules"


@pytest.fixture(params=["mysql", "mongodb", "redis"])
def server(request, runner, monkeypatch):
    clients = []
    original_init = runner.Docker.__init__

    def track(client, install_id):
        original_init(client, install_id)
        clients.append(client)

    monkeypatch.setattr(runner.Docker, "__init__", track)
    profile = request.param
    tags = {
        "mysql": "mysql:8.4",
        "mongodb": "mongo:8",
        "redis": "redis:8-bookworm",
        "postgresql": "postgres:17",
    }
    client = runner.Docker("library-servers-" + uuid4().hex)
    if runner.PROFILES[profile] and not runner.profile_tools(profile, None).is_dir():
        pytest.skip("Cây công cụ servers ngoại tuyến chưa có")
    image = client.run("image", "inspect", tags[profile], check=False)
    if image.returncode:
        pytest.skip("Image máy chủ ngoại tuyến chưa có: " + tags[profile])
    try:
        yield profile, client
    finally:
        runner.cleanup(client)
    for owned in clients:
        assert owned.owned("container") == owned.owned("volume") == ()


def run(runner, server, tmp_path, body, **kwargs):
    profile, client = server
    return runner.execute(
        client,
        tmp_path,
        profile,
        {"sample.test.mjs": body},
        "sample.test.mjs",
        "node",
        kwargs.pop("expected", None),
        **kwargs,
    )


OPEN = {
    "mysql": (
        "import mysql from 'mysql2/promise'; "
        "const c = await mysql.createConnection(process.env.DATABASE_URL);"
    ),
    "mongodb": (
        "import {MongoClient} from 'mongodb'; "
        "const c = await new MongoClient(process.env.DATABASE_URL).connect(); const db=c.db();"
    ),
    "redis": (
        "import {createClient} from 'redis'; const c = await createClient({"
        "url:process.env.DATABASE_URL,socket:{reconnectStrategy:false}}).on('error',()=>{}).connect();"
    ),
}
CLOSE = {"mysql": "await c.end();", "mongodb": "await c.close();", "redis": "await c.quit();"}


def sample(profile, body):
    return (
        "import {test} from 'node:test'; import assert from 'node:assert/strict';\n"
        + OPEN[profile]
        + "\ntest('server', async()=>{try {"
        + body
        + "} finally {"
        + CLOSE[profile]
        + "}});"
    )


BEHAVIOR = {
    "mysql": """const fs=await import('node:fs');
assert.throws(()=>fs.writeFileSync('/run/library-db/leftover','1'),e=>e.code==='EROFS');
await c.query('CREATE TABLE value(n INT PRIMARY KEY)');
await c.query('INSERT INTO value VALUES (42)');
assert.equal((await c.query('SELECT n FROM value'))[0][0].n,42);
const b=await mysql.createConnection(process.env.DATABASE_URL);
try { await c.beginTransaction(); await c.query('SELECT * FROM value FOR UPDATE');
await assert.rejects(b.query('SELECT * FROM value FOR UPDATE NOWAIT'),e=>e.code==='ER_LOCK_NOWAIT');
await c.rollback(); } finally { await b.end(); }
await assert.rejects(mysql.createConnection(process.env.DATABASE_URL.replace('sample@','root@')));
assert.equal((await c.query("SELECT LOAD_FILE('/etc/passwd') AS content"))[0][0].content,null);
await assert.rejects(c.query('CREATE DATABASE forbidden'));
await assert.rejects(c.query('SELECT * FROM mysql.user'));
await assert.rejects(c.query('SET PERSIST max_connections=31'));
""",
    "mongodb": """await db.createCollection('values');
const session=c.startSession();
try { session.startTransaction(); await db.collection('values').insertOne({n:42},{session});
await session.abortTransaction(); } finally { await session.endSession(); }
assert.equal(await db.collection('values').countDocuments(),0);
await c.db('other').collection('values').insertOne({n:42});
""",
    "redis": """assert.equal(await c.set('value','42',{NX:true,EX:60}),'OK');
assert.equal(await c.set('value','43',{NX:true,EX:60}),null);
assert.equal(await c.get('value'),'42');
assert.ok(await c.ttl('value')>0);
await c.configSet('maxmemory-policy','allkeys-lru');
await c.eval("redis.call('SET', KEYS[1], '42'); return 1",{keys:['script-value']});
""",
}
CLEAN = {
    "mysql": """assert.equal((await c.query("SHOW TABLES"))[0].length,0);
assert.equal((await c.query('SELECT @@max_connections AS n'))[0][0].n,30);""",
    "mongodb": "assert.equal(await c.db('other').collection('values').countDocuments(),0);",
    "redis": """assert.equal(await c.get('script-value'),null);
assert.equal((await c.configGet('maxmemory-policy'))['maxmemory-policy'],'noeviction');
const {createHash}=await import('node:crypto');
const sha=createHash('sha1').update("redis.call('SET', KEYS[1], '42'); return 1").digest('hex');
assert.deepEqual(await c.scriptExists(sha),[0]);""",
}


def test_behavior_and_reset(runner, server, tmp_path):
    profile, client = server
    with ExitStack() as resources:
        database = {}
        for body in (BEHAVIOR[profile], CLEAN[profile]):
            result = run(
                runner, server, tmp_path, sample(profile, body), resources=resources, database=database
            )
            assert result["accepted"], result["code"]
    assert client.owned("container") == client.owned("volume") == ()


def test_network_and_limits(runner, server, tmp_path, monkeypatch):
    profile, client = server
    original = client.run
    seen = []

    def inspect(*args, **kwargs):
        out = original(*args, **kwargs)
        if args[0] == "start" and args[1].startswith(("library-db-", "library-box-")):
            info = json.loads(original("inspect", args[1]).stdout)[0]
            host = info["HostConfig"]
            assert host["NetworkMode"] == "none" and host["ReadonlyRootfs"]
            assert host["PidsLimit"] == 256
            assert "ALL" in host["CapDrop"]
            assert "no-new-privileges" in host["SecurityOpt"]
            if args[1].startswith("library-db-"):
                assert host["CapAdd"] in (None, [])
                assert host["Memory"] == {"mysql": 1024, "mongodb": 768, "redis": 128}[profile] * 1024**2
                assert (
                    info["Config"]["User"]
                    == {"mysql": "mysql", "mongodb": "mongodb", "redis": "redis"}[profile]
                )
            else:
                socket_modes = tuple(m["RW"] for m in info["Mounts"] if m["Destination"] == "/run/library-db")
                assert socket_modes == (False,)
                assert not any(m["Destination"] == "/run/library" for m in info["Mounts"])
            seen.append(args[1].startswith("library-db-"))
        return out

    monkeypatch.setattr(client, "run", inspect)
    result = run(runner, server, tmp_path, sample(profile, "assert.ok(true);"))
    assert result["accepted"], result["code"]
    assert sorted(seen) == [False, True]


def test_dead_server_cannot_match_failure(runner, server, tmp_path, monkeypatch):
    import threading

    profile, client = server
    original = runner.Sandbox.run
    docker_run = client.run
    names = []
    stopped = threading.Event()
    errors = []

    def capture(*args, **kwargs):
        out = docker_run(*args, **kwargs)
        if args[0] == "start" and args[1].startswith("library-db-"):
            names.append(args[1])
        return out

    def stop(box):
        try:
            for _ in range(200):
                found = client.run(
                    "exec", box.container, "test", "-e", "/tmp/library-sample-started", check=False
                )
                if not found.returncode:
                    client.run("stop", "-t", "0", names[0])
                    stopped.set()
                    return
            errors.append("sample_not_started")
        except runner.DockerError:
            errors.append("stop_failed")

    def execute(box, argv, *args, **kwargs):
        thread = threading.Thread(target=stop, args=(box,))
        thread.start()
        try:
            return original(box, argv, *args, **kwargs)
        finally:
            thread.join(30)
            assert not thread.is_alive()

    monkeypatch.setattr(client, "run", capture)
    monkeypatch.setattr(runner.Sandbox, "run", execute)
    body = sample(
        profile,
        "await import('node:fs').then(fs=>fs.writeFileSync('/tmp/library-sample-started','1'));"
        "await new Promise(resolve=>setTimeout(resolve,3000));assert.equal(1,2);",
    )
    result = run(runner, server, tmp_path, body, expected="server")
    assert stopped.is_set() and not errors
    assert not result["accepted"] and result["code"] == "database_failed"
    assert result["output"] is None and result["seen"] is None


def test_exception_cleanup(runner, server, tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("injected")

    monkeypatch.setattr(runner.Sandbox, "run", broken)
    with pytest.raises(RuntimeError, match="injected"):
        run(runner, server, tmp_path, sample(server[0], "assert.ok(true);"))
    assert server[1].owned("container") == server[1].owned("volume") == ()


@pytest.mark.parametrize("profile", ["mongodb", "redis"])
def test_setup_is_rejected(runner, tmp_path, profile):
    with pytest.raises(runner.Rejected, match="sample_config"):
        runner.execute(
            None,
            tmp_path,
            profile,
            {"setup.sql": "SELECT 1;", "sample.test.mjs": ""},
            "sample.test.mjs",
            "node",
            None,
        )


@pytest.mark.parametrize("server", ["redis"], indirect=True)
def test_full_server_cannot_match_failure(runner, server, tmp_path):
    body = sample("redis", "await c.configSet('maxmemory','1'); assert.equal(1,2);")
    result = run(runner, server, tmp_path, body, expected="server")
    assert not result["accepted"] and result["code"] == "database_failed"
    assert result["seen"] is None and result["output"] is None


@pytest.mark.parametrize("server", ["mysql"], indirect=True)
def test_mysql_kills_leftover_session(runner, server, tmp_path):
    _, client = server
    with ExitStack() as resources:
        database = {}
        result = run(
            runner,
            server,
            tmp_path,
            sample("mysql", BEHAVIOR["mysql"]),
            resources=resources,
            database=database,
        )
        assert result["accepted"], result["code"]
        name = database["server"]
        client.run(
            "exec",
            "-d",
            name,
            *runner.servers.KINDS["mysql"].setup,
            "-e",
            "SELECT GET_LOCK('leftover',0); SELECT SLEEP(120)",
        )
        for _ in range(100):
            observed = runner.servers._query(
                client,
                name,
                "mysql",
                "SELECT COUNT(*) FROM information_schema.PROCESSLIST "
                "WHERE USER='sample' AND INFO='SELECT SLEEP(120)'",
            )
            if observed.stdout.strip() == b"1":
                break
        else:
            pytest.fail("Không thấy kết nối còn mở")
        body = (
            CLEAN["mysql"]
            + "assert.equal((await c.query(\"SELECT IS_FREE_LOCK('leftover') AS n\"))[0][0].n,1);"
        )
        result = run(runner, server, tmp_path, sample("mysql", body), resources=resources, database=database)
        assert result["accepted"], result["code"]


@pytest.mark.parametrize("server", ["mysql"], indirect=True)
@pytest.mark.parametrize("layer", ["permissions", "reset"])
def test_broken_layer_turns_oracle_red(runner, server, tmp_path, monkeypatch, layer):
    with ExitStack() as resources:
        database = {}
        if layer == "permissions":
            spec = runner.servers.KINDS["mysql"]
            monkeypatch.setitem(
                runner.servers.KINDS,
                "mysql",
                spec.model_copy(
                    update={"reset": spec.reset[:-1] + ("GRANT ALL ON *.* TO 'sample'@'localhost'",)}
                ),
            )
            body = "await assert.rejects(c.query('CREATE DATABASE forbidden'));"
        else:
            result = run(
                runner,
                server,
                tmp_path,
                sample("mysql", "await c.query('CREATE TABLE leftover(n INT)');"),
                resources=resources,
                database=database,
            )
            assert result["accepted"], result["code"]
            monkeypatch.setattr(runner, "reset_database", lambda *_: None)
            body = CLEAN["mysql"]
        result = run(runner, server, tmp_path, sample("mysql", body), resources=resources, database=database)
        assert not result["accepted"] and result["code"] == "assertion_failed"
        assert result["seen"]["failed"] == 1


@pytest.mark.parametrize("server", ["mysql"], indirect=True)
@pytest.mark.parametrize(
    "setup,code", [("SELECT 1;", "passed"), ("SELECT missing; CREATE TABLE late(n INT);", "setup_failed")]
)
def test_mysql_setup(runner, server, tmp_path, setup, code):
    with ExitStack() as resources:
        database = {}
        result = runner.execute(
            server[1],
            tmp_path,
            "mysql",
            {"setup.sql": setup, "sample.test.mjs": sample("mysql", "assert.ok(true);")},
            "sample.test.mjs",
            "node",
            None,
            resources=resources,
            database=database,
        )
        assert result["code"] == code and result["accepted"] is (code == "passed")
        late = runner.servers._query(
            server[1],
            database["server"],
            "mysql",
            "SELECT COUNT(*) FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA='aegisflow_test' AND TABLE_NAME='late'",
        )
        assert late.returncode == 0 and late.stdout.strip() == b"0"


@pytest.mark.parametrize("kind", ["mysql", "mongodb", "postgresql"])
def test_full_data_volume_is_not_ready(runner, kind):
    from subprocess import CompletedProcess

    class Client:
        def run(self, *args, **kwargs):
            output = b"true false\n" if args[0] == "inspect" else b"1\n"
            if "df" in args:
                output = (
                    b"Filesystem 1024-blocks Used Available Capacity Mounted\ntmpfs 1024 1024 0 100% /data\n"
                )
            return CompletedProcess(args, 0, output, b"")

    with pytest.raises(runner.Rejected, match="database_failed"):
        runner.servers.database_ready(Client(), "server", kind)


@pytest.mark.parametrize("kind", ["mysql", "mongodb", "redis", "postgresql"])
def test_facts_pin_every_server_field(runner, monkeypatch, kind):
    spec = runner.servers.KINDS[kind]
    first = runner.database_facts(None, "box", "config", "image", kind)
    assert runner.database_facts(None, "box", "config", "other", kind)[0] != first[0]
    fixed = runner.run_config_digest("node", None)
    for field, value in (
        ("arguments", spec.arguments + ("changed",)),
        ("url", spec.url + "changed"),
        ("memory_mb", spec.memory_mb + 1),
        ("reuse", not spec.reuse),
        ("ready", ("changed",)),
        ("tmpfs", ("changed",)),
        ("user", "changed"),
    ):
        monkeypatch.setitem(runner.servers.KINDS, kind, spec.model_copy(update={field: value}))
        assert runner.database_facts(None, "box", "config", "image", kind)[1] != first[1]
        assert runner.run_config_digest("node", None) == fixed
    monkeypatch.setitem(runner.servers.KINDS, kind, spec)


def test_never_ready_cleans_up(runner, server, tmp_path, monkeypatch):
    from types import SimpleNamespace

    profile, client = server
    spec = runner.servers.KINDS[profile]
    monkeypatch.setitem(runner.servers.KINDS, profile, spec.model_copy(update={"ready": ("false",)}))
    ticks = iter((0, 0, 0, 31))
    monkeypatch.setattr(
        runner.servers, "time", SimpleNamespace(monotonic=lambda: next(ticks, 31), sleep=lambda _: None)
    )
    result = run(runner, server, tmp_path, sample(profile, "assert.equal(1,2);"), expected="server")
    assert not result["accepted"] and result["code"] == "database_not_ready"
    assert result["output"] is None and result["seen"] is None
    assert client.owned("container") == client.owned("volume") == ()


def test_postgresql_pins_include_server(runner, tmp_path, monkeypatch):
    prove = importlib.import_module("prove")
    (tmp_path / "stack.yaml").write_text(json.dumps({"sample_profile": "postgresql"}))
    monkeypatch.setattr(prove, "tools_digest", lambda *_: "tools")
    monkeypatch.setattr(runner, "image_id", lambda *_: "sha256:box")
    monkeypatch.setattr(runner, "database_facts", lambda *a, **kw: ("server-image", "server-config"))
    pins = prove.current_pins(None, tmp_path, "check", {"tool": "postgresql", "argv": ["psql"]}, None)
    assert pins == {"tool_digest": "tools", "image_digest": "server-image", "config_digest": "server-config"}


@pytest.mark.parametrize("server", ["postgresql"], indirect=True)
def test_psql_setup_death_is_database_failed(runner, server, tmp_path, monkeypatch):
    client = server[1]
    original = client.run
    stopped = []

    def stop(*args, **kwargs):
        if args[:2] == ("exec", "-i") and kwargs.get("stdin") == b"SELECT 1;":
            original("stop", "-t", "0", args[2])
            stopped.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(client, "run", stop)
    with pytest.raises(runner.Rejected, match="database_failed"):
        runner.execute(
            client,
            tmp_path,
            "postgresql",
            {"setup.sql": "SELECT 1;", "sample.sql": "SELECT 1/0;"},
            "sample.sql",
            "psql",
            "22012",
        )
    assert stopped == [True]


@pytest.mark.parametrize("server", ["mysql"], indirect=True)
def test_mysql_setup_cannot_run_client_commands(runner, server, tmp_path):
    client = server[1]
    with ExitStack() as resources:
        database = {}
        result = runner.execute(
            client,
            tmp_path,
            "mysql",
            {
                "setup.sql": "system touch /tmp/library-client-command\nSELECT 1;",
                "sample.test.mjs": sample("mysql", "assert.ok(true);"),
            },
            "sample.test.mjs",
            "node",
            None,
            resources=resources,
            database=database,
        )
        assert not result["accepted"] and result["code"] == "setup_failed"
        marker = client.run(
            "exec", database["server"], "test", "-e", "/tmp/library-client-command", check=False
        )
        assert marker.returncode == 1


@pytest.mark.parametrize("stays", [False, True])
def test_mysql_session_that_ends_by_itself_is_not_a_failure(runner, monkeypatch, stays):
    from subprocess import CompletedProcess
    from types import SimpleNamespace

    listed = []

    def query(docker, server, kind, sql):
        if sql.startswith("KILL"):
            return CompletedProcess(sql, 1, b"", b"")
        listed.append(sql)
        return CompletedProcess(sql, 0, b"7\n" if stays or len(listed) == 1 else b"", b"")

    monkeypatch.setattr(runner.servers, "_query", query)
    monkeypatch.setattr(runner.servers, "time", SimpleNamespace(sleep=lambda _: None))
    if stays:
        with pytest.raises(runner.Rejected, match="database_failed"):
            runner.servers._end_mysql_sessions(None, "server")
    else:
        runner.servers._end_mysql_sessions(None, "server")
        assert len(listed) == 2
