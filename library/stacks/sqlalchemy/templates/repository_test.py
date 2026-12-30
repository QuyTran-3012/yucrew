# library-expected: templates/repository_test.py::test_list_customers
import os
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.exc import InvalidRequestError
from sample import Base, Customer, Order, list_customers


def test_list_customers():
    engine = create_engine(os.environ['DATABASE_URL'].replace('postgresql://', 'postgresql+psycopg://'))
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            session.add_all([Customer(name='Ada', orders=[Order(amount=1)]), Customer(name='Bo', orders=[Order(amount=2)])])
            session.commit()
        statements = []
        def record(conn, cursor, statement, parameters, context, many):
            if statement.lstrip().upper().startswith('SELECT'):
                statements.append(statement)
        event.listen(engine, 'before_cursor_execute', record)
        with Session(engine) as session:
            customers = list_customers(session, 'name')
            assert sum(len(c.orders) for c in customers) == 2
            assert len(statements) == 2
            with pytest.raises(InvalidRequestError):
                _ = customers[0].orders[0].customer
            with pytest.raises(ValueError):
                list_customers(session, 'invalid')
    finally:
        engine.dispose()
