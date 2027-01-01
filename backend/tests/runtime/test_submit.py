import threading

import pytest

from aegisflow.context.outputs import OutputRejected
from aegisflow.runtime.submit import OutputBox


def test_valid_invalid_close_and_limits():
    box = OutputBox(frozenset({"requirements"}))
    box.submit("requirements", "first")
    with pytest.raises(OutputRejected):
        box.submit("requirements", "")
    assert box.drafts() == {"requirements": "first"}
    assert box.missing() == ()
    with pytest.raises(OutputRejected) as error:
        box.submit("un" + "known", "x")
    assert error.value.problems[0].code == "unknown_output"
    assert "first" not in repr(box)
    box.close()
    with pytest.raises(OutputRejected) as error:
        box.submit("requirements", "second")
    assert error.value.problems[0].code == "revoked"


def test_simultaneous_submissions_and_count_limit():
    box = OutputBox(frozenset({"requirements"}))
    barrier = threading.Barrier(2, timeout=5)

    def submit(value):
        barrier.wait()
        box.submit("requirements", value)

    threads = [threading.Thread(target=submit, args=(str(i),)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert box.drafts()["requirements"] in ("0", "1")
    for _ in range(58):
        box.submit("requirements", "ok")
    with pytest.raises(OutputRejected) as error:
        box.submit("requirements", "ok")
    assert error.value.problems[0].code == "too_many_submissions"


def test_content_size_and_missing():
    box = OutputBox(frozenset({"requirements"}))
    assert box.missing() == ("requirements",)
    with pytest.raises(OutputRejected) as error:
        box.submit("requirements", "x" * (5 * 1024 * 1024 + 1))
    assert error.value.problems[0].code == "too_large"
    assert box.missing() == ("requirements",)


def test_intake_facts_errors_are_returned_to_agent():
    box = OutputBox(frozenset({"intake_facts"}))
    with pytest.raises(OutputRejected) as missing:
        box.submit("intake_facts", '{"changes_data":false,"changes_api":false,"reason":"small"}')
    assert any(problem.path == "large" and problem.code == "required" for problem in missing.value.problems)
    assert box.missing() == ("intake_facts",)
    with pytest.raises(OutputRejected) as wrong:
        box.submit(
            "intake_facts", '{"changes_data":false,"changes_api":"yes","large":false,"reason":"small"}'
        )
    assert any(problem.path == "changes_api" for problem in wrong.value.problems)
    box.submit("intake_facts", '{"changes_data":false,"changes_api":false,"large":false,"reason":"small"}')
    assert box.missing() == ()
