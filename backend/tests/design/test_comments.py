from types import SimpleNamespace
from typing import Any

from aegisflow.design.comments import DesignObject, DesignObjects, rebase_comments


def thread(thread_id: str, kind: str, target_id: str) -> Any:
    return SimpleNamespace(id=thread_id, target_kind=kind, target_id=target_id)


def objects(*items: DesignObject) -> DesignObjects:
    return DesignObjects(items=items)


def test_removed_component_keeps_its_thread_for_manual_check():
    result = rebase_comments(
        objects(DesignObject(kind="component", id="OldCard", file="src/card.tsx")),
        objects(),
        (thread("thread-1", "component", "OldCard"),),
    )

    assert result.for_thread("thread-1").model_dump() == {
        "threadId": "thread-1",
        "state": "check",
        "targetId": None,
        "candidates": (),
    }


def test_component_renamed_in_the_same_file_is_rebased():
    result = rebase_comments(
        objects(DesignObject(kind="component", id="OldCard", file="src/card.tsx")),
        objects(DesignObject(kind="component", id="NewCard", file="src/card.tsx")),
        (thread("thread-1", "component", "OldCard"),),
    )

    assert result.for_thread("thread-1").model_dump() == {
        "threadId": "thread-1",
        "state": "renamed",
        "targetId": "NewCard",
        "candidates": (),
    }


def test_component_with_two_same_file_candidates_requires_check():
    result = rebase_comments(
        objects(DesignObject(kind="component", id="OldCard", file="src/card.tsx")),
        objects(
            DesignObject(kind="component", id="NewCard", file="src/card.tsx"),
            DesignObject(kind="component", id="OtherCard", file="src/card.tsx"),
        ),
        (thread("thread-1", "component", "OldCard"),),
    )

    place = result.for_thread("thread-1")
    assert place.state == "check"
    assert place.targetId is None
    assert place.candidates == ("NewCard", "OtherCard")


def test_token_and_screen_stay_at_the_same_id():
    old = objects(
        DesignObject(kind="token", id="color.brand"),
        DesignObject(kind="screen", id="/settings|success"),
    )
    result = rebase_comments(
        old,
        old,
        (thread("token", "token", "color.brand"), thread("screen", "screen", "/settings|success")),
    )

    assert result.for_thread("token").state == "same"
    assert result.for_thread("screen").state == "same"


def test_empty_versions_keep_every_thread_for_check():
    result = rebase_comments(objects(), objects(), (thread("one", "node", "n1"),))

    assert result.for_thread("one").state == "check"
