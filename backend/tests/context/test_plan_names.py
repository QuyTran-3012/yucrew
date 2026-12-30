import pytest

from aegisflow.context.outputs import OutputRejected
from aegisflow.context.plan_names import PlanNames
from aegisflow.runtime.submit import OutputBox

NAMES = PlanNames(("pytest", "vitest"), ("loading", "success"))


def plan(suites, states=()):
    ui = {"states": list(states)} if states else None
    return {"required_suites": list(suites), "tasks": [{"ui": None}, {"ui": ui}]}


def problems(names, draft):
    with pytest.raises(OutputRejected) as caught:
        names.check("plan", draft)
    return [(p.path, p.code) for p in caught.value.problems]


def test_known_names_and_library_suites_pass():
    NAMES.check("plan", plan(["vitest", "library:react-hooks"], ["success"]))


def test_test_file_used_as_a_suite_is_returned_to_the_planner():
    assert problems(NAMES, plan(["vitest", "src/app/page.test.tsx"])) == [
        ("required_suites[1]", "suite_unknown")
    ]


def test_unknown_ui_state_names_the_task_and_position():
    assert problems(NAMES, plan(["vitest"], ["success", "saving"])) == [
        ("tasks[1].ui.states[1]", "ui_state_unknown")
    ]


def test_states_are_not_checked_without_ui_config():
    PlanNames(("vitest",)).check("plan", plan(["vitest"], ["anything"]))


def test_other_outputs_are_untouched():
    NAMES.check("plan_md", "required_suites")


def test_prompt_lists_every_name():
    text = "\n".join(NAMES.lines())
    assert all(name in text for name in ("pytest", "vitest", "loading", "success"))
    assert "ui.states" not in "\n".join(PlanNames(("vitest",)).lines())


def test_box_refuses_and_keeps_nothing():
    def refuse(name, draft):
        raise OutputRejected(())

    box = OutputBox(frozenset({"plan_md"}), refuse)
    with pytest.raises(OutputRejected):
        box.submit("plan_md", "text")
    assert box.missing() == ("plan_md",)


def test_outside_packages_reject_known_existing_and_duplicates():
    names = PlanNames(
        ("pytest",),
        known_packages=frozenset({("npm", "known")}),
        existing_packages=frozenset({("npm", "existing")}),
    )
    draft = {
        "outside_library": [
            {"name": "known", "ecosystem": "npm", "purpose": "x", "reason": "x"},
            {"name": "existing", "ecosystem": "npm", "purpose": "x", "reason": "x"},
            {"name": "other", "ecosystem": "npm", "purpose": "x", "reason": "x"},
            {"name": "other", "ecosystem": "npm", "purpose": "x", "reason": "x"},
        ]
    }
    with pytest.raises(OutputRejected) as rejected:
        names.check("plan", draft)
    assert [(p.path, p.code) for p in rejected.value.problems] == [
        ("outside_library[0].name", "package_known"),
        ("outside_library[1].name", "package_existing"),
        ("outside_library[3].name", "package_duplicate"),
    ]


def test_missing_suite_configuration_keeps_package_validation():
    names = PlanNames(None, known_packages=frozenset({("npm", "socket.io")}))
    names.check("plan", {"required_suites": ["project-suite"], "tasks": []})
    assert "required_suites" not in "\n".join(names.lines())
    assert problems(names, {"outside_library": [{"name": "socket.io", "ecosystem": "npm"}]}) == [
        ("outside_library[0].name", "package_known")
    ]
