# library-expected: cases/02_test.py::test_query_count_does_not_grow_with_customers
import os

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from sample import Base, Customer, Order, list_orders


def test_query_count_does_not_grow_with_customers():
    engine = create_engine(os.environ["DATABASE_URL"].replace("postgresql://", "postgresql+psycopg://", 1))
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with factory.begin() as session:
        session.add_all([Customer(name=f"customer-{i}", orders=[Order()]) for i in range(6)])

    def measure(limit):
        statements = []
        def record(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)
        event.listen(engine, "before_cursor_execute", record)
        try:
            with factory() as session:
                result = list_orders(session, limit)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert result == [1] * limit
        return len(statements)

    assert measure(3) == measure(6)
