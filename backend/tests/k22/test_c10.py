from pathlib import Path
from time import perf_counter

import pytest

from aegisflow.context import agent_versions as av
from aegisflow.context.agent_bundle import AgentVersionError
from aegisflow.context.agent_changes import Changes, apply_changes
from aegisflow.library import loader
from aegisflow.library.registry import LibraryCandidate, LibraryChange, default_policy
from tests.api.conftest import *  # noqa: F403

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def setup(settings):
    bundle = av.installed_bundle(ROOT, settings)
    release = loader.read_library(ROOT / "library")
    candidate = LibraryCandidate(files=release.files, policy=default_policy(release.digest), revision=1)
    change = LibraryChange(library_digest=release.digest)
    return bundle, candidate, change


def test_old_dump():
    old = {
        "prompts": {"example": "text"},
        "skills": {},
        "cli_order": {},
        "model_tier": {},
        "token_limit": {},
        "minutes": {},
    }
    assert Changes.model_validate(old).model_dump(mode="json") == old


def test_library_and_prompt(setup):
    bundle, candidate, change = setup
    changes = Changes(library={"global": change})
    start = perf_counter()
    edited = apply_changes(bundle, changes, candidate)
    print("apply_changes seconds:", perf_counter() - start)
    assert edited.version != bundle.version
    assert edited == apply_changes(bundle, changes, candidate)
    assert edited.library_policy == candidate.policy
    assert tuple(f for f in edited.files if not f.path.startswith("library/")) == bundle.files
    stage = next(iter(av.materialize(bundle).config.prompts))
    prompt = av.materialize(bundle).config.prompts[stage] + "\nextra\n"
    combined = apply_changes(bundle, Changes(library={"global": change}, prompts={stage: prompt}), candidate)
    assert combined.version != edited.version
    preserved = apply_changes(edited, Changes(prompts={stage: prompt}))
    assert preserved.library_policy == edited.library_policy
    assert [f for f in preserved.files if f.path.startswith("library/")] == [
        f for f in edited.files if f.path.startswith("library/")
    ]
    assert preserved.subject.compiler == edited.subject.compiler


def test_candidate_mismatch(setup):
    bundle, candidate, change = setup
    changes = Changes(library={"global": change})
    for bad in (
        None,
        candidate.model_copy(
            update={"policy": candidate.policy.model_copy(update={"library_digest": "0" * 64})}
        ),
        candidate.model_copy(
            update={"policy": candidate.policy.model_copy(update={"cases_stacks": ("unknown",)})}
        ),
        candidate.model_copy(update={"policy": candidate.policy.model_copy(update={"stages": ()})}),
    ):
        with pytest.raises(AgentVersionError, match="snapshot_invalid"):
            apply_changes(bundle, changes, bad)
    with pytest.raises(AgentVersionError, match="snapshot_invalid"):
        apply_changes(bundle, Changes(), candidate)


@pytest.mark.parametrize(
    "code", ["missing", "library_revoked", "unknown_stack", "cases_not_proven", "invalid"]
)
def test_closed_codes(setup, code):
    from aegisflow.context.agent_checks import check

    bundle, _, change = setup
    stage = next(iter(av.materialize(bundle).config.prompts))
    results, built = check(
        bundle, stage, Changes(library={"global": change}).model_dump(mode="json"), True, library_error=code
    )
    assert built is None
    assert next(r for r in results if r["code"] == "library_available") == {
        "code": "library_available",
        "passed": False,
        "errorCode": code,
    }


def test_budget_check(setup):
    from aegisflow.context.agent_checks import check
    from aegisflow.contracts.library import LibraryLimits

    bundle, candidate, change = setup
    stage = candidate.policy.stages[0].stage_id
    limit = LibraryLimits(stage_id=stage, foundation_tokens=0)
    change = change.model_copy(update={"stages": (limit,)})
    policy = candidate.policy.model_copy(
        update={
            "stages": (
                candidate.policy.stages[0].model_copy(update={"foundation_tokens": 0}),
                *candidate.policy.stages[1:],
            )
        }
    )
    candidate = candidate.model_copy(update={"policy": policy})
    results, _ = check(
        bundle, stage, Changes(library={"global": change}).model_dump(mode="json"), True, library=candidate
    )
    result = next(r for r in results if r["code"] == "library_budget")
    assert not result["passed"]
    assert (
        result["stage"] == stage and result["part"] == "foundation" and result["value"] > result["limit"] == 0
    )


def test_available_and_budget_pass(setup):
    from aegisflow.context.agent_checks import check

    bundle, candidate, change = setup
    stage = candidate.policy.stages[0].stage_id
    results, built = check(
        bundle, stage, Changes(library={"global": change}).model_dump(mode="json"), True, library=candidate
    )
    assert built is not None
    assert next(r for r in results if r["code"] == "library_available")["passed"]
    assert next(r for r in results if r["code"] == "library_budget")["passed"]
    old_results, _ = check(bundle, stage, {}, True)
    assert not any(r["code"].startswith("library_") for r in old_results)


def test_changed_limit_rejected(setup):
    bundle, candidate, change = setup
    first = candidate.policy.stages[0]
    stages = (first.model_copy(update={"stack_tokens": first.stack_tokens - 1}), *candidate.policy.stages[1:])
    candidate = candidate.model_copy(
        update={"policy": candidate.policy.model_copy(update={"stages": stages})}
    )
    with pytest.raises(AgentVersionError, match="snapshot_invalid"):
        apply_changes(bundle, Changes(library={"global": change}), candidate)


def test_library_takes_the_present_compiler_and_a_later_prompt_keeps_it(setup, monkeypatch):
    from aegisflow.context import agent_bundle as ab

    bundle, candidate, change = setup
    present = apply_changes(bundle, Changes(library={"global": change}), candidate).subject.compiler
    old = bundle.model_copy(update={"subject": bundle.subject.model_copy(update={"compiler": "5" * 64})})
    monkeypatch.setattr(ab, "COMPATIBLE_COMPILERS", frozenset({"5" * 64}))
    stage = next(iter(av.materialize(old).config.prompts))
    prompt = Changes(prompts={stage: "Another prompt.\n"})
    assert apply_changes(old, prompt).subject.compiler == "5" * 64
    edited = apply_changes(old, Changes(library={"global": change}), candidate)
    assert edited.subject.compiler == present
    stale = edited.model_copy(update={"subject": edited.subject.model_copy(update={"compiler": "5" * 64})})
    assert apply_changes(stale, prompt).subject.compiler == "5" * 64


def test_answer_schema_names_every_field():
    schema = Changes.model_json_schema(mode="serialization")
    assert set(schema["properties"]) == set(Changes.model_fields)
