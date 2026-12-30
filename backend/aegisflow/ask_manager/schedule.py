"""Lập báo cáo theo ngày địa phương."""

import hashlib
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, exists, select, update
from sqlalchemy.dialects.postgresql import insert

from aegisflow.api.errors import ApiError
from aegisflow.ask_manager import reports
from aegisflow.db import tables as t
from aegisflow.db.engine import bound_locks

log = logging.getLogger(__name__)


def run_due(engine: Engine, now: datetime, timezone: str) -> int:
    if now.utcoffset() is None:
        raise ValueError("timezone required")
    s, r = t.ask_report_schedule, t.ask_report_run
    # Múi giờ lấy từ policy hiện hành, cùng ranh giới ngày với quỹ token.
    local = now.astimezone(ZoneInfo(timezone))
    today, minute = local.date(), local.hour * 60 + local.minute
    with engine.connect() as conn:
        ids = tuple(
            conn.scalars(
                select(s.c.id).where(
                    s.c.enabled.is_(True),
                    s.c.minute_of_day <= minute,
                    ~exists(select(1).where(r.c.schedule_id == s.c.id, r.c.period == today)),
                )
            )
        )
    count = 0
    for schedule_id in ids:
        try:
            with engine.begin() as conn:
                bound_locks(conn)
                row = conn.execute(
                    select(s).where(s.c.id == schedule_id).with_for_update(skip_locked=True)
                ).first()
                if row is None or not row.enabled:
                    continue
                if minute < row.minute_of_day:
                    continue
                inserted = conn.scalar(
                    insert(r)
                    .values(schedule_id=row.id, period=today)
                    .on_conflict_do_nothing()
                    .returning(r.c.schedule_id)
                )
                if inserted is None:
                    continue
                digest = hashlib.sha256(f"{row.id}:{today.isoformat()}".encode()).hexdigest()
                try:
                    with conn.begin_nested():
                        question = reports.create(
                            conn,
                            row.actor_id,
                            digest,
                            kind="day",
                            project_id=row.project_id,
                            request_key=None,
                            language=row.language,
                            today=today,
                            now=now,
                        )
                except ApiError as error:
                    if error.status == 404:
                        continue
                    raise
                conn.execute(
                    update(r)
                    .where(r.c.schedule_id == row.id, r.c.period == today)
                    .values(question_id=question.question_id)
                )
                count += 1
        except ApiError:
            continue  # quá nhiều câu đang mở: hoàn tác lịch này, nhịp sau thử lại
        except Exception as error:
            log.warning("ask_schedule %s", type(error).__name__)
    return count
