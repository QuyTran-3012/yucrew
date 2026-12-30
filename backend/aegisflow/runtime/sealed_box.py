"""Hộp nhận chỉ worker mở được; khóa riêng không đi qua DB."""

import hashlib
import os
import stat
from pathlib import Path
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import Engine, select
from sqlalchemy.dialects.postgresql import insert

from aegisflow.contracts.base import Contract, canonical_json
from aegisflow.db.tables import runtime_box_key


class BoxError(Exception):
    def __init__(self):
        super().__init__("box_invalid")


class Binding(Contract):
    table: str
    row_id: str
    owner_id: str
    credential_version: str
    key_id: str

    def associated_data(self) -> bytes:
        return canonical_json(self.model_dump())


def _key(shared: bytes, data: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"aegisflow-box-v1\x00" + data).derive(
        shared
    )


def seal(public_key: bytes, binding: Binding, secret: bytes) -> bytes:
    try:
        ephemeral = X25519PrivateKey.generate()
        data, nonce = binding.associated_data(), os.urandom(12)
        shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(public_key))
        return (
            b"AFB1"
            + ephemeral.public_key().public_bytes_raw()
            + nonce
            + ChaCha20Poly1305(_key(shared, data)).encrypt(nonce, secret, data)
        )
    except (ValueError, TypeError):
        raise BoxError() from None


def runtime_directory(data_dir: Path) -> int:
    parent = os.open(data_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            os.mkdir("runtime", 0o700, dir_fd=parent)
            os.fsync(parent)
        except FileExistsError:
            pass
        return os.open("runtime", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    finally:
        os.close(parent)


def _private_key(data_dir: Path) -> X25519PrivateKey:
    directory = runtime_directory(data_dir)
    temporary = ".box-" + uuid4().hex
    try:
        # link không ghi đè khóa mà worker khác đã công bố.
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        with os.fdopen(fd, "wb") as file:
            file.write(X25519PrivateKey.generate().private_bytes_raw())
            file.flush()
            os.fsync(file.fileno())
        try:
            os.link(temporary, "box.key", src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        except FileExistsError:
            pass
        os.unlink(temporary, dir_fd=directory)
        os.fsync(directory)
        fd = os.open("box.key", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o777 != 0o600 or info.st_uid != os.getuid():
                raise BoxError()
            raw = file.read(33)
        return X25519PrivateKey.from_private_bytes(raw)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass
        os.close(directory)


class WorkerBox:
    def __init__(self, engine: Engine, data_dir: Path):
        self.data_dir = data_dir
        try:
            self._private = _private_key(data_dir)
        except (OSError, ValueError):
            raise BoxError() from None
        self.public_key = self._private.public_key().public_bytes_raw()
        self.key_id = hashlib.sha256(self.public_key).hexdigest()
        with engine.begin() as conn:
            conn.execute(
                insert(runtime_box_key)
                .values(key_id=self.key_id, public_key=self.public_key)
                .on_conflict_do_nothing()
            )
            row = conn.execute(select(runtime_box_key)).mappings().one()
            if row["key_id"] != self.key_id or row["public_key"] != self.public_key:
                raise BoxError()

    def open(self, binding: Binding, ciphertext: bytes) -> bytes:
        try:
            if binding.key_id != self.key_id or ciphertext[:4] != b"AFB1" or len(ciphertext) < 64:
                raise BoxError()
            data = binding.associated_data()
            shared = self._private.exchange(X25519PublicKey.from_public_bytes(ciphertext[4:36]))
            return ChaCha20Poly1305(_key(shared, data)).decrypt(ciphertext[36:48], ciphertext[48:], data)
        except (ValueError, TypeError, InvalidTag):
            raise BoxError() from None
