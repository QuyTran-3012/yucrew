# library-expected: templates/database_test.py::test_engine
import os
import pytest
from sqlalchemy import text
from sqlalchemy.exc import TimeoutError
from sample import make_engine, make_sessions


def test_engine():
    engine = make_engine(os.environ['DATABASE_URL'].replace('postgresql://', 'postgresql+psycopg://'))
    try:
        assert engine.pool.size() == 2
        assert engine.hide_parameters
        engine.pool._timeout = 0
        with engine.connect(), engine.connect():
            with pytest.raises(TimeoutError):
                engine.connect()
        with make_sessions(engine)() as session:
            assert session.scalar(text('select 1')) == 1
    finally:
        engine.dispose()
