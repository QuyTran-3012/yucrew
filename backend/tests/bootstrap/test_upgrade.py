import json
import shutil
from pathlib import Path

import pytest

from aegisflow.bootstrap.templates import TemplateError, load_templates, render_tree
from aegisflow.bootstrap.upgrade import UpgradeError, apply_upgrade, plan_upgrade


def make_template(root: Path, files: dict[str, str] | None = None) -> Path:
    directory = root / "config/templates/demo/1.0.0"
    (directory / "files").mkdir(parents=True)
    (directory / "template.yaml").write_text(
        """id: demo
version: 1.0.0
status: approved
stack: next
lockfile: package-lock.json
inputs:
  project_name: {type: string, pattern: '^[\\s\\S]+$', max_length: 80}
  package_name: {type: string, pattern: '^[a-z0-9-]+$', max_length: 80}
  description: {type: string, pattern: '^[\\s\\S]*$', max_length: 200}
  integrations: {type: list, pattern: '^[a-z0-9-]*$', max_length: 40}
  domains: {type: list, pattern: '^[a-z0-9-]*$', max_length: 40}
profiles:
  P1: [src/app/page.tsx]
  P2: ["src/adapters/{integration}", src/adapters/payments]
  P3: [src/app, "src/domains/{domain}"]
commands:
  install: [npm, ci]
  dev: [npm, run, dev]
  build: [npm, run, build]
  lint: [npm, run, lint]
  typecheck: [npm, run, typecheck]
  test: [npm, test]
hosts: [registry.npmjs.org]
rules: [safe-rule]
skills: [safe-skill]
boundaries:
  - {from: src/domains, may_not_import: [src/app], isolate_children: true}
"""
    )
    content = files or {
        "package.json": (
            '{"name":"{{package_name}}","displayName":"{{project_name}}","description":"{{description}}"}'
        ),
        "package-lock.json": '{"packages":{"":{"dependencies":{},"devDependencies":{}}}}',
        "src/app/page.tsx": "export default function Page(){return null}\n",
    }
    for name, value in content.items():
        target = directory / "files" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(value)
    return root


def options(**changes):
    value = {
        "project_name": "Demo",
        "package_name": "demo",
        "description": "Example",
        "integrations": (),
        "domains": (),
    }
    value.update(changes)
    return value


class Tree:
    def __init__(self, files):
        self.files = files
        self.commit = "a" * 40

    def paths(self):
        return tuple((path, "file") for path in self.files)

    def read(self, path, max_bytes=1024 * 1024):
        data = self.files[path]
        if len(data) > max_bytes:
            raise ValueError("too_large")
        return data


def setup(tmp_path):
    make_template(tmp_path)
    base = tmp_path / "config/templates/demo"
    shutil.copytree(base / "1.0.0", base / "1.1.0")
    meta = base / "1.1.0/template.yaml"
    meta.write_text(meta.read_text().replace("version: 1.0.0", "version: 1.1.0"))
    (base / "1.1.0/files/new.md").write_text("new")
    registry = load_templates(tmp_path)
    old = render_tree(registry.templates["demo"]["1.0.0"], options())
    return registry, Tree({f.path: f.content.encode() for f in old.files})


def test_record_and_add_and_stable_plan(tmp_path):
    registry, tree = setup(tmp_path)
    record = json.loads(tree.files[".aegisflow/template.json"])
    assert record["version"] == "1.0.0"
    plan = plan_upgrade(registry, tree, to_version="1.1.0")
    assert next(f.action for f in plan.files if f.path == "new.md") == "add"
    assert plan.digest == plan_upgrade(registry, tree, to_version="1.1.0").digest
    assert apply_upgrade(plan, tree)["new.md"] == b"new"


def test_tampered_record_rejected(tmp_path):
    registry, tree = setup(tmp_path)
    record = json.loads(tree.files[".aegisflow/template.json"])
    record["version"] = "1.1.0"
    tree.files[".aegisflow/template.json"] = json.dumps(record).encode()
    with pytest.raises(UpgradeError, match="record_invalid"):
        plan_upgrade(registry, tree, to_version="1.1.0")


@pytest.mark.parametrize(
    ("old", "new", "project", "action"),
    [
        ("a", "a", "a", "unchanged"),
        ("a", "b", "a", "update"),
        (None, "b", None, "add"),
        ("a", None, "a", "remove"),
        ("a", "a", "edited", "keep"),
        ("a", "b", "b", "same"),
        ("a", "b", "edited", "conflict"),
        ("a", None, "edited", "conflict"),
        ("a", "b", None, "conflict"),
        (None, "b", "edited", "conflict"),
    ],
)
def test_three_way_actions(tmp_path, old, new, project, action):
    make_template(tmp_path)
    base = tmp_path / "config/templates/demo"
    if old is not None:
        (base / "1.0.0/files/item.md").write_text(old)
    shutil.copytree(base / "1.0.0", base / "1.1.0")
    meta = base / "1.1.0/template.yaml"
    meta.write_text(meta.read_text().replace("version: 1.0.0", "version: 1.1.0"))
    target = base / "1.1.0/files/item.md"
    if new is None:
        target.unlink(missing_ok=True)
    else:
        target.write_text(new)
    registry = load_templates(tmp_path)
    rendered = render_tree(registry.templates["demo"]["1.0.0"], options())
    tree = Tree({f.path: f.content.encode() for f in rendered.files})
    if project is None:
        tree.files.pop("item.md", None)
    else:
        tree.files["item.md"] = project.encode()
    plan = plan_upgrade(registry, tree, to_version="1.1.0")
    assert next(f.action for f in plan.files if f.path == "item.md") == action


@pytest.mark.parametrize("change", ["options", "hash", "extra", "oversized", "digest"])
def test_record_validation(tmp_path, change):
    registry, tree = setup(tmp_path)
    record = json.loads(tree.files[".aegisflow/template.json"])
    if change == "options":
        record["options"]["package_name"] = "../bad"
    elif change == "hash":
        record["files"]["package.json"] = "0" * 64
    elif change == "extra":
        record["extra"] = True
    elif change == "digest":
        record["digest"] = "0" * 64
    tree.files[".aegisflow/template.json"] = (
        b" " * (1024 * 1024 + 1) if change == "oversized" else json.dumps(record).encode()
    )
    with pytest.raises(UpgradeError, match="record_invalid"):
        plan_upgrade(registry, tree, to_version="1.1.0")


def test_conflicts_require_all_decisions(tmp_path):
    registry, tree = setup(tmp_path)
    tree.files["new.md"] = b"owner"
    tree.files["New.md"] = b"owner"
    plan = plan_upgrade(registry, tree, to_version="1.1.0")
    with pytest.raises(UpgradeError, match="conflicts_open"):
        apply_upgrade(plan, tree)
    changes = apply_upgrade(plan, tree, resolved_conflicts={"new.md"})
    assert "new.md" not in changes
    assert ".aegisflow/template.json" in changes


def test_withdrawn_and_numeric_versions(tmp_path):
    registry, tree = setup(tmp_path)
    versions = dict(registry.templates["demo"])
    old = versions.pop("1.0.0")
    newer = versions.pop("1.1.0")
    versions["1.0.0"] = old.model_copy(update={"status": "withdrawn"})
    versions["1.1.0"] = newer.model_copy(update={"status": "withdrawn"})
    registry = registry.model_copy(update={"templates": {"demo": versions}})
    with pytest.raises(TemplateError, match="template_withdrawn"):
        render_tree(versions["1.0.0"], options())
    with pytest.raises(UpgradeError, match="template_withdrawn"):
        plan_upgrade(registry, tree, to_version="1.1.0")
    versions["1.1.0"] = newer
    assert plan_upgrade(registry, tree, to_version="1.1.0")
    versions["1.9.0"] = old.model_copy(update={"version": "1.9.0", "status": "withdrawn"})
    versions["1.10.0"] = newer.model_copy(update={"version": "1.10.0"})
    old_tree = render_tree(old.model_copy(update={"version": "1.9.0"}), options())
    tree = Tree({f.path: f.content.encode() for f in old_tree.files})
    assert plan_upgrade(registry, tree, to_version="1.10.0")
    with pytest.raises(UpgradeError, match="not_newer"):
        plan_upgrade(registry, tree, to_version="1.1.0")


def test_missing_record_and_new_input(tmp_path):
    registry, tree = setup(tmp_path)
    saved = tree.files.pop(".aegisflow/template.json")
    with pytest.raises(UpgradeError, match="not_from_template"):
        plan_upgrade(registry, tree, to_version="1.1.0")
    tree.files[".aegisflow/template.json"] = saved
    versions = dict(registry.templates["demo"])
    new = versions["1.1.0"]
    versions["1.1.0"] = new.model_copy(
        update={"inputs": dict(new.inputs) | {"extra": new.inputs["description"]}}
    )
    registry = registry.model_copy(update={"templates": {"demo": versions}})
    with pytest.raises(UpgradeError, match="options_needed") as exc:
        plan_upgrade(registry, tree, to_version="1.1.0")
    assert exc.value.names == ("extra",)


def test_source_tree_adapter_real_git(tmp_path):
    import os
    import subprocess

    from aegisflow.bootstrap.upgrade import SourceTreeAdapter
    from aegisflow.context.source_tree import SourceTree

    registry, tree = setup(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0")

    def git(*args):
        return subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", *args],
            cwd=repo,
            env=env,
            timeout=10,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ).stdout

    git("init", "-q")
    for path, data in tree.files.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "test")
    sha = git("rev-parse", "HEAD").decode().strip()
    plan = plan_upgrade(registry, SourceTreeAdapter(SourceTree(repo, sha)), to_version="1.1.0")
    assert next(f.action for f in plan.files if f.path == "new.md") == "add"


def test_reserved_record_refused(tmp_path):
    with pytest.raises(TemplateError, match="reserved_path"):
        load_templates(make_template(tmp_path, {".aegisflow/template.json": "{}", "package-lock.json": "{}"}))


def test_record_rejects_duplicate_keys_and_boolean_schema(tmp_path):
    registry, tree = setup(tmp_path)
    original = tree.files[".aegisflow/template.json"]
    for raw in (
        original.replace(b'"schema_version":1', b'"schema_version":true'),
        original.replace(b'"schema_version":1', b'"schema_version":1,"schema_version":1'),
    ):
        tree.files[".aegisflow/template.json"] = raw
        with pytest.raises(UpgradeError, match="record_invalid"):
            plan_upgrade(registry, tree, to_version="1.1.0")


def test_multiple_conflicts_apply_only_clean_files(tmp_path):
    registry, tree = setup(tmp_path)
    versions = dict(registry.templates["demo"])
    new = versions["1.1.0"]
    versions["1.1.0"] = new.model_copy(update={"files": dict(new.files) | {"second.md": "second"}})
    registry = registry.model_copy(update={"templates": {"demo": versions}})
    tree.files.update({"new.md": b"owner", "second.md": b"owner"})
    plan = plan_upgrade(registry, tree, to_version="1.1.0")
    for resolved in (set(), {"new.md"}):
        with pytest.raises(UpgradeError, match="conflicts_open"):
            apply_upgrade(plan, tree, resolved_conflicts=resolved)
    changes = apply_upgrade(plan, tree, resolved_conflicts={"new.md", "second.md"})
    assert set(changes) == {".aegisflow/template.json"}


@pytest.mark.parametrize("obstruction", ["NEW.md", "new.md/child", "new.md"])
def test_obstructed_paths_are_conflicts(tmp_path, obstruction):
    registry, tree = setup(tmp_path)
    tree.files[obstruction] = b"owner"
    if obstruction == "new.md":
        tree.paths = lambda: tuple(
            (path, "symlink" if path == obstruction else "file") for path in tree.files
        )
    plan = plan_upgrade(registry, tree, to_version="1.1.0")
    file = next(f for f in plan.files if f.path == "new.md")
    assert file.action == "conflict"
    assert file.reason == "path_obstructed"


def test_reserved_record_directory_refused(tmp_path):
    with pytest.raises(TemplateError, match="reserved_path"):
        load_templates(
            make_template(tmp_path, {".aegisflow/template.json/child.md": "x", "package-lock.json": "{}"})
        )


def test_apply_returns_update_remove_and_record(tmp_path):
    make_template(tmp_path)
    base = tmp_path / "config/templates/demo"
    (base / "1.0.0/files/update.md").write_text("old")
    (base / "1.0.0/files/remove.md").write_text("old")
    shutil.copytree(base / "1.0.0", base / "1.1.0")
    meta = base / "1.1.0/template.yaml"
    meta.write_text(meta.read_text().replace("version: 1.0.0", "version: 1.1.0"))
    (base / "1.1.0/files/update.md").write_text("new")
    (base / "1.1.0/files/remove.md").unlink()
    registry = load_templates(tmp_path)
    rendered = render_tree(registry.templates["demo"]["1.0.0"], options())
    tree = Tree({f.path: f.content.encode() for f in rendered.files})
    result = apply_upgrade(plan_upgrade(registry, tree, to_version="1.1.0"), tree)
    assert result["update.md"] == b"new"
    assert result["remove.md"] is None
    record = result[".aegisflow/template.json"]
    assert record is not None
    assert json.loads(record)["version"] == "1.1.0"


@pytest.mark.parametrize(("new", "action"), [("a", "keep"), ("b", "conflict")])
def test_a_project_file_that_cannot_be_read_counts_as_changed(tmp_path, new, action):
    from aegisflow.context.source_tree import SourceRejected

    registry, tree = setup(tmp_path)
    versions = dict(registry.templates["demo"])
    for version, content in (("1.0.0", "a"), ("1.1.0", new)):
        item = versions[version]
        versions[version] = item.model_copy(update={"files": dict(item.files) | {"big.md": content}})
    registry = registry.model_copy(update={"templates": {"demo": versions}})

    class Large(Tree):
        def read(self, path, max_bytes=1024 * 1024):
            if path == "big.md":
                raise SourceRejected("too_large")
            return super().read(path, max_bytes)

    rendered = render_tree(versions["1.0.0"], options())
    plan = plan_upgrade(
        registry, Large({f.path: f.content.encode() for f in rendered.files}), to_version="1.1.0"
    )
    found = next(f for f in plan.files if f.path == "big.md")
    assert (found.action, found.reason) == (action, "project_unreadable")
