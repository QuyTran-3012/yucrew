import concurrent.futures
from uuid import uuid4

import pytest

from aegisflow.runtime.sealed_box import Binding, BoxError, WorkerBox, seal
from tests.api.conftest import *  # noqa: F403


def test_box_binding_and_private_key(engine, db, tmp_path):
    box = WorkerBox(engine, tmp_path)
    binding = Binding(
        table="runtime_account_draft",
        row_id=uuid4().hex,
        owner_id="owner",
        credential_version="1",
        key_id=box.key_id,
    )
    secret = ("fake-" + uuid4().hex).encode()
    ciphertext = seal(box.public_key, binding, secret)
    assert bool(secret not in ciphertext)
    assert bool(box.open(binding, ciphertext) == secret)
    for field, value in (
        ("table", "other"),
        ("row_id", "other"),
        ("owner_id", "other"),
        ("credential_version", "2"),
        ("key_id", "other"),
    ):
        with pytest.raises(BoxError, match="^box_invalid$"):
            box.open(binding.model_copy(update={field: value}), ciphertext)
    assert (tmp_path / "runtime/box.key").stat().st_mode & 0o777 == 0o600


def test_two_workers_publish_same_key(engine, db, tmp_path):
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        boxes = tuple(pool.map(lambda _: WorkerBox(engine, tmp_path), range(2)))
    assert boxes[0].key_id == boxes[1].key_id
    assert boxes[0].public_key == boxes[1].public_key
    assert WorkerBox(engine, tmp_path).public_key == boxes[0].public_key


def test_box_refuses_symlink(engine, db, tmp_path):
    folder = tmp_path / "runtime"
    folder.mkdir()
    other = tmp_path / "other"
    other.write_bytes(b"x" * 32)
    (folder / "box.key").symlink_to(other)
    with pytest.raises(BoxError):
        WorkerBox(engine, tmp_path)


def test_worker_refuses_key_that_differs_from_published_key(engine, db, tmp_path):
    WorkerBox(engine, tmp_path)
    other = tmp_path / "different"
    other.mkdir()
    with pytest.raises(BoxError, match="^box_invalid$"):
        WorkerBox(engine, other)
