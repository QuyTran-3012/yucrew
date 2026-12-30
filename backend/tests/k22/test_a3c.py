"""Kiểm tra dùng chung cây công cụ của sample runner."""

import importlib.util
import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest


def runner():
    path = Path(__file__).resolve().parents[3] / "tools/library/sample_runner.py"
    spec = importlib.util.spec_from_file_location("sample_runner_a3c", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_shared_tools_copies_and_imports_once_per_profile(tmp_path, monkeypatch):
    m = runner()
    calls = []
    monkeypatch.setattr(
        m,
        "copy_tools",
        lambda source, target, packages: (calls.append((source, target)), ({"node": "22"}, "digest"))[1],
    )
    monkeypatch.setattr(
        m,
        "import_tree",
        lambda docker, tree, grant, **kwargs: (
            calls.append((docker, tree)),
            SimpleNamespace(volume="volume"),
        )[1],
    )
    monkeypatch.setattr(m, "cleanup", lambda docker, **kwargs: calls.append(("cleanup", docker)))
    docker = m.Docker("library-test")
    with m.shared_tools(docker, tmp_path) as shared:
        first = shared.get("node", tmp_path, "image")
        second = shared.get("node", tmp_path, "image")
        assert first == second
        assert len(calls) == 2
        shared.get("typescript", tmp_path, "image")
        assert len(calls) == 4
    assert calls[-1][0] == "cleanup"


def test_next_environment_file_is_reserved(tmp_path):
    m = runner()
    with pytest.raises(m.Rejected, match="sample_config"):
        m.build_tree(tmp_path, {"next-env.d.ts": "sample"})
    m.build_tree(tmp_path, {"app/page.tsx": "export default function Page() {}"})
    assert (tmp_path / "app/page.tsx").is_file()


def test_shared_volume_is_read_only_and_removed(tmp_path, monkeypatch):
    m = runner()
    docker = m.Docker("library-a3c-" + uuid.uuid4().hex)
    copies = []
    original = m.copy_tools
    imports = []
    original_import = m.import_tree

    def copy(source, target, packages):
        copies.append(source)
        return original(source, target, packages)

    monkeypatch.setattr(m, "copy_tools", copy)

    def import_tree(docker, tree, grant, **kwargs):
        if tree.name == "tools":
            imports.append(tree)
        return original_import(docker, tree, grant, **kwargs)

    monkeypatch.setattr(m, "import_tree", import_tree)
    sample = """const {test}=require('node:test');
const assert=require('node:assert/strict'); const fs=require('node:fs');
test('readonly',()=>assert.throws(()=>fs.writeFileSync('/workspace/node_modules/probe','x'),
  e=>e.code==='EROFS'));
"""
    try:
        with m.shared_tools(docker, tmp_path) as shared:
            for _ in range(2):
                result = m.execute(
                    docker, tmp_path, "node", {"test.cjs": sample}, "test.cjs", "node", None, shared=shared
                )
                assert result["accepted"], result["code"]
            assert len(copies) == 1
            assert len(imports) == 1
            assert len(docker.owned("volume", owner="library-shared")) == 1
        assert not docker.owned("volume", owner="library-shared")
    finally:
        m.cleanup(docker)


def test_shared_tools_cleanup_on_interrupt(tmp_path, monkeypatch):
    m = runner()
    cleaned = []
    monkeypatch.setattr(m, "cleanup", lambda docker, **kwargs: cleaned.append(kwargs))
    with pytest.raises(KeyboardInterrupt):
        with m.shared_tools(m.Docker("library-a3c"), tmp_path):
            raise KeyboardInterrupt
    assert cleaned == [{"owner": "library-shared"}]


def test_app_build_verdict_requires_one_matching_slug():
    m = runner()
    fail = {"phase": "build_failed", "slugs": ["dynamic-server-error"]}
    assert m.app_verdict(fail, "/app/test.cjs", "next-build/dynamic-server-error") == (True, "matched")
    assert m.app_verdict(fail, "/app/test.cjs", "next-build/other") == (False, "build_failed")
    assert m.app_verdict(fail, "/app/test.cjs", "named") == (False, "build_failed")
    assert m.app_verdict({"phase": "build_failed", "slugs": []}, "/app/test.cjs", "named") == (
        False,
        "build_failed",
    )
    assert m.app_verdict({"phase": "server_failed"}, "/app/test.cjs", None) == (False, "server_failed")


def test_next_options_are_plain_restricted_data():
    m = runner()
    assert m.next_options('{"cacheComponents":true,"basePath":"/x"}') == {
        "cacheComponents": True,
        "basePath": "/x",
    }
    for value in ('{"webpack":"bad"}', '{"cacheComponents":"true"}', '{"distDir":"../escape"}', "[]"):
        with pytest.raises(m.Rejected, match="sample_config"):
            m.next_options(value)


LAYOUT = """import type { ReactNode } from 'react';
export default function Layout({ children }: { children: ReactNode }) {
  return <html lang="vi"><body>{children}</body></html>;
}
"""
HTTP = """// library-expected: greets-by-header
const { test } = require('node:test');
const assert = require('node:assert/strict');
test('greets-by-header', async () => {
  for (const name of ['an', 'binh']) {
    const response = await fetch(process.env.AEGIS_BASE_URL, { headers: { 'x-name': name } });
    assert.match(await response.text(), new RegExp('hello-' + name));
  }
});
"""
# Chỉ server thật mới lộ: bản lỗi trả lời cho người đầu tiên với mọi người sau.
PAGE = """import { headers } from 'next/headers';
const seen = new Map<string, string>();
export default async function Page() {
  const name = (await headers()).get('x-name') ?? 'none';
  const text = %s;
  return <main>{text}</main>;
}
"""
SHARED = "seen.get('all') ?? (seen.set('all', 'hello-' + name), 'hello-' + name)"
OWN = "'hello-' + name"
CACHED = """import { headers } from 'next/headers';
async function name() {
  'use cache';
  return (await headers()).get('x-name');
}
export default async function Page() {
  return <main>{await name()}</main>;
}
"""


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    m = runner()
    if not (m.TOOLS.is_dir() and m.BROWSER.is_dir()):
        pytest.skip("sample tools are not installed")
    docker = m.Docker("library-a3c-" + uuid.uuid4().hex)
    root = tmp_path_factory.mktemp("a3c")
    try:
        with m.shared_tools(docker, root) as shared:

            def run(files, target="page.test.cjs", expected=None):
                return m.execute(docker, root, "nextjs", files, target, "node", expected, shared=shared)

            yield m, run
    finally:
        m.cleanup(docker)


def app(page, test=HTTP, **more):
    return {"app/layout.tsx": LAYOUT, "app/page.tsx": page, "page.test.cjs": test, **more}


def test_a_running_server_tells_the_faulty_page_from_the_fixed_one(lab):
    _, run = lab
    before = run(app(PAGE % SHARED), expected="greets-by-header")
    assert (before["accepted"], before["code"]) == (True, "matched")
    after = run(app(PAGE % OWN))
    assert (after["accepted"], after["code"]) == (True, "passed")
    assert after["limits"] == {"timeout_s": 120, "memory_mb": 2048, "cpus": 2, "pids": 256}
    assert after["argv"] == ["node", "/skills/next.cjs"] and "chromium" not in after["versions"]


def test_a_build_error_counts_only_under_its_own_slug(lab):
    _, run = lab
    files = app(CACHED, **{"next.options.json": '{"cacheComponents":true}'})
    right = run(files, expected="next-build/next-request-in-use-cache")
    assert (right["accepted"], right["code"]) == (True, "matched")
    assert "next-request-in-use-cache" in right["seen"]["slugs"]
    wrong = run(files, expected="next-build/blocking-route")
    assert (wrong["accepted"], wrong["code"]) == (False, "build_failed")


def test_a_syntax_error_is_never_the_expected_failure(lab):
    _, run = lab
    result = run(app("export default function Page( { return <main/> }"), expected="greets-by-header")
    assert (result["accepted"], result["code"]) == (False, "build_failed")


def test_a_sample_cannot_bring_its_own_configuration(lab):
    m, run = lab
    for name, content in (
        ("next.config.mjs", "export default {}"),
        ("tsconfig.json", "{}"),
        ("next.options.json", '{"webpack":"x"}'),
    ):
        with pytest.raises(m.Rejected, match="sample_config"):
            run(app(PAGE % OWN, **{name: content}))


def test_chromium_reads_the_page_after_hydration_and_has_no_network(lab):
    _, run = lab
    page = """'use client';
import { useEffect, useState } from 'react';
export default function Page() {
  const [text, setText] = useState('before');
  useEffect(() => setText('hydrated'), []);
  return <main>{text}</main>;
}
"""
    test = """const { test } = require('node:test');
const assert = require('node:assert/strict');
const { chromium } = require('playwright-core');
test('hydrated', async () => {
  const browser = await chromium.launch({ args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    await page.goto(process.env.AEGIS_BASE_URL);
    await page.waitForFunction(() => document.querySelector('main').textContent === 'hydrated');
    await assert.rejects(page.goto('http://example.com'), /ERR_(NAME_NOT_RESOLVED|INTERNET_DISCONNECTED)/);
  } finally {
    await browser.close();
  }
});
"""
    result = run(app(page, test))
    assert (result["accepted"], result["code"]) == (True, "passed")
    assert re.fullmatch(r"\d+(\.\d+){3}", result["versions"]["chromium"])


def test_static_check_of_an_app_file_does_not_build(lab, monkeypatch, tmp_path):
    m, _ = lab
    monkeypatch.setattr(m, "image_id", lambda *_: (_ for _ in ()).throw(m.Rejected("plain")))
    with pytest.raises(m.Rejected, match="plain"):
        m.execute(
            m.Docker("library-a3c"), Path("/tmp"), "nextjs", app(PAGE % OWN), "app/page.tsx", "tsc", None
        )


def test_preflight_opens_chromium_or_stays_draft(lab, monkeypatch, tmp_path):
    m, _ = lab
    monkeypatch.setattr(m, "PROFILES", {"nextjs": {}})
    docker = m.Docker("library-a3c-" + uuid.uuid4().hex)
    ready = m.preflight(docker, "nextjs", tmp_path)
    assert ready["state"] == "ready" and re.fullmatch("[0-9a-f]{64}", ready["present"]["chromium"]["digest"])
    monkeypatch.setattr(m, "BROWSER", tmp_path)
    absent = m.preflight(docker, "nextjs", tmp_path)
    assert absent["state"] == "draft" and absent["missing"] == ["chromium"]
