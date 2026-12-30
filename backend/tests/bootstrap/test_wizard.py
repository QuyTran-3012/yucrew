from pathlib import Path

import pytest

from aegisflow.bootstrap.templates import load_templates, render_tree
from aegisflow.bootstrap.wizard import preview

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(
    "profile,integrations,domains", [("P1", (), ()), ("P2", ("mail",), ()), ("P3", (), ("billing",))]
)
def test_preview_covers_tree(profile, integrations, domains):
    template = load_templates(ROOT).templates["next-web"]["1.0.1"]
    options = {
        "project_name": "Demo",
        "package_name": "demo",
        "description": "",
        "integrations": integrations,
        "domains": domains,
        "profile": profile,
    }
    tree = render_tree(template, options)
    result = preview(template, options, "off")
    assert result.digest == tree.digest
    assigned = [path for task in result.plan for path in task.allowedFiles]
    assert sorted(assigned) == sorted(file.path for file in tree.files)
    assert len(assigned) == len(set(assigned))
    assert "src/app" in result.diagram.nodes
    assert {(e.source, e.target) for e in result.diagram.edges} >= {
        ("src/app", "src/features/welcome"),
        ("src/features/welcome", "src/shared"),
    }
    assert result.diagram.forbidden == template.boundaries
    if profile == "P2":
        assert "src/adapters/mail" in result.diagram.nodes
    if profile == "P3":
        assert "src/domains/billing" in result.diagram.nodes
    assert next(file for file in result.files if file.path == template.lockfile).content is None


def test_p2_empty_has_same_files_as_p1():
    template = load_templates(ROOT).templates["next-web"]["1.0.1"]
    options = {
        "project_name": "Demo",
        "package_name": "demo",
        "description": "",
        "integrations": (),
        "domains": (),
    }
    one = preview(template, options | {"profile": "P1"}, "off")
    two = preview(template, options | {"profile": "P2"}, "off")

    def code(result):  # bản ghi nguồn gốc có ghi profile nên luôn khác nhau
        return [file for file in result.files if file.path != ".aegisflow/template.json"]

    assert code(one) == code(two) and len(code(one)) == len(one.files) - 1
