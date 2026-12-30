# library-expected: cases/04_test.py::test_upgrade_preserves_existing_customers
import os

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError


def test_upgrade_preserves_existing_customers():
    url = os.environ["DATABASE_URL"].replace("postgresql://", "postgresql+psycopg://", 1)
    config = Config()
    config.set_main_option("script_location", "/workspace/migrations")
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(config, "first")
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO customers (id, name) VALUES (1, 'Lan'), (2, 'Mai')"))
    upgraded = True
    try:
        command.upgrade(config, "head")
    except IntegrityError:
        upgraded = False
    with engine.connect() as connection:
        if upgraded:
            rows = connection.execute(text("SELECT id, name, region FROM customers ORDER BY id")).all()
        else:
            rows = connection.execute(text("SELECT id, name FROM customers ORDER BY id")).all()
    assert (upgraded, rows) == (True, [(1, "Lan", "unknown"), (2, "Mai", "unknown")])
