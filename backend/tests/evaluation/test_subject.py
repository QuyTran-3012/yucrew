import shutil

import pytest

from aegisflow.context.config import load_context_config
from aegisflow.evaluation.release_state import installed_host
from aegisflow.evaluation.subject import installed_subject
from aegisflow.orchestration.registry import load_registry
from tests.evaluation.support import ROOT


@pytest.fixture
def product(tmp_path):
    for name in (
        "config",
        "prompts",
        "workflows",
        "backend/aegisflow/context",
        "backend/aegisflow/knowledge",
        "scripts",
    ):
        shutil.copytree(ROOT / name, tmp_path / name, ignore=shutil.ignore_patterns("__pycache__"))
    return tmp_path


def read(root, settings):
    return installed_subject(load_context_config(root, load_registry(root), {}), settings, root)


def test_every_loaded_part_changes_the_version(product, settings):
    first = read(product, settings)
    assert read(product, settings) == first
    prompt = next((product / "prompts/stages").glob("*.md"))
    prompt.write_text(prompt.read_text() + "\nThêm.\n")
    second = read(product, settings)
    assert second.prompts != first.prompts and second.compiler == first.compiler
    source = product / "backend/aegisflow/context/compiler.py"
    source.write_text(source.read_text() + "\n# x\n")
    third = read(product, settings)
    assert third.compiler != second.compiler and third.prompts == second.prompts
    fourth = read(product, settings.model_copy(update={"claude_model_cheap": "another-model"}))
    assert len({x.version for x in (first, second, third, fourth)}) == 4


def test_retrieval_changes_the_version(product, settings):
    first = read(product, settings)
    switched = read(product, settings.model_copy(update={"knowledge": "on"}))
    path = product / "config/knowledge.yaml"
    path.write_text(path.read_text().replace("review: {max_tokens: 2000}", "review: {max_tokens: 1999}"))
    limited = read(product, settings)
    source = product / "backend/aegisflow/knowledge/search.py"
    source.write_text(source.read_text() + "\n# x\n")
    searched = read(product, settings)
    assert len({x.version for x in (first, switched, limited, searched)}) == 4


def test_unreadable_checkout_has_no_commit(tmp_path):
    assert installed_host(tmp_path).commit is None


def test_modified_checkout_has_no_commit(tmp_path):
    from aegisflow.delivery.git import run_git

    def commit():
        names = ("-c", "user.name=T", "-c", "user.email=t@example.invalid")
        run_git(tmp_path, *names, "commit", "-qm", "x")

    run_git(tmp_path, "init", "-q")
    (tmp_path / "file").write_text("one")
    run_git(tmp_path, "add", "file")
    commit()
    head = run_git(tmp_path, "rev-parse", "HEAD").decode().strip()
    assert installed_host(tmp_path).commit == head
    installed_host.cache_clear()
    (tmp_path / "file").write_text("two")
    assert installed_host(tmp_path).commit is None
    installed_host.cache_clear()


def test_version_management_files_do_not_build_prompts(product, settings):
    first = read(product, settings)
    path = product / "backend/aegisflow/context/agent_versions.py"
    path.write_text("# Thay đổi cách lưu phiên bản.\n")
    assert read(product, settings).compiler == first.compiler
    path = product / "backend/aegisflow/context/agent_proposals.py"
    path.write_text("# Thay đổi đề xuất.\n")
    assert read(product, settings).version == first.version
