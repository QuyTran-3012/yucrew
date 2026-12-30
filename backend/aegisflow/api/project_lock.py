"""Khóa chung của project trước khi thay đổi tập request."""

from sqlalchemy import Connection, select

from aegisflow.db.tables import project


def lock_project(conn: Connection, project_id: str) -> None:
    """FOR NO KEY UPDATE, giống khóa cấp số key của request."""
    conn.execute(select(project.c.id).where(project.c.id == project_id).with_for_update(key_share=True)).one()
