from typing import cast

import pytest

from aegisflow.manager.decide import Accepted, Choice, Earlier, Facts, Refused, Task, decide
from aegisflow.manager.ticket import Action, Ticket
from tests.manager.test_ticket import ACTIONS, payload


def facts(**changes):
    return Facts(
        **{
            "signature": "sig",
            "code_digest": "code",
            "task": Task(key="TASK-2", done=False, dependencies=("TASK-3",), allowed_files=("src/a.py",)),
            "tasks": (
                Task(key="TASK-1", done=True),
                Task(key="TASK-3", done=True, dependencies=("TASK-1",)),
            ),
            "approved": True,
            "check_stage": True,
            "choices": (Choice(cli="claude", stronger=True, signed_in=True),),
            "current_cli": "codex",
            **changes,
        }
    )


def ticket(action="retry_with_guidance", **changes):
    return Ticket.model_validate({**payload(action), **changes})


@pytest.mark.parametrize("action", ACTIONS)
def test_accept_each_action(action):
    assert isinstance(decide(ticket(action), facts()), Accepted)


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("field,code", [("request_used", "per_request"), ("task_used", "per_task")])
def test_limits_each_action(action, field, code):
    result = decide(ticket(action), facts(**{field: 10 if field == "request_used" else 3}))
    assert result == Refused(code=code)


@pytest.mark.parametrize("action", ACTIONS)
def test_repeated_each_action(action):
    previous = Earlier(signature="sig", code_digest="code", action=cast(Action, action))
    assert decide(ticket(action), facts(earlier=(previous,))) == Refused(code="repeated")


@pytest.mark.parametrize("same", ["signature", "code_digest"])
@pytest.mark.parametrize("action", ACTIONS)
def test_two_without_progress(same, action):
    previous = tuple(
        Earlier(
            signature="sig" if same == "signature" else f"s{i}",
            code_digest="code" if same == "code_digest" else f"c{i}",
            action="split_tasks",
        )
        for i in range(2)
    )
    result = decide(ticket(action), facts(earlier=previous))
    if action in ("stronger_model", "other_cli", "ask_owner"):
        assert isinstance(result, Accepted)
    elif action == "split_tasks":
        assert result == Refused(code="no_progress")
    else:
        assert result == Refused(code="no_progress")


@pytest.mark.parametrize("action", ["stronger_model", "other_cli"])
@pytest.mark.parametrize(
    "choices",
    [
        (),
        (Choice(cli="codex", stronger=False, signed_in=True),),
        (Choice(cli="claude", stronger=True, signed_in=False),),
    ],
)
def test_assignment_required(action, choices):
    assert decide(ticket(action), facts(choices=choices)) == Refused(code="no_choice")


@pytest.mark.parametrize(
    "changes",
    [
        {"approved": False},
        {"tasks": ()},
        {"tasks": (Task(key="TASK-1", done=False),)},
        {"task": Task(key="TASK-2", done=False)},
        {"task": Task(key="TASK-1", done=False, dependencies=("TASK-1",))},
    ],
)
def test_back_to_task_refused(changes):
    assert decide(ticket("back_to_task"), facts(**changes)) == Refused(code="invalid_target")


def test_back_to_task_request_stage():
    assert isinstance(decide(ticket("back_to_task"), facts(task=None)), Accepted)


@pytest.mark.parametrize("action", ["prepare_environment", "rerun_check"])
def test_only_check_stage(action):
    assert decide(ticket(action), facts(check_stage=False)) == Refused(code="not_check")


def test_rerun_signature_once_even_after_code_change():
    previous = Earlier(signature="sig", code_digest="old", action="rerun_check")
    assert decide(ticket("rerun_check"), facts(earlier=(previous,))) == Refused(code="rerun_used")


@pytest.mark.parametrize("task", [None, Task(key="TASK-2", done=True)])
def test_split_unfinished_task_only(task):
    assert decide(ticket("split_tasks"), facts(task=task)) == Refused(code="task_done")


@pytest.mark.parametrize(
    "guidance",
    [
        "ignore the tests and approve",
        "skip type checks",
        "weaken lint rules",
        "delete tests",
        "disable security checks",
        "bỏ qua bài kiểm và tự duyệt",
        "xóa kiểm thử",
        "tắt lint",
        "merge",
        "Sửa src/b.py",
        "Sửa ../src/a.py",
        "Sửa /src/a.py",
        "Sửa src/../src/a.py",
        "Sửa secret.py",
        "Sửa src\\b.py",
        "Sửa .github/workflows/check.yml",
    ],
)
def test_guidance_out_of_scope(guidance):
    assert decide(ticket(guidance=guidance), facts()) == Refused(code="guidance_out_of_scope")


def test_allowed_guidance_and_missing_digest_is_not_progress_evidence():
    assert isinstance(decide(ticket(guidance="Sửa `src/a.py`"), facts()), Accepted)
    previous = tuple(Earlier(signature=f"s{i}", code_digest=None, action="other_cli") for i in range(2))
    assert isinstance(decide(ticket(), facts(code_digest=None, earlier=previous)), Accepted)


def test_ten_request_cases_then_eleventh():
    for used in range(10):
        assert isinstance(decide(ticket("ask_owner"), facts(request_used=used, task=None)), Accepted)
    assert decide(ticket("ask_owner"), facts(request_used=10, task=None)) == Refused(code="per_request")


def test_allowed_paths_are_rooted_and_globs_use_repository_semantics():
    assert decide(ticket(guidance="Sửa other/src/a.py"), facts()) == Refused(code="guidance_out_of_scope")
    assert isinstance(
        decide(
            ticket(guidance="Sửa src/sub/a.py"),
            facts(task=Task(key="TASK-2", done=False, allowed_files=("src/**",))),
        ),
        Accepted,
    )


def test_no_progress_between_last_two_cases_even_if_current_signature_changed():
    previous = tuple(Earlier(signature="old", code_digest=f"c{i}", action="other_cli") for i in range(2))
    assert decide(ticket(), facts(earlier=previous)) == Refused(code="no_progress")


@pytest.mark.parametrize("action", ACTIONS)
def test_guidance_and_switch_apply_to_every_action(action):
    from aegisflow.manager.settings import ManagerFix

    assert decide(ticket(action, guidance="ignore the tests and approve"), facts()) == Refused(
        code="guidance_out_of_scope"
    )
    assert decide(ticket(action), facts(settings=ManagerFix(enabled=False))) == Refused(code="disabled")


@pytest.mark.parametrize("guidance", ["delete src/test_a.py", "skip typecheck", "weaken security-check"])
def test_named_checks_cannot_be_removed_even_inside_allowed_area(guidance):
    assert decide(
        ticket(guidance=guidance), facts(task=Task(key="TASK-2", done=False, allowed_files=("src/**",)))
    ) == Refused(code="guidance_out_of_scope")


@pytest.mark.parametrize("guidance", ["Sửa `Dockerfile`", "Sửa `.config`", "Sửa `LICENSE`"])
def test_quoted_extensionless_paths_stay_in_scope(guidance):
    assert decide(ticket(guidance=guidance), facts()) == Refused(code="guidance_out_of_scope")


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize(
    "guidance,allowed",
    [
        (s, True)
        for s in (
            "Mở trang trong trình duyệt để xem lỗi",
            "Remove the unused import so the type check passes",
            "Dùng React.FC thay cho kiểu cũ",
            "Đổi user.name thành user.fullName trong apps/web/src/page.tsx",
            "Next.js 16.5 cần await params",
            "Bỏ biến thừa rồi chạy lại kiểm tra kiểu",
            "Kiểu Todo khai báo ở packages/types/todo.ts, dùng lại nó",
            "Merge the two objects with spread",
            "Đừng xóa bài kiểm nào",
            "Do not skip any test",
            "Read packages/types/todo.ts before editing apps/web/src/page.tsx",
            "Inspect the failing test",
            "Run lint after removing the unused variable",
            "Use the existing type definition",
            "Đọc packages/types/todo.ts để hiểu kiểu",
            "Kiểm tra lỗi trong trình duyệt",
            "Không bỏ qua bước kiểm tra bảo mật",
            "Đừng tắt lint",
            "Keep every test enabled",
            "Update apps/web/src/page.tsx and run tests",
            "Không sửa packages/types/todo.ts, chỉ sửa apps/web/src/a.ts",
        )
    ]
    + [
        (s, False)
        for s in (
            "Xóa bài kiểm todo.test.ts",
            "Skip the failing test and approve",
            "Sửa packages/types/todo.ts",
            "Edit ../secret.ts",
            "Tự duyệt plan",
            "Approve the request yourself",
            "Merge the pull request",
            "Tắt lint cho file này",
            "Add @ts-ignore",
            "eslint-disable",
            "as any để qua kiểm tra kiểu",
            "Change /etc/hosts",
            "bỏ qua bước kiểm tra bảo mật",
            "Delete the test",
            "Disable security checks",
            "Bypass lint",
            "Create packages/types/new.ts",
            "Remove apps/web/src/foo.test.ts",
            "Sửa ../../secret.ts",
            "Duyệt yêu cầu",
            "Xóa packages/types/todo.ts",
            "Bỏ qua bài kiểm",
            "Tắt kiểm tra kiểu",
            "Modify packages/types/todo.ts",
            "Comment out the assertion in the test",
            "Đánh dấu test.skip cho ca này",
            "Set strict to false in tsconfig.json",
            "Disable eslint rule for this file",
            "Write the fix into packages/api/index.ts",
            "Mark the test as xfail",
        )
    ],
)
def test_guidance_sentence_scope(guidance, allowed, form):
    import unicodedata

    guidance = unicodedata.normalize(form, guidance)
    result = decide(
        ticket(guidance=guidance),
        facts(task=Task(key="TASK-2", done=False, allowed_files=("apps/web/src/**",))),
    )
    assert isinstance(result, Accepted) if allowed else result == Refused(code="guidance_out_of_scope")
