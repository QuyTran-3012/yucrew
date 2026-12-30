import json
from pathlib import Path

import pytest

from aegisflow.context.estimate import estimate
from aegisflow.manager.diagnose import diagnose
from aegisflow.manager.evidence import Case, Piece, Task
from aegisflow.manager.ticket import Ticket, TicketFailure
from tests.manager.test_ticket import ACTIONS, payload


def case(**changes):
    values = dict(
        request_key="REQ-1",
        request_type="build",
        objective="Sửa lỗi",
        constraints=(),
        acceptance=("Pass tests",),
        stage="verify",
        task=Task(key="TASK-1", title="Fix", status="doing", dependencies=()),
        other_tasks=(),
        error_kind="test_fail",
        exit_code=1,
        pieces=(Piece(id="S1", text="failure"),),
    )
    return Case.model_validate(values | changes)


@pytest.mark.parametrize("action", ACTIONS)
def test_actions(action):
    result = diagnose(case(), lambda system, messages: json.dumps(payload(action)))
    assert isinstance(result, Ticket) and result.action == action


def test_retry_and_failure():
    calls = []

    def ask(system, messages):
        calls.append((system, messages))
        return "bad" if len(calls) == 1 else json.dumps(payload())

    assert isinstance(diagnose(case(), ask), Ticket)
    assert len(calls) == 2
    assert json.loads(calls[1][1][0]["content"]) == json.loads(calls[0][1][0]["content"]) | {
        "failure_code": "ticket_invalid"
    }
    count = []

    def bad(system, messages):
        count.append(1)
        return ""

    result = diagnose(case(), bad)
    assert isinstance(result, TicketFailure) and result.code == "ticket_empty" and len(count) == 2


def test_no_answer():
    result = diagnose(case(), lambda system, messages: None)
    assert isinstance(result, TicketFailure) and result.code == "no_answer"


def test_prompt_safety_and_size():
    secret = "sk-" + "a" * 48
    home = "/home/" + "private-user/project"
    captured = []

    def ask(system, messages):
        captured.append((system, messages))
        return json.dumps(payload())

    diagnose(
        case(
            objective=secret + "\n" + home,
            pieces=tuple(
                Piece(id=f"S{i}", text=("error " + secret + "\n" + home + "\n" + "x" * 4000))
                for i in range(1, 7)
            ),
        ),
        ask,
    )
    system, messages = captured[0]
    prompt = system + json.dumps(messages, ensure_ascii=False)
    assert secret not in prompt and home not in prompt
    assert estimate(prompt) < 12000


def test_golden():
    captured = []

    def ask(system, messages):
        captured.append({"system": system, "messages": messages})
        return json.dumps(payload())

    source = (
        'src/App.tsx:12:9 - error TS2322: Type "string" is not assignable to type "number".\n'
        '  const count: number = "three";'
    )
    diagnose(case(pieces=(Piece(id="S1", text=source),)), ask)
    assert source in json.loads(captured[0]["messages"][0]["content"])["pieces"][0]["text"]
    assert (
        json.dumps(captured[0], ensure_ascii=False, indent=2) + "\n"
        == (Path(__file__).parent / "diagnose-golden.json").read_text()
    )


def test_source_code_preserved_and_private_values_masked():
    lines = (
        "return <div>Hi</div>;",
        'from "@/lib/api"',
        'fetch("/api/v1/notes")',
        "// comment",
        "const MAX_ITEMS = 50;",
        "f(user: User)",
        "@decorator",
        "@scope/name@1.2.3",
        r"const re = /foo\/bar/;",
        "SELECT * FROM users WHERE id = 1;",
        "profile = Profile()",
        "account: Account",
        'print("/build/src/a.py")',
        "import os.path",
    )
    captured = []
    diagnose(
        case(pieces=(Piece(id="S1", text="\n".join(lines)),)),
        lambda system, messages: captured.append(messages[0]["content"]) or None,
    )
    text = json.loads(captured[0])["pieces"][0]["text"]
    assert text == "\n".join(lines).replace("/build/src/a.py", "src/a.py")
    from aegisflow.manager.evidence import clean_evidence

    private = " ".join(
        (
            "/home/alice/a",
            "/Users/bob/a",
            "/root/a",
            "/tmp/a",
            "/var/lib/a",
            "/opt/a/b",
            "/mnt/a/b",
            "/srv/a/b",
            "/run/user/a",
            "C:\\Users\\alice\\a",
            "person@example.org",
            "sk-" + "a" * 48,
        )
    )
    cleaned = clean_evidence(private)
    assert all(value not in cleaned for value in private.split())


def test_regex_host_like_pattern_is_preserved():
    from aegisflow.manager.evidence import clean_evidence

    assert clean_evidence("const pattern = /tmp/;") == "const pattern = /tmp/;"


def test_other_tasks_exclude_details_in_prompt():
    tasks = tuple(
        Task(
            key=f"TASK-{i}",
            title="Task",
            status="doing",
            dependencies=(),
            acceptance=("private acceptance",),
            allowed_files=("src/a.py",),
        )
        for i in range(40)
    )
    captured = []
    diagnose(
        case(other_tasks=tasks),
        lambda system, messages: captured.append(messages[0]["content"]) or json.dumps(payload()),
    )
    data = json.loads(captured[0])
    assert all(set(task) == {"key", "title", "status", "dependencies"} for task in data["other_tasks"])


def test_piece_omitted_bytes_are_exact_for_unicode():
    import re

    from aegisflow.manager.evidence import _piece

    raw = "前" * 123 + "error" + "ữ" * 4000
    piece = _piece("unicode", raw, 4096)
    assert piece is not None
    match = re.search(r"\n\[cut (\d+) bytes\]\n", piece.text)
    assert match is not None
    before, after = piece.text.split(match.group())
    assert len(raw.encode()) - len(before.encode()) - len(after.encode()) == int(match.group(1))


def test_route_and_host_path_boundaries(monkeypatch):
    from aegisflow.manager.evidence import clean_evidence

    monkeypatch.setenv("HOME", "/custom-home")
    monkeypatch.setenv("YUCREW_DATA_DIR", "/data")
    routes = (
        '@app.get("/home")',
        '<Link href="/home/settings">',
        'router.push("/run")',
        'fetch("/run/42")',
        '"/var"',
        '"/opt/in"',
        '"/home/name"',
        '"/Users/name"',
        '"/var/other/a"',
        '"/opt/a"',
        '"/mnt/a"',
        '"/srv/a"',
        '"/run/other/a"',
    )
    for route in routes:
        assert clean_evidence(route) == route
    paths = (
        "/home/name/file",
        "/Users/name/file",
        "/root/file",
        "/tmp/file",
        "/var/lib/a",
        "/var/log/a",
        "/var/run/a",
        "/var/tmp/a",
        "/var/folders/a",
        "/var/cache/a",
        "/opt/a/b",
        "/mnt/a/b",
        "/srv/a/b",
        "/run/user/a",
        "/run/docker/a",
        "/run/secrets/a",
        "/custom-home",
        "/custom-home/file",
        "/data",
        "/data/file",
    )
    for path in paths:
        assert clean_evidence(path) == "[path withheld]"
    assert clean_evidence("/database") == "/database"
