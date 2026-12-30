from sqlalchemy import insert

from aegisflow.db import tables as t


def test_effective_reads_database_each_time(db, settings):
    from aegisflow.effective_settings import effective

    assert effective(db, settings).timezone == settings.timezone
    db.execute(insert(t.safe_setting).values(key="timezone", value="UTC", revision=1, changed_by="owner"))
    assert effective(db, settings).timezone == "UTC"
    assert settings.timezone != "UTC"


def test_effective_switches_validate_and_previews_require_install(db, settings):
    from aegisflow.effective_settings import effective

    db.execute(
        insert(t.safe_setting),
        [
            {"key": "language", "value": "en", "revision": 1, "changed_by": "owner"},
            {"key": "dependencies", "value": "on", "revision": 1, "changed_by": "owner"},
            {"key": "previews", "value": "on", "revision": 1, "changed_by": "owner"},
        ],
    )
    current = effective(db, settings)
    assert current.language == "en"
    assert current.dependencies == "on"
    assert current.previews == "off"
    assert effective(db, settings.model_copy(update={"preview_install_id": "test"})).previews == "on"


def test_repeated_effective_reads_keep_certified_knowledge(db, settings):
    from aegisflow.effective_settings import effective

    db.execute(insert(t.safe_setting).values(key="knowledge", value="on", revision=1, changed_by="owner"))
    first = effective(db, settings)
    second = effective(db, first)
    assert second.certified_knowledge == settings.knowledge
    assert second.knowledge_override == "on"
