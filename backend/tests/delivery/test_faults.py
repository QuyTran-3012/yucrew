import pytest
from sqlalchemy import func, select

from aegisflow.db import tables as t
from aegisflow.delivery.transport import TransportFailed


def check_delivery(lab, request):
    with lab.engine.connect() as conn:
        confirmed = conn.scalar(
            select(func.count())
            .select_from(t.external_operation)
            .where(
                t.external_operation.c.request_id == request.id,
                t.external_operation.c.kind == "pull_request",
                t.external_operation.c.status == "confirmed",
            )
        )
        duplicates = conn.execute(
            select(t.usage_record.c.attempt_id)
            .join(
                t.attempt,
                (t.attempt.c.project_id == t.usage_record.c.project_id)
                & (t.attempt.c.id == t.usage_record.c.attempt_id),
            )
            .where(t.attempt.c.request_id == request.id)
            .group_by(t.usage_record.c.attempt_id)
            .having(func.count() > 1)
        ).all()
    assert confirmed == len(lab.github.pulls) <= 1
    assert not duplicates
    assert len(lab.pushes) <= 1
    if request.status == "pr_open":
        assert lab.git(lab.remote, "rev-parse", f"refs/heads/aegisflow/{request.key}") == request.head_sha


@pytest.mark.parametrize("kind", ["push", "create"])
def test_lost_answer(small_lab, monkeypatch, kind):
    lab = small_lab
    reached = []
    if kind == "push":
        push = lab.transport.push

        def lost(*args, **kwargs):
            push(*args, **kwargs)
            reached.append(True)
            raise TransportFailed("transport_failed")

        monkeypatch.setattr(lab.transport, "push", lost)
    else:
        lab.github.after = lambda: reached.append(True)
        lab.github.error = "unknown_outcome"
    request = lab.run()
    assert reached and request.status == "pr_open"
    check_delivery(lab, request)


@pytest.mark.parametrize("kind", ["base", "foreign"])
def test_remote_moves_before_delivery(small_lab, monkeypatch, kind):
    lab = small_lab
    (lab.repo / "other.txt").write_text("other")
    lab.git(lab.repo, "add", "other.txt")
    lab.git(
        lab.repo,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-m",
        "Other change",
    )
    other = lab.git(lab.repo, "rev-parse", "HEAD")
    original = lab.github.repository
    reached = []

    def move(remote):
        if not reached:
            branch = "main" if kind == "base" else lab.github.intent.branch
            lab.git(lab.repo, "push", str(lab.remote), f"{other}:refs/heads/{branch}")
            reached.append(True)
        return original(remote)

    monkeypatch.setattr(lab.github, "repository", move)
    request = lab.run()
    assert reached and request.status != "pr_open"
    assert not lab.pushes and not lab.github.pulls
    with lab.engine.connect() as conn:
        errors = (
            conn.execute(select(t.attempt.c.error_kind).where(t.attempt.c.request_id == request.id))
            .scalars()
            .all()
        )
    assert ("stale_revision" if kind == "base" else "reconciliation_required") in errors
    branch = "main" if kind == "base" else lab.github.intent.branch
    assert lab.git(lab.remote, "rev-parse", f"refs/heads/{branch}") == other
    check_delivery(lab, request)
