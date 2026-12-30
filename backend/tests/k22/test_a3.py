"""Chứng minh mẫu bằng công cụ ghim và oracle tách quyền."""

import importlib.util
import json
from pathlib import Path
from uuid import uuid4

import pytest

_PATH = Path(__file__).resolve().parents[3] / "tools/library/sample_runner.py"


def runner():
    spec = importlib.util.spec_from_file_location("library_sample_runner", _PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("name", ["../x", "/x", "a//b", "a/./b", "a\\b", "x\n", ".env"])
def test_refused_paths(tmp_path, name):
    m = runner()
    with pytest.raises(m.Rejected, match="sample_path"):
        m.build_tree(tmp_path, {name: "data"})


@pytest.mark.parametrize(
    "name", ["eslint.config.mjs", ".eslintrc", "tsconfig.json", ".npmrc", "node_modules/x"]
)
def test_sample_configuration(tmp_path, name):
    m = runner()
    with pytest.raises(m.Rejected, match="sample_config"):
        m.build_tree(tmp_path, {name: "data"})


def test_symlink_and_tree(tmp_path):
    m = runner()
    source = tmp_path / "source"
    source.mkdir()
    (source / "link").symlink_to(tmp_path / "absent")
    with pytest.raises(m.Rejected, match="sample_path"):
        m.read_source(source, "link")
    target = tmp_path / "target"
    m.build_tree(target, {"src/a.ts": "export const a = 1;"})
    assert (target / "src/a.ts").read_text() == "export const a = 1;"


def test_profiles_and_transitive_tools(tmp_path):
    m = runner()
    assert set(m.PROFILES) == {
        "mysql",
        "mongodb",
        "redis",
        "rust",
        "sqlalchemy",
        "prisma",
        "typeorm",
        "drizzle",
        "playwright",
        "jest",
        "node",
        "typescript",
        "react",
        "nextjs",
        "postgresql",
        "nestjs",
        "vue",
        "python",
        "fastapi",
    }
    assert m.PROFILES["typescript"]["typescript"] == "5.9.3"
    assert m.PROFILES["nestjs"]["@nestjs/core"] == "11.1.6"
    tools = tmp_path / "tools"
    for name, data in {"a": {"version": "1", "dependencies": {"b": "1"}}, "b": {"version": "1"}}.items():
        (tools / name).mkdir(parents=True)
        (tools / name / "package.json").write_text(json.dumps({"name": name, **data}))
    dest = tmp_path / "copy"
    versions, digest = m.copy_tools(tools, dest, {"a": "1"})
    assert versions == {"a": "1", "b": "1"}
    assert len(digest) == 64 and (dest / "b/package.json").is_file()
    (tools / "b/package.json").write_text('{"name":"b","version":"2"}')
    assert m.copy_tools(tools, tmp_path / "copy2", {"a": "1"})[1] != digest
    with pytest.raises(m.Rejected, match="tool_missing"):
        m.copy_tools(tools, tmp_path / "missing", {"absent": "1"})


def test_receipt_canonical_and_hash(tmp_path):
    m = runner()
    receipt = {"versions": {"node": "22.24.0"}, "date": "2026-12-27", "samples": []}
    digest = m.write_receipt(tmp_path, receipt)
    path = tmp_path / "receipts" / (digest + ".json")
    assert path.read_bytes() == m.canonical(receipt)
    assert m._receipt_bytes_match(path, digest)
    path.write_bytes(path.read_bytes() + b" ")
    assert not m._receipt_bytes_match(path, digest)


def test_cleanup_selects_owned_names():
    m = runner()
    calls = []

    class Owned:
        def owned(self, kind, **labels):
            if labels:
                return ()
            return {"container": ("own-c",), "volume": ("own-v",), "network": ("own-n",)}[kind]

        def run(self, *args):
            calls.append(args)

    m.cleanup(Owned())
    assert calls == [("rm", "-f", "own-c"), ("volume", "rm", "own-v"), ("network", "rm", "own-n")]


@pytest.fixture
def docker():
    m = runner()
    client = m.Docker("library-a3-" + uuid4().hex)
    yield client
    assert client.owned("container") == client.owned("volume") == client.owned("network") == ()


def test_docker_typescript_positive_negative_exception(docker, tmp_path):
    m = runner()
    for body, expected in [
        ("const n: number = 1;", None),
        ("const n: number = 'x';", "TS2322"),
        ("const n: number | string = 'x';", None),
    ]:
        result = m.execute(docker, tmp_path, "typescript", {"sample.ts": body}, "sample.ts", "tsc", expected)
        assert result["accepted"], result["code"]


@pytest.mark.parametrize(
    "body,code",
    [
        ("console.log('ok');", "report_missing"),
        ("process.exit(0);", "report_missing"),
        ("require('node:fs').writeFileSync('/build/fake.json','{}');process.exit(0);", "report_missing"),
        ("setInterval(()=>{},100);", "timeout"),
        ("const a=[];while(true)a.push(Buffer.alloc(1024*1024,1));", "resource_limit"),
    ],
)
def test_docker_hostile_samples(docker, tmp_path, body, code):
    m = runner()
    result = m.execute(
        docker,
        tmp_path,
        "node",
        {"sample.test.cjs": body},
        "sample.test.cjs",
        "node",
        None,
        timeout=2,
        memory=96,
    )
    assert not result["accepted"] and result["code"] == code


def test_docker_node_case_and_network(docker, tmp_path):
    m = runner()
    test = (
        "const {test}=require('node:test');const a=require('node:assert/strict');"
        "test('named',()=>a.equal(require('./value.cjs'),1));"
    )
    for value, expected in [(0, "named"), (1, None)]:
        result = m.execute(
            docker,
            tmp_path,
            "node",
            {"value.cjs": f"module.exports={value};", "same.test.cjs": test},
            "same.test.cjs",
            "node",
            expected,
        )
        assert result["accepted"], result["code"]
    body = "const {test}=require('node:test');test('network',async()=>{await fetch('http://192.0.2.1',{signal:AbortSignal.timeout(200)})});"
    result = m.execute(docker, tmp_path, "node", {"net.test.cjs": body}, "net.test.cjs", "node", None)
    assert not result["accepted"]


def test_docker_postgresql_sqlstate(docker, tmp_path):
    m = runner()
    result = m.execute(
        docker, tmp_path, "postgresql", {"sample.sql": "SELECT 1/0;"}, "sample.sql", "psql", "22012"
    )
    assert result["accepted"], result["code"]


def test_wrong_diagnostic_and_forged_nonce():
    m = runner()
    report = {"visited": ["/workspace/a.ts"], "diagnostics": [{"id": "TS1005", "file": "/workspace/a.ts"}]}
    assert m.verdict(report, "/workspace/a.ts", "TS2322", "tsc") == (False, "wrong_reason")
    assert m.validate_report({"nonce": "wrong"}, "right") == "report_forged"


@pytest.mark.parametrize(
    "argv",
    [
        ["node", "--require=plugin.cjs"],
        ["eslint", "--config", "evil.mjs"],
        ["npm", "test"],
        ["tsc", "--project", "tsconfig.json"],
    ],
)
def test_argv_cannot_load_sample_configuration(argv):
    m = runner()
    with pytest.raises(m.Rejected, match="command_invalid"):
        m.approve_argv(argv)


def test_docker_hostile_eslint_plugin_is_refused(docker, tmp_path):
    m = runner()
    with pytest.raises(m.Rejected, match="sample_config"):
        m.execute(
            docker,
            tmp_path,
            "node",
            {
                "eslint.config.mjs": "import './plugin.mjs';",
                "plugin.mjs": "throw Error('loaded');",
                "a.cjs": "console.log('ok');",
            },
            "a.cjs",
            "eslint",
            None,
        )


def test_docker_missing_tool_and_changed_hash(docker, tmp_path):
    m = runner()
    with pytest.raises(m.Rejected, match="tool_missing"):
        m.execute(
            docker,
            tmp_path,
            "typescript",
            {"a.ts": "const a=1;"},
            "a.ts",
            "tsc",
            None,
            tools=tmp_path / "empty",
        )
    with pytest.raises(m.Rejected, match="hash_changed"):
        m.execute(
            docker,
            tmp_path,
            "node",
            {"a.cjs": "console.log('ok');"},
            "a.cjs",
            "node",
            None,
            pins={"config_digest": "0" * 64},
        )


def test_docker_cleanup_after_interruption(docker, tmp_path, monkeypatch):
    m = runner()
    original = m.Sandbox.run

    def interrupt(box, argv, timeout_s, **kwargs):
        if tuple(argv) == m.CONFIG["node"]:
            raise KeyboardInterrupt
        return original(box, argv, timeout_s, **kwargs)

    monkeypatch.setattr(m.Sandbox, "run", interrupt)
    with pytest.raises(KeyboardInterrupt):
        m.execute(docker, tmp_path, "node", {"a.cjs": "setInterval(()=>{},100);"}, "a.cjs", "node", None)


def test_commands_build_same_oracle_and_only_opt_in_receipts(tmp_path, monkeypatch):
    from argparse import Namespace
    from contextlib import nullcontext

    m = runner()
    monkeypatch.setattr(m, "shared_tools", lambda *_: nullcontext(None))
    base = tmp_path / "stacks/nodejs"
    (base / "cases").mkdir(parents=True)
    (base / "templates").mkdir()
    (base / "stack.yaml").write_text(json.dumps({"sample_profile": "node", "checks_path": "checks.json"}))
    (base / "checks.json").write_text("[]")
    oracle = "// library-expected: named\nrequire('node:test').test('named',()=>{});"
    (base / "oracle.test.cjs").write_text(oracle)
    (base / "cases/01.json").write_text(
        json.dumps(
            {
                "id": "case-one",
                "before": {"value.cjs": "module.exports=0;"},
                "after": {"value.cjs": "module.exports=1;"},
                "test_template": "oracle.test.cjs",
            }
        )
    )
    (base / "templates/example.json").write_text(
        json.dumps(
            {
                "id": "template-one",
                "path_pattern": "{{name}}.cjs",
                "content": "module.exports='{{name}}';",
                "placeholders": ["name"],
                "test": "oracle.test.cjs",
            }
        )
    )
    trees = []

    def capture(_docker, temp, profile, files, target, tool, expected, **kwargs):
        destination = temp / str(len(trees))
        m.build_tree(destination, files)
        trees.append(
            {
                p.relative_to(destination).as_posix(): p.read_text()
                for p in destination.rglob("*")
                if p.is_file()
            }
        )
        return {"accepted": True, "expected": expected}

    monkeypatch.setattr(m, "execute", capture)
    args = Namespace(
        library=tmp_path,
        stack="nodejs",
        identifier=None,
        command="case",
        tools=tmp_path,
        write_receipts=False,
    )
    receipts = m.run_library(args, None)
    assert len(receipts[0]["samples"]) == 2
    assert trees[0]["oracle.test.cjs"] == trees[1]["oracle.test.cjs"] == oracle
    assert trees[0]["value.cjs"] != trees[1]["value.cjs"]
    assert not (tmp_path / "receipts").exists()
    args.command, args.write_receipts = "template", True
    m.run_library(args, None)
    assert trees[2]["sample.cjs"] == "module.exports='sample';"
    assert len(tuple((tmp_path / "receipts").glob("*.json"))) == 1


def test_receipt_is_immutable(tmp_path):
    m = runner()
    value = {"date": "2026-12-27"}
    digest = m.write_receipt(tmp_path, value)
    assert m.write_receipt(tmp_path, value) == digest
    (tmp_path / "receipts" / (digest + ".json")).write_text("{}\n")
    with pytest.raises(m.Rejected, match="receipt_changed"):
        m.write_receipt(tmp_path, value)


def test_docker_receipt_inputs_are_reproducible(docker, tmp_path):
    m = runner()
    files = {"same.test.cjs": "require('node:test').test('same',()=>{});"}
    first = m.execute(docker, tmp_path, "node", files, "same.test.cjs", "node", None)
    second = m.execute(docker, tmp_path, "node", files, "same.test.cjs", "node", None)
    assert first["accepted"] and first == second


def test_docker_enforces_limits_and_protects_oracle(docker, tmp_path):
    m = runner()
    body = (Path(__file__).parent / "fixtures/a3/hardening.test.cjs").read_text()
    result = m.execute(
        docker,
        tmp_path,
        "node",
        {"hardening.test.cjs": body},
        "hardening.test.cjs",
        "node",
        None,
        version="22.23.5",
    )
    assert result["accepted"], result["code"]


def test_preflight_missing_stays_draft(tmp_path, monkeypatch):
    m = runner()
    monkeypatch.setattr(m, "image_id", lambda *args: "sha256:" + "a" * 64)
    monkeypatch.setattr(m, "image_version", lambda *args: "22.24.0")
    result = m.preflight(None, "nestjs", tmp_path)
    assert result["state"] == "draft"
    assert set(result["missing"]) == set(m.PROFILES["nestjs"])
    assert result["present"]["node"]["version"] == "22.24.0"


def test_docker_postgresql_case_uses_one_server_and_same_assertion(docker, tmp_path, monkeypatch):
    from contextlib import ExitStack

    m = runner()
    created = []
    original = docker.run

    def record(*args, **kwargs):
        if args[0] == "create" and "aegisflow.role=library-db" in args:
            created.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(docker, "run", record)
    oracle = (
        "DO $$ BEGIN IF (SELECT n FROM sample_value) <> 1 THEN "
        "RAISE EXCEPTION USING ERRCODE='AF001'; END IF; END $$;"
    )
    with ExitStack() as resources:
        database = {}
        for value, expected in [(0, "AF001"), (1, None)]:
            setup = f"CREATE TABLE sample_value(n int); INSERT INTO sample_value VALUES ({value});"
            result = m.execute(
                docker,
                tmp_path,
                "postgresql",
                {"before.sql": setup, "oracle.sql": oracle},
                "oracle.sql",
                "psql",
                expected,
                resources=resources,
                database=database,
            )
            assert result["accepted"], result["code"]
    assert len(created) == 1


def test_preflight_write_receipts_opt_in(tmp_path, monkeypatch):
    from argparse import Namespace
    from contextlib import nullcontext

    m = runner()
    monkeypatch.setattr(m, "shared_tools", lambda *_: nullcontext(None))
    base = tmp_path / "stacks/nodejs"
    base.mkdir(parents=True)
    (base / "stack.yaml").write_text('{"sample_profile":"node"}')
    monkeypatch.setattr(m, "preflight", lambda *args: {"state": "ready", "missing": [], "present": {}})
    args = Namespace(
        library=tmp_path, stack="nodejs", command="preflight", tools=tmp_path, write_receipts=False
    )
    m.run_library(args, None)
    assert not (tmp_path / "receipts").exists()
    args.write_receipts = True
    m.run_library(args, None)
    assert len(tuple((tmp_path / "receipts").glob("*.json"))) == 1


FILE = "/workspace/a.test.cjs"


def case(name="named", status="failed", assertion=True):
    return {"id": name, "status": status, "assertion": assertion}


@pytest.mark.parametrize(
    ("cases", "expected", "result"),
    [
        ([case()], "named", (True, "matched")),
        ([case("other")], "named", (False, "wrong_reason")),
        ([case(assertion=False)], "named", (False, "wrong_reason")),
        ([case(status="passed")], "named", (False, "wrong_reason")),
        ([], "named", (False, "report_missing")),
        ([case(status="passed")], None, (True, "passed")),
        ([case(status="passed"), case("other")], None, (False, "assertion_failed")),
        ([], None, (False, "report_missing")),
    ],
)
def test_node_verdict_needs_the_named_assertion(cases, expected, result):
    assert runner().verdict({"visited": [FILE], "cases": cases}, FILE, expected, "node") == result


@pytest.mark.parametrize("tool", ["tsc", "eslint", "node-check"])
@pytest.mark.parametrize(
    ("found", "expected", "accepted"),
    [
        ([("TS2322", FILE)], "TS2322", True),
        ([("TS2345", FILE)], "TS2322", False),
        ([("TS2322", "/workspace/b.ts")], "TS2322", False),
        ([("TS2322", FILE), ("TS2345", FILE)], "TS2322", False),
        ([("TS2307", FILE)], "TS2307", False),
        ([], "TS2322", False),
        ([], None, True),
        ([("TS2322", FILE)], None, False),
    ],
)
def test_diagnostic_verdict_needs_the_expected_code_in_the_file(tool, found, expected, accepted):
    report = {"visited": [FILE], "diagnostics": [{"id": i, "file": f} for i, f in found]}
    assert runner().verdict(report, FILE, expected, tool)[0] is accepted
    assert runner().verdict({**report, "visited": []}, FILE, expected, tool) == (False, "report_missing")


LATE = "export function f(a) {\n  const b = c;\n  const c = a;\n  return b;\n}\n"


@pytest.mark.parametrize(
    ("profile", "name", "body", "expected"),
    [
        ("typescript", "a.mjs", LATE, "no-use-before-define"),
        ("typescript", "a.ts", LATE.replace("(a)", "(a: number)"), "no-use-before-define"),
        ("typescript", "a.mjs", "export const f = () => g();\nfunction g() {}\n", None),
        (
            "react",
            "a.mjs",
            "import { useEffect } from 'react';\n"
            "export function useRoom(room) {\n  useEffect(() => room.open(), []);\n}\n",
            "react-hooks/exhaustive-deps",
        ),
    ],
)
def test_docker_eslint_reports_its_rule(docker, tmp_path, profile, name, body, expected):
    result = runner().execute(
        docker, tmp_path, profile, {name: body}, name, "eslint", expected, timeout=60, memory=512
    )
    assert result["accepted"], (result["code"], result["seen"])
