"""Cấu hình chạy mẫu Prisma."""

import importlib
from pathlib import Path

import pytest


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools/library"))
    return importlib.import_module("sample_runner")


def test_prisma_profile_and_mode(runner):
    assert runner.PROFILES["prisma"]["prisma"] == "7.10.1"
    assert runner.database_sample("prisma", "node")
    assert not runner.database_sample("prisma", "tsc")
    assert runner.sample_mode("prisma", "node", {"prisma/schema.prisma": ""}, "test.ts")


@pytest.fixture
def docker(runner):
    from uuid import uuid4

    client = runner.Docker("library-prisma-" + uuid4().hex)
    try:
        yield client
    finally:
        runner.cleanup(client)


SCHEMA = """generator client {
  provider = "prisma-client"
  output = "../generated"
}
datasource db {
  provider = "postgresql"
}
model Item {
  id Int @id @default(autoincrement())
  name String @unique
}
"""


def run_prisma(runner, docker, tmp_path, body, schema=SCHEMA, **kwargs):
    if not runner.profile_tools("prisma", None).is_dir():
        pytest.skip("Cây công cụ Prisma ngoại tuyến chưa có")
    return runner.execute(
        docker,
        tmp_path,
        "prisma",
        {
            "prisma/schema.prisma": schema,
            "setup.sql": 'CREATE TABLE "Item" (id SERIAL PRIMARY KEY, name TEXT UNIQUE NOT NULL);',
            "sample.test.ts": body,
        },
        "sample.test.ts",
        "node",
        None,
        **kwargs,
    )


def test_generated_client(runner, docker, tmp_path):
    body = """import { test } from 'node:test';
import assert from 'node:assert/strict';
import { PrismaPg } from '@prisma/adapter-pg';
import { PrismaClient } from './generated/client.ts';
test('client', async () => {
 const db = new PrismaClient({adapter: new PrismaPg({connectionString: process.env.DATABASE_URL})});
 try {
  await db.item.create({data:{name:'one'}});
  assert.equal((await db.item.findMany()).length, 1);
  await assert.rejects(db.item.create({data:{name:'one'}}), e => e.code === 'P2002');
 } finally { await db.$disconnect(); }
});
"""
    result = run_prisma(runner, docker, tmp_path, body)
    assert result["accepted"], result["code"]


@pytest.mark.parametrize("expected", [None, "sample.test.ts::red"])
def test_broken_schema(runner, docker, tmp_path, expected):
    if not runner.profile_tools("prisma", None).is_dir():
        pytest.skip("Cây công cụ Prisma ngoại tuyến chưa có")
    result = runner.execute(
        docker,
        tmp_path,
        "prisma",
        {"prisma/schema.prisma": "broken", "sample.test.ts": ""},
        "sample.test.ts",
        "node",
        expected,
    )
    assert not result["accepted"] and result["code"] == "generate_failed"


def test_modes_and_digests(runner, tmp_path):
    assert runner.sample_mode("prisma", "node", {}, "x.ts") is None
    assert runner.sample_mode("prisma", "tsc", {"prisma/schema.prisma": ""}, "x.ts") is None
    mode = runner.sample_mode("prisma", "node", {"prisma/schema.prisma": ""}, "x.ts")
    assert mode is not None and mode.name == "prisma" and not mode.browser
    assert runner.run_config_digest("node", mode) != runner.run_config_digest("node", None)
    for name in ("package.json", "prisma.config.ts"):
        with pytest.raises(runner.Rejected, match="sample_config"):
            runner.build_tree(tmp_path, {name: ""})


def test_isolation(runner, docker, tmp_path):
    body = r"""import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import net from 'node:net';
test('isolation', async () => {
 assert.throws(() => fs.writeFileSync('/build/app/node_modules/forbidden', 'x'));
 assert.throws(() => fs.readdirSync('/build/private'));
 assert.throws(() => fs.writeFileSync('/build/private/forged.json', '{}'));
 await new Promise(resolve => {
  const s = net.connect(80, '192.0.2.1');
  s.on('error', resolve);
  s.on('connect', () => { s.destroy(); assert.fail('network'); });
 });
});
"""
    result = run_prisma(runner, docker, tmp_path, body)
    assert result["accepted"], result["code"]


def test_two_migrations(runner, docker, tmp_path):
    if not runner.profile_tools("prisma", None).is_dir():
        pytest.skip("Cây công cụ Prisma ngoại tuyến chưa có")
    body = """import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { spawnSync } from 'node:child_process';
import pg from 'pg';
test('migrations', async () => {
 const migrate = () => spawnSync(process.execPath,
  ['node_modules/prisma/build/index.js', 'migrate', 'deploy'],
  {encoding:'utf8'});
 assert.equal(migrate().status, 0);
 const db = new pg.Client({connectionString:process.env.DATABASE_URL});
 await db.connect();
 try {
  await db.query("INSERT INTO \\"Item\\" (name) VALUES ('first')");
  fs.mkdirSync('prisma/migrations/002');
  fs.writeFileSync('prisma/migrations/002/migration.sql',
   'ALTER TABLE "Item" ADD COLUMN n INTEGER DEFAULT 42;');
  assert.equal(migrate().status, 0);
  assert.equal((await db.query('SELECT n FROM "Item"')).rows[0].n, 42);
 } finally { await db.end(); }
});
"""
    result = runner.execute(
        docker,
        tmp_path,
        "prisma",
        {
            "prisma/schema.prisma": SCHEMA,
            "prisma/migrations/migration_lock.toml": 'provider = "postgresql"',
            "prisma/migrations/001/migration.sql": (
                'CREATE TABLE "Item" (id SERIAL PRIMARY KEY, name TEXT UNIQUE NOT NULL);'
            ),
            "sample.test.ts": body,
        },
        "sample.test.ts",
        "node",
        None,
    )
    assert result["accepted"], result["code"]


def test_tool_digest_independent_of_path(runner, tmp_path):
    import shutil

    source = runner.profile_tools("prisma", None)
    if not source.is_dir():
        pytest.skip("Cây công cụ Prisma ngoại tuyến chưa có")
    left, right = tmp_path / "left", tmp_path / "right"
    shutil.copytree(source, left, symlinks=True)
    shutil.copytree(source, right, symlinks=True)
    first = runner.copy_tools(left, tmp_path / "out-one", runner.PROFILES["prisma"])
    second = runner.copy_tools(right, tmp_path / "out-two", runner.PROFILES["prisma"])
    assert first == second


def test_database_is_reset(runner, docker, tmp_path):
    from contextlib import ExitStack

    if not runner.profile_tools("prisma", None).is_dir():
        pytest.skip("Cây công cụ Prisma ngoại tuyến chưa có")
    first = """import {test} from 'node:test';
import pg from 'pg';
test('dirty',async()=>{
 const c=new pg.Client({connectionString:process.env.DATABASE_URL});await c.connect();
 try{await c.query('CREATE TABLE leftover(n integer)')}finally{await c.end()}});
"""
    second = """import {test} from 'node:test';
import assert from 'node:assert/strict';
import pg from 'pg';
test('clean',async()=>{
 const c=new pg.Client({connectionString:process.env.DATABASE_URL});await c.connect();
 try{assert.equal((await c.query("SELECT to_regclass('public.leftover') AS name")).rows[0].name,null)}
 finally{await c.end()}});
"""
    with ExitStack() as resources:
        shared = resources.enter_context(runner.shared_tools(docker, tmp_path))
        database = {}
        for body in (first, second):
            result = run_prisma(
                runner, docker, tmp_path, body, resources=resources, shared=shared, database=database
            )
            assert result["accepted"], result["code"]


def test_broken_assertion_layer_is_red(runner, docker, tmp_path):
    result = run_prisma(
        runner,
        docker,
        tmp_path,
        "import {test} from 'node:test'; import assert from 'node:assert/strict'; "
        "test('red',()=>assert.equal(1,2));",
    )
    assert not result["accepted"] and result["code"] == "assertion_failed"


def test_broken_authentication_is_red(runner, docker, tmp_path, monkeypatch):
    monkeypatch.setattr(runner.servers, "DATABASE_HBA", "local all all trust\n")
    body = """import {test} from 'node:test';
import assert from 'node:assert/strict';
import pg from 'pg';
test('denied', async () => {
 const c = new pg.Client({connectionString:process.env.DATABASE_URL.replace('sample@','postgres@')});
 try { await assert.rejects(c.connect()); } finally { await c.end(); }
});
"""
    result = run_prisma(runner, docker, tmp_path, body)
    assert not result["accepted"] and result["code"] == "assertion_failed"
