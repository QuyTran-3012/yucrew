from sqlalchemy import text


def find_member(connection, member_name: str):
    statement = text("SELECT id, name FROM members WHERE name = :name")
    return connection.execute(statement, {"name": member_name}).mappings().all()


def count_active(connection) -> int:
    statement = text("SELECT count(*) FROM members WHERE active = true")
    return int(connection.execute(statement).scalar_one())
