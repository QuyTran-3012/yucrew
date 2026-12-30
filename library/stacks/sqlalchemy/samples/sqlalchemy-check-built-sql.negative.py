from sqlalchemy import text


# library-expected: S608
def find_member(connection, member_name: str):
    query = text(f"SELECT id, name FROM members WHERE name = '{member_name}'")
    return connection.execute(query).mappings().all()


def count_active(connection) -> int:
    query = text("SELECT count(*) FROM members WHERE active = true")
    return int(connection.execute(query).scalar_one())
