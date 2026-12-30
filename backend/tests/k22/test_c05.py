"""Chọn nội dung cố định theo thư mục, phiên bản, stage và ngân sách."""

import json
import random
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from aegisflow.context.estimate import estimate
from aegisflow.contracts.library import (
    LibraryBinding,
    LibraryPolicy,
    LibraryReleaseContent,
    LibraryScope,
    LibraryStagePolicy,
)
from aegisflow.library.loader import _digest, parse, read_library
from aegisflow.library.registry import default_policy
from aegisflow.library.render import render
from aegisflow.library.resolver import Resolution, ResolutionError, resolve

SOURCE = {
    "repository": "notes",
    "path": "a.md",
    "url": None,
    "accessed": None,
    "anchor": None,
    "source_digest": "a" * 64,
    "author": "x",
    "license": "x",
    "attribution": "x",
    "scope": "x",
    "parent_digest": None,
}
VERIFIED = {
    key: None
    for key in (
        "harness_digest check_digest config_digest tool_digest image_digest framework_version argv cwd "
        "expected before_result after_result exception_result date"
    ).split()
} | {"receipt_digest": "b" * 64}
FIXED = ("rule", "review", "check", "syntax", "structure", "file_template", "test_template")


def rule(id: str, level: str = "required", key: str | None = None, value: str | None = None, size: int = 0):
    meta = {
        "id": id,
        "version": "1",
        "scope": "code",
        "level": level,
        "key": key,
        "value": value,
        "principles": [],
        "sources": [SOURCE],
        "checks": [],
    }
    body = f"Sai: a\nĐúng: b\nKiểm: review\nKhông áp dụng khi: c{'x' * size}\n"
    return f"### {id}\n```json library-rule\n{json.dumps(meta)}\n```\n{body}\n"


def check(id: str, receipt: str | None) -> dict[str, Any]:
    return {
        "id": id,
        "rule_ids": [],
        "case_ids": [],
        "tool": "eslint",
        "tool_version": "1",
        "tool_digest": None,
        "image_digest": None,
        "config_digest": None,
        "argv": ["eslint"],
        "cwd": "samples",
        "timeout_s": 60,
        "memory_mb": 512,
        "scope": "code",
        "baseline_allowed": True,
        "mode": "advisory",
        "positive": [],
        "negative": [],
        "exceptions": [],
        "receipt": receipt,
    }


def template(id: str, *, state: str = "verified", versions: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "id": id,
        "content_version": "1",
        "kind": "service",
        "path_pattern": "src/{{name}}.ts",
        "content": "export const {{name}} = 1;",
        "placeholders": ["name"],
        "rule_ids": [],
        "test": f"templates/{id}.test.mjs",
        "versions": versions,
        "sources": [SOURCE],
        "rights": "own",
        "state": state,
        "verification": VERIFIED,
    }


class Release:
    """Bản phát hành nhỏ dựng bằng đúng bộ nạp thật."""

    def __init__(self, foundation: str = "", order: random.Random | None = None):
        self.files = {"format.json": '{"format_version": "1"}', "foundation/rules.md": foundation}
        self.order = order

    def stack(
        self,
        id: str,
        *,
        supports: dict[str, str] | None = None,
        requires: tuple[str, ...] = (),
        rules: str | None = None,
        review: str = "review",
        checks: tuple[dict[str, Any], ...] = (),
        templates: tuple[dict[str, Any], ...] = (),
        syntax: str | None = None,
        structure: str | None = None,
        test: str | None = None,
    ) -> "Release":
        base = f"stacks/{id}/"
        manifest = {
            "id": id,
            "content_version": "1",
            "detector_ids": [],
            "requires": list(requires),
            "detect_packages": [],
            "scopes": ["code"],
            "supports": {id: "1"} if supports is None else supports,
            "rule_paths": ["rules.md"],
            "review_path": "review.md",
            "checks_path": "checks.json",
            "test_templates": [] if test is None else ["t.test.mjs"],
            "syntax_path": None if syntax is None else "syntax.md",
            "structure_path": None if structure is None else "structure.md",
            "file_templates": [f"templates/{t['id']}.json" for t in templates],
            "cases": [],
            "source_digests": {"a.md": "a" * 64},
            "sample_profile": "node",
        }
        self.files[base + "stack.yaml"] = json.dumps(manifest)
        self.files[base + "rules.md"] = rule(f"{id}-rule") if rules is None else rules
        self.files[base + "review.md"] = review
        self.files[base + "checks.json"] = json.dumps(checks)
        for name, text in (("syntax.md", syntax), ("structure.md", structure), ("t.test.mjs", test)):
            if text is not None:
                self.files[base + name] = text
        for item in templates:
            self.files[f"{base}templates/{item['id']}.json"] = json.dumps(item)
            self.files[base + item["test"]] = "test"
        return self

    def resolve(
        self,
        scopes: dict[tuple[str, str], dict[str, str]],
        paths: tuple[str, ...] = (),
        kinds: tuple[str, ...] = FIXED,
        templates: tuple[str, ...] = (),
        **budget: int,
    ) -> Resolution:
        files, bound = list(self.files.items()), list(scopes.items())
        if self.order:
            for values in (files, bound):
                self.order.shuffle(values)
        digest = _digest(dict(files))
        policy = LibraryPolicy.model_validate(
            {
                "library_digest": digest,
                "stages": [{"stage_id": "plan", "kinds": kinds, **budget}, {"stage_id": "none", "kinds": []}],
            }
        )
        return resolve(
            parse(dict(files), digest), digest, bind(dict(bound)), policy, "plan", paths, templates
        )


def bind(scopes: dict[tuple[str, str], dict[str, str]]) -> LibraryBinding:
    return LibraryBinding(
        scopes=tuple(
            LibraryScope(path=path, stack_id=stack, versions=versions)
            for (path, stack), versions in scopes.items()
        ),
        revision=1,
        confirmed_by="owner",
        confirmed_at=datetime(2026, 12, 27, tzinfo=UTC),
    )


def ids(result: Resolution) -> set[str]:
    return {item.reference.item_id for item in result.items}


def left_out(result: Resolution) -> dict[str, str]:
    return {item.id: item.reason for item in result.omitted}


def where(result: Resolution, id: str) -> set[tuple[str, str]]:
    item = next(i for i in result.items if i.reference.item_id == id)
    return {(s.path, s.stack_id) for s in item.scopes}


def refused(code: str, call: Any) -> ResolutionError:
    with pytest.raises(ResolutionError) as exc:
        call()
    assert exc.value.code == code and str(exc.value) == code
    return exc.value


def test_digest_mismatch_is_refused() -> None:
    content = LibraryReleaseContent(format_version="1", foundation_rules=(), stacks=())
    binding = LibraryBinding(scopes=(), revision=1, confirmed_by="owner", confirmed_at=datetime.now(UTC))
    policy = LibraryPolicy(library_digest="a" * 64, stages=())
    with pytest.raises(ResolutionError) as exc:
        resolve(content, "b" * 64, binding, policy, "plan", ())
    assert exc.value.code == "digest_mismatch"


def test_stage_off_reports_reason() -> None:
    content = LibraryReleaseContent(format_version="1", foundation_rules=(), stacks=())
    binding = LibraryBinding(scopes=(), revision=1, confirmed_by="owner", confirmed_at=datetime.now(UTC))
    policy = LibraryPolicy(library_digest="a" * 64, stages=())
    result = resolve(content, "a" * 64, binding, policy, "plan", ())
    assert result.reason == "stage_off"
    assert result.items == ()


def test_real_library_scopes_do_not_leak() -> None:
    files = read_library(Path(__file__).resolve().parents[3] / "library")
    content = parse(files.files, files.digest)
    binding = LibraryBinding(
        scopes=(
            LibraryScope(
                path="apps/web",
                stack_id="nextjs",
                versions={"next": "16.4.6", "react": "19.3.1", "typescript": "5.9.3", "node": "22.23.5"},
            ),
            LibraryScope(
                path="apps/api",
                stack_id="nestjs",
                versions={"nestjs": "11.1.6", "node": "22.23.5", "typescript": "5.9.3"},
            ),
        ),
        revision=1,
        confirmed_by="owner",
        confirmed_at=datetime.now(UTC),
    )
    policy = LibraryPolicy(
        library_digest=files.digest, stages=(LibraryStagePolicy(stage_id="plan", kinds=("review",)),)
    )
    web = resolve(content, files.digest, binding, policy, "plan", ("apps/web/a.ts",))
    api = resolve(content, files.digest, binding, policy, "plan", ("apps/api/a.ts",))
    assert {s.stack_id for item in web.items for s in item.scopes} == {"nextjs", "react", "typescript"}
    assert {s.stack_id for item in api.items for s in item.scopes} == {"nestjs", "nodejs", "typescript"}


def test_unknown_binding_stack_is_refused() -> None:
    content = LibraryReleaseContent(format_version="1", foundation_rules=(), stacks=())
    binding = LibraryBinding(
        scopes=(LibraryScope(path=".", stack_id="missing", versions={}),),
        revision=1,
        confirmed_by="owner",
        confirmed_at=datetime.now(UTC),
    )
    policy = LibraryPolicy(
        library_digest="a" * 64, stages=(LibraryStagePolicy(stage_id="plan", kinds=("rule",)),)
    )
    with pytest.raises(ResolutionError) as exc:
        resolve(content, "a" * 64, binding, policy, "plan", ())
    assert exc.value.code == "unknown_stack"
    assert exc.value.ids == ("missing",)


def test_paths_choose_the_deepest_folder_and_a_parent_folder_includes_its_apps() -> None:
    release = Release().stack("a").stack("b")
    scopes = {(".", "a"): {"a": "1.0.0"}, ("apps/b", "b"): {"b": "1.0.0"}}
    assert ids(release.resolve(scopes, ("apps/b/x.ts",))) == {"b-rule", "b-review"}
    assert ids(release.resolve(scopes, ("apps/b2/x.ts",))) == {"a-rule", "a-review"}
    both = {"a-rule", "a-review", "b-rule", "b-review"}
    assert ids(release.resolve(scopes, ("apps",))) == both
    assert ids(release.resolve(scopes)) == both


def test_a_path_without_scope_is_named_and_gets_only_the_foundation() -> None:
    release = Release(rule("base")).stack("a")
    result = release.resolve({("apps/a", "a"): {"a": "1.0.0"}}, ("docs/x.md", "docs/x.md"))
    assert ids(result) == {"base"}
    assert result.unscoped_paths == ("docs/x.md",)


def test_required_stacks_come_transitively_with_the_versions_of_the_folder() -> None:
    release = Release().stack("a", requires=("b",)).stack("b", requires=("c",)).stack("c")
    result = release.resolve({("w", "a"): {"a": "1.0.0", "b": "1.2.0", "c": "1.3.0"}})
    assert where(result, "c-rule") == {("w", "c")}
    assert {"a-rule", "b-rule", "c-rule"} <= ids(result)
    # Version của công nghệ do stack khác trong cùng thư mục xác nhận cũng dùng được.
    split = release.resolve({("w", "a"): {"a": "1.0.0", "b": "1.2.0"}, ("w", "c"): {"c": "1.3.0"}})
    assert ids(split) == ids(result)


def test_missing_and_cyclic_requires_are_refused_without_the_loader() -> None:
    files = Release().stack("a", requires=("b",)).stack("b").files
    content = parse(files, _digest(files))
    by_id = {s.metadata.id: s for s in content.stacks}
    looped = by_id["b"].model_copy(
        update={"metadata": by_id["b"].metadata.model_copy(update={"requires": ("a",)})}
    )
    policy = LibraryPolicy(library_digest="a" * 64, stages=())
    for stacks in ((by_id["a"],), (by_id["a"], looped)):
        broken = content.model_copy(update={"stacks": stacks})
        refused("requires", lambda broken=broken: resolve(broken, "a" * 64, bind({}), policy, "plan", ()))


def test_versions_must_all_match_and_are_never_guessed() -> None:
    release = Release().stack("a", supports={"a": "16.4", "r": "19"})
    for versions, reason in (
        ({"a": "16.4.6", "r": "19.3.1"}, None),
        ({"a": "16.4.6"}, "version_unknown"),
        ({"a": "16.40.0", "r": "19.3.1"}, "version_mismatch"),
        ({"a": "16.4.6", "r": "18.0.0"}, "version_mismatch"),
    ):
        result = release.resolve({("w", "a"): versions})
        assert left_out(result) == ({} if reason is None else {"a": reason})
        assert bool(ids(result)) is (reason is None)
        if reason:
            assert result.omitted[0].scopes[0].path == "w"


def test_one_item_at_two_folders_comes_once_and_each_folder_keeps_its_version() -> None:
    release = Release().stack("a")
    result = release.resolve({("x", "a"): {"a": "1.1.0"}, ("y", "a"): {"a": "1.2.0"}})
    assert len(result.items) == 2
    assert where(result, "a-rule") == {("x", "a"), ("y", "a")}
    assert {s.versions["a"] for s in result.items[0].scopes} == {"1.1.0", "1.2.0"}
    assert [p.part for p in result.parts] == ["a@a=1.1.0", "a@a=1.2.0"]


def test_kinds_come_from_the_policy_of_this_stage_only() -> None:
    release = Release(rule("base")).stack("a", syntax="s", structure="t", test="u")
    scopes = {("w", "a"): {"a": "1.0.0"}}
    assert ids(release.resolve(scopes, kinds=("review", "syntax"))) == {"a-review", "a-syntax"}
    assert ids(release.resolve(scopes)) == {
        "base",
        "a-rule",
        "a-review",
        "a-syntax",
        "a-structure",
        "a-test-1",
    }
    assert release.resolve(scopes, kinds=()).items == ()


def test_unproven_checks_and_templates_are_not_given() -> None:
    release = Release().stack(
        "a",
        checks=(check("proven", "c" * 64), check("unproven", None)),
        templates=(template("done"), template("draft", state="draft"), template("old", versions={"a": "2"})),
    )
    scopes = {("w", "a"): {"a": "1.0.0"}}
    result = release.resolve(scopes)
    proven = next(i for i in result.items if i.reference.item_id == "proven")
    assert (proven.check_scope, proven.mode) == ("code", "advisory")
    assert left_out(result) == {
        "unproven": "not_verified",
        "draft": "not_verified",
        "old": "version_mismatch",
    }
    # Chưa chọn mẫu: chỉ có danh sách, không có nội dung.
    assert "done" not in ids(result)
    assert [(t.id, t.kind, t.path_pattern) for t in result.available_templates] == [
        ("done", "service", "src/{{name}}.ts")
    ]
    chosen = release.resolve(scopes, templates=("done",))
    assert "done" in ids(chosen) and chosen.available_templates == ()
    for id in ("draft", "old", "absent"):
        assert any(
            o.id == id and o.reason == "template_unavailable"
            for o in release.resolve(scopes, templates=(id,)).omitted
        )
    assert any(
        o.id == "done" and o.reason == "template_unavailable"
        for o in release.resolve(scopes, kinds=("rule",), templates=("done",)).omitted
    )


def test_required_rules_that_contradict_at_one_folder_are_refused() -> None:
    release = Release().stack("a", rules=rule("one", key="quote", value="single"))
    release.stack("b", rules=rule("two", key="quote", value="double"))
    error = refused(
        "conflict",
        lambda: release.resolve({("w", "a"): {"a": "1.0.0"}, ("w", "b"): {"b": "1.0.0"}}),
    )
    assert (error.ids, error.paths) == (("one", "two"), ("w",))
    apart = release.resolve({("x", "a"): {"a": "1.0.0"}, ("y", "b"): {"b": "1.0.0"}})
    assert {"one", "two"} <= ids(apart)


def test_required_wins_over_advisory_only_where_both_apply() -> None:
    release = Release().stack("a", rules=rule("must", key="quote", value="single"))
    release.stack("b", rules=rule("may", "advisory", key="quote", value="double"))
    scopes = {("x", "a"): {"a": "1.0.0"}, ("x", "b"): {"b": "1.0.0"}, ("y", "b"): {"b": "1.0.0"}}
    result = release.resolve(scopes)
    assert where(result, "may") == {("y", "b")}
    assert [(o.id, o.reason, o.scopes[0].path) for o in result.omitted] == [("may", "overridden", "x")]
    assert "may" not in ids(release.resolve(scopes, ("x/f.ts",)))


def test_foundation_advice_loses_only_at_the_folder_of_the_stack() -> None:
    release = Release(rule("base", "advisory", key="quote", value="double"))
    release.stack("a", rules=rule("must", key="quote", value="single")).stack("b")
    result = release.resolve({("x", "a"): {"a": "1.0.0"}, ("y", "b"): {"b": "1.0.0"}})
    assert where(result, "base") == {("y", "b")}
    assert left_out(result) == {"base": "overridden"}
    assert next(p.tokens for p in result.parts if p.part == "foundation") > 0
    assert "base" not in ids(release.resolve({("x", "a"): {"a": "1.0.0"}}))


def test_contradicting_advice_and_prose() -> None:
    advice = rule("one", "advisory", key="quote", value="a") + rule("two", "advisory", key="quote", value="b")
    scopes = {("w", "a"): {"a": "1.0.0"}}
    refused("conflict", lambda: Release().stack("a", rules=advice).resolve(scopes))
    same = rule("one", key="quote", value="a") + rule("two", key="quote", value="a") + rule("three")
    assert {"one", "two", "three"} <= ids(Release().stack("a", rules=same).resolve(scopes))


def test_budget_drops_advice_in_the_fixed_order_and_never_cuts() -> None:
    text = "x" * 300
    release = Release().stack(
        "a",
        rules=rule("must") + rule("may", "advisory"),
        review=text,
        syntax=text,
        structure=text,
        test=text,
        templates=(template("done"),),
    )
    scopes = {("w", "a"): {"a": "1.0.0"}}
    everything = release.resolve(scopes, templates=("done",))
    order = ["a-test-1", "done", "a-structure", "a-syntax", "may", "a-review"]
    limit = everything.total_tokens
    for n in range(1, len(order) + 1):
        for budget in ("stack_tokens", "total_tokens"):
            small: dict[str, Any] = {budget: limit - 1}
            result = release.resolve(scopes, templates=("done",), **small)
            assert left_out(result) == dict.fromkeys(order[:n], "budget")
            shown = [render(i.reference.item_id, i.kind, i.text, i.level) for i in result.items]
            assert [i.tokens for i in result.items] == [estimate(text) for text in shown]
        limit = result.total_tokens
        assert release.resolve(scopes, templates=("done",), stack_tokens=limit).total_tokens == limit
    error = refused("budget", lambda: release.resolve(scopes, templates=("done",), stack_tokens=limit - 1))
    assert (error.ids, error.numbers) == (("a@a=1.0.0",), (limit, limit - 1))


def test_foundation_and_total_have_their_own_limits() -> None:
    release = Release(rule("base")).stack("a").stack("b")
    scopes = {("x", "a"): {"a": "1.0.0"}, ("y", "b"): {"b": "1.0.0"}}
    base = next(p.tokens for p in release.resolve(scopes).parts if p.part == "foundation")
    assert refused("budget", lambda: release.resolve(scopes, foundation_tokens=base - 1)).ids == (
        "foundation",
    )
    required = sum(i.tokens for i in release.resolve(scopes, kinds=("rule",)).items)
    result = release.resolve(scopes, total_tokens=required)
    assert ids(result) == {"base", "a-rule", "b-rule"}
    assert refused("budget", lambda: release.resolve(scopes, total_tokens=required - 1)).ids == ("total",)


def test_order_of_files_and_scopes_never_changes_the_result() -> None:
    results = set()
    for seed in range(12):
        release = Release(rule("base", "advisory", key="k", value="0"), random.Random(seed))
        release.stack("a", rules=rule("m", key="k", value="1") + rule("n", "advisory"), syntax="y" * 60)
        release.stack("b", requires=("a",), rules=rule("p", "advisory", key="k", value="2"), review="z" * 60)
        paths = ["x/1", "y/2", "x/3"]
        random.Random(seed).shuffle(paths)
        result = release.resolve(
            {
                ("x", "b"): {"a": "1.0.0", "b": "1.0.0"},
                ("y", "b"): {"a": "1.1.0", "b": "1.0.0"},
                ("y", "a"): {"a": "1.1.0"},
            },
            tuple(paths),
            total_tokens=80,
        )
        results.add(result.model_dump_json())
    assert len(results) == 1
    assert '"budget"' in results.pop()


STAGE_KINDS = {
    "plan": ("rule", "structure", "check", "test_template", "file_template"),
    "implement": ("rule", "syntax", "test_template", "file_template"),
    "review": ("rule", "review", "check"),
}


@pytest.mark.parametrize("stage", STAGE_KINDS)
def test_every_real_stack_fits_the_budget_of_each_stage(stage: str) -> None:
    files = read_library(Path(__file__).resolve().parents[3] / "library")
    content = parse(files.files, files.digest)
    policy = default_policy(files.digest)
    exact = {
        "next": "16.4.6",
        "react": "19.3.1",
        "typescript": "5.9.3",
        "node": "22.23.5",
        "python": "3.12.3",
    }
    for stack in content.stacks:
        own = {k: f"{v}.0" if v.count(".") < 2 else v for k, v in stack.metadata.supports.items()}
        binding = bind({("w", stack.metadata.id): own | exact})
        result = resolve(content, files.digest, binding, policy, stage, ())
        assert stack.metadata.id + "-review" in ids(result) or stage != "review"
        assert "budget" not in left_out(result).values(), stack.metadata.id
        assert next(p.tokens for p in result.parts if p.part == "foundation") <= 1170
