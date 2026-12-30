"""Cài đặt có hiệu lực tại thời điểm đọc."""

from typing import Literal

from pydantic import Field
from sqlalchemy import Connection, select

from aegisflow.db import tables as t
from aegisflow.settings import Settings


class EffectiveSettings(Settings):
    knowledge_override: Literal["on", "off"] | None = Field(default=None, exclude=True)
    certified_knowledge: Literal["on", "off"] = Field(default="off", exclude=True)


def certified_settings(settings: Settings) -> Settings:
    if isinstance(settings, EffectiveSettings):
        return settings.model_copy(update={"knowledge": settings.certified_knowledge})
    return settings


def knowledge_for(settings: Settings, certified: str) -> Literal["on", "off"]:
    override = settings.knowledge_override if isinstance(settings, EffectiveSettings) else settings.knowledge
    return "on" if certified == "on" and override != "off" else "off"


def effective(conn: Connection, settings: Settings) -> EffectiveSettings:
    values = {}
    values.update(
        {row.key: row.value for row in conn.execute(select(t.safe_setting.c.key, t.safe_setting.c.value))}
    )
    values["knowledge_override"] = values.get("knowledge")
    values["certified_knowledge"] = certified_settings(settings).knowledge
    if settings.preview_install_id is None:
        values["previews"] = "off"
    return EffectiveSettings.model_construct(**(settings.model_dump() | values))


def active_knowledge(conn: Connection, settings: Settings, installed) -> str:
    from pydantic import ValidationError

    from aegisflow.context.agent_bundle import Bundle, content_digest
    from aegisflow.evaluation.pointer import active_version

    version = active_version(conn)
    if version is None:
        return getattr(installed, "knowledge", settings.knowledge)
    row = conn.execute(select(t.agent_snapshot).where(t.agent_snapshot.c.version == version)).first()
    if row is None:
        return "off"
    try:
        bundle = Bundle.model_validate(row.content)
        if (
            content_digest(row.content) != row.content_digest
            or bundle.version != version
            or bundle.subject.model_dump(mode="json") != row.subject
        ):
            return "off"
        return bundle.knowledge
    except (ValidationError, ValueError, TypeError):
        return "off"
