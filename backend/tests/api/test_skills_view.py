from pathlib import Path

import pytest

from aegisflow.context import agent_versions


def test_skills_real_config(client, signed_in, app, engine, settings):
    bundle = agent_versions.installed_bundle(Path(__file__).resolve().parents[3], settings)
    app.state.agent_bundle = bundle
    response = client.get("/api/v1/skills")
    assert response.status_code == 200
    body = response.json()
    assert body["version"] == bundle.version
    assert body["limit"] == 6
    browser = next(s for s in body["stages"] if "playwright-cli" in s["skillIds"])
    assert browser["name"] == app.state.registry.stages[browser["id"]].label
    assert not browser["usesAi"]
    unused = {s["id"] for s in body["skills"] for u in s["uses"] if u["state"] == "unused"}
    assert {"playwright-cli", "a11y-debugging"} <= unused


def test_project_scan_and_access(client, signed_in, app, settings, engine, member_project, make_project):
    from sqlalchemy import insert

    from aegisflow.db import tables as t

    app.state.agent_bundle = agent_versions.installed_bundle(Path(__file__).resolve().parents[3], settings)
    project_id = member_project("Example")
    foreign = make_project("Other")
    assert client.get("/api/v1/skills", params={"projectId": foreign}).status_code == 404
    missing = client.get("/api/v1/skills", params={"projectId": "missing"})
    denied = client.get("/api/v1/skills", params={"projectId": foreign})
    assert missing.status_code == denied.status_code == 404
    assert missing.json()["code"] == denied.json()["code"]
    assert missing.json()["message"] == denied.json()["message"]
    before = client.get("/api/v1/skills", params={"projectId": project_id}).json()["project"]
    assert before["name"] == "Example" and before["scannedAt"] is None
    with engine.begin() as conn:
        conn.execute(
            insert(t.project_library_scan).values(
                project_id=project_id,
                repository_id="repo",
                repository_epoch=1,
                base_sha="a" * 40,
                library_digest="b" * 64,
                proposal={"packages": [{"ecosystem": "npm", "name": "react"}]},
            )
        )
    after = client.get("/api/v1/skills", params={"projectId": project_id}).json()["project"]
    assert after["scannedAt"] is not None
    assert any(s["reason"] == "deps_any" for stage in after["stages"] for s in stage["skills"])


def test_condition_matches_selection_for_all_combinations():
    from itertools import product
    from typing import Literal

    from aegisflow.context.config import Condition, ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import check_condition, select_skills
    from aegisflow.contracts.artifacts import Stack, StackSignal

    condition = Condition(
        deps_any=("react",),
        task_files_any=("**/*.tsx",),
        request_any=("ui",),
        signals_any=("components.json",),
    )
    skill = Skill(
        id="example",
        function="example",
        stages=("x",),
        when={"x": condition},
        requires=(),
        source=SkillSource(root="builtin", path="example"),
        sha256="a" * 64,
        summary="Example",
        available=True,
    )
    config = ContextConfig(profiles={}, skills=(skill,), scripts={}, prompts={}, digest="a" * 64)
    for dep, files, request, signal in product((False, True), repeat=4):
        entries = ((StackSignal(source="package.json", evidence="line 1: react"),) if dep else ()) + (
            (StackSignal(source="components.json", evidence="present"),) if signal else ()
        )
        stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=entries)
        paths = ("src/app.tsx",) if files else ()
        tags: frozenset[Literal["api", "db", "ui"]] = frozenset({"ui"}) if request else frozenset()
        packages = frozenset({"react"}) if dep else frozenset()
        signals = frozenset(x.source for x in entries)
        reason = check_condition(condition, packages, paths, tags, signals)
        selection = select_skills("x", config, stack, paths, tags, ())
        assert (selection.skipped[0].reason if selection.skipped else None) == reason


def test_corrupt_live_snapshot(client, signed_in, app, settings, engine, owner):
    from sqlalchemy import insert

    from aegisflow.db import tables as t

    bundle = agent_versions.installed_bundle(Path(__file__).resolve().parents[3], settings)
    app.state.agent_bundle = bundle
    first = next(iter(agent_versions.materialize(bundle).config.prompts))
    bundle = agent_versions.apply_changes(bundle, agent_versions.Changes(prompts={first: "Changed."}))
    with engine.begin() as conn:
        conn.execute(
            insert(t.agent_snapshot).values(
                version=bundle.version,
                base_version=bundle.version,
                content_digest="0" * 64,
                content=bundle.model_dump(mode="json"),
                subject=bundle.subject.model_dump(mode="json"),
                origin="edited",
            )
        )
        conn.execute(
            insert(t.evaluation_version).values(
                scope="global",
                revision=1,
                subject_version=bundle.version,
                snapshot_version=bundle.version,
                subject=bundle.subject.model_dump(mode="json"),
                action="activate",
                profile="test",
                reason="test",
                actor_id=owner,
                command_key="corrupt",
            )
        )
    response = client.get("/api/v1/skills")
    assert response.status_code == 503
    assert response.json()["code"] == "snapshot_corrupt"


@pytest.mark.parametrize("case", ("repository", "dependencies", "non-llm", "parity", "no-manifest"))
def test_project_states_follow_selection(
    client, signed_in, app, settings, engine, member_project, make_request, monkeypatch, case
):
    from itertools import combinations
    from typing import Literal, cast
    from uuid import uuid4

    from sqlalchemy import insert, update

    from aegisflow.api import skills_view as view
    from aegisflow.context.config import Condition, Skill, SkillSource
    from aegisflow.context.skills import RepoSkill, select_skills
    from aegisflow.contracts.artifacts import Stack, StackSignal
    from aegisflow.db import tables as t
    from tests.api.conftest import artifact_row

    bundle = agent_versions.installed_bundle(Path(__file__).resolve().parents[3], settings)
    app.state.agent_bundle = bundle
    loaded = agent_versions.materialize(bundle)
    stages = tuple(loaded.registry.stages)
    ai = tuple(k for k, v in loaded.registry.stages.items() if v.kind == "llm")
    assert ai and len(ai) < len(stages)

    def skill(name, condition, requires=(), available=True):
        return Skill(
            id=name,
            function=name,
            stages=stages,
            when={k: condition for k in stages},
            requires=requires,
            source=SkillSource(root="builtin", path=name),
            sha256="a" * 64,
            summary=name,
            available=available,
        )

    config = loaded.config.model_copy(
        update={
            "skills": (
                skill("repo-met", Condition(signals_any=("found",)), available=False),
                skill("repo-missed", Condition(signals_any=("missing",)), available=False),
                skill("repo-request", Condition(request_any=("ui",)), available=False),
                skill("chain-root", Condition(request_any=("api",)), ("chain-mid",)),
                skill("chain-mid", Condition(signals_any=("missing",)), ("chain-leaf",)),
                skill("chain-leaf", Condition(signals_any=("missing",))),
            )
        }
    )
    monkeypatch.setattr(view, "materialize", lambda _: loaded.model_copy(update={"config": config}))
    project = member_project("Skills")
    request = make_request(project)
    run, attempt, artifact = (uuid4().hex for _ in range(3))
    tree = [f".claude/skills/{name}/SKILL.md" for name in ("repo-met", "repo-missed")]
    tree.append("apps/web/.claude/skills/repo-request/SKILL.md")
    if case != "no-manifest":
        tree.append("apps/web/package.json")
    with engine.begin() as conn:
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                id=run,
                request_id=request,
                stage_id=stages[0],
                scope="request",
                revision=1,
                status="succeeded",
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                id=attempt,
                request_id=request,
                stage_run_id=run,
                generation=1,
                policy_epoch=0,
            )
        )
        conn.execute(
            insert(t.artifact).values(
                artifact_row(
                    project,
                    request,
                    run,
                    attempt,
                    "context_pack",
                    id=artifact,
                    content={"tree": tree, "stack": {"signals": [{"source": "found"}]}},
                )
            )
        )
        conn.execute(
            insert(t.project_library_scan).values(
                project_id=project,
                repository_id="repo",
                repository_epoch=1,
                base_sha="a" * 40,
                library_digest="b" * 64,
                proposal={"packages": []},
            )
        )

    def read():
        response = client.get("/api/v1/skills", params={"projectId": project})
        assert response.status_code == 200
        return {s["stageId"]: {x["id"]: x for x in s["skills"]} for s in response.json()["project"]["stages"]}

    page = read()
    for stage in ai if case == "no-manifest" else ():
        assert (page[stage]["repo-request"]["state"], page[stage]["repo-request"]["reason"]) == (
            "depends",
            None,
        )
    for stage in ai if case == "repository" else ():
        rows = page[stage]
        assert (rows["repo-met"]["state"], rows["repo-met"]["reason"]) == ("depends", None)
        assert (rows["repo-missed"]["state"], rows["repo-missed"]["reason"]) == ("off", "signals_any")
        assert (rows["repo-request"]["state"], rows["repo-request"]["reason"]) == (
            "depends",
            None,
        )
    for stage in ai if case == "dependencies" else ():
        rows = page[stage]
        for name in ("chain-root", "chain-mid", "chain-leaf"):
            assert (rows[name]["state"], rows[name]["reason"]) == ("depends", None)
    for stage in (set(stages) - set(ai)) if case == "non-llm" else ():
        assert all((row["state"], row["reason"]) == ("off", "unused") for row in page[stage].values())

    repo = tuple(
        RepoSkill(id=name, sha256="a" * 64, summary=name)
        for name in ("repo-met", "repo-missed", "repo-request")
    )
    stack = Stack(
        lang=(),
        framework=(),
        ui=(),
        db=(),
        test=(),
        signals=(StackSignal(source="found", evidence="present"),),
    )
    for stage in ai if case == "parity" else ():
        for count in range(4):
            for tags in combinations(("api", "db", "ui"), count):
                selected = select_skills(
                    stage,
                    config,
                    stack,
                    (),
                    cast(frozenset[Literal["api", "db", "ui"]], frozenset(tags)),
                    repo,
                )
                chosen = {s.id for s in selected.chosen}
                for name, row in page[stage].items():
                    if row["state"] == "on":
                        assert name in chosen
                    elif row["state"] == "off":
                        assert name not in chosen
    if case == "dependencies":
        config = config.model_copy(
            update={
                "skills": tuple(
                    s.model_copy(update={"when": {}}) if s.id == "chain-root" else s for s in config.skills
                )
            }
        )
        on_page = read()
        for stage in ai:
            for name in ("chain-root", "chain-mid", "chain-leaf"):
                assert (on_page[stage][name]["state"], on_page[stage][name]["reason"]) == ("on", None)
    with engine.begin() as conn:
        conn.execute(
            update(t.artifact)
            .where(t.artifact.c.id == artifact)
            .values(content={"tree": tree, "stack": {"signals": []}})
        )
    if case == "repository":
        assert read()[ai[0]]["repo-met"]["reason"] == "signals_any"


def test_old_scan_without_packages_is_uncertain(client, signed_in, app, settings, engine, member_project):
    from sqlalchemy import insert

    from aegisflow.db import tables as t

    app.state.agent_bundle = agent_versions.installed_bundle(Path(__file__).resolve().parents[3], settings)
    project = member_project("Old scan")
    with engine.begin() as conn:
        conn.execute(
            insert(t.project_library_scan).values(
                project_id=project,
                repository_id="repo",
                repository_epoch=1,
                base_sha="a" * 40,
                library_digest="b" * 64,
                proposal={"entries": [], "omitted": 0},
            )
        )
    body = client.get("/api/v1/skills", params={"projectId": project}).json()
    dependency_ids = {
        s["id"]
        for s in body["skills"]
        if s["available"] and any(u["conditions"]["packages"] for u in s["uses"])
    }
    rows = [s for stage in body["project"]["stages"] for s in stage["skills"] if s["id"] in dependency_ids]
    assert any(s["state"] == "depends" for s in rows)
    assert all(s["reason"] != "deps_any" for s in rows)


def test_project_scoped_skill_is_not_shown_on(client, signed_in, app, settings, member_project, monkeypatch):
    from aegisflow.api import skills_view as view

    bundle = agent_versions.installed_bundle(Path(__file__).resolve().parents[3], settings)
    app.state.agent_bundle = bundle
    loaded = agent_versions.materialize(bundle)
    project = member_project("Scoped")
    skill = loaded.config.skills[0].model_copy(update={"projects": ("another-project",)})
    config = loaded.config.model_copy(update={"skills": (skill,)})
    monkeypatch.setattr(view, "materialize", lambda _: loaded.model_copy(update={"config": config}))
    response = client.get("/api/v1/skills", params={"projectId": project})
    assert response.status_code == 200
    stages = response.json()["project"]["stages"]
    states = [item for stage in stages for item in stage["skills"] if item["id"] == skill.id]
    assert states
    assert all(item["state"] == "off" for item in states)
    assert any(item["reason"] == "other_project" for item in states)


def test_skill_view_exposes_scope(client, signed_in, app, settings):
    app.state.agent_bundle = agent_versions.installed_bundle(Path(__file__).resolve().parents[3], settings)
    body = client.get("/api/v1/skills").json()
    assert all(skill["scope"] == {"place": "aegisflow", "projects": "all"} for skill in body["skills"])


def test_skill_folders_require_manifest():
    from aegisflow.context.skills import skill_folders

    paths = ("apps/web/.claude/skills/s/SKILL.md", ".claude/skills/root/SKILL.md")
    assert skill_folders(paths) == {("", "root")}
    assert skill_folders((*paths, "apps/web/package.json")) == {("", "root"), ("apps/web", "s")}


def test_forecast_does_not_claim_unverified_repository_skill_is_on():
    from aegisflow.api.skills_view import forecast_skill
    from aegisflow.context.config import Skill, SkillSource

    skill = Skill(
        id="custom",
        function="custom",
        stages=("intake",),
        when={},
        requires=(),
        source=SkillSource(root="builtin", path="custom"),
        sha256="a" * 64,
        summary="Custom",
        repository={"p": "apps/web"},
    )
    assert forecast_skill(skill, "intake", "p", frozenset(), None, frozenset(), None).state == "depends"


def test_forecast_agrees_with_selection_for_known_scope_and_conditions():
    from aegisflow.api.skills_view import forecast_skill
    from aegisflow.context.config import Condition, ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import select_skills
    from aegisflow.contracts.artifacts import Stack

    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
    for projects, condition, expected in (
        (None, None, "on"),
        (("other",), None, "off"),
        (None, Condition(deps_any=("react",)), "off"),
    ):
        skill = Skill(
            id="custom",
            function="custom",
            stages=("intake",),
            when={"intake": condition} if condition else {},
            requires=(),
            source=SkillSource(root="builtin", path="custom"),
            sha256="a" * 64,
            summary="Custom",
            projects=projects,
            available=True,
        )
        config = ContextConfig(profiles={}, skills=(skill,), scripts={}, prompts={}, digest="a" * 64)
        selection = select_skills("intake", config, stack, None, frozenset(), (), project_id="p")
        forecast = forecast_skill(skill, "intake", "p", frozenset(), True, frozenset(), {})
        assert forecast.state == expected
        assert bool(selection.chosen) == (forecast.state == "on")


def test_forecast_repository_folder_depends_for_both_possible_selections():
    from aegisflow.api.skills_view import forecast_skill
    from aegisflow.context.config import ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import RepoSkill, select_skills
    from aegisflow.contracts.artifacts import Stack

    skill = Skill(
        id="custom",
        function="custom",
        stages=("intake",),
        when={},
        requires=(),
        source=SkillSource(root="builtin", path="custom"),
        sha256="a" * 64,
        summary="Custom",
        repository={"p": "apps/web"},
    )
    config = ContextConfig(profiles={}, skills=(skill,), scripts={}, prompts={}, digest="a" * 64)
    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
    repo = (RepoSkill(id="custom", folder="apps/web", sha256="b" * 64, summary="Custom"),)
    for files, selected in ((("apps/web/a",), True), (("apps/api/a",), False)):
        result = select_skills("intake", config, stack, files, frozenset(), repo, project_id="p")
        assert bool(result.chosen) is selected
        assert (
            forecast_skill(
                skill, "intake", "p", frozenset(), True, frozenset(), {"custom": {"apps/web"}}
            ).state
            == "depends"
        )


def test_forecast_file_condition_remains_uncertain_for_request_stage_plan():
    from aegisflow.api.skills_view import forecast_skill
    from aegisflow.context.config import Condition, ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import select_skills
    from aegisflow.contracts.artifacts import Stack

    skill = Skill(
        id="conditional",
        function="conditional",
        stages=("intake",),
        when={"intake": Condition(task_files_any=("apps/web/**",))},
        requires=(),
        source=SkillSource(root="builtin", path="conditional"),
        sha256="a" * 64,
        summary="Conditional",
        available=True,
    )
    config = ContextConfig(profiles={}, skills=(skill,), scripts={}, prompts={}, digest="a" * 64)
    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
    result = select_skills(
        "intake",
        config,
        stack,
        None,
        frozenset(),
        (),
        project_id="p",
        folder_files=("apps/web/a", "apps/web/b"),
    )
    assert not result.chosen
    assert result.skipped[0].reason == "task_files_any"
    assert forecast_skill(skill, "intake", "p", frozenset(), True, frozenset(), {}).state == "depends"
