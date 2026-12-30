from sqlalchemy import text


TABLE = "members"
COUNT_ACTIVE = " ".join(("SELECT count(*) FROM", TABLE, "WHERE active = true"))


def count_active(connection) -> int:
    query = text(COUNT_ACTIVE)
    return int(connection.execute(query).scalar_one())
