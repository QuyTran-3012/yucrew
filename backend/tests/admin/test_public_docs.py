from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_public_documents_exist() -> None:
    required = (
        "README.vi.md",
        "SECURITY.md",
        "CHANGELOG.md",
        ".github/ISSUE_TEMPLATE/bug-report.md",
        ".github/pull_request_template.md",
        "docs/third-party/source-inventory.md",
    )
    assert all((ROOT / name).is_file() for name in required)


def test_readmes_link_each_other() -> None:
    assert "README.vi.md" in (ROOT / "README.md").read_text()
    assert "README.md" in (ROOT / "README.vi.md").read_text()


def test_public_context_has_no_private_repository_reference() -> None:
    for path in (ROOT / "AGENTS.md", ROOT / "context.md", ROOT / "docs/adr/0001-engine-and-writer.md"):
        assert "Claude-storage" not in path.read_text()
