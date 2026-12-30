# library-expected: cases/03_test.py::test_concurrent_key_is_a_domain_conflict
import os

from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from sample import Base, DuplicateName, Member, create_member


def test_concurrent_key_is_a_domain_conflict():
    engine = create_engine(os.environ["DATABASE_URL"].replace("postgresql://", "postgresql+psycopg://", 1))
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)

    def competing_insert():
        with engine.begin() as connection:
            connection.execute(Member.__table__.insert().values(name="mai"))

    result = "created"
    try:
        create_member(factory, "mai", competing_insert)
    except DuplicateName:
        result = "duplicate"
    except IntegrityError:
        result = "database-error"
    with engine.connect() as connection:
        count = connection.scalar(select(func.count()).select_from(Member))
    assert (result, count) == ("duplicate", 1)
