from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier

from sqlalchemy import insert, select

from aegisflow.ask_manager import jobs, schedule
from aegisflow.db import tables as t
from aegisflow.usage.policy import BudgetPolicy

NEW_YORK = "America/New_York"


def test_due_race_and_queue(engine, owner, member_project):
    project = member_project("Schedule")
    now = datetime(2026, 11, 1, 6, 30, tzinfo=UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(t.ask_report_schedule).values(
                id="schedule",
                actor_id=owner,
                project_id=project,
                enabled=True,
                minute_of_day=60,
                timezone="America/New_York",
                language="en",
                revision=1,
            )
        )
    barrier = Barrier(2, timeout=10)

    def compete(_):
        barrier.wait()
        return schedule.run_due(engine, now, NEW_YORK)

    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(compete, range(2))) == 1
    assert schedule.run_due(engine, datetime(2026, 11, 1, 7, 30, tzinfo=UTC), NEW_YORK) == 0
    with engine.connect() as conn:
        run = conn.execute(select(t.ask_report_run)).one()
        assert run._mapping["question_id"] is not None
    claimed = jobs.claim(engine, "worker", now=now)
    assert claimed is not None and claimed.id == run._mapping["question_id"]


def test_settings_and_no_makeup(client, signed_in, engine, member_project):
    project = member_project("Settings")
    url = "/api/v1/ask-manager/report-schedule"
    params = {"projectId": project}
    initial = client.get(url, params=params)
    assert initial.status_code == 200
    assert initial.json()["enabled"] is False and initial.json()["minuteOfDay"] == 480
    body = {"enabled": True, "minuteOfDay": 0, "language": "vi", "revision": 0}
    headers = signed_in | {"Idempotency-Key": "schedule-settings", "If-Match": initial.headers["etag"]}
    saved = client.put(url, params=params, json=body, headers=headers)
    assert saved.status_code == 200
    assert client.put(url, params=params, json=body, headers=headers).json() == saved.json()
    assert (
        client.put(url, params=params, json=body, headers=headers | {"Idempotency-Key": "stale"}).status_code
        == 412
    )
    with engine.connect() as conn:
        row = conn.execute(select(t.ask_report_run)).one()
        assert row.question_id is None
    assert schedule.run_due(engine, datetime.now(UTC), BudgetPolicy().timezone) == 0
    assert client.get(url, params={"projectId": "missing"}).status_code == 404


def test_policy_timezone_and_expired_day(engine, owner, member_project):
    project = member_project("Timezone")
    with engine.begin() as conn:
        conn.execute(
            insert(t.ask_report_schedule).values(
                id="tz",
                actor_id=owner,
                project_id=project,
                enabled=True,
                minute_of_day=480,
                timezone="UTC",
                language="en",
                revision=1,
            )
        )
    assert schedule.run_due(engine, datetime(2026, 3, 8, 11, 30, tzinfo=UTC), NEW_YORK) == 0
    assert schedule.run_due(engine, datetime(2026, 3, 8, 12, 30, tzinfo=UTC), NEW_YORK) == 1
    with engine.connect() as conn:
        assert len(conn.execute(select(t.ask_report_run)).all()) == 1


def test_lost_membership_and_retry_isolation(engine, owner, member_project, monkeypatch):
    from sqlalchemy import delete

    from aegisflow.api.errors import ApiError
    from aegisflow.ask_manager import reports

    first = member_project("Lost")
    second = member_project("Retry")
    with engine.begin() as conn:
        for ident, project in [("lost", first), ("retry", second)]:
            conn.execute(
                insert(t.ask_report_schedule).values(
                    id=ident,
                    actor_id=owner,
                    project_id=project,
                    enabled=True,
                    minute_of_day=0,
                    timezone="UTC",
                    language="en",
                    revision=1,
                )
            )
        conn.execute(delete(t.project_member).where(t.project_member.c.project_id == first))
    original = reports.create

    def blocked(*args, **kwargs):
        if kwargs["project_id"] == second:
            raise ApiError(409, "too_many_open", "Too many")
        return original(*args, **kwargs)

    monkeypatch.setattr(reports, "create", blocked)
    now = datetime(2026, 12, 27, 10, tzinfo=UTC)
    assert schedule.run_due(engine, now, "UTC") == 0
    with engine.connect() as conn:
        rows = conn.execute(select(t.ask_report_run)).all()
        assert len(rows) == 1 and rows[0].schedule_id == "lost" and rows[0].question_id is None
    monkeypatch.setattr(reports, "create", original)
    assert schedule.run_due(engine, now, "UTC") == 1


def test_global_stale_revision_and_no_makeup_after_toggle(client, signed_in, engine):
    url = "/api/v1/ask-manager/report-schedule"
    current = client.get(url)
    body = {"enabled": True, "minuteOfDay": 0, "language": "en", "revision": 0}
    headers = signed_in | {"Idempotency-Key": "global-one", "If-Match": current.headers["etag"]}
    assert client.put(url, json=body, headers=headers).status_code == 200
    assert client.put(url, json=body, headers=headers).json()["value"] == {"revision": 1}
    assert client.put(url, json=body | {"language": "vi"}, headers=headers).status_code == 409
    current = client.get(url)
    body.update(enabled=False, revision=1)
    assert (
        client.put(
            url,
            json=body,
            headers=signed_in | {"Idempotency-Key": "global-two", "If-Match": current.headers["etag"]},
        ).status_code
        == 200
    )
    current = client.get(url)
    body.update(enabled=True, revision=2)
    assert (
        client.put(
            url,
            json=body,
            headers=signed_in | {"Idempotency-Key": "global-three", "If-Match": current.headers["etag"]},
        ).status_code
        == 200
    )
    assert schedule.run_due(engine, datetime.now(UTC), BudgetPolicy().timezone) == 0
    with engine.connect() as conn:
        assert len(conn.execute(select(t.ask_report_run)).all()) == 1


def test_worker_down_for_days_and_time_moved(client, signed_in, engine, owner, member_project):
    from sqlalchemy import update

    project = member_project("Late")
    with engine.begin() as conn:
        conn.execute(
            insert(t.ask_report_schedule).values(
                id="late",
                actor_id=owner,
                project_id=project,
                enabled=True,
                minute_of_day=480,
                timezone="UTC",
                language="en",
                revision=1,
            )
        )

    def at(day, hour):
        return schedule.run_due(engine, datetime(2026, 12, day, hour, tzinfo=UTC), "UTC")

    assert at(20, 7) == 0
    # Worker tắt từ 20 tới 23: chỉ có báo cáo của ngày 23, và đến muộn vẫn có.
    assert at(23, 15) == 1 and at(23, 16) == 0
    with engine.begin() as conn:
        conn.execute(update(t.ask_report_schedule).values(minute_of_day=1200))
    assert at(23, 21) == 0
    with engine.begin() as conn:
        conn.execute(update(t.ask_report_schedule).values(enabled=False))
    assert at(24, 21) == 0
    with engine.connect() as conn:
        assert [row.period.day for row in conn.execute(select(t.ask_report_run))] == [23]


def test_worker_tick_runs_the_schedule_after_the_beat(engine, monkeypatch):
    from unittest.mock import MagicMock

    from aegisflow.orchestration import worker

    service = worker.WorkerService(engine, MagicMock(), MagicMock(), MagicMock(), MagicMock(), "")
    service._next_probe = service._next_redelivery = service._next_statistics = float("inf")
    service._next_library = float("inf")
    order = []
    for name in ("_beat", "_repositories", "_relay", "_fairness"):
        monkeypatch.setattr(service, name, lambda name=name: order.append(name))
    monkeypatch.setattr(schedule, "run_due", lambda engine, now, timezone: order.append(timezone) or 0)
    service.tick()
    assert order[0] == "_beat" and service.budget.timezone in order
