import os

import pytest
from sqlalchemy import String, UniqueConstraint, create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


# Thay bằng Base và model của dự án.
class Base(DeclarativeBase):
    pass


class Member(Base):
    __tablename__ = "members"
    __table_args__ = (UniqueConstraint("name", name="uq_members_name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))


@pytest.fixture
def session():
    url = os.environ["DATABASE_URL"].replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_engine(url)
    with engine.connect() as connection, connection.begin() as outer:
        Base.metadata.create_all(connection)
        with Session(connection, join_transaction_mode="create_savepoint") as db:
            yield db
        outer.rollback()
    engine.dispose()


@pytest.mark.parametrize("name", ["Lan", "Mai"])
def test_unique_name(session, name):
    assert session.scalars(select(Member)).all() == []
    session.add(Member(name=name))
    session.commit()
    session.add(Member(name=name))
    with pytest.raises(IntegrityError) as caught:
        session.commit()
    assert caught.value.orig.diag.constraint_name == "uq_members_name"
