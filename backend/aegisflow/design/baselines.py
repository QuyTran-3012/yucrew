"""Chuẩn bị và lưu bộ ảnh chuẩn bất biến."""

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Literal
from uuid import uuid4

from pydantic import Field
from sqlalchemy import Connection, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.api.blobs import BlobStore, lock_blobs
from aegisflow.contracts.artifacts import ArtifactError
from aegisflow.contracts.base import Contract, GitSha, Id, Sha256, canonical_json
from aegisflow.db import tables as t
from aegisflow.design.browser import capture_defaults, png_dimensions
from aegisflow.design.browser_image import BrowserImage
from aegisflow.design.errors import DesignRejected
from aegisflow.design.keys import comparison_key, parse_key
from aegisflow.design.ui_config import UiConfig

Source = Literal["design", "provided", "base"]


class CaptureEnvironment(Contract):
    image_id: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    browser_version: Id
    device_scale_factor: float = Field(gt=0, allow_inf_nan=False)
    locale: Id
    theme: Literal["light", "dark"]
    timezone: Id
    now: datetime
    reduced_motion: Literal["reduce", "no-preference"]

    @property
    def digest(self) -> str:
        return hashlib.sha256(canonical_json(self.model_dump(mode="json"))).hexdigest()


def capture_environment(image: BrowserImage, config: UiConfig) -> CaptureEnvironment:
    scale, motion = capture_defaults()
    return CaptureEnvironment.model_validate(
        dict(
            image_id=image.id,
            browser_version=image.browser_version,
            device_scale_factor=scale,
            reduced_motion=motion,
            **config.model_dump(include={"locale", "theme", "timezone", "now"}),
        )
    )


class BaselineImage(Contract):
    key: str = Field(min_length=1, max_length=2000)
    sha256: Sha256
    size_bytes: int = Field(ge=1, le=8388608)
    width: int = Field(gt=0)
    height: int = Field(gt=0)


class PreparedBaseline(Contract):
    source: Source
    base_sha: GitSha
    environment: CaptureEnvironment
    images: tuple[BaselineImage, ...] = Field(min_length=1, max_length=64)

    @property
    def digest(self) -> str:
        return hashlib.sha256(
            canonical_json(
                {
                    "source": self.source,
                    "base_sha": self.base_sha,
                    "environment_digest": self.environment.digest,
                    "images": sorted([image.key, image.sha256] for image in self.images),
                }
            )
        ).hexdigest()


class Baseline(PreparedBaseline):
    project_id: Id
    id: Id
    request_id: Id
    created_at: datetime


def prepare_baseline(
    store: BlobStore,
    *,
    source: Source,
    base_sha: str,
    environment: CaptureEnvironment,
    images: Mapping[str, bytes],
) -> PreparedBaseline:
    if not images:
        raise DesignRejected("baseline_empty")
    if len(images) > 64:
        raise DesignRejected("ui_matrix_too_large")
    try:
        environment = CaptureEnvironment.model_validate(environment.model_dump())
        if source not in ("design", "provided", "base") or not re.fullmatch(r"[0-9a-f]{40}", base_sha):
            raise ValueError
        if len(json.dumps(environment.model_dump(mode="json"), ensure_ascii=False).encode()) > 16384:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise DesignRejected("baseline_environment_mismatch") from None
    rows = []
    for key, data in sorted(images.items()):
        try:
            parts = parse_key(key)
            if len(key) > 2000 or comparison_key(**parts.model_dump()) != key:
                raise ValueError
            if re.fullmatch(r"[1-9][0-9]*x[1-9][0-9]*", parts.viewport) is None:
                raise ValueError
            width, height = map(int, parts.viewport.split("x"))
        except (ValueError, TypeError):
            raise DesignRejected("baseline_key_invalid") from None
        if (parts.locale, parts.theme) != (environment.locale, environment.theme):
            raise DesignRejected("baseline_environment_mismatch")
        try:
            actual = png_dimensions(data)
            if actual != (width * environment.device_scale_factor, height * environment.device_scale_factor):
                raise ValueError
        except (ValueError, TypeError):
            raise DesignRejected("baseline_image_invalid") from None
        rows.append(
            BaselineImage(
                key=key,
                sha256=hashlib.sha256(data).hexdigest(),
                size_bytes=len(data),
                width=actual[0],
                height=actual[1],
            )
        )
    prepared = PreparedBaseline(source=source, base_sha=base_sha, environment=environment, images=tuple(rows))
    for image in prepared.images:
        store.write(images[image.key])
    return prepared


def insert_baseline(
    conn: Connection, prepared: PreparedBaseline, *, project_id: str, request_id: str
) -> Baseline:
    lock_blobs(conn, shared=True)
    if (
        conn.scalar(
            select(t.request.c.id).where(t.request.c.project_id == project_id, t.request.c.id == request_id)
        )
        is None
    ):
        raise DesignRejected("baseline_request_missing")
    identifier = uuid4().hex
    result = conn.scalar(
        pg_insert(t.ui_baseline)
        .values(
            project_id=project_id,
            id=identifier,
            request_id=request_id,
            source=prepared.source,
            base_sha=prepared.base_sha,
            environment=prepared.environment.model_dump(mode="json"),
            environment_digest=prepared.environment.digest,
            digest=prepared.digest,
        )
        .on_conflict_do_nothing(index_elements=["project_id", "request_id", "digest"])
        .returning(t.ui_baseline.c.id)
    )
    if result is not None:
        conn.execute(
            insert(t.ui_baseline_image),
            [
                dict(project_id=project_id, baseline_id=identifier, **image.model_dump())
                for image in prepared.images
            ],
        )
    baseline = load_baseline(conn, project_id=project_id, request_id=request_id, digest=prepared.digest)
    if baseline is None:
        raise DesignRejected("baseline_corrupt")
    return baseline


def load_baseline(conn: Connection, *, project_id: str, request_id: str, digest: str) -> Baseline | None:
    row = (
        conn.execute(
            select(t.ui_baseline).where(
                t.ui_baseline.c.project_id == project_id,
                t.ui_baseline.c.request_id == request_id,
                t.ui_baseline.c.digest == digest,
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    images = (
        conn.execute(
            select(t.ui_baseline_image)
            .where(
                t.ui_baseline_image.c.project_id == project_id, t.ui_baseline_image.c.baseline_id == row["id"]
            )
            .order_by(t.ui_baseline_image.c.key)
        )
        .mappings()
        .all()
    )
    try:
        baseline = Baseline.model_validate(
            {key: value for key, value in row.items() if key not in {"digest", "environment_digest"}}
            | {
                "images": tuple(
                    {key: value for key, value in image.items() if key not in {"project_id", "baseline_id"}}
                    for image in images
                )
            }
        )
        if baseline.digest != row["digest"] or baseline.environment.digest != row["environment_digest"]:
            raise ValueError
        return baseline
    except (ValueError, TypeError):
        raise DesignRejected("baseline_corrupt") from None


def read_image(store: BlobStore, baseline: Baseline, key: str) -> bytes:
    image = next((image for image in baseline.images if image.key == key), None)
    if image is None:
        raise DesignRejected("baseline_missing_key")
    try:
        with store.open(image.sha256) as handle:
            data = handle.read(image.size_bytes + 1)
        if len(data) != image.size_bytes or hashlib.sha256(data).hexdigest() != image.sha256:
            raise ValueError
        return data
    except (ArtifactError, OSError, ValueError):
        raise DesignRejected("baseline_corrupt") from None


def comparable(baseline: Baseline, environment: CaptureEnvironment) -> bool:
    return baseline.environment.digest == environment.digest


def missing_keys(baseline: Baseline, keys: tuple[str, ...]) -> tuple[str, ...]:
    present = {image.key for image in baseline.images}
    return tuple(key for key in keys if key not in present)
