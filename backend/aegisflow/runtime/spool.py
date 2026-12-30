import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import BinaryIO

_MAX_PAYLOAD = 8 * 1024 * 1024
_RESERVE = 1024 * 1024
_MARKER = b"[spool truncated]"
_LINE = re.compile(rb"AF1 ([1-9][0-9]*) (open|stdout|stderr|receipt|exit) (0|[1-9][0-9]*) ([0-9a-f]{64})\n")


class SpoolCorrupt(Exception):
    pass


class SpoolConflict(Exception):
    pass


@dataclass(frozen=True)
class SpoolHeader:
    attempt_id: str
    generation: int
    policy_epoch: int
    controller_id: str


@dataclass(frozen=True)
class Frame:
    seq: int
    kind: str
    payload: bytes


@dataclass(frozen=True)
class EventBatch:
    header: SpoolHeader
    frames: tuple[Frame, ...]
    next_seq: int
    torn: bool


def _scan(file: BinaryIO, ack_seq: int) -> tuple[EventBatch, int, bool]:
    if ack_seq < 0:
        raise SpoolCorrupt("invalid acknowledgement")
    frames: list[Frame] = []
    digests: dict[int, bytes] = {}
    header = None
    next_seq = 1
    valid_end = 0
    truncated = False
    torn = False
    while True:
        line = file.readline(256)
        if not line:
            break
        if not line.endswith(b"\n"):
            if len(line) == 256:
                raise SpoolCorrupt("invalid frame header")
            torn = True
            break
        match = _LINE.fullmatch(line)
        if match is None:
            raise SpoolCorrupt("invalid frame header")
        seq = int(match[1])
        kind = match[2].decode("ascii")
        length = int(match[3])
        if length > _MAX_PAYLOAD:
            raise SpoolCorrupt("frame too large")
        payload = file.read(length)
        if len(payload) != length:
            torn = True
            break
        ending = file.read(1)
        if not ending:
            torn = True
            break
        if ending != b"\n" or hashlib.sha256(payload).hexdigest().encode() != match[4]:
            raise SpoolCorrupt("invalid frame")
        digest = match[4]
        if seq < next_seq:
            if digests.get(seq) != digest:
                raise SpoolConflict("conflicting sequence")
        elif seq != next_seq:
            raise SpoolCorrupt("sequence gap")
        else:
            if seq == 1:
                if kind != "open":
                    raise SpoolCorrupt("missing header")
                try:
                    obj = json.loads(payload)
                    if not isinstance(obj, dict) or set(obj) != {
                        "attempt_id",
                        "generation",
                        "policy_epoch",
                        "controller_id",
                    }:
                        raise ValueError
                    if (
                        type(obj["attempt_id"]) is not str
                        or type(obj["controller_id"]) is not str
                        or type(obj["generation"]) is not int
                        or type(obj["policy_epoch"]) is not int
                    ):
                        raise ValueError
                    header = SpoolHeader(**obj)
                except (ValueError, TypeError, UnicodeDecodeError) as exc:
                    raise SpoolCorrupt("invalid spool header") from exc
            elif kind == "open":
                raise SpoolCorrupt("unexpected header")
            digests[seq] = digest
            if seq > ack_seq:
                frames.append(Frame(seq, kind, payload))
            if kind == "stderr" and payload == _MARKER:
                truncated = True
            next_seq += 1
        valid_end = file.tell()
    if header is None or ack_seq >= next_seq:
        raise SpoolCorrupt("invalid spool or acknowledgement")
    return EventBatch(header, tuple(frames), next_seq, torn), valid_end, truncated


def replay(path: str | Path, ack_seq: int) -> EventBatch:
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    with os.fdopen(fd, "r+b") as file:
        batch, _, _ = _scan(file, ack_seq)
        os.fsync(file.fileno())
        return batch


class SpoolWriter:
    def __init__(self, path: str | Path, header: SpoolHeader, *, max_bytes: int):
        if max_bytes < 0:
            raise ValueError("invalid limit")
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.next_seq = 1
        self.truncated = False
        self._failed = False
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            fd = os.open(self.path, os.O_RDWR | os.O_NOFOLLOW)
            with os.fdopen(fd, "r+b") as file:
                batch, end, self.truncated = _scan(file, 0)
                if batch.header != header:
                    raise SpoolConflict("header mismatch") from None
                if batch.torn:
                    file.truncate(end)
                os.fsync(file.fileno())
                self.next_seq = batch.next_seq
        else:
            with os.fdopen(fd, "r+b") as file:
                payload = json.dumps(asdict(header), separators=(",", ":")).encode()
                self._write(file, (Frame(1, "open", payload),))
                self.next_seq = 2
            directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

    def _write(self, file: BinaryIO, frames: tuple[Frame, ...]) -> None:
        data = bytearray()
        for frame in frames:
            digest = hashlib.sha256(frame.payload).hexdigest()
            line = f"AF1 {frame.seq} {frame.kind} {len(frame.payload)} {digest}\n".encode("ascii")
            data.extend(line + frame.payload + b"\n")
        file.seek(0, os.SEEK_END)
        start = file.tell()
        try:
            if file.write(data) != len(data):
                raise OSError("incomplete spool write")
            file.flush()
            os.fsync(file.fileno())
        except OSError:
            # Lỗi hoàn tác buộc mở lại để đối soát tiền tố trước khi thử tiếp.
            self._failed = True
            file.flush()
            file.truncate(start)
            os.fsync(file.fileno())
            self._failed = False
            raise

    def append(self, kind: str, payload: bytes) -> int | None:
        return self.append_many(kind, (payload,))[0]

    def append_many(self, kind: str, payloads: tuple[bytes, ...]) -> tuple[int | None, ...]:
        """Một batch bền hoặc hoàn tác; bên gọi giữ khóa giữa hai pipe."""
        if self._failed:
            raise OSError("spool requires reopen")
        if kind not in {"stdout", "stderr", "receipt", "exit"}:
            raise ValueError("invalid frame")
        for payload in payloads:
            if not isinstance(payload, bytes):
                raise ValueError("invalid frame")
            if len(payload) > _MAX_PAYLOAD:
                raise ValueError("payload too large")
        if not payloads:
            return ()
        with os.fdopen(os.open(self.path, os.O_RDWR | os.O_NOFOLLOW), "r+b") as file:
            file.seek(0, os.SEEK_END)
            size = file.tell()
            frames: list[Frame] = []
            result: list[int | None] = []
            truncated = self.truncated
            for payload in payloads:
                seq = self.next_seq + len(frames)
                overhead = len(f"AF1 {seq} {kind} {len(payload)} ") + 66
                if kind in {"stdout", "stderr"} and (
                    truncated or size + overhead + len(payload) > self.max_bytes
                ):
                    if not truncated:
                        frames.append(Frame(seq, "stderr", _MARKER))
                        truncated = True
                    result.append(None)
                    continue
                if kind in {"receipt", "exit"} and size + overhead + len(payload) > self.max_bytes + _RESERVE:
                    raise ValueError("spool reserve exhausted")
                frames.append(Frame(seq, kind, payload))
                result.append(seq)
                size += overhead + len(payload)
            if frames:
                self._write(file, tuple(frames))
                self.next_seq += len(frames)
                self.truncated = truncated
            return tuple(result)
