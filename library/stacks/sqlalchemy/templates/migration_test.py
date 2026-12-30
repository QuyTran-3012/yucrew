# library-expected: templates/migration_test.py::test_upgrade
import os
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
import sample


def test_upgrade():
    engine = create_engine(os.environ['DATABASE_URL'].replace('postgresql://', 'postgresql+psycopg://'))
    try:
        with engine.begin() as conn:
            conn.execute(text('CREATE TABLE customers (id integer PRIMARY KEY)'))
            conn.execute(text('INSERT INTO customers (id) VALUES (1)'))
            with Operations.context(MigrationContext.configure(conn)):
                sample.upgrade()
            assert conn.scalar(text('SELECT region FROM customers WHERE id = 1')) == 'unknown'
            assert not next(c for c in inspect(conn).get_columns('customers') if c['name'] == 'region')['nullable']
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text('INSERT INTO customers (id) VALUES (2)'))
        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                sample.downgrade()
            assert 'region' not in {c['name'] for c in inspect(conn).get_columns('customers')}
    finally:
        engine.dispose()
