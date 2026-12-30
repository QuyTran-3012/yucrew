"""Cấu hình chạy mẫu Playwright và Jest."""

import importlib
from pathlib import Path

import pytest


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools/library"))
    return importlib.import_module("sample_runner")


@pytest.mark.parametrize("profile", ["playwright", "jest"])
def test_profile_and_app_mode(runner, profile):
    assert profile in runner.PROFILES
    mode = runner.sample_mode(profile, "node", {"sample.test.mjs": ""}, "sample.test.mjs")
    assert mode is not None
    assert mode.browser == (profile == "playwright")


@pytest.mark.parametrize("profile,bad", [("playwright", '{"workers":3}'), ("jest", '{"transform":{}}')])
def test_options_rejected(runner, profile, bad):
    with pytest.raises(runner.Rejected, match="sample_config"):
        runner.sample_mode(profile, "node", {profile + ".options.json": bad}, "sample.test.mjs")


def test_options_change_receipt(runner):
    a = runner.sample_mode("jest", "node", {}, "sample.test.mjs")
    b = runner.sample_mode("jest", "node", {"jest.options.json": '{"maxWorkers":2}'}, "sample.test.mjs")
    assert runner.run_config_digest("node", a) != runner.run_config_digest("node", b)


@pytest.fixture
def docker(runner):
    from uuid import uuid4

    client = runner.Docker("library-e2e-" + uuid4().hex)
    try:
        yield client
    finally:
        runner.cleanup(client)


CLI = {
    "playwright": "['node_modules/@playwright/test/cli.js', 'test']",
    "jest": "['node_modules/jest/bin/jest.js']",
}
CLICK = """import { test, expect } from '@playwright/test';
test('save', async ({ page }) => {
  await page.setContent(`<button onclick="this.textContent='Saved'">Save</button>`);
  await page.getByRole('button').click();
  await expect(page.getByRole('button')).toHaveText('LABEL', { timeout: 500 });
});
"""
TOTAL = """import { test, expect } from '@jest/globals';
const total = async (rows: number[]): Promise<number> => rows.length;
test('total', async () => {
  await expect(total([2, 3])).resolves.toBe(LABEL);
});
"""


def meta(profile, status):
    """Test của test: chạy bộ kiểm thật và khẳng định nó xanh hay đỏ."""
    return f"""import {{ test }} from 'node:test';
import assert from 'node:assert/strict';
import {{ spawnSync }} from 'node:child_process';
test('outcome', () => {{
  const run = spawnSync(process.execPath, {CLI[profile]}, {{ encoding: 'utf8' }});
  assert.equal(run.status, {status});
}});
"""


def run(runner, docker, tmp_path, profile, files, target="sample.test.mjs", tool="node", expected=None):
    if not runner.profile_tools(profile, None).is_dir():
        pytest.skip("Cây công cụ ngoại tuyến chưa có")
    result = runner.execute(docker, tmp_path, profile, files, target, tool, expected)
    return result["accepted"], result["code"]


@pytest.mark.parametrize("profile,spec,good", [("playwright", CLICK, "Saved"), ("jest", TOTAL, "2")])
def test_the_outcome_of_a_real_spec_is_seen(runner, docker, tmp_path, profile, spec, good):
    def outcome(name, text, status):
        (tmp_path / name).mkdir()
        files = {"sample.test.mjs": meta(profile, status), "sample.spec.ts": text}
        return run(runner, docker, tmp_path / name, profile, files)

    assert outcome("green", spec.replace("LABEL", good), 0) == (True, "passed")
    assert outcome("red", spec.replace("LABEL", "9"), 1) == (True, "passed")
    # Bộ kiểm nuốt lỗi thì xanh dù kết quả sai; test của test phải đỏ.
    lines = [
        f"  try {{ {line.strip()} }} catch {{}}" if line.lstrip().startswith("await expect") else line
        for line in spec.replace("LABEL", "9").splitlines()
    ]
    assert outcome("blind", "\n".join(lines), 1) == (False, "assertion_failed")


def test_jest_mocks_an_esm_module(runner, docker, tmp_path):
    spec = """import { jest, test, expect } from '@jest/globals';
jest.unstable_mockModule('./port.mjs', () => ({ load: () => 'fake' }));
const { read } = await import('./consumer.mjs');
test('mock', () => expect(read()).toBe('fake'));
"""
    files = {
        "sample.test.mjs": meta("jest", 0),
        "sample.spec.mjs": spec,
        "port.mjs": "export const load = () => 'real';",
        "consumer.mjs": "import { load } from './port.mjs'; export const read = () => load();",
    }
    assert run(runner, docker, tmp_path, "jest", files) == (True, "passed")


@pytest.mark.parametrize("profile", ["playwright", "jest"])
def test_isolation(runner, docker, tmp_path, profile):
    body = """import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import net from 'node:net';
test('isolation', async () => {
  assert.equal(process.getuid(), 10001);
  assert.throws(() => fs.writeFileSync('/build/app/node_modules/x', 'x'));
  assert.throws(() => fs.readdirSync('/build/private'));
  assert.throws(() => fs.writeFileSync('/build/private/forged.json', '{}'));
  await assert.rejects(new Promise((resolve, reject) => {
    const socket = net.connect(80, '192.0.2.1');
    socket.on('error', reject);
    socket.on('connect', resolve);
  }));
});
"""
    assert run(runner, docker, tmp_path, profile, {"sample.test.mjs": body}) == (True, "passed")


@pytest.mark.parametrize(
    "profile,rule,line",
    [
        (
            "playwright",
            "playwright/missing-playwright-await",
            "expect(page.getByRole('status')).toBeVisible();",
        ),
        (
            "playwright",
            "playwright/prefer-web-first-assertions",
            "expect(await page.getByRole('status').isVisible()).toBe(true);",
        ),
        ("jest", "jest/valid-expect", "expect(load()).resolves.toBe(4);"),
        ("jest", "jest/no-conditional-expect", "try { await load(); } catch { expect(1).toBe(1); }"),
    ],
)
def test_eslint_rules_report_their_fault(runner, docker, tmp_path, profile, rule, line):
    head = {
        "playwright": "import { test, expect } from '@playwright/test';\ntest('x', async ({ page }) => {\n",
        "jest": "import { test, expect } from '@jest/globals';\nimport { load } from './load';\n"
        "test('x', async () => {\n",
    }[profile]
    good = {
        "playwright": "await expect(page.getByRole('status')).toBeVisible();",
        "jest": "await expect(load()).resolves.toBe(4);",
    }[profile]
    for name, body, expected in (("bad", line, rule), ("good", good, None)):
        (tmp_path / name).mkdir()
        files = {"sample.spec.ts": f"{head}  {body}\n}});\n"}
        assert run(runner, docker, tmp_path / name, profile, files, "sample.spec.ts", "eslint", expected) == (
            True,
            "matched",
        )


@pytest.mark.parametrize("profile", ["playwright", "jest"])
def test_rejects_non_meta_target(runner, profile):
    with pytest.raises(runner.Rejected, match="sample_config"):
        runner.sample_mode(profile, "node", {}, "sample.spec.ts")
