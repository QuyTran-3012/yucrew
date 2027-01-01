"""E7: gắn skill thiết kế bằng dữ kiện và giữ chứng cứ khi vượt trần."""

import pytest

from aegisflow.context.config import load_context_config
from aegisflow.context.resolver import resolve
from aegisflow.context.skills import RepoSkill, select_skills
from aegisflow.context.sources import SourceBundle
from aegisflow.contracts.artifacts import ContextPack, Stack, StackSignal
from aegisflow.evaluation.subject import PRODUCT_ROOT
from aegisflow.orchestration.registry import load_registry

DATABASES = (
    ("pg", "supabase-postgres-best-practices"),
    ("pymongo", "mongodb-schema-design"),
    ("mysql2", "mysql-patterns"),
    ("redis", "redis-core"),
)


@pytest.fixture
def setup():
    registry = load_registry(PRODUCT_ROOT)
    config = load_context_config(PRODUCT_ROOT, registry, {"builtin": PRODUCT_ROOT / "skills/builtin"})
    stages = tuple(
        next(key for key, stage in registry.stages.items() if any(o.name == name for o in stage.outputs))
        for name in ("system_design", "system_design_review")
    )
    return registry, config, stages


def stack(package=None):
    return Stack(
        lang=(),
        framework=(),
        ui=(),
        db=(),
        test=(),
        signals=()
        if package is None
        else (StackSignal(source="package.json", evidence=f"line 1: {package}"),),
    )


def choose(setup, index, facts, package=None):
    _, config, stages = setup
    return select_skills(
        stages[index], config, stack(package), None, frozenset({"api", "db"}), (), facts=facts
    )


@pytest.mark.parametrize(
    "index,facts,expected",
    (
        (0, {}, ("codebase-design", "documentation-and-adrs")),
        (
            0,
            {"design_full": False, "design_large": False, "api_change": False, "data_change": False},
            ("codebase-design", "documentation-and-adrs"),
        ),
        (
            0,
            {"design_full": True},
            ("codebase-design", "senior-architect", "architecture-patterns", "documentation-and-adrs"),
        ),
        (
            0,
            {"design_full": False, "design_large": True, "api_change": True},
            ("codebase-design", "architecture-patterns", "api-design-principles", "documentation-and-adrs"),
        ),
        (1, {"design_full": True}, ("codebase-design", "architecture-patterns", "api-design-principles")),
        (1, {"design_full": False, "design_large": True}, ("codebase-design", "api-design-principles")),
    ),
)
def test_design_skill_tiers(setup, index, facts, expected):
    assert tuple(item.id for item in choose(setup, index, facts).chosen) == expected


@pytest.mark.parametrize("index", (0, 1))
@pytest.mark.parametrize("package,skill", DATABASES)
@pytest.mark.parametrize("change", (True, False, None))
def test_database_skill_matches_engine_and_change_fact(setup, index, package, skill, change):
    facts = {} if change is None else {"data_change": change}
    result = choose(setup, index, facts, package)
    database = {name for _, name in DATABASES}
    assert database.intersection(item.id for item in result.chosen) == (
        {skill} if change or index == 1 else set()
    )
    if not change and index == 0:
        assert next(item.reason for item in result.skipped if item.id == skill) == (
            "facts_unknown" if change is None else "facts_any"
        )


@pytest.mark.parametrize("index", (0, 1))
def test_data_change_without_database_does_not_guess_engine(setup, index):
    result = choose(setup, index, {"data_change": True})
    assert not {name for _, name in DATABASES}.intersection(item.id for item in result.chosen)


@pytest.mark.parametrize("index", (0, 1))
def test_cap_is_visible_in_manifest_and_repository_replacement_keeps_rank(setup, index, monkeypatch):
    registry, config, stages = setup
    stage = stages[index]
    parent = next(item for item in config.skills if item.id == "codebase-design")
    # Chín phần cần thêm: cụm ưu tiên đầu chiếm đủ mười chỗ.
    dependencies = tuple(
        parent.model_copy(
            update={"id": f"dep-{n}", "function": f"dep-{n}", "stages": (), "when": {}, "order": {}}
        )
        for n in range(9)
    )
    config = config.model_copy(
        update={
            "skills": tuple(
                item.model_copy(update={"requires": tuple(dep.id for dep in dependencies)})
                if item.id == parent.id
                else item
                for item in config.skills
            )
            + dependencies
        }
    )
    replacement = RepoSkill(id=parent.id, sha256=parent.sha256, summary="Repo guidance")
    manifest = resolve(
        stage,
        registry,
        config,
        ContextPack.model_construct(stack=stack()),
        SourceBundle(sha="a" * 40, items=(), skipped=()),
        None,
        request_tags=frozenset(),
        repo_skills=(replacement,),
        certified=frozenset({("claude", "read")}),
        facts={"design_full": True, "data_change": True, "api_change": True},
    )
    assert len(manifest.skills) == 10
    assert next(item for item in manifest.skills if item.id == parent.id).source == "repository"
    skipped = {(item.id, item.reason) for item in manifest.skipped}
    assert ("architecture-patterns", "over_limit") in skipped
    assert ("api-design-principles", "over_limit") in skipped
    assert manifest.write == "none" and manifest.network == "none"

    # Đi qua đường chụp skill thật; chỉ thay biên Docker để kiểm ngoại tuyến.
    from aegisflow.runtime import skills as runtime_skills
    from aegisflow.runtime.docker import Docker
    from aegisflow.runtime.sandbox import Grant, Snapshot

    observed = []

    def imported(_docker, directory, _grant, *, image):
        names = {path.name for path in directory.iterdir()}
        assert names == {skill.id for skill in manifest.skills}
        assert "architecture-patterns" not in names
        assert all((directory / name / "SKILL.md").is_file() for name in names)
        observed.append(names)
        return Snapshot(volume="offline", tree_digest="a" * 64)

    monkeypatch.setattr(runtime_skills, "import_tree", imported)
    runtime_skills.skills_volume(
        Docker("e7"),
        Grant(install_id="e7", attempt_id="a", request_id="r", generation=1, policy_epoch=1, writable=False),
        {
            skill.id: (PRODUCT_ROOT / "skills/builtin" / parent.source.path, skill.sha256)
            for skill in manifest.skills
        },
        image="unused",
    )
    assert len(observed) == 1
