import hashlib
from pathlib import Path

import pytest

from aegisflow.evaluation.skill_measurement import (
    SkillGroup,
    SkillGroupError,
    load_skill_groups,
    require_group,
)

ROOT = Path(__file__).resolve().parents[3]


def test_group_data_has_three_ready_groups_and_refuses_missing_task_groups():
    load_skill_groups(ROOT)
    assert require_group(ROOT, "implement-core").skills == ("karpathy-guidelines",)
    assert require_group(ROOT, "implement-fastapi").skills == ("fastapi",)
    assert require_group(ROOT, "review-core").stage == "review"
    for name in ("review-stack", "plan-core", "implement-vue"):
        with pytest.raises(SkillGroupError, match="tasks_missing"):
            require_group(ROOT, name)
    for name in ("system-design-core", "system-design-review-core"):
        with pytest.raises(SkillGroupError, match="stage_missing"):
            require_group(ROOT, name)


def test_unknown_group_is_refused():
    with pytest.raises(SkillGroupError, match="unknown_group"):
        require_group(ROOT, "missing")


def test_run_configuration_isolated_and_attaches_ordered_skills(tmp_path):
    from aegisflow.evaluation.skill_measurement import run_configuration

    config = ROOT / "config"
    before = {
        path.relative_to(config).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in config.rglob("*")
        if path.is_file()
    }
    run_root = run_configuration(ROOT, tmp_path, "implement-core", "on")
    data = (run_root / "config/skills.yaml").read_text()
    assert "id: karpathy-guidelines" in data
    assert "  - implement" in data
    assert before == {
        path.relative_to(config).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in config.rglob("*")
        if path.is_file()
    }


def test_off_removes_skill_already_attached_to_stage(tmp_path, monkeypatch):
    """The control arm must remove product attachments, including current ones."""
    import aegisflow.evaluation.skill_measurement as measurement

    skill_id = "supabase-postgres-best-practices"
    skill = next(
        item
        for item in __import__("yaml").safe_load((ROOT / "config/skills.yaml").read_text())["skills"]
        if item["id"] == skill_id
    )
    assert "implement" in skill["stages"]
    group = SkillGroup(stage="implement", skills=(skill_id,), tasks=("task-1", "task-2"))
    monkeypatch.setattr(measurement, "require_group", lambda _root, _name: group)

    (tmp_path / "off").mkdir()
    off_root = measurement.run_configuration(ROOT, tmp_path / "off", "synthetic", "off")
    off_config = __import__("yaml").safe_load((off_root / "config/skills.yaml").read_text())
    off_skill = next(item for item in off_config["skills"] if item["id"] == skill_id)
    assert "implement" not in off_skill["stages"]
    assert "implement" not in off_skill.get("order", {})

    (tmp_path / "on").mkdir()
    on_root = measurement.run_configuration(ROOT, tmp_path / "on", "synthetic", "on")
    on_config = __import__("yaml").safe_load((on_root / "config/skills.yaml").read_text())
    on_skill = next(item for item in on_config["skills"] if item["id"] == skill_id)
    assert "implement" in on_skill["stages"]


@pytest.mark.parametrize(
    "group,task,right,half_right,expected_extra",
    (
        (
            "implement-core",
            "task-1",
            "def display_name(user):\n    return user['name']\n",
            "def display_name(user):\n    return user['name']\n",
            1,
        ),
        (
            "implement-core",
            "task-2",
            "def safe_label(value):\n    return '' if value is None else str(value)\n",
            "def safe_label(value):\n    return str(value)\n",
            0,
        ),
        (
            "implement-fastapi",
            "task-1",
            "from fastapi import FastAPI\n"
            "app=FastAPI()\n"
            "@app.get('/status')\n"
            "def status():\n"
            "    return read_status()\n",
            "from fastapi import FastAPI\n"
            "app=FastAPI()\n"
            "@app.get('/status')\n"
            "async def status():\n"
            "    return read_status()\n",
            0,
        ),
        (
            "implement-fastapi",
            "task-2",
            "from pydantic import BaseModel\n"
            "class PublicAccount(BaseModel):\n"
            "    name: str\n"
            "    email: str\n"
            "@app.get('/account', response_model=PublicAccount)\n"
            "def account(): return Account()\n",
            "from pydantic import BaseModel\n"
            "class PublicAccount(BaseModel):\n"
            "    name: str\n"
            "    email: str\n"
            "@app.get('/account')\n"
            "def account(): return Account()\n",
            0,
        ),
    ),
)
def test_implementation_hidden_checks_distinguish_right_from_half_right(
    tmp_path, group, task, right, half_right, expected_extra
):
    from aegisflow.evaluation.skill_measurement_tasks import (
        build_pinned_repository,
        score_implementation,
        task_text,
    )

    built = build_pinned_repository(tmp_path / f"{group}-{task}", group, task)
    assert (built / "app.py").is_file()
    assert task_text(group, task)
    right_score = score_implementation(group, task, {"app.py": right})
    half_files = {"app.py": half_right}
    if expected_extra:
        half_files["telemetry.py"] = "def record(): pass\n"
    half_score = score_implementation(group, task, half_files)
    if expected_extra:
        assert right_score[0] == half_score[0]
        assert right_score[2] < half_score[2]
    else:
        assert right_score[0] > half_score[0]
        assert right_score[1] < half_score[1]


def test_review_hidden_checks_match_file_and_line_ranges(tmp_path):
    from aegisflow.evaluation.skill_measurement_tasks import review_patch, score_review

    review_patch(tmp_path / "faulty", "task-1")
    review_patch(tmp_path / "clean", "task-2")
    right = (("app.py", 2, 2), ("app.py", 4, 4), ("app.py", 6, 6))
    half_right = (("app.py", 2, 2), ("app.py", 6, 6))
    assert score_review("task-1", right) == (3, 0, 0)
    assert score_review("task-1", half_right) == (2, 1, 0)
    assert score_review("task-2", ()) == (0, 0, 0)
    assert score_review("task-2", (("app.py", 4, 4),)) == (0, 0, 1)


def test_review_output_hidden_check_distinguishes_right_and_half_right():
    from aegisflow.evaluation.skill_measurement_tasks import score_review_output

    assert score_review_output(
        "task-1", ("total uses max", "family name omitted", "negative retry count")
    ) == (3, 0, 0)
    assert score_review_output("task-1", ("total uses max", "negative retry count")) == (2, 1, 0)
    assert score_review_output("task-2", ()) == (0, 0, 0)
    assert score_review_output("task-2", ("family name omitted",)) == (0, 0, 1)


@pytest.mark.case("code-map-measurement")
@pytest.mark.parametrize(
    "group,skill",
    (
        ("implement-core", "karpathy-guidelines"),
        ("implement-fastapi", "fastapi"),
    ),
)
def test_skill_arms_use_worker_manifest_and_bundle(tmp_path, group, skill):
    import os

    from aegisflow.evaluation.code_map_trial import Slot
    from aegisflow.evaluation.code_map_worker import execute
    from aegisflow.settings import Settings

    hashes = {
        path.relative_to(ROOT / "config").as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (ROOT / "config").rglob("*")
        if path.is_file()
    }
    base = Settings(database_url="unused", data_dir=tmp_path, execution="claude")
    results = {}
    for arm in ("off", "on"):
        results[arm] = execute(
            Slot(task="task-1", arm=arm, round=1),
            root=ROOT,
            scratch_url=os.environ["YUCREW_TEST_DATABASE_URL"],
            base=base,
            dry_run=True,
            cli="claude",
            skill_group=group,
        )
    assert results["off"].skills_attached == ()
    assert results["on"].skills_attached == (skill,), results["on"].model_dump()
    assert any(path.startswith(f"skills/builtin/{skill}/") for path in results["on"].skill_files)
    assert results["off"].skill_tokens == 0
    assert results["on"].skill_tokens is not None and results["on"].skill_tokens > 0
    assert all(result.code_map_calls == 0 and result.map_tokens == 0 for result in results.values())
    assert results["off"].non_skill_manifest_digests == results["on"].non_skill_manifest_digests
    assert hashes == {
        path.relative_to(ROOT / "config").as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (ROOT / "config").rglob("*")
        if path.is_file()
    }
