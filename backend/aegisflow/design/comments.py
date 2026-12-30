"""Định vị góp ý chủ sở hữu qua các phiên bản thiết kế."""

from collections.abc import Iterable
from typing import Literal, Protocol

from aegisflow.contracts.artifacts import DesignCheck, Prototype, Tokens
from aegisflow.contracts.base import Contract, Id

TargetKind = Literal["component", "token", "screen", "node"]
PlaceState = Literal["same", "renamed", "check"]


class DesignObject(Contract):
    kind: TargetKind
    id: Id
    file: str | None = None


class DesignObjects(Contract):
    items: tuple[DesignObject, ...]


class ThreadLike(Protocol):
    id: str
    target_kind: TargetKind
    target_id: str


class CommentPlace(Contract):
    threadId: Id
    state: PlaceState
    targetId: Id | None = None
    candidates: tuple[Id, ...] = ()


class CommentMap(Contract):
    places: tuple[CommentPlace, ...]

    def for_thread(self, thread_id: str) -> CommentPlace:
        return next(place for place in self.places if place.threadId == thread_id)


def objects_from_artifacts(artifacts: Iterable[object]) -> DesignObjects:
    """Lấy đối tượng có thể góp ý từ artifact của một phiên bản."""
    found: list[DesignObject] = []
    for artifact in artifacts:
        if isinstance(artifact, Prototype):
            found.extend(
                DesignObject(kind="component", id=item.name, file=item.path)
                for item in artifact.components.created
            )
        elif isinstance(artifact, Tokens):
            found.extend(DesignObject(kind="token", id=name) for name in artifact.used)
            found.extend(DesignObject(kind="token", id=item.name) for item in artifact.proposed)
        elif isinstance(artifact, DesignCheck):
            found.extend(DesignObject(kind="screen", id=item.comparison_key) for item in artifact.screenshots)
    unique: dict[tuple[str, str], DesignObject] = {}
    for item in found:
        unique[item.kind, item.id] = item
    return DesignObjects(items=tuple(unique.values()))


def rebase_comments(old: DesignObjects, new: DesignObjects, threads: Iterable[ThreadLike]) -> CommentMap:
    """So vị trí góp ý cũ với bản mới, không tự đóng hay làm mất góp ý."""
    old_by_key = {(item.kind, item.id): item for item in old.items}
    new_by_key = {(item.kind, item.id): item for item in new.items}
    places: list[CommentPlace] = []
    for thread in threads:
        key = (thread.target_kind, thread.target_id)
        if key in new_by_key:
            places.append(CommentPlace(threadId=thread.id, state="same", targetId=thread.target_id))
            continue
        prior = old_by_key.get(key)
        candidates = ()
        if thread.target_kind == "component" and prior is not None and prior.file is not None:
            candidates = tuple(
                item.id
                for item in new.items
                if item.kind == "component"
                and item.file == prior.file
                and (item.kind, item.id) not in old_by_key
            )
        if len(candidates) == 1:
            places.append(CommentPlace(threadId=thread.id, state="renamed", targetId=candidates[0]))
        else:
            places.append(CommentPlace(threadId=thread.id, state="check", candidates=candidates))
    return CommentMap(places=tuple(places))
