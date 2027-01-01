"""Worker vẽ artifact đã lưu; không giữ giao dịch trong lúc gọi Docker."""

import fcntl
import hashlib
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import cast

from sqlalchemy import Engine, select, tuple_

from aegisflow.contracts.artifacts import ArtifactError
from aegisflow.db import tables
from aegisflow.diagrams.store import Failure, Language, Result, load_design, read_result, write_result
from aegisflow.runtime.design_diagram import DiagramError, check_html, render, to_candidates
from aegisflow.runtime.docker import Docker


def design_page(after: tuple[str, str] | None):
    query = select(
        tables.artifact.c.project_id,
        tables.artifact.c.id,
        tables.artifact.c.blob_sha256,
        tables.artifact.c.size_bytes,
    ).where(tables.artifact.c.kind == "system_design")
    if after is not None:
        query = query.where(tuple_(tables.artifact.c.project_id, tables.artifact.c.id) > after)
    return query.order_by(tables.artifact.c.project_id, tables.artifact.c.id).limit(16)


class DiagramCycle:
    def __init__(self, engine: Engine, root: Path, install: str, *, image: str | None):
        self.engine = engine
        self.root = root
        self.image = image
        self.docker = Docker(install)
        self.after: tuple[str, str] | None = None

    def run(self, stop: Callable[[], bool]) -> bool:
        if self.image is None or stop():
            return False
        # Một trang metadata mỗi lượt, không truy vấn riêng cho từng artifact.
        with self.engine.connect() as conn:
            rows = tuple(conn.execute(design_page(self.after)))
        if not rows:
            self.after = None
            return False
        for row in rows:
            if stop():
                break
            self.after = (row.project_id, row.id)
            self._render(row.blob_sha256, row.size_bytes, stop)
        return True

    def _render(self, digest: str, size: int, stop: Callable[[], bool]) -> None:
        image = self.image
        if image is None:
            return
        try:
            design = load_design(self.root, digest, size)
        except (ArtifactError, OSError, ValueError):
            return
        # Nhiều worker dùng cùng data không mở hai hộp cho cùng artifact/image.
        directory = self.root / "diagrams"
        directory.mkdir(parents=True, exist_ok=True, mode=0o750)
        key = hashlib.sha256((digest + image).encode()).hexdigest()
        fd = os.open(directory / (key + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            for language in cast(tuple[Language, ...], ("en", "vi")):
                for kind, candidate in to_candidates(design, language=language).items():
                    if stop():
                        return
                    try:
                        existing = read_result(self.root, digest, image, kind, language)
                    except DiagramError:
                        existing = None
                    if existing is not None:
                        continue
                    result = Result(source_digest=digest, image=image, kind=kind, language=language)
                    try:
                        html = check_html(
                            render(
                                self.docker,
                                image,
                                candidate,
                                deadline=time.monotonic() + 20,
                                stop=stop,
                            )
                        )
                        result = result.model_copy(
                            update={"html": html.decode(), "html_digest": hashlib.sha256(html).hexdigest()}
                        )
                    except DiagramError as error:
                        # Khi worker dừng, lượt sau được phép thử lại kết quả chưa hoàn tất.
                        if stop():
                            return
                        result = result.model_copy(update={"error": cast(Failure, error.code)})
                    write_result(self.root, result)
        return
