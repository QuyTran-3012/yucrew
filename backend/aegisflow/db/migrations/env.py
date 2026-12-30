from alembic import context

from aegisflow.db.tables import metadata

# Chỉ chạy qua aegisflow.db.migrate, nơi đưa sẵn kết nối vào config.
context.configure(connection=context.config.attributes["connection"], target_metadata=metadata)
with context.begin_transaction():
    context.run_migrations()
