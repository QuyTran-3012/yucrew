# library-expected: templates/models_test.py::test_constraints
import os
import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sample import Base, Customer, Order


def test_constraints():
    engine = create_engine(os.environ['DATABASE_URL'].replace('postgresql://', 'postgresql+psycopg://'))
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            session.add(Customer(name='Ada'))
            session.commit()
            session.add(Customer(name='Ada'))
            with pytest.raises(IntegrityError):
                session.flush()
            session.rollback()
            session.add(Order(customer_id=1, amount=-1))
            with pytest.raises(IntegrityError):
                session.flush()
            session.rollback()
        with Session(engine) as session:
            session.add(Order(customer_id=999, amount=1))
            with pytest.raises(IntegrityError):
                session.flush()
            session.rollback()
        names = {c.name for t in Base.metadata.tables.values() for c in t.constraints}
        assert 'ck_orders_positive_amount' in names
    finally:
        engine.dispose()
