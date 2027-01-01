"""Kiểm kho skill chưa gắn, không làm thay đổi phiên bản agent."""

import re
import shutil

import yaml

from aegisflow.api.secret_filter import find_secrets
from aegisflow.context.agent_versions import installed_bundle
from aegisflow.context.config import skill_digest
from aegisflow.evaluation.subject import PRODUCT_ROOT
from aegisflow.settings import Settings
from aegisflow.skills_import.scan import scan
from aegisflow.skills_import.unpack import SourceFile

ROOT = PRODUCT_ROOT / "skills/builtin"
CLOSED_COMMANDS = re.compile(
    r"\b(?:curl|wget|pip\s+install|npm\s+install|npm\s+ci|uv\s+(?:add|sync)|"
    r"git\s+(?:clone|fetch|pull)|brew\s+install|apt(?:-get)?\s+install|"
    r"(?:pip3|pipx|poetry|pnpm|yarn|cargo|gem|go)\s+(?:install|add|get)|"
    r"(?:npm|pnpm|yarn|bun)\s+(?:i|install|add|dlx)|"
    r"uv\s+pip\s+install|(?:npx|bunx|uvx)\b|(?:docker|podman)\s+pull|"
    r"(?:scp|sftp|rsync|ssh|ftp)\b)\b",
    re.I,
)


def entries(*, include_attached=False):
    data = yaml.safe_load((ROOT / "unattached.yaml").read_text())
    assert set(data) == {"skills"}
    items = data["skills"]
    assert items
    assert len({item["id"] for item in items}) == len(items)
    assert len({item["path"] for item in items}) == len(items)
    if include_attached:
        configured = yaml.safe_load((PRODUCT_ROOT / "config/skills.yaml").read_text())["skills"]
        items += [
            {
                "id": item["id"],
                "path": item["source"]["path"],
                "sha256": item["sha256"],
                "summary": item["summary"],
            }
            for item in configured
            if item["id"]
            in {
                "architecture-patterns",
                "codebase-design",
                "documentation-and-adrs",
                "senior-architect",
                "redis-core",
                "mysql-patterns",
                "mongodb-schema-design",
            }
        ]
    return items


def test_unattached_skills_are_safe_and_recorded():
    for item in entries(include_attached=True):
        assert set(item) == {"id", "path", "sha256", "summary"}
        assert item["id"] == item["path"]
        assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", item["id"])
        assert 0 < len(item["summary"]) <= 160 and "\n" not in item["summary"]
        directory = ROOT / item["path"]
        assert directory.is_dir() and not directory.is_symlink()
        paths = sorted(directory.rglob("*"))
        assert all(not p.is_symlink() for p in paths)
        files = [p for p in paths if p.is_file()]
        assert files and (directory / "SKILL.md") in files
        assert (directory / "SKILL.md").stat().st_size <= 8 * 1024
        assert sum(p.stat().st_size for p in files) <= 60 * 1024
        if item["id"] == "ui-ux-pro-max":
            assert sum(p.stat().st_size for p in files) <= 40 * 1024
        source = []
        for path in files:
            assert not (path.stat().st_mode & 0o111)
            assert path.suffix.lower() in {".md", ".txt"}
            data = path.read_bytes()
            assert not data.startswith(b"#!")
            assert not find_secrets(data)
            text = data.decode("utf-8")
            assert not CLOSED_COMMANDS.search(text)
            links = re.findall(r"\[[^\]\n]*\]\(([^)\n]+)\)", text)
            links += re.findall(r"(?m)^ {0,3}\[[^\]`\n]+\]:[ \t]+(\S+)", text)
            links += re.findall(r"(?:href|src)=[\"\']([^\"\']+)[\"\']", text)
            for link in links:
                target = link.split("#", 1)[0]
                if target and not re.match(r"[a-z]+:", target):
                    resolved = (path.parent / target).resolve()
                    assert resolved.is_relative_to(directory.resolve()) and resolved.exists()
            source.append(SourceFile(path=path.relative_to(directory).as_posix(), data=data))
        assert not [f for f in scan(tuple(source), license="MIT") if f.severity == "danger"]
        assert re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
        assert skill_digest(directory) == item["sha256"]
        front = yaml.safe_load((directory / "SKILL.md").read_text().split("---", 2)[1])
        assert front["name"] == item["id"] and front["description"] == item["summary"]


def test_unattached_does_not_change_installed_bundle(tmp_path):
    settings = Settings.model_validate(dict(database_url="unused", data_dir=tmp_path))
    before = installed_bundle(PRODUCT_ROOT, settings)
    copy = tmp_path / "builtin"
    shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(*(item["path"] for item in entries())))
    # Point the settings at an equivalent store with only configured skills.
    without = settings.model_copy(update={"skill_roots": f"builtin={copy}"})
    after = installed_bundle(PRODUCT_ROOT, without)
    assert before.version == after.version
    assert before.files == after.files


def test_browser_qa_and_stage_memberships():
    config = yaml.safe_load((PRODUCT_ROOT / "config/skills.yaml").read_text())["skills"]
    unattached = {item["id"] for item in entries()}
    assert unattached.isdisjoint(item["id"] for item in config)
    browser = {item["id"] for item in config if "browser_qa" in item["stages"]}
    assert browser == {"playwright-cli", "a11y-debugging"}


def test_all_unattached_skills_are_present():
    expected = {
        "architecture-patterns",
        "codebase-design",
        "documentation-and-adrs",
        "fastapi",
        "karpathy-guidelines",
        "mongodb-schema-design",
        "mysql-patterns",
        "redis-core",
        "rust-best-practices",
        "senior-architect",
        "spec-assumptions",
        "spec-task-split",
        "nestjs-best-practices",
        "vue-best-practices",
        "design-system-patterns",
        "ui-ux-pro-max",
        "ui-ux-rules",
    }
    assert expected == {item["id"] for item in entries(include_attached=True)}


def test_first_group_retains_substantial_original_guidance():
    minimum = {
        "karpathy-guidelines": 2_000,
        "codebase-design": 9_000,
        "documentation-and-adrs": 8_000,
        "architecture-patterns": 22_000,
        "senior-architect": 20_000,
    }
    registered = {item["id"] for item in entries(include_attached=True)}
    assert minimum.keys() <= registered
    for name, size in minimum.items():
        assert sum(p.stat().st_size for p in (ROOT / name).rglob("*") if p.is_file()) >= size
    assert "The deletion test" in (ROOT / "codebase-design/SKILL.md").read_text()
    assert (
        "Anti-Corruption Layer"
        in (ROOT / "architecture-patterns/references/advanced-patterns.md").read_text()
    )
    assert "Alternatives Considered" in (ROOT / "documentation-and-adrs/SKILL.md").read_text()
    assert "Trade-offs" in (ROOT / "senior-architect/references/architecture-patterns.md").read_text()
    karpathy = (ROOT / "karpathy-guidelines/SKILL.md").read_text()
    assert "open question for the Manager in the hand-off" in karpathy
    assert "If something is unclear, stop" not in karpathy


def test_second_group_retains_substantial_original_guidance():
    minimum = {
        "spec-assumptions": 2_000,
        "spec-task-split": 2_000,
        "fastapi": 24_000,
        "mysql-patterns": 9_000,
        "redis-core": 5_500,
    }
    assert minimum.keys() <= {item["id"] for item in entries(include_attached=True)}
    for name, size in minimum.items():
        assert sum(p.stat().st_size for p in (ROOT / name).rglob("*") if p.is_file()) >= size
    assert "Surface assumptions immediately" in (ROOT / "spec-assumptions/SKILL.md").read_text()
    assert "Each task has explicit acceptance criteria" in (ROOT / "spec-task-split/SKILL.md").read_text()


def test_design_extracts_keep_substantial_guidance():
    limits = {
        "design-system-patterns": (30 * 1024, 60 * 1024),
        "ui-ux-pro-max": (25 * 1024, 40 * 1024),
        "ui-ux-rules": (12 * 1024, 30 * 1024),
    }
    for name, (minimum, maximum) in limits.items():
        size = sum(p.stat().st_size for p in (ROOT / name).rglob("*") if p.is_file())
        assert minimum <= size <= maximum
    for reference in ("styles.md", "colors.md", "typography.md"):
        assert (ROOT / "ui-ux-pro-max/references" / reference).is_file()
    assert (ROOT / "ui-ux-rules/references/ux-guidelines.md").is_file()


def test_unattached_skills_have_source_rows():
    readme = (ROOT / "README.md").read_text()
    for item in entries(include_attached=True):
        assert f"| `{item['id']}` |" in readme


def test_design_reference_tables_have_complete_rows():
    references = {
        "ui-ux-pro-max/references/styles.md": 13,
        "ui-ux-pro-max/references/colors.md": 19,
        "ui-ux-pro-max/references/typography.md": 8,
        "ui-ux-rules/references/ux-guidelines.md": 10,
    }
    for name, columns in references.items():
        rows = (ROOT / name).read_text().splitlines()[2:]
        assert len(rows) > 10
        for row in rows:
            assert row.startswith("| ") and row.endswith(" |")
            cells = re.split(r"(?<!\\)\|", row.strip().strip("|"))
            assert len(cells) == columns
