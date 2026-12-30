"""Hình dạng trả về của API tri thức và phép so hai nội dung theo dòng."""

from datetime import datetime
from difflib import SequenceMatcher
from typing import Literal

from aegisflow.api.views import View

Status = Literal["draft", "pending", "approved", "published", "revoked"]
Kind = Literal["corpus", "lesson", "promoted"]


class Line(View):
    kind: Literal["same", "added", "removed"]
    text: str


class Hunk(View):
    oldStart: int
    newStart: int
    lines: tuple[Line, ...]


class VersionRef(View):
    versionId: str
    number: int
    digest: str


class NewestVersion(VersionRef):
    revision: int
    status: Status
    title: str
    holdReason: str | None


class SourceItem(View):
    sourceId: str
    projectId: str | None
    kind: Kind
    stacks: tuple[str, ...]
    versionRange: tuple[str, str] | None
    revision: int
    revokedReason: Literal["rights", "outdated"] | None
    served: VersionRef | None
    newest: NewestVersion


class SourceList(View):
    items: tuple[SourceItem, ...]
    nextCursor: str | None
    # "off": tri thức đã xuất bản chưa được đưa vào prompt.
    retrieval: Literal["off", "on"]


class Origin(View):
    """Nguồn gốc ở project người đọc không thấy chỉ còn `anotherProject`."""

    versionId: str
    path: str | None
    requestKey: str | None
    mergeSha: str | None
    anotherProject: bool


class Decision(View):
    versionId: str
    action: Literal["approve", "publish", "revoke"]
    actorName: str
    revision: int
    digest: str
    revokeReason: Literal["rights", "outdated"] | None
    acceptedUnmeasured: bool
    time: datetime


class VersionSummary(VersionRef):
    revision: int
    status: Status
    title: str
    holdReason: str | None
    createdAt: datetime


class SourceDetail(View):
    source: SourceItem
    versions: tuple[VersionSummary, ...]
    origins: tuple[Origin, ...]
    decisions: tuple[Decision, ...]


class Measurement(View):
    state: Literal["measured", "not_measured"]
    runId: str | None
    verdict: str | None


class VersionDetail(VersionSummary):
    sourceId: str
    tags: tuple[str, ...]
    body: str
    parentId: str | None
    parentDiff: tuple[Hunk, ...] | None
    servedDiff: tuple[Hunk, ...] | None
    measurement: Measurement


class ProposalItem(View):
    requestKey: str
    target: str
    change: str
    time: datetime


class ProposalList(View):
    """Chỉ để chép tay; không lệnh nào áp các đề xuất này. `limit` đếm theo lượt `learn`."""

    items: tuple[ProposalItem, ...]
    nextCursor: str | None


_MAX_COMPARED = 4_000_000  # số cặp dòng: hai bài 2.000 dòng


def line_hunks(old: str, new: str) -> tuple[Hunk, ...]:
    """Chỉ tách ở LF: ký tự điều khiển khác là nội dung."""
    if old == new:
        return ()
    before, after = old.split("\n"), new.split("\n")
    if len(before) * len(after) > _MAX_COMPARED:
        # Quá lớn để dò từng dòng: hiện là thay cả bài.
        lines = [Line(kind="removed", text=text) for text in before]
        lines += [Line(kind="added", text=text) for text in after]
        return (Hunk(oldStart=1, newStart=1, lines=tuple(lines)),)
    hunks = []
    for group in SequenceMatcher(None, before, after, autojunk=False).get_grouped_opcodes(3):
        lines = []
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                lines += [Line(kind="same", text=text) for text in before[i1:i2]]
                continue
            lines += [Line(kind="removed", text=text) for text in before[i1:i2]]
            lines += [Line(kind="added", text=text) for text in after[j1:j2]]
        hunks.append(Hunk(oldStart=group[0][1] + 1, newStart=group[0][3] + 1, lines=tuple(lines)))
    return tuple(hunks)
