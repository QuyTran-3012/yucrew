"""Nhập một thư mục corpus thành bản nháp. Không bao giờ duyệt, dù file ghi `state: approved`."""

from pathlib import Path

from sqlalchemy import Connection, Engine, func, insert, select

from aegisflow.admin.owner import BAD_INPUT, NO_OWNER, OwnerError
from aegisflow.contracts.base import Contract
from aegisflow.db.tables import audit_log, knowledge_source, knowledge_version, owner_credential
from aegisflow.knowledge.catalog import (
    Content,
    CorpusFile,
    KnowledgeRefused,
    NewSource,
    create_draft,
    create_source,
)
from aegisflow.knowledge.retrieval import load_corpus
from aegisflow.knowledge.search import Entry

IMPORT_LOCK = 70410014


class ImportCounts(Contract):
    added: int
    unchanged: int
    skipped: int  # mục mà chính corpus ghi là đã thu hồi


def _import(conn: Connection, entry: Entry, owner_id: str) -> bool:
    content = Content(title=entry.title, tags=entry.tags, body=entry.body)
    origin = CorpusFile(path=f"entries/{entry.id}.md")
    found = conn.execute(
        select(knowledge_source).where(
            knowledge_source.c.key == entry.id,
            knowledge_source.c.project_id.is_not_distinct_from(entry.project_id),
        )
    ).first()
    if found is None:
        new = NewSource(
            project_id=entry.project_id,
            kind="corpus",
            owner_id=owner_id,
            stacks=entry.stacks,
            version_range=entry.version_range,
            key=entry.id,
        )
        create_source(conn, new, content, origin, number=entry.version)
        return True
    if found.kind != "corpus" or (tuple(found.stacks), found.version_low, found.version_high) != (
        entry.stacks,
        *(entry.version_range or (None, None)),
    ):
        raise OwnerError(BAD_INPUT, "source_changed")
    digest = conn.scalar(
        select(knowledge_version.c.digest).where(
            knowledge_version.c.source_id == found.id, knowledge_version.c.number == entry.version
        )
    )
    if digest is None:
        create_draft(conn, entry.project_id, found.id, content, origin, number=entry.version)
        return True
    if digest != content.digest:
        raise OwnerError(BAD_INPUT, "content_changed")
    return False


def import_corpus(engine: Engine, root: Path) -> ImportCounts:
    """Ghi tất cả hoặc không ghi gì."""
    try:
        entries, _ = load_corpus(root)
    except Exception:  # Lỗi gốc có thể chứa nội dung file.
        raise OwnerError(BAD_INPUT, "invalid_corpus") from None
    wanted = [entry for entry in entries if entry.state != "revoked"]
    try:
        with engine.begin() as conn:
            # Hai lượt nhập lần lượt chạy; các nguồn đã có được khóa một lần, theo id.
            conn.execute(select(func.pg_advisory_xact_lock(IMPORT_LOCK)))
            conn.execute(
                select(knowledge_source.c.id)
                .where(knowledge_source.c.key.in_([entry.id for entry in wanted]))
                .order_by(knowledge_source.c.id)
                .with_for_update(key_share=True)
            ).all()
            owner_id = conn.scalar(select(owner_credential.c.actor_id))
            if owner_id is None:
                raise OwnerError(NO_OWNER, "there is no owner yet, run owner-init first")
            added = sum(_import(conn, entry, owner_id) for entry in wanted)
            if added:
                conn.execute(
                    insert(audit_log).values(
                        actor_id=owner_id, action="knowledge.import", detail={"added": added}
                    )
                )
    except KnowledgeRefused as error:
        raise OwnerError(BAD_INPUT, error.code) from None
    return ImportCounts(added=added, unchanged=len(wanted) - added, skipped=len(entries) - len(wanted))
