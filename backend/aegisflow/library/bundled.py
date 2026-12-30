"""Library đi kèm bản cài: gắn vào bản đã cài và ghi sẵn vào DB, không cần ai bấm."""

import sys
from pathlib import Path

from sqlalchemy import Connection
from sqlalchemy.dialects.postgresql import insert

from aegisflow.contracts.library import LibraryPolicy
from aegisflow.db import tables as t
from aegisflow.library import lifecycle
from aegisflow.library.loader import LibraryError, LibraryFiles, read_library
from aegisflow.settings import Settings

# Chạy trước khi có chủ sở hữu; không có mật khẩu hay phiên nên không đăng nhập được.
ACTOR = "yucrew-installation"


def bundled(root: Path, settings: Settings) -> tuple[LibraryFiles, LibraryPolicy] | None:
    if settings.library == "off":
        return None
    from aegisflow.library.registry import default_policy

    files = read_library(root / "library")
    return files, default_policy(files.digest)


def policy(root: Path, settings: Settings) -> LibraryPolicy | None:
    found = bundled(root, settings)
    return found[1] if found else None


def ensure(conn: Connection, root: Path) -> lifecycle.Release:
    """Nhập và duyệt bản đi kèm; chạy lại không đổi gì. Mục đã thu hồi vẫn bị giữ lại lúc cấp cho agent."""
    candidate = lifecycle.prepare(root / "library")
    conn.execute(
        insert(t.actor).values(id=ACTOR, kind="worker", name="installation").on_conflict_do_nothing()
    )
    release = lifecycle.import_release(conn, candidate, ACTOR)
    return lifecycle.approve(conn, release.digest, release.revision, ACTOR, withdrawn_items=True)


def main() -> int:
    """Bước một lần của bản cài Docker, ngay sau migration."""
    import os

    from aegisflow.db.engine import make_engine

    root = Path(__file__).resolve().parents[3]
    engine = make_engine(Path(os.environ["YUCREW_DATABASE_URL_FILE"]).read_text().strip())
    try:
        with engine.begin() as conn:
            ensure(conn, root)
    except LibraryError as error:
        print(f"bundled_library_{error.code}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
