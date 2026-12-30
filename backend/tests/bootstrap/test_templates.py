import json
import re
from pathlib import Path

import pytest

from aegisflow.bootstrap.templates import (
    TemplateError,
    _safe_path,
    load_templates,
    render_tree,
)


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


def test_same_input_same_digest_and_each_option_changes_it(tmp_path):
    registry = load_templates(make_template(tmp_path))
    template = registry.templates["demo"]["1.0.0"]
    first = render_tree(template, options())
    assert first.digest == render_tree(template, options()).digest
    for change in ("project_name", "package_name", "description", "integrations", "domains"):
        changed = options(
            **{
                change: ("auth",)
                if change in {"integrations", "domains"}
                else "changed"
                if change == "package_name"
                else "Changed"
            }
        )
        assert render_tree(template, changed).digest != first.digest


def test_values_are_escaped_once_and_rendered_json_parses(tmp_path):
    registry = load_templates(make_template(tmp_path))
    template = registry.templates["demo"]["1.0.0"]
    strange = 'quote " ${x}\n{{package_name}}'
    tree = render_tree(template, options(project_name=strange, description=strange))
    package = json.loads(next(file.content for file in tree.files if file.path == "package.json"))
    assert package["displayName"] == strange
    assert package["description"] == strange


@pytest.mark.parametrize(
    "path", ["../escape", "/absolute", "a\\b", "CON", "bad\x01name", ".env", "src/.env.local"]
)
def test_unsafe_file_paths_are_refused(tmp_path, path):
    if path in {"../escape", "/absolute", "a\\b", "bad\x01name"}:
        assert not _safe_path(path)
        return
    with pytest.raises(TemplateError):
        load_templates(make_template(tmp_path, {path: "x", "package-lock.json": "{}"}))


def test_case_conflict_symlink_executable_oversize_and_invalid_utf8_refused(tmp_path):
    for files in ({"A.ts": "a", "a.ts": "b"},):
        with pytest.raises(TemplateError):
            load_templates(make_template(tmp_path / str(len(files)), files | {"package-lock.json": "{}"}))
    root = make_template(tmp_path / "link")
    f = root / "config/templates/demo/1.0.0/files/linked.ts"
    f.symlink_to(f.parent / "src/app/page.tsx")
    with pytest.raises(TemplateError):
        load_templates(root)
    root = make_template(tmp_path / "exec")
    (root / "config/templates/demo/1.0.0/files/src/app/page.tsx").chmod(0o755)
    with pytest.raises(TemplateError):
        load_templates(root)
    for body in (b"x" * (256 * 1024 + 1), b"\xff"):
        root = make_template(tmp_path / str(len(body)))
        (root / "config/templates/demo/1.0.0/files/src/app/page.tsx").write_bytes(body)
        with pytest.raises(TemplateError):
            load_templates(root)


def test_package_lifecycle_scripts_and_missing_lockfile_are_refused(tmp_path):
    for key in ("preinstall", "install", "postinstall", "prepare"):
        root = make_template(
            tmp_path / key,
            {"package.json": json.dumps({"scripts": {key: "echo x"}}), "package-lock.json": "{}"},
        )
        with pytest.raises(TemplateError):
            load_templates(root)
    root = make_template(tmp_path / "missing", {"package.json": "{}"})
    with pytest.raises(TemplateError):
        load_templates(root)


def test_unknown_yaml_keys_are_refused(tmp_path):
    root = make_template(tmp_path)
    path = root / "config/templates/demo/1.0.0/template.yaml"
    path.write_text(path.read_text() + "surprise: true\n")
    with pytest.raises(TemplateError):
        load_templates(root)


def test_duplicate_yaml_keys_are_refused(tmp_path):
    root = make_template(tmp_path)
    path = root / "config/templates/demo/1.0.0/template.yaml"
    path.write_text(path.read_text() + "status: approved\n")
    with pytest.raises(TemplateError):
        load_templates(root)


def test_unknown_variable_and_invalid_option_are_refused_without_echo(tmp_path):
    root = make_template(tmp_path, {"package.json": '{"name":"{{unknown}}"}', "package-lock.json": "{}"})
    with pytest.raises(TemplateError):
        load_templates(root)
    root = make_template(tmp_path / "option")
    template = load_templates(root).templates["demo"]["1.0.0"]
    with pytest.raises(TemplateError) as error:
        render_tree(template, options(package_name="unsafe/name"))
    assert "unsafe/name" not in str(error.value)


def test_render_rejects_forbidden_resolved_import(tmp_path):
    root = make_template(
        tmp_path,
        {
            "package.json": '{"name":"{{package_name}}"}',
            "package-lock.json": "{}",
            "src/app/page.tsx": "export const page = true;\n",
            "src/domains/{domain}/page.ts": "import { page } from '@/app/page';\nexport { page };\n",
        },
    )
    template = load_templates(root).templates["demo"]["1.0.0"]
    with pytest.raises(TemplateError) as error:
        render_tree(template, options(domains=("billing",), profile="P3"))
    assert error.value.code == "boundary_violation"


def test_generated_eslint_rule_uses_declared_boundary(tmp_path):
    root = make_template(
        tmp_path,
        {
            "package.json": '{"name":"{{package_name}}"}',
            "package-lock.json": '{"packages":{"":{"dependencies":{},"devDependencies":{}}}}',
            "src/domains/{domain}/page.ts": "export {};\n",
        },
    )
    template = load_templates(root).templates["demo"]["1.0.0"]
    tree = render_tree(template, options(domains=("billing",), profile="P3"))
    eslint = next(file.content for file in tree.files if file.path == "eslint.boundaries.mjs")
    assert '"from": "src/domains"' in eslint
    assert '"src/app"' in eslint and '"isolateChildren": true' in eslint


def test_withdrawn_template_cannot_render(tmp_path):
    root = make_template(tmp_path)
    path = root / "config/templates/demo/1.0.0/template.yaml"
    path.write_text(path.read_text().replace("status: approved", "status: withdrawn"))
    with pytest.raises(TemplateError):
        render_tree(load_templates(root).templates["demo"]["1.0.0"], options())


@pytest.mark.parametrize(
    "source",
    [
        "export { page } from '@/app/page';",
        "const page = import('@/app/page');",
        "const page = require('../../app/page');",
        "import('../../app/page').then(() => {});",
        "import { x } from '@/app';",
        "import { x } from '@/domains/../app/page';",
        "import { x } from '@/domains/accounts';",
        "import { x } from '../accounts/page';",
    ],
)
def test_all_import_forms_are_checked(tmp_path, source):
    root = make_template(
        tmp_path,
        {
            "package.json": '{"name":"{{package_name}}"}',
            "package-lock.json": "{}",
            "src/app/page.tsx": "export const page = true;",
            "src/domains/{domain}/page.ts": source,
        },
    )
    template = load_templates(root).templates["demo"]["1.0.0"]
    with pytest.raises(TemplateError, match="boundary_violation"):
        render_tree(template, options(domains=("billing",), profile="P3"))


def test_variables_restricted_and_per_path_variables_render(tmp_path):
    root = make_template(
        tmp_path,
        {
            "package.json": '{"name":"{{package_name}}","description":"{{description}}"}',
            "package-lock.json": '{"packages":{"":{"dependencies":{},"devDependencies":{}}}}',
            "src/app/page.tsx": 'export const text = "{{description}}";\n',
        },
    )
    template = load_templates(root).templates["demo"]["1.0.0"]
    strange = 'đôi " \\ ${x} </script> {{description}}'
    tree = render_tree(template, options(description=strange))
    script = next(f.content for f in tree.files if f.path == "src/app/page.tsx")
    match = re.search(r'"((?:\\.|[^"\\])*)"', script)
    assert match is not None
    rendered = match.group(1)
    assert json.loads('"' + rendered + '"') == strange
    for index, content in enumerate(
        (
            "const x = '{{description}}';",
            "const x = `{{description}}`;",
            "// {{description}}",
            "<p>{{description}}</p>",
        )
    ):
        with pytest.raises(TemplateError, match="variable_context"):
            bad = load_templates(
                make_template(
                    tmp_path / str(index),
                    {
                        "package.json": '{"name":"{{package_name}}"}',
                        "package-lock.json": "{}",
                        "src/app/page.tsx": content,
                    },
                )
            ).templates["demo"]["1.0.0"]
            render_tree(bad, options())


def test_generated_boundaries_use_separate_reserved_file_and_domain_rules(tmp_path):
    root = make_template(
        tmp_path,
        {
            "package.json": '{"name":"{{package_name}}"}',
            "package-lock.json": "{}",
            "eslint.config.mjs": "export default [];\n",
            "src/domains/{domain}/page.ts": "export {};\n",
        },
    )
    template = load_templates(root).templates["demo"]["1.0.0"]
    tree = render_tree(template, options(domains=("billing", "accounts"), profile="P3"))
    paths = {f.path for f in tree.files}
    assert "eslint.boundaries.mjs" in paths
    assert "eslint.config.mjs" in paths
    assert "src/domains/billing/page.ts" in paths and "src/domains/accounts/page.ts" in paths


def test_duplicate_and_too_many_list_options_are_refused(tmp_path):
    root = make_template(
        tmp_path,
        {
            "package.json": '{"name":"{{package_name}}"}',
            "package-lock.json": "{}",
            "src/adapters/{integration}/adapter.ts": 'export const name = "{{integration}}";\n',
        },
    )
    template = load_templates(root).templates["demo"]["1.0.0"]
    for values in (("one", "one"), tuple(f"x{i}" for i in range(21))):
        with pytest.raises(TemplateError):
            render_tree(template, options(integrations=values, profile="P2"))
    with pytest.raises(TemplateError, match="invalid_option"):
        render_tree(template, options(integrations="one", profile="P2"))
    with pytest.raises(TemplateError, match="unsafe_path"):
        render_tree(template, options(integrations=("con",), profile="P2"))


def test_case_conflicts_created_by_rendering_are_refused(tmp_path):
    root = make_template(
        tmp_path,
        {
            "package.json": '{"name":"{{package_name}}"}',
            "package-lock.json": "{}",
            "src/adapters/{integration}/adapter.ts": 'export const name = "{{integration}}";\n',
            "src/adapters/payments/adapter.ts": "export {};\n",
        },
    )
    template = load_templates(root).templates["demo"]["1.0.0"]
    with pytest.raises(TemplateError, match="case_conflict"):
        render_tree(template, options(integrations=("payments",), profile="P2"))


def test_markdown_variables_escape_html_and_link_starters(tmp_path):
    root = make_template(
        tmp_path,
        {
            "package.json": '{"name":"{{package_name}}"}',
            "package-lock.json": "{}",
            "README.md": "# {{project_name}}\n\n{{description}}\n",
        },
    )
    template = load_templates(root).templates["demo"]["1.0.0"]
    tree = render_tree(template, options(project_name="<script>", description="[link](url)"))
    readme = next(file.content for file in tree.files if file.path == "README.md")
    assert "&lt;script&gt;" in readme
    assert r"\[link\]" in readme


def test_per_file_variables_are_scoped_and_rendered_safely(tmp_path):
    root = make_template(
        tmp_path,
        {
            "package.json": '{"name":"{{package_name}}"}',
            "package-lock.json": "{}",
            "src/adapters/{integration}/adapter.ts": 'export const name = "{{integration}}";\n',
            "src/domains/{domain}/domain.ts": 'export const name = "{{domain}}";\n',
        },
    )
    template = load_templates(root).templates["demo"]["1.0.0"]
    p2 = render_tree(template, options(integrations=("payments",), profile="P2"))
    p3 = render_tree(template, options(domains=("billing",), profile="P3"))
    assert '"payments"' in next(f.content for f in p2.files if f.path.endswith("adapter.ts"))
    assert '"billing"' in next(f.content for f in p3.files if f.path.endswith("domain.ts"))


def test_lockfile_resolved_hosts_and_dependency_roots_are_checked(tmp_path):
    package = '{"name":"{{package_name}}","dependencies":{"left-pad":"1.0.0"}}'
    lock_template = '{"packages":{"":{"dependencies":{"left-pad":"1.0.0"}},"node_modules/left-pad":{"resolved":"https://outside.invalid/left-pad.tgz"}}}'
    root = make_template(tmp_path, {"package.json": package, "package-lock.json": lock_template})
    with pytest.raises(TemplateError, match="lockfile_host"):
        load_templates(root)
    root = make_template(
        tmp_path / "mismatch",
        {
            "package.json": package,
            "package-lock.json": '{"packages":{"":{"dependencies":{}}}}',
        },
    )
    with pytest.raises(TemplateError, match="lockfile_mismatch"):
        load_templates(root)


def test_a_domain_may_import_its_own_files_and_shared(tmp_path):
    root = make_template(
        tmp_path,
        {
            "package.json": '{"name":"{{package_name}}"}',
            "package-lock.json": "{}",
            "src/domains/{domain}/page.ts": "import './rule';\nimport '@/shared/ui/button';\nimport 'zod';",
        },
    )
    template = load_templates(root).templates["demo"]["1.0.0"]
    assert render_tree(template, options(domains=("billing", "accounts"), profile="P3")).files


def test_variables_need_a_file_type_that_can_be_escaped(tmp_path):
    files = {"package.json": "{}", "package-lock.json": "{}", "src/app/page.css": "/* {{project_name}} */"}
    with pytest.raises(TemplateError, match="variable_context"):
        load_templates(make_template(tmp_path, files))
