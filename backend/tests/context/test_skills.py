from aegisflow.contracts.artifacts import Framework, Stack


def test_missing_skills_reports_uncovered_stack_items():
    from aegisflow.context.config import Condition, ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import missing_skills

    skill = Skill(
        id="react-skill",
        function="react-skill",
        stages=("x",),
        when={"x": Condition(deps_any=("react", "@prisma/client"))},
        requires=(),
        source=SkillSource(root="shared", path="react-skill"),
        sha256="a" * 64,
        summary="React",
        available=True,
    )
    config = ContextConfig(profiles={}, skills=(skill,), scripts={}, prompts={}, digest="a" * 64)
    stack = Stack(
        lang=(),
        framework=(Framework(name="react", version="1"), Framework(name="fastapi", version="1")),
        ui=(),
        db=("prisma",),
        test=(),
        signals=(),
    )
    assert tuple(item.stack_item for item in missing_skills(stack, config)) == ("fastapi",)


def test_select_skills_respects_files_and_dependency_order():
    from aegisflow.context.config import Condition, ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import select_skills
    from aegisflow.contracts.artifacts import StackSignal

    def skill(name, condition, requires=()):
        return Skill(
            id=name,
            function=name,
            stages=("x",),
            when={"x": condition},
            requires=requires,
            source=SkillSource(root="shared", path=name),
            sha256="a" * 64,
            summary=name,
            available=True,
        )

    config = ContextConfig(
        profiles={},
        skills=(
            skill("base", Condition(request_any=("db",))),
            skill("react", Condition(deps_any=("react",), task_files_any=("**/*.tsx",)), ("base",)),
        ),
        scripts={},
        prompts={},
        digest="a" * 64,
    )
    stack = Stack(
        lang=(),
        framework=(),
        ui=(),
        db=(),
        test=(),
        signals=(StackSignal(source="package.json", evidence="line 1: react"),),
    )
    result = select_skills("x", config, stack, ("src/lib/planner.ts",), frozenset(), ())
    assert not result.chosen
    assert {item.reason for item in result.skipped} == {"request_any", "task_files_any"}
    result = select_skills("x", config, stack, ("src/**",), frozenset(), ())
    assert tuple(item.id for item in result.chosen) == ("base", "react")
    assert result.chosen[0].reason == "required_by:react"


def test_task_globs_select_react_only_when_the_scope_can_touch_tsx():
    from aegisflow.context.config import Condition, ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import select_skills
    from aegisflow.contracts.artifacts import StackSignal

    skill = Skill(
        id="react",
        function="react",
        stages=("x",),
        when={"x": Condition(deps_any=("react",), task_files_any=("**/*.tsx",))},
        requires=(),
        source=SkillSource(root="shared", path="react"),
        sha256="a" * 64,
        summary="React",
        available=True,
    )
    config = ContextConfig(profiles={}, skills=(skill,), scripts={}, prompts={}, digest="a" * 64)
    stack = Stack(
        framework=(Framework(name="react", version="1"),),
        lang=(),
        ui=(),
        db=(),
        test=(),
        signals=(StackSignal(source="package.json", evidence="line 1: react"),),
    )
    for files, expected in (
        (("src/lib/planner.ts",), ()),
        (("src/view.tsx",), ("react",)),
        (("src/**",), ("react",)),
    ):
        result = select_skills("x", config, stack, files, frozenset(), ())
        assert tuple(item.id for item in result.chosen) == expected


def test_repo_skill_rejections_are_machine_readable():
    from typing import Literal, cast

    from aegisflow.context.skills import repo_skills
    from aegisflow.context.source_tree import SourceTree, TreeEntry

    class Tree:
        def __init__(self, entries, blobs=None):
            self.entries = entries
            self.blobs = blobs or {}

        def paths(self):
            return self.entries

        def read_many(self, paths, max_bytes=1024 * 1024):
            return {path: self.blobs[path] for path in paths if path in self.blobs}, {
                path: "binary"
                if path.endswith("SKILL.md") and self.blobs.get(path) == b"x\0y"
                else "path_missing"
                for path in paths
                if path not in self.blobs or b"\0" in self.blobs.get(path, b"")
            }

    def entry(path, kind: Literal["file", "symlink", "submodule"] = "file", size=1):
        return TreeEntry(path=path, kind=kind, size=size, blob_id="a" * 40)

    good = b"---\ndescription: Good\n---\nbody\n"
    cases = {
        "protected": (entry(".claude/skills/protected/SKILL.md"), entry(".claude/skills/protected/.env")),
        "symlink": (entry(".claude/skills/symlink/SKILL.md"), entry(".claude/skills/symlink/ref", "symlink")),
        "submodule": (
            entry(".claude/skills/submodule/SKILL.md"),
            entry(".claude/skills/submodule/ref", "submodule"),
        ),
        "too_large": (entry(".claude/skills/large/SKILL.md", size=5 * 1024 * 1024 + 1),),
        "binary": (entry(".claude/skills/binary/SKILL.md"),),
        "no_description": (entry(".claude/skills/nodesc/SKILL.md"),),
        "name_invalid": (entry(".claude/skills/bad name/SKILL.md"),),
    }
    for code, entries in cases.items():
        blobs = {item.path: good for item in entries if item.kind == "file"}
        if code == "binary":
            blobs[entries[0].path] = b"x\0y"
        if code == "no_description":
            blobs[entries[0].path] = b"---\ntitle: none\n---\n"
        result = repo_skills(cast(SourceTree, Tree(entries, blobs)))
        assert tuple(item.reason for item in result.rejected) == (code,)


def test_repository_skill_replaces_by_function_but_cannot_apply_alone():
    from aegisflow.context.config import Condition, ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import RepoSkill, select_skills

    configured = Skill(
        id="registry-id",
        function="same-function",
        stages=("x",),
        when={"x": Condition()},
        requires=(),
        source=SkillSource(root="shared", path="registry-id"),
        sha256="a" * 64,
        summary="Registry",
        available=False,
        reason="root_missing",
    )
    config = ContextConfig(profiles={}, skills=(configured,), scripts={}, prompts={}, digest="a" * 64)
    replacement = RepoSkill(id="same-function", sha256="b" * 64, summary="Repo")
    selected = select_skills(
        "x",
        config,
        Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=()),
        None,
        frozenset(),
        (replacement,),
    )
    assert selected.chosen[0].id == "same-function"
    assert selected.chosen[0].source == "repository"
    assert (
        select_skills(
            "x",
            ContextConfig(profiles={}, skills=(), scripts={}, prompts={}, digest="a" * 64),
            Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=()),
            None,
            frozenset(),
            (replacement,),
        ).chosen
        == ()
    )


def test_review_without_a_task_has_no_task_scoped_react_skill():
    from aegisflow.context.config import Condition, ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import select_skills
    from aegisflow.contracts.artifacts import StackSignal

    skill = Skill(
        id="react",
        function="react",
        stages=("review",),
        when={"review": Condition(deps_any=("react",), task_files_any=("**/*.tsx",))},
        requires=(),
        source=SkillSource(root="shared", path="react"),
        sha256="a" * 64,
        summary="React",
        available=True,
    )
    stack = Stack(
        lang=(),
        framework=(Framework(name="react", version="1"),),
        ui=(),
        db=(),
        test=(),
        signals=(StackSignal(source="package.json", evidence="line 1: react"),),
    )
    result = select_skills(
        "review",
        ContextConfig(profiles={}, skills=(skill,), scripts={}, prompts={}, digest="a" * 64),
        stack,
        None,
        frozenset(),
        (),
    )
    assert not result.chosen
    assert result.skipped[0].reason == "task_files_any"


def test_repository_skill_digest_matches_export(tmp_path):
    from typing import cast

    from aegisflow.context.config import skill_digest
    from aegisflow.context.skills import repo_skills
    from aegisflow.context.source_tree import SourceTree, TreeEntry

    files = {
        ".claude/skills/sample/SKILL.md": b"---\ndescription: Example skill\n---\nBody\n",
        ".claude/skills/sample/ref.txt": b"Reference\n",
    }

    class Tree:
        def paths(self):
            return tuple(
                TreeEntry(path=path, kind="file", size=len(data), blob_id="a" * 40)
                for path, data in files.items()
            )

        def read(self, path, max_bytes=1024 * 1024):
            return files[path]

        def read_many(self, paths, max_bytes=1024 * 1024):
            return {path: files[path] for path in paths}, {}

    directory = tmp_path / "sample"
    directory.mkdir()
    for path, data in files.items():
        (directory / path.rsplit("/", 1)[-1]).write_bytes(data)
    result = repo_skills(cast(SourceTree, Tree()))
    assert len(result.items) == 1
    assert result.items[0].id == "sample" and result.items[0].summary == "Example skill"
    assert result.items[0].sha256 == skill_digest(directory)


def test_repo_skills_discovers_app_and_prefers_matching_task():
    from typing import cast

    from aegisflow.context.config import ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import repo_skills, select_skills
    from aegisflow.context.source_tree import SourceTree, TreeEntry

    files = {
        "apps/web/package.json": b'{"name":"web"}',
        "apps/api/package.json": b'{"name":"api"}',
        ".claude/skills/sample/SKILL.md": b"---\ndescription: Root\n---\n",
        "apps/web/.claude/skills/sample/SKILL.md": b"---\ndescription: Web\n---\n",
        "apps/api/.claude/skills/sample/SKILL.md": b"---\ndescription: API\n---\n",
    }

    class Tree:
        def paths(self):
            return tuple(
                TreeEntry(path=p, kind="file", size=len(v), blob_id="a" * 40) for p, v in files.items()
            )

        def read_many(self, paths, max_bytes=1024 * 1024):
            return {p: files[p] for p in paths}, {}

    found = repo_skills(cast(SourceTree, Tree()))
    assert len(found.items) == 3
    skill = Skill(
        id="sample",
        function="sample",
        stages=("x",),
        when={},
        requires=(),
        source=SkillSource(root="shared", path="sample"),
        sha256="a" * 64,
        summary="Built in",
        available=True,
    )
    config = ContextConfig(profiles={}, skills=(skill,), scripts={}, prompts={}, digest="a" * 64)
    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
    for paths, expected in (
        (("apps/web/src/**",), "Web"),
        (("apps/web/a", "apps/api/b"), "Root"),
        (("other/a",), "Root"),
        ((), "Root"),
        (("apps/*/src",), "Root"),
    ):
        result = select_skills("x", config, stack, paths, frozenset(), found.items)
        assert result.chosen[0].summary == expected
        assert result.chosen[0].folder == ("apps/web" if expected == "Web" else "")
    result = select_skills("x", config, stack, None, frozenset(), found.items)
    assert result.chosen[0].summary == "Root"
    result = select_skills("x", config, stack, (), frozenset(), tuple(s for s in found.items if s.folder))
    assert result.chosen[0].summary == "Built in"


def test_app_skill_checks_manifest_depth_and_rejections():
    from typing import cast

    from aegisflow.context.skills import repo_skills
    from aegisflow.context.source_tree import SourceTree, TreeEntry

    good = b"---\ndescription: Good\n---\n"
    files = {
        "apps/web/package.json": b"{}",
        "a/b/c/Cargo.toml": b"",
        "a/b/c/d/package.json": b"{}",
        "apps/web/.claude/skills/link/SKILL.md": good,
        "apps/web/.claude/skills/link/ref": b"",
        "apps/web/.claude/skills/symlink-skill/SKILL.md": good,
        "apps/web/.claude/skills/secret/SKILL.md": good + (b"sk-" + b"a" * 30),
        "apps/web/.claude/skills/large/SKILL.md": good,
        "a/b/c/.claude/skills/ok/SKILL.md": good,
        "a/b/c/d/.claude/skills/deep/SKILL.md": good,
        "other/.claude/skills/ignored/SKILL.md": good,
    }

    class Tree:
        def paths(self):
            return tuple(
                TreeEntry(
                    path=path,
                    kind="symlink" if path.endswith(("/link/ref", "/symlink-skill/SKILL.md")) else "file",
                    size=5 * 1024 * 1024 + 1 if "/large/" in path else len(data),
                    blob_id="a" * 40,
                )
                for path, data in files.items()
            )

        def read_many(self, paths, max_bytes=1024 * 1024):
            return {path: files[path] for path in paths}, {}

    result = repo_skills(cast(SourceTree, Tree()))
    assert [(item.id, item.folder) for item in result.items] == [("ok", "a/b/c")]
    assert {(item.id, item.reason) for item in result.rejected} == {
        ("link", "symlink"),
        ("symlink-skill", "symlink"),
        ("secret", "secret"),
        ("large", "too_large"),
    }


def test_repo_skill_total_limits_and_old_serialization():
    from typing import cast

    from aegisflow.context.skills import RepoSkill, SelectedSkill, repo_skills
    from aegisflow.context.source_tree import SourceTree, TreeEntry

    data = b"---\ndescription: Good\n---\n"

    class Tree:
        def __init__(self, count, size):
            self.count = count
            self.size = size

        def paths(self):
            return tuple(
                TreeEntry(
                    path=f".claude/skills/s{i:03}/SKILL.md", kind="file", size=self.size, blob_id="a" * 40
                )
                for i in range(self.count)
            )

        def read_many(self, paths, max_bytes=1024 * 1024):
            return dict.fromkeys(paths, data), {}

    for count, size, accepted in ((101, len(data), 100), (5, 5 * 1024 * 1024, 4)):
        result = repo_skills(cast(SourceTree, Tree(count, size)))
        assert len(result.items) == accepted
        assert [item.reason for item in result.rejected] == ["too_large"]
    assert "folder" not in RepoSkill(id="s", sha256="a", summary="s").model_dump()
    assert (
        "folder"
        not in SelectedSkill(
            id="s", source="repository", sha256="a", summary="s", reason="applies"
        ).model_dump()
    )


def test_project_scope_and_repository_entry_selection():
    from aegisflow.context.config import ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import RepoSkill, SkippedSkill, select_skills

    skill = Skill(
        id="custom",
        function="custom",
        stages=("x",),
        when={},
        requires=(),
        source=SkillSource(root="builtin", path="custom"),
        sha256="a" * 64,
        summary="Custom",
        projects=("p1",),
        repository={"p1": "apps/web"},
    )
    config = ContextConfig(profiles={}, skills=(skill,), scripts={}, prompts={}, digest="a" * 64)
    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
    root = RepoSkill(id="custom", sha256="b" * 64, summary="Root")
    app = RepoSkill(id="custom", sha256="c" * 64, summary="App", folder="apps/web")

    def select(project, items=(), rejected=()):
        return select_skills(
            "x", config, stack, ("apps/web/**",), frozenset(), items, project_id=project, rejected=rejected
        )

    assert select("p2", (app,)).skipped[0].reason == "other_project"
    assert select("p1", (root,)).skipped[0].reason == "not_in_repository"
    assert (
        select("p1", (root,), (SkippedSkill(id="custom", reason="secret", folder="apps/web"),))
        .skipped[0]
        .reason
        == "secret"
    )
    chosen = select("p1", (root, app)).chosen[0]
    assert (chosen.source, chosen.folder, chosen.sha256) == ("repository", "apps/web", "c" * 64)


def test_most_skills_counts_scoped_dependencies_and_extra():
    from aegisflow.context.config import ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import most_skills

    def make(name, **kwargs):
        return Skill(
            id=name,
            function=name,
            stages=("x",),
            when={},
            requires=(),
            source=SkillSource(root="builtin", path=name),
            sha256="a" * 64,
            summary=name,
            available=True,
            **kwargs,
        )

    base = make("base", projects=("p1",))
    extra = make("extra", projects=("p1",))
    config = ContextConfig(profiles={}, skills=(base,), scripts={}, prompts={}, digest="a" * 64)
    assert most_skills("x", config, "p1", extra) == 2
    assert most_skills("x", config, "p2", extra) == 0
    assert most_skills("other", config, "p1", extra) == 0


def test_most_skills_counts_request_tags_that_can_coexist():
    from aegisflow.context.config import Condition, ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import most_skills

    skills = tuple(
        Skill(
            id=tag,
            function=tag,
            stages=("x",),
            when={"x": Condition(request_any=(tag,))},
            requires=(),
            source=SkillSource(root="builtin", path=tag),
            sha256="a" * 64,
            summary=tag,
            available=True,
        )
        for tag in ("api", "db", "ui")
    )
    config = ContextConfig(profiles={}, skills=skills, scripts={}, prompts={}, digest="a" * 64)
    assert most_skills("x", config, "p") == 3


def test_configured_app_skill_requires_all_allowed_files_in_app():
    from aegisflow.context.config import ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import RepoSkill, select_skills

    skill = Skill(
        id="app-skill",
        function="app-skill",
        stages=("x",),
        when={},
        requires=(),
        source=SkillSource(root="builtin", path="app-skill"),
        sha256="a" * 64,
        summary="App",
        repository={"p1": "apps/web"},
    )
    config = ContextConfig(profiles={}, skills=(skill,), scripts={}, prompts={}, digest="a" * 64)
    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
    repo = (RepoSkill(id="app-skill", folder="apps/web", sha256="b" * 64, summary="App"),)

    def selection(files):
        return select_skills("x", config, stack, files, frozenset(), repo, project_id="p1")

    assert selection(("apps/web/src/**",)).chosen
    assert not selection(("apps/api/src/**",)).chosen
    assert not selection(("apps/web/src/**", "apps/api/src/**")).chosen
    assert not selection(None).chosen


def test_rejected_skills_do_not_consume_repository_limits():
    from typing import cast

    from aegisflow.context.skills import repo_skills
    from aegisflow.context.source_tree import SourceTree, TreeEntry

    data = b"---\ndescription: Good\n---\n"

    class Tree:
        def paths(self):
            return tuple(
                TreeEntry(path=f".claude/skills/{name}/SKILL.md", kind="file", size=size, blob_id="a" * 40)
                for name, size in [(f"a{i:03}", 21 * 1024 * 1024) for i in range(101)] + [("z", len(data))]
            )

        def read_many(self, paths, max_bytes=1024 * 1024):
            return dict.fromkeys(paths, data), {}

    result = repo_skills(cast(SourceTree, Tree()))
    assert [item.id for item in result.items] == ["z"]
    assert len(result.rejected) == 101


def test_request_plan_changes_folder_only_and_task_files_default_still_applies():
    from aegisflow.context.config import Condition, ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import RepoSkill, select_skills

    base = Skill(
        id="custom",
        function="custom",
        stages=("x",),
        when={},
        requires=(),
        source=SkillSource(root="builtin", path="custom"),
        sha256="a" * 64,
        summary="Custom",
        available=True,
    )
    conditional = base.model_copy(
        update={
            "id": "conditional",
            "function": "conditional",
            "when": {"x": Condition(task_files_any=("apps/web/**",))},
        }
    )
    config = ContextConfig(profiles={}, skills=(base, conditional), scripts={}, prompts={}, digest="a" * 64)
    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
    repo = tuple(
        RepoSkill(id="custom", folder=folder, sha256="b" * 64, summary="Custom")
        for folder in ("", "apps/web")
    )
    without = select_skills("x", config, stack, None, frozenset(), repo)
    with_plan = select_skills(
        "x", config, stack, None, frozenset(), repo, folder_files=("apps/web/a", "apps/web/b")
    )
    assert {item.id for item in without.chosen} == {item.id for item in with_plan.chosen} == {"custom"}
    assert without.chosen[0].folder == ""
    assert with_plan.chosen[0].folder == "apps/web"
    task = select_skills("x", config, stack, ("apps/web/a",), frozenset(), repo)
    assert {item.id for item in task.chosen} == {"custom", "conditional"}
    assert next(item for item in task.chosen if item.id == "custom").folder == "apps/web"


def test_equal_rank_is_stable():
    from aegisflow.context.config import ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import select_skills

    def make(name, rank):
        return Skill(
            id=name,
            function=name,
            stages=("x",),
            when={},
            requires=(),
            source=SkillSource(root="builtin", path=name),
            sha256="a" * 64,
            summary=name,
            available=True,
            order={"x": rank},
        )

    config = ContextConfig(
        profiles={}, skills=(make("z", 1), make("a", 1)), scripts={}, prompts={}, digest="a" * 64
    )
    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
    result = select_skills("x", config, stack, None, frozenset(), ())
    assert tuple(item.id for item in result.chosen) == ("a", "z")


def test_a_group_that_does_not_fit_is_dropped_whole():
    from aegisflow.context.config import ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import select_skills

    def make(name, requires=(), stages=("x",)):
        return Skill(
            id=name,
            function=name,
            stages=stages,
            when={},
            requires=requires,
            source=SkillSource(root="builtin", path=name),
            sha256="a" * 64,
            summary=name,
            available=True,
        )

    items = tuple(make(f"a{i}") for i in range(9)) + (make("z", ("dep",)), make("dep", stages=()))
    config = ContextConfig(profiles={}, skills=items, scripts={}, prompts={}, digest="a" * 64)
    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
    result = select_skills("x", config, stack, None, frozenset(), ())
    assert len(result.chosen) == 9
    assert {(item.id, item.reason) for item in result.skipped} == {("dep", "over_limit"), ("z", "over_limit")}


def test_a_shared_requirement_counts_once():
    from aegisflow.context.config import ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import select_skills

    def make(name, dependencies=(), stages=("x",)):
        return Skill(
            id=name,
            function=name,
            stages=stages,
            when={},
            requires=dependencies,
            source=SkillSource(root="builtin", path=name),
            sha256="a" * 64,
            summary=name,
            available=True,
        )

    items = (make("a", ("dep",)), make("b", ("dep",)), make("dep", stages=()))
    config = ContextConfig(profiles={}, skills=items, scripts={}, prompts={}, digest="a" * 64)
    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
    result = select_skills("x", config, stack, None, frozenset(), ())
    assert tuple(item.id for item in result.chosen) == ("dep", "a", "b")


def test_repo_replacement_keeps_the_rank():
    from aegisflow.context.config import ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import RepoSkill, select_skills

    def make(name, rank):
        return Skill(
            id=name,
            function=name,
            stages=("x",),
            when={},
            requires=(),
            order={"x": rank},
            source=SkillSource(root="builtin", path=name),
            sha256="a" * 64,
            summary=name,
            available=True,
        )

    config = ContextConfig(
        profiles={}, skills=(make("a", 2), make("z", 1)), scripts={}, prompts={}, digest="a" * 64
    )
    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
    repo = (RepoSkill(id="z", sha256="b" * 64, summary="Repo"),)
    result = select_skills("x", config, stack, None, frozenset(), repo)
    assert tuple((item.id, item.source) for item in result.chosen) == (("z", "repository"), ("a", "builtin"))


def test_preview_and_run_agree():
    import random

    from aegisflow.context.config import ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import most_skills, select_skills
    from aegisflow.contracts.skills import MAX_STAGE_SKILLS
    from aegisflow.skills_import.preview import preview

    rng = random.Random(321)
    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())

    def group_for(skill_id: str, group: list[str], chosen: list[str], by_id: dict[str, Skill]) -> None:
        if skill_id in chosen or skill_id in group:
            return
        for dependency in sorted(by_id[skill_id].requires):
            group_for(dependency, group, chosen, by_id)
        group.append(skill_id)

    for count in range(1, 31):
        items = []
        for index in range(count):
            name = f"s{index:02}"
            dependencies = tuple(f"s{n:02}" for n in range(index) if rng.randrange(9) == 0)
            items.append(
                Skill(
                    id=name,
                    function=name,
                    stages=("x",),
                    when={},
                    requires=dependencies,
                    order={"x": rng.randrange(1, 5)} if rng.randrange(2) else {},
                    source=SkillSource(root="builtin", path=name),
                    sha256="a" * 64,
                    summary=name,
                    available=True,
                )
            )
        config = ContextConfig(profiles={}, skills=tuple(items), scripts={}, prompts={}, digest="a" * 64)
        selection = select_skills("x", config, stack, None, frozenset(), (), project_id="p")
        expected: list[str] = []
        omitted: set[str] = set()
        by_id = {item.id: item for item in items}

        for item in sorted(
            items, key=lambda value: (value.order.get("x") is None, value.order.get("x", 0), value.id)
        ):
            group: list[str] = []
            group_for(item.id, group, expected, by_id)
            if len(expected) + len(group) <= MAX_STAGE_SKILLS:
                expected.extend(group)
                omitted.difference_update(group)
            else:
                omitted.update(group)
        assert [item.id for item in selection.chosen] == expected
        assert {item.id for item in selection.skipped if item.reason == "over_limit"} == omitted
        assert len(selection.chosen) <= MAX_STAGE_SKILLS
        predicted = preview(config, items[-1], ("x",), ("p",), kind="skill", extras=())
        assert predicted.perStage[0].now == most_skills("x", config, "p")
        assert predicted.perStage[0].now == len(selection.chosen) + sum(
            item.reason == "over_limit" for item in selection.skipped
        )


def test_no_rank_keeps_prompt_and_digest():
    from aegisflow.context.compiler import compile_prompt
    from aegisflow.context.config import ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import select_skills
    from aegisflow.contracts.base import digest_of
    from tests.context.test_compiler import full_input

    items = tuple(
        Skill(
            id=name,
            function=name,
            stages=("implement",),
            when={},
            requires=(),
            source=SkillSource(root="builtin", path=name),
            sha256="a" * 64,
            summary=name,
            available=True,
        )
        for name in ("a", "b", "c")
    )
    assert all("order" not in item.model_dump(mode="json") for item in items)
    config = ContextConfig(profiles={}, skills=items, scripts={}, prompts={}, digest="a" * 64)
    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
    first = select_skills("implement", config, stack, None, frozenset(), ())
    other = config.model_copy(
        update={"skills": tuple(item.model_copy(update={"order": {}}) for item in items)}
    )
    second = select_skills("implement", other, stack, None, frozenset(), ())
    assert first == second and digest_of(first) == digest_of(second)
    assert digest_of(first) == "6c00154a91a63f220728847139167e74f16388a03a7e0d22cd7f26634dc703f8"
    _, manifest, sources, inputs = full_input()
    left = compile_prompt(
        manifest.model_copy(update={"skills": first.chosen}), sources, inputs, window_tokens=100_000
    )
    right = compile_prompt(
        manifest.model_copy(update={"skills": second.chosen}), sources, inputs, window_tokens=100_000
    )
    assert (left.text, left.digest) == (right.text, right.digest)


def test_rank_must_be_positive_and_match_a_stage(tmp_path):
    from typing import cast

    import pytest
    import yaml
    from pydantic import ValidationError

    from aegisflow.context.config import ConfigError, Skill, load_context_config
    from tests.context.test_config import copied_config
    from tests.context.test_resolver import _config_and_registry

    registry, config = _config_and_registry()
    original = Skill.model_validate(config.skills[0].model_dump(exclude={"order"}))
    with pytest.raises(ValidationError):
        Skill.model_validate(original.model_dump() | {"order": {original.stages[0]: 0}})
    assert not original.order
    with pytest.raises(TypeError):
        cast(dict, original.order)[original.stages[0]] = 1
    root = copied_config(tmp_path / "product")
    path = root / "config/skills.yaml"
    data = yaml.safe_load(path.read_text())
    data["skills"][0]["order"] = {"not-a-stage": 1}
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ConfigError, match="unknown_stage"):
        load_context_config(root, registry, {})


def test_over_limit_unavailable_skill_does_not_block():
    from aegisflow.context.config import ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import select_skills
    from aegisflow.contracts.skills import MAX_STAGE_SKILLS

    items = tuple(
        Skill(
            id=f"s{index:02}",
            function=f"s{index:02}",
            stages=("x",),
            when={},
            requires=(),
            source=SkillSource(root="builtin", path=f"s{index:02}"),
            sha256="a" * 64,
            summary="Skill",
            available=index < MAX_STAGE_SKILLS,
        )
        for index in range(MAX_STAGE_SKILLS + 1)
    )
    config = ContextConfig(profiles={}, skills=items, scripts={}, prompts={}, digest="a" * 64)
    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
    selected = select_skills("x", config, stack, None, frozenset(), ())
    assert len(selected.chosen) == MAX_STAGE_SKILLS
    assert [(item.id, item.reason) for item in selected.skipped] == [(items[-1].id, "over_limit")]


def test_requirement_dropped_with_group_is_removed_from_skips_when_chosen_later():
    from aegisflow.context.config import ContextConfig, Skill, SkillSource
    from aegisflow.context.skills import select_skills
    from aegisflow.contracts.skills import MAX_STAGE_SKILLS

    def skill(name, rank, requires=()):
        return Skill(
            id=name,
            function=name,
            stages=("x",),
            when={},
            requires=requires,
            order={"x": rank},
            source=SkillSource(root="builtin", path=name),
            sha256="a" * 64,
            summary=name,
            available=True,
        )

    items = tuple(skill(f"a{index}", 1) for index in range(MAX_STAGE_SKILLS - 1)) + (
        skill("parent", 2, ("shared",)),
        skill("shared", 3),
    )
    config = ContextConfig(profiles={}, skills=items, scripts={}, prompts={}, digest="a" * 64)
    stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
    result = select_skills("x", config, stack, None, frozenset(), ())
    assert result.chosen[-1].id == "shared"
    assert [(item.id, item.reason) for item in result.skipped] == [("parent", "over_limit")]
