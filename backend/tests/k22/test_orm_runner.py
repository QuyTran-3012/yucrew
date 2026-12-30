"""Mẫu TypeORM và Drizzle chạy trên PostgreSQL thật."""

import importlib
from pathlib import Path
from uuid import uuid4

import pytest

from aegisflow.library import configuration


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools/library"))
    return importlib.import_module("sample_runner")


@pytest.fixture
def docker(runner):
    client = runner.Docker("library-orm-" + uuid4().hex)
    try:
        yield client
    finally:
        runner.cleanup(client)


TYPEORM = {
    "src/member.ts": """import 'reflect-metadata';
import { Column, DataSource, Entity, PrimaryGeneratedColumn } from 'typeorm';
@Entity('members')
export class Member {
  @PrimaryGeneratedColumn() id!: number;
  @Column({ type: 'text', unique: true }) name!: string;
}
export const open = () =>
  new DataSource({ type: 'postgres', url: process.env.DATABASE_URL, entities: [Member] }).initialize();
""",
    "sample.test.mjs": """import { test } from 'node:test';
import assert from 'node:assert/strict';
import { Member, open } from './src/member.ts';
test('unique name', async () => {
  const source = await open();
  try {
    const members = source.getRepository(Member);
    await members.insert({ name: 'Lan' });
    await assert.rejects(members.insert({ name: 'Lan' }), (e) => e.driverError.code === '23505');
    assert.equal(await members.count(), COUNT);
  } finally { await source.destroy(); }
});
""",
}
DRIZZLE = {
    "src/member.ts": """import { drizzle } from 'drizzle-orm/node-postgres';
import { pgTable, serial, text } from 'drizzle-orm/pg-core';
import pg from 'pg';
export const members = pgTable('members', { id: serial().primaryKey(), name: text().notNull().unique() });
export const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL, max: 2 });
export const db = drizzle({ client: pool });
""",
    "sample.test.mjs": """import { test } from 'node:test';
import assert from 'node:assert/strict';
import { db, members, pool } from './src/member.ts';
test('unique name', async () => {
  try {
    await db.insert(members).values({ name: 'Lan' });
    await assert.rejects(db.insert(members).values({ name: 'Lan' }), (e) => e.cause.code === '23505');
    assert.equal((await db.select().from(members)).length, COUNT);
  } finally { await pool.end(); }
});
""",
}
TABLE = "CREATE TABLE members (id SERIAL PRIMARY KEY, name TEXT NOT NULL UNIQUE);"


def run(runner, docker, tmp_path, profile, files, target="sample.test.mjs", tool="node", expected=None):
    if not runner.profile_tools(profile, None).is_dir():
        pytest.skip("Cây công cụ ngoại tuyến chưa có")
    result = runner.execute(docker, tmp_path, profile, files, target, tool, expected)
    return result["accepted"], result["code"]


@pytest.mark.parametrize("profile,files", [("typeorm", TYPEORM), ("drizzle", DRIZZLE)])
@pytest.mark.parametrize("count,outcome", [("1", (True, "passed")), ("2", (False, "assertion_failed"))])
def test_reads_and_writes(runner, docker, tmp_path, profile, files, count, outcome):
    sample = {name: text.replace("COUNT", count) for name, text in files.items()}
    assert run(runner, docker, tmp_path, profile, sample | {"setup.sql": TABLE}) == outcome


@pytest.mark.parametrize("profile,files", [("typeorm", TYPEORM), ("drizzle", DRIZZLE)])
def test_types_are_checked(runner, docker, tmp_path, profile, files):
    source = files["src/member.ts"]
    for name, text, expected in (
        ("good", source, None),
        ("bad", source + "export const x: number = 'a';", "TS2322"),
    ):
        (tmp_path / name).mkdir()
        assert run(
            runner,
            docker,
            tmp_path / name,
            profile,
            {"src/member.ts": text},
            "src/member.ts",
            "tsc",
            expected,
        ) == (True, "matched")


@pytest.mark.parametrize(
    "profile,bad,good",
    [
        ("typeorm", "export const o = { synchronize: true };", "export const o = { synchronize: false };"),
        (
            "drizzle",
            "export const f = async (db, t) => { await db.delete(t); };",
            "export const f = async (db, t, c) => { await db.delete(t).where(c); };",
        ),
        (
            "drizzle",
            "export const f = async (db, t) => { await db.update(t).set({ a: 1 }); };",
            "export const f = async (db, t, c) => { await db.update(t).set({ a: 1 }).where(c); };",
        ),
    ],
)
def test_checks_report_their_fault(runner, docker, tmp_path, profile, bad, good):
    for name, text, expected in (("bad", bad, "no-restricted-syntax"), ("good", good, None)):
        (tmp_path / name).mkdir()
        files = {"sample.ts": text}
        assert run(runner, docker, tmp_path / name, profile, files, "sample.ts", "eslint", expected) == (
            True,
            "matched",
        )


def test_checks_with_one_eslint_rule_keep_all_their_options():
    selectors = [
        option["selector"]
        for rules in configuration.RULES.values()
        for option in rules.get("no-restricted-syntax", ["error"])[1:]
    ]
    merged = configuration.sample_rules()["no-restricted-syntax"]
    assert isinstance(merged, list)
    assert [option["selector"] for option in merged[1:]] == selectors and len(selectors) == 7
