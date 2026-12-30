from typing import Any, cast, get_args

import pytest
from pydantic import ValidationError

from aegisflow.contracts.library import LibraryKind, LibrarySource, revocation_blocks


def test_source_requires_exactly_one_location():
    data = dict(
        path=None,
        url=None,
        anchor=None,
        source_digest=None,
        author=None,
        license=None,
        attribution=None,
        scope="all",
        parent_digest=None,
        accessed=None,
        repository=None,
    )
    with pytest.raises(ValidationError):
        LibrarySource.model_validate(data)


def test_revocation_table():
    assert len(get_args(LibraryKind)) == 8
    for kind in get_args(LibraryKind):
        for pinned in (False, True):
            for later_attempt in (False, True):
                assert revocation_blocks("rights", kind, pinned=pinned, later_attempt=later_attempt)
                expected = not pinned or (kind == "case" and later_attempt)
                assert (
                    revocation_blocks("outdated", kind, pinned=pinned, later_attempt=later_attempt)
                    == expected
                )


def test_documented_examples():
    import json
    import re
    from pathlib import Path

    from aegisflow.contracts import library

    text = Path("docs/operations/library-format.md").read_text()
    examples = re.findall(r"Ví dụ (hợp lệ|không hợp lệ) \(`(\w+)`\):\s*```json\s*(.*?)\s*```", text, re.S)
    assert len(examples) == 16
    for validity, kind, payload in examples:
        model = getattr(library, "Library" + "".join(part.title() for part in kind.split("_")))
        if kind == "stack" and validity == "không hợp lệ":
            continue  # Vòng phụ thuộc được kiểm giữa các file.
        if validity == "hợp lệ":
            model.model_validate(json.loads(payload))
        else:
            with pytest.raises(ValidationError):
                model.model_validate(json.loads(payload))


def test_every_stack_manifest():
    import json
    from pathlib import Path

    from aegisflow.contracts.library import LibraryStack

    manifests = list(Path("library/stacks").glob("*/stack.yaml"))
    assert manifests
    for path in manifests:
        assert LibraryStack.model_validate(json.loads(path.read_text())).id == path.parent.name


def test_frozen_and_unknown_fields():
    from aegisflow.contracts.library import LibraryRelease

    release = LibraryRelease(state="draft", version="1", digest="a" * 64, receipt=None)
    with pytest.raises(ValidationError):
        release.version = "2"
    with pytest.raises(ValidationError):
        LibraryRelease.model_validate({**release.model_dump(), "other": "value"})


def test_item_digest_stable_with_key_order():
    from hashlib import sha256

    from aegisflow.contracts.base import canonical_json
    from aegisflow.contracts.library import LibraryItem

    data = {"id": "item", "kind": "rule", "content": "text"}
    digest = sha256(canonical_json(data)).hexdigest()
    first = LibraryItem.model_validate({**data, "digest": digest})
    second = LibraryItem.model_validate(dict(reversed(list({**data, "digest": digest}.items()))))
    assert first.digest == second.digest
    with pytest.raises(ValidationError):
        LibraryItem.model_validate({**data, "content": "changed", "digest": digest})


def test_release_content_models_rules_and_stack_sections():
    from aegisflow.contracts.library import LibraryReleaseContent, LibraryStackContent

    assert {
        "metadata",
        "rules",
        "review",
        "checks",
        "cases",
        "syntax",
        "structure",
        "file_templates",
        "test_templates",
    } <= set(LibraryStackContent.model_fields)
    assert {"format_version", "foundation_rules", "stacks"} <= set(LibraryReleaseContent.model_fields)


def test_node_agrees_on_manifest_mutations(tmp_path):
    import json
    import shutil
    import subprocess
    from pathlib import Path

    from aegisflow.contracts.library import LibraryStack

    root = Path("library")
    target = tmp_path / "library"
    shutil.copytree(root, target)
    manifest = target / "stacks/nodejs/stack.yaml"
    original = json.loads(manifest.read_text())
    changes = [
        ("sample_profile", "x"),
        ("sample_profile", "x" * 1024),
        ("sample_profile", ""),
        ("sample_profile", "x" * 1025),
        ("sample_profile", None),
        ("sample_profile", 1),
        ("content_version", "1"),
        ("content_version", ""),
        ("content_version", "x" * 1024),
        ("content_version", "x" * 1025),
        ("detect_packages", []),
        ("detect_packages", ["a"] * 256),
        ("detect_packages", ["a"] * 257),
        ("detect_packages", [""]),
        ("detect_packages", None),
        ("scopes", []),
        ("scopes", ["a"]),
        ("scopes", ["a"] * 256),
        ("scopes", ["a"] * 257),
        ("scopes", [""]),
        ("supports", {}),
        ("supports", {"a": "1"}),
        ("supports", {"": "1"}),
        ("supports", {"a": ""}),
        ("unknown_field", "x"),
        ("detector_ids", ["BAD_ID"]),
    ]
    for field, value in changes:
        data = {**original, field: value}
        manifest.write_text(json.dumps(data))
        result = subprocess.run(
            ["node", "tools/library/validate.mjs", str(target), "--json"],
            capture_output=True,
            check=False,
            timeout=20,
            text=True,
        )
        output = json.loads(result.stdout)
        node_ok = not any(error["file"] == "stacks/nodejs/stack.yaml" for error in output["errors"])
        try:
            LibraryStack.model_validate(data)
            python_ok = True
        except ValidationError:
            python_ok = False
        assert python_ok == node_ok, field


def test_outdated_unknown_kind_denied():
    assert revocation_blocks("outdated", cast(Any, "unknown"), pinned=True, later_attempt=False)
    assert not revocation_blocks("outdated", "case", pinned=True, later_attempt=False)


def test_binding_rejects_non_exact_version():
    from aegisflow.contracts.library import LibraryScope

    LibraryScope.model_validate({"path": "app", "stack_id": "nodejs", "versions": {"nodejs": "1.2.3"}})
    with pytest.raises(ValidationError):
        LibraryScope.model_validate({"path": "app", "stack_id": "nodejs", "versions": {"nodejs": "^1.2.3"}})


def test_binding_rejects_size_above_limit():
    from aegisflow.contracts.library import LibraryBinding

    with pytest.raises(ValidationError):
        LibraryBinding.model_validate(
            {
                "scopes": [],
                "revision": 1,
                "confirmed_by": "a" * (1024 * 1024),
                "confirmed_at": "2026-12-27T00:00:00Z",
            }
        )


def test_release_metadata_has_digest():
    import json
    import re
    from hashlib import sha256
    from pathlib import Path

    from aegisflow.contracts.base import canonical_json, digest_of
    from aegisflow.contracts.library import LibraryRule, LibraryRuleContent

    text = Path("docs/operations/library-format.md").read_text()
    match = re.search(r"Ví dụ hợp lệ \(`rule`\):\s*```json\s*(.*?)\s*```", text, re.S)
    assert match is not None
    rule = LibraryRule.model_validate(json.loads(match.group(1)))
    item = {"id": "prose", "kind": "rule", "content": "text"}
    item["digest"] = sha256(canonical_json(item)).hexdigest()
    data = {"metadata": rule, "metadata_digest": digest_of(rule), "prose": item}
    LibraryRuleContent.model_validate(data)
    with pytest.raises(ValidationError):
        LibraryRuleContent.model_validate({**data, "metadata_digest": "a" * 64})


def test_node_agrees_on_other_source_object_mutations(tmp_path):
    import copy
    import json
    import re
    import shutil
    import subprocess
    from pathlib import Path

    from aegisflow.contracts import library

    text = Path("docs/operations/library-format.md").read_text()
    examples = re.findall(r"Ví dụ hợp lệ \(`(\w+)`\):\s*```json\s*(.*?)\s*```", text, re.S)
    valid = {kind: json.loads(payload) for kind, payload in examples}
    root = tmp_path / "library"
    root.mkdir()
    shutil.copy("library/format.json", root / "format.json")
    folder = root / "stacks" / "stack-one"
    (folder / "cases").mkdir(parents=True)
    (folder / "templates").mkdir()
    mutations = [
        ("source", "scope", ""),
        ("source", "scope", "x" * 1025),
        ("source", "repository", None),
        ("source", "path", None),
        ("source", "source_digest", "x"),
        ("source", "anchor", "ok"),
        ("verification", "date", "bad"),
        ("verification", "date", "2026-12-27"),
        ("verification", "argv", [""]),
        ("verification", "argv", []),
        ("rule", "level", "bad"),
        ("rule", "value", "x"),
        ("rule", "principles", ["bad"]),
        ("rule", "version", ""),
        ("case", "version_independent", 1),
        ("case", "origin", "real"),
        ("case", "state", "verified"),
        ("case", "version_independent", False),
        ("case", "title", ""),
        ("case", "symptom", "x" * 4097),
        ("case", "symptom", "x" * 4096),
        ("check", "mode", "blocking"),
        ("check", "timeout_s", 0),
        ("check", "timeout_s", 1048576),
        ("check", "timeout_s", 1048577),
        ("file_template", "state", "approved"),
        ("file_template", "kind", ""),
        ("file_template", "content", "x" * 65537),
        ("file_template", "placeholders", ["unused"]),
    ]
    schema_codes = {
        "unknown_field",
        "required",
        "type",
        "limit",
        "pattern",
        "map_key",
        "condition",
        "placeholders",
    }
    for kind, field, value in mutations:
        data = copy.deepcopy(valid[kind])
        data[field] = value
        if kind in ("source", "verification"):
            parent_kind = "rule" if kind == "source" else "case"
            parent = copy.deepcopy(valid[parent_kind])
            if kind == "source":
                parent["sources"] = [data]
            else:
                parent["verification"] = data
            node_data = parent
            file_kind = parent_kind
        else:
            node_data = data
            file_kind = kind
        if file_kind == "rule":
            path = folder / "rules.md"
            payload = (
                "### Rule\n```json library-rule\n"
                + json.dumps(node_data)
                + "\n```\nSai: Đúng: Kiểm: Không áp dụng khi:\n"
            )
        else:
            name = {"case": "cases/01.json", "check": "checks.json", "file_template": "templates/one.json"}[
                file_kind
            ]
            path = folder / name
            payload = json.dumps([node_data] if file_kind == "check" else node_data)
        path.write_text(payload)
        result = subprocess.run(
            ["node", "tools/library/validate.mjs", str(root), "--json"],
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
        errors = json.loads(result.stdout)["errors"]
        node_ok = not any(
            e["file"] == path.relative_to(root).as_posix() and e["code"] in schema_codes for e in errors
        )
        model = getattr(library, "Library" + "".join(part.title() for part in kind.split("_")))
        try:
            model.model_validate(data)
            python_ok = True
        except ValidationError:
            python_ok = False
        assert python_ok == node_ok, (kind, field)
        path.unlink()


def test_absent_optional_stack_templates_are_none():
    import json
    from pathlib import Path

    from aegisflow.contracts.library import LibraryStack

    data = json.loads(Path("library/stacks/nodejs/stack.yaml").read_text())
    data.pop("file_templates", None)
    assert LibraryStack.model_validate(data).file_templates is None
    with pytest.raises(ValidationError):
        LibraryStack.model_validate({**data, "file_templates": None})


def test_optional_stack_round_trip():
    import json
    from pathlib import Path

    from aegisflow.contracts.library import LibraryStack

    data = json.loads(Path("library/stacks/nodejs/stack.yaml").read_text())
    data.pop("file_templates", None)
    stack = LibraryStack.model_validate(data)
    assert LibraryStack.model_validate(stack.model_dump(mode="json")) == stack


def test_release_content_enforces_size():
    from aegisflow.contracts.library import LibraryReleaseContent

    data = {"format_version": "1", "foundation_rules": [], "stacks": []}
    LibraryReleaseContent.model_validate(data)
    with pytest.raises(ValidationError):
        LibraryReleaseContent.model_validate({**data, "format_version": "x" * (8 * 1024 * 1024)})


def test_item_must_be_in_the_section_of_its_kind():
    import json
    from hashlib import sha256
    from pathlib import Path

    from aegisflow.contracts.base import canonical_json, digest_of
    from aegisflow.contracts.library import LibraryStack, LibraryStackContent

    def item(kind: str) -> dict[str, str]:
        data = {"id": "x", "kind": kind, "content": "text"}
        return {**data, "digest": sha256(canonical_json(data)).hexdigest()}

    stack = LibraryStack.model_validate(json.loads(Path("library/stacks/nodejs/stack.yaml").read_text()))
    valid = {
        "metadata": stack,
        "metadata_digest": digest_of(stack),
        "rules": [],
        "review": item("review"),
        "checks": [item("check")],
        "cases": [item("case")],
        "syntax": item("syntax"),
        "structure": item("structure"),
        "file_templates": {"a": item("file_template")},
        "test_templates": {"a": item("test_template")},
    }
    LibraryStackContent.model_validate(valid)
    for field, value in valid.items():
        if field in ("metadata", "metadata_digest", "rules"):
            continue
        wrong = item("case" if field == "review" else "rule")
        changed = [wrong] if isinstance(value, list) else {"a": wrong} if "templates" in field else wrong
        with pytest.raises(ValidationError):
            LibraryStackContent.model_validate({**valid, field: changed})
    with pytest.raises(ValidationError):
        LibraryStackContent.model_validate({**valid, "metadata_digest": "a" * 64})


def test_binding_refuses_repeated_and_unsafe_paths():
    from aegisflow.contracts.library import LibraryBinding

    def binding(*paths: str) -> dict[str, Any]:
        scopes = [{"path": p, "stack_id": "nodejs", "versions": {"nodejs": "22"}} for p in paths]
        return {
            "scopes": scopes,
            "revision": 1,
            "confirmed_by": "a",
            "confirmed_at": "2026-12-27T00:00:00Z",
        }

    LibraryBinding.model_validate(binding("web", "api"))
    with pytest.raises(ValidationError, match="duplicate scope"):
        LibraryBinding.model_validate(binding("web", "web"))
    both = binding("web", "web")
    both["scopes"] = [
        {"path": "web", "stack_id": "nextjs", "versions": {"next": "16.4.6", "node": "22"}},
        {"path": "web", "stack_id": "postgresql", "versions": {"postgresql": "17", "node": "22"}},
    ]
    LibraryBinding.model_validate(both)
    both["scopes"][1]["versions"] = {"postgresql": "17", "node": "20"}
    with pytest.raises(ValidationError, match="conflicting versions"):
        LibraryBinding.model_validate(both)
    for path in ("../web", "web/../api", "./web", "/web", "web//api", "web\\api", "web\napi", ""):
        with pytest.raises(ValidationError):
            LibraryBinding.model_validate(binding(path))
