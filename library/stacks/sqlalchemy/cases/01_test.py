# library-expected: cases/01_test.py::test_failed_order_leaves_no_customer
import os

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from sample import Base, Customer, create_order


def test_failed_order_leaves_no_customer():
    engine = create_engine(os.environ["DATABASE_URL"].replace("postgresql://", "postgresql+psycopg://", 1))
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with pytest.raises(IntegrityError):
        create_order(factory, "Lan", -1)
    with engine.connect() as connection:
        count = connection.scalar(select(func.count()).select_from(Customer))
    assert count == 0
