from types import SimpleNamespace

import pytest

from aegisflow.knowledge import catalog, publish
from tests.orchestration.conftest import *  # noqa: F403


def nothing(conn, row):
    """Chỉ mục rỗng."""


@pytest.fixture
def kb(engine, owner):
    """Đưa tri thức qua từng bước, mỗi bước một giao dịch đã commit."""

    def content(text="alpha beta", tags=("tag",)):
        return catalog.Content(title="Title", tags=tags, body=text)

    def create(
        project, text="alpha beta", *, key=None, stacks=("python",), version_range=None, tags=("tag",)
    ):
        new = catalog.NewSource(
            project_id=project,
            kind="corpus",
            owner_id=owner,
            stacks=stacks,
            version_range=version_range,
            key=key,
        )
        with engine.begin() as conn:
            return catalog.create_source(conn, new, content(text, tags), catalog.CorpusFile(path="a.md"))

    def add(project, source_id, text):
        with engine.begin() as conn:
            return catalog.create_draft(
                conn, project, source_id, content(text), catalog.CorpusFile(path="a.md")
            )

    def approve(project, draft):
        with engine.begin() as conn:
            publish.submit(conn, project, draft.version_id, digest=draft.digest, revision=1)
            publish.approve(conn, project, draft.version_id, digest=draft.digest, revision=2, actor_id=owner)
        return draft

    def release(project, draft, *, source_revision=1, index=nothing, accept=True):
        with engine.begin() as conn:
            publish.publish(
                conn,
                project,
                draft.version_id,
                digest=draft.digest,
                revision=3,
                source_revision=source_revision,
                actor_id=owner,
                index=index,
                accept_unmeasured=accept,
            )
        return draft

    def live(project, text="alpha beta", **over):
        return release(project, approve(project, create(project, text, **over)))

    return SimpleNamespace(
        owner=owner, content=content, create=create, add=add, approve=approve, release=release, live=live
    )
