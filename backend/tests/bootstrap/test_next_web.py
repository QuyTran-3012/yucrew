import os
import subprocess
from pathlib import Path

import pytest

from aegisflow.bootstrap.templates import load_templates, render_old_template, render_tree
from aegisflow.bootstrap.upgrade import plan_upgrade
from tests.delivery.test_repositories import git

ROOT = Path(__file__).resolve().parents[3]


def template(version="1.0.1"):
    return load_templates(ROOT).templates["next-web"][version]


def base():
    return {
        "project_name": "Demo",
        "package_name": "demo",
        "description": "Demo app",
        "integrations": (),
        "domains": (),
    }


def paths(tree):
    return {file.path for file in tree.files}


def test_p1_renders_app_features_and_shared():
    result = render_tree(template(), base() | {"profile": "P1"})
    assert any(path.startswith("src/app/") for path in paths(result))
    assert any(path.startswith("src/features/") for path in paths(result))
    assert any(path.startswith("src/shared/") for path in paths(result))


def test_project_inputs_are_rendered_as_page_metadata_and_content():
    result = render_tree(
        template(),
        base() | {"project_name": "Demo Name", "description": "A starter description."},
    )
    files = {file.path: file.content for file in result.files}
    assert 'title: "Demo Name"' in files["src/app/layout.tsx"]
    assert 'description: "A starter description."' in files["src/app/layout.tsx"]
    assert 'const projectName = "Demo Name";' in files["src/app/page.tsx"]


def test_p2_renders_each_named_integration():
    result = render_tree(template(), base() | {"profile": "P2", "integrations": ("payments", "email")})
    assert "src/adapters/payments/adapter.ts" in paths(result)
    assert "src/adapters/email/adapter.ts" in paths(result)


def test_p2_without_integrations_matches_p1():
    one = render_tree(template(), base() | {"profile": "P1"})
    two = render_tree(template(), base() | {"profile": "P2"})
    assert paths(one) == paths(two)


def test_p3_renders_each_named_domain():
    result = render_tree(template(), base() | {"profile": "P3", "domains": ("billing", "accounts")})
    assert "src/domains/billing/index.ts" in paths(result)
    assert "src/domains/accounts/index.ts" in paths(result)


def test_profiles_have_no_empty_directories():
    result = render_tree(template(), base() | {"profile": "P1"})
    assert all(not path.endswith("/") for path in paths(result))


def test_generated_boundary_file_preserves_next_config():
    result = render_tree(template(), base() | {"profile": "P3", "domains": ("billing",)})
    files = {file.path: file.content for file in result.files}
    assert "eslint.boundaries.mjs" in files
    assert "eslint.config.mjs" in files
    assert "eslint-config-next" in files["eslint.config.mjs"]
    assert '"from": "src/domains"' in files["eslint.boundaries.mjs"]


def test_commands_are_argument_lists_for_a_shell_free_runner():
    assert template().commands["install"] == ("npm", "ci")
    assert template().commands["typecheck"] == ("npm", "run", "typecheck")


@pytest.mark.parametrize(
    "version,digest",
    [
        ("1.0.0", "6b8fd87914425ab00f1ef7625c9a9c32ed0822450e53e5465d1fdce86ef51d99"),
        ("1.0.1", "aee00f37225868bce63bc07f79baaf7c52241180d2f6967bbd7ebe2c68f33e26"),
    ],
)
def test_a_published_version_always_renders_the_same_tree(version, digest):
    """Đỏ nghĩa là project cũ không nâng version được nữa: thêm version mới thay vì đổi bản đã phát hành.

    Trạng thái thu hồi không nằm trong digest nên dựng bằng `render_old_template`.
    """
    options = base() | {"profile": "P3", "domains": ("billing",)}
    assert render_old_template(template(version), options).digest == digest


@pytest.mark.parametrize(
    "profile,options",
    [
        ("P1", {}),
        ("P2", {"integrations": ("coverage", "mail")}),
        ("P3", {"domains": ("billing", "coverage")}),
    ],
)
def test_no_generated_file_is_ignored_by_the_templates_own_gitignore(tmp_path, profile, options):
    tree = render_tree(template(), base() | {"profile": profile} | options)
    for file in tree.files:
        target = tmp_path / file.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(file.content)
    git(tmp_path, "init", "-q")
    env = os.environ | {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
    command = ["git", "-c", "core.hooksPath=/dev/null", "check-ignore", "--no-index", "--stdin"]
    found = subprocess.run(
        command,
        cwd=tmp_path,
        env=env,
        input="\n".join([*(file.path for file in tree.files), "coverage/index.html"]),
        capture_output=True,
        text=True,
        timeout=30,
    )
    # Đường dẫn cuối là báo cáo phủ ở gốc: vẫn phải bị bỏ qua, và chứng tỏ lệnh có đọc .gitignore.
    assert found.stdout.splitlines() == ["coverage/index.html"]


def test_only_the_corrected_version_is_offered():
    versions = load_templates(ROOT).templates["next-web"]
    assert {version: item.status for version, item in versions.items()} == {
        "1.0.0": "withdrawn",
        "1.0.1": "approved",
    }
    old, new = versions["1.0.0"], versions["1.0.1"]
    assert {path for path in new.files if new.files[path] != old.files.get(path)} == {
        ".gitignore",
        "vitest.config.ts",
    }
    assert old.files.keys() == new.files.keys()
    assert old.model_copy(update={"version": "1.0.1", "status": "approved", "files": new.files}) == new


@pytest.mark.parametrize("edited,action", [(False, "update"), (True, "conflict")])
def test_a_project_from_the_withdrawn_version_can_upgrade(edited, action):
    old = render_old_template(template("1.0.0"), base() | {"profile": "P1"})
    files = {file.path: file.content.encode() for file in old.files}
    if edited:
        files["vitest.config.ts"] += b"// ours\n"

    class Project:
        commit = "a" * 40

        def paths(self):
            return tuple((path, "file") for path in files)

        def read(self, path, max_bytes=1024 * 1024):
            return files[path]

    plan = plan_upgrade(load_templates(ROOT), Project(), to_version="1.0.1")
    assert {file.path: file.action for file in plan.files if file.action != "unchanged"} == {
        "vitest.config.ts": action,
        ".gitignore": "update",
    }
