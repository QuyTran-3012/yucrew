"""Kiểm tra profile NestJS và Vue của runner."""

import importlib.util
import uuid
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[3] / "tools/library/sample_runner.py"


def runner():
    spec = importlib.util.spec_from_file_location("sample_runner_a3b", _PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module", autouse=True)
def shared_dependencies(tmp_path_factory):
    """Cả file dùng chung một bản chép gói; bản chép riêng cho từng mẫu mất gấp đôi thời gian."""
    original = runner
    module = original()
    if not (module.TOOLS.is_dir() and module.LIBRARY_TOOLS.is_dir()):
        pytest.skip("sample tools are not installed")
    docker = module.Docker("library-a3b-shared-" + uuid.uuid4().hex)
    patch = pytest.MonkeyPatch()
    with module.shared_tools(docker, tmp_path_factory.mktemp("a3b-tools")) as shared:

        def cached_runner():
            loaded = original()
            execute = loaded.execute

            def run(*args, **kwargs):
                return execute(*args, **kwargs, shared=shared)

            loaded.__dict__["execute"] = run
            return loaded

        patch.setitem(globals(), "runner", cached_runner)
        try:
            yield
        finally:
            patch.undo()


def test_profile_tool_selection_and_override(tmp_path, monkeypatch):
    m = runner()
    assert m.profile_tools("nestjs", None) == m.LIBRARY_TOOLS
    assert m.profile_tools("vue", None) == m.LIBRARY_TOOLS
    assert m.profile_tools("typescript", None) == m.TOOLS
    assert m.profile_tools("vue", tmp_path) == tmp_path
    assert m.profile_tools("nestjs", tmp_path) == tmp_path
    monkeypatch.setattr(m, "image_id", lambda *_: "sha256:" + "a" * 64)
    monkeypatch.setattr(m, "image_version", lambda *_: "22.23.5")
    assert m.preflight(None, "vue", tmp_path / "missing")["state"] == "draft"
    with pytest.raises(m.Rejected, match="tool_missing"):
        m.copy_tools(tmp_path / "missing", tmp_path / "copy", m.PROFILES["vue"])


def test_vue_tsc_command_is_approved():
    m = runner()
    m.approve_argv(["vue-tsc", "--noEmit", "--strict"])
    assert "vue-tsc" in m.CONFIG


def test_nestjs_typescript_and_vue_typecheck(tmp_path):
    m = runner()
    docker = m.Docker("library-a3b-" + __import__("uuid").uuid4().hex)
    try:
        for profile, tool, name, source, expected in [
            ("nestjs", "tsc", "sample.ts", "const value: number = 'x';", "TS2322"),
            ("nestjs", "tsc", "sample.ts", "const value: number = 1;", None),
            (
                "vue",
                "vue-tsc",
                "sample.vue",
                '<script setup lang="ts">\nconst value: number = "x";\n</script>',
                "TS2322",
            ),
            (
                "vue",
                "vue-tsc",
                "sample.vue",
                '<script setup lang="ts">\nconst value: number = 1;\n</script>',
                None,
            ),
        ]:
            result = m.execute(docker, tmp_path, profile, {name: source}, name, tool, expected, memory=512)
            assert result["accepted"], result["code"]
    finally:
        m.cleanup(docker)


def test_nestjs_decorator_typechecking(tmp_path):
    m = runner()
    docker = m.Docker("library-a3b-" + __import__("uuid").uuid4().hex)
    source = (
        "import { Injectable, Inject } from '@nestjs/common';\n@Injectable()\n"
        "class Service { constructor(@Inject('dep') dep: object) {} }\n"
    )
    try:
        result = m.execute(
            docker, tmp_path, "nestjs", {"sample.ts": source}, "sample.ts", "tsc", None, memory=512
        )
        assert result["accepted"], result["code"]
    finally:
        m.cleanup(docker)


def test_nestjs_runtime_injection_and_syntax(tmp_path):
    m = runner()
    docker = m.Docker("library-a3b-" + __import__("uuid").uuid4().hex)
    test = """import 'reflect-metadata';
import { Injectable, Module, Optional } from '@nestjs/common';
import { Test } from '@nestjs/testing';
import { test } from 'node:test';
import assert from 'node:assert/strict';
@Injectable() class Dependency {}
@Injectable() class Consumer { constructor(@Optional() public dep: Dependency) {} }
@Module({providers:[Dependency], exports:[Dependency]}) class Shared {}
@Module({imports:[Shared], providers:[Consumer]}) class App {}
test('injected', async () => {
 const mod = await Test.createTestingModule({imports:[App]}).compile();
 assert.ok(mod.get(Consumer).dep instanceof Dependency);
});
"""
    try:
        for source, expected in [
            (test.replace("exports:[Dependency]", "exports:[]"), "injected"),
            (test, None),
        ]:
            result = m.execute(
                docker,
                tmp_path,
                "nestjs",
                {"sample.test.ts": source},
                "sample.test.ts",
                "node",
                expected,
                memory=512,
            )
            assert result["accepted"], result["code"]
        result = m.execute(
            docker,
            tmp_path,
            "nestjs",
            {"sample.test.ts": "this is invalid !"},
            "sample.test.ts",
            "node",
            "injected",
            memory=512,
        )
        assert not result["accepted"]
    finally:
        m.cleanup(docker)


def test_vue_component_reactivity_and_sfc(tmp_path):
    m = runner()
    docker = m.Docker("library-a3b-" + __import__("uuid").uuid4().hex)
    test = """import { JSDOM } from 'jsdom';
import { test } from 'node:test';
import assert from 'node:assert/strict';
const dom = new JSDOM('<!doctype html><html><body></body></html>');
for (const key of ['window','document','Node','Element','HTMLElement','SVGElement'])
 globalThis[key] = dom.window[key];
const { mount } = await import('@vue/test-utils');
const { defineComponent, reactive, h, nextTick } = await import('vue');
const Sfc = (await import('./child.vue')).default;
test('reactive', async () => {
 const state = reactive({ count: 0 });
 const get = GETTER;
 const wrapper = mount(defineComponent({ setup: () => () => h('div', [String(get()), h(Sfc)]) }));
 state.count++; await nextTick();
 assert.equal(wrapper.text(), '1child');
});
"""
    try:
        for getter, expected in [
            ("(() => { const {count} = state; return () => count; })()", "reactive"),
            ("() => state.count", None),
        ]:
            files = {
                "sample.test.ts": test.replace("GETTER", getter),
                "child.vue": (
                    "<template><span>child</span></template>"
                    '<script setup lang="ts">const n: number = 1;</script>'
                ),
            }
            result = m.execute(docker, tmp_path, "vue", files, "sample.test.ts", "node", expected, memory=512)
            assert result["accepted"], result["code"]
    finally:
        m.cleanup(docker)


def test_loader_cannot_forge_private_report(tmp_path):
    m = runner()
    docker = m.Docker("library-a3b-" + __import__("uuid").uuid4().hex)
    source = "import { writeFileSync } from 'node:fs'; writeFileSync('/build/private/forged.json', '{}');"
    protected = (
        "import { test } from 'node:test'; import assert from 'node:assert/strict'; "
        "import { writeFileSync } from 'node:fs'; test('private', () => "
        "assert.throws(() => writeFileSync('/build/private/forged.json', '{}'), {code: 'EACCES'}));"
    )
    try:
        result = m.execute(
            docker,
            tmp_path,
            "nestjs",
            {"sample.test.ts": source},
            "sample.test.ts",
            "node",
            "forged",
            memory=512,
        )
        assert not result["accepted"]
        checked = m.execute(
            docker,
            tmp_path,
            "nestjs",
            {"sample.test.ts": protected},
            "sample.test.ts",
            "node",
            None,
            memory=512,
        )
        assert checked["accepted"], checked["code"]
    finally:
        m.cleanup(docker)


def test_vue_tsc_prop_type(tmp_path):
    m = runner()
    docker = m.Docker("library-a3b-" + __import__("uuid").uuid4().hex)
    component = (
        '<script setup lang="ts">\ndefineProps<{ count: number }>();\n</script>\n'
        "<template>{{ count }}</template>"
    )
    parent = (
        '<script setup lang="ts">\nimport Child from "./child.vue";\n</script>\n'
        "<template><Child VALUE /></template>"
    )
    try:
        for value, expected in [('count="wrong"', "TS2322"), (':count="1"', None)]:
            files = {"sample.vue": parent.replace("VALUE", value), "child.vue": component}
            result = m.execute(docker, tmp_path, "vue", files, "sample.vue", "vue-tsc", expected, memory=512)
            assert result["accepted"], (result["code"], result["seen"])
    finally:
        m.cleanup(docker)


def test_vue_tsc_checks_typescript(tmp_path):
    m = runner()
    docker = m.Docker("library-a3b-" + __import__("uuid").uuid4().hex)
    try:
        # Ca giữa cho thông báo nhiều dòng: dòng thụt vào không được làm hỏng báo cáo.
        nested = "const n: { a: { b: number } } = { a: { b: 1 } };\nconst s: { a: { b: string } } = n;"
        for source, expected in [
            ("const n: number = 'bad';", "TS2322"),
            (nested, "TS2322"),
            ("const n: number = 1;", None),
        ]:
            result = m.execute(
                docker, tmp_path, "vue", {"sample.ts": source}, "sample.ts", "vue-tsc", expected, memory=512
            )
            assert result["accepted"], (result["code"], result["seen"])
    finally:
        m.cleanup(docker)
