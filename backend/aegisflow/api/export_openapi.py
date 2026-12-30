"""Xuất OpenAPI mà không kết nối cơ sở dữ liệu."""

import argparse
from pathlib import Path

from aegisflow.api.app import create_app
from aegisflow.db.engine import make_engine
from aegisflow.export_schemas import json_bytes
from aegisflow.settings import Settings


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[3]
    path = root / "contracts/openapi.json"
    url = "postgresql+psycopg://localhost/aegisflow_test"
    engine = make_engine(url)
    try:
        app = create_app(Settings(database_url=url, data_dir=root), engine)
        data = json_bytes(app.openapi())
    finally:
        engine.dispose()
    if args.check:
        return int(not path.is_file() or path.read_bytes() != data)
    path.write_bytes(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
