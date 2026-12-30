import pytest

from tests.runtime.test_controller import test_binary_changed_refused_without_create as check_binding


@pytest.mark.case("binding-changed")
def test_binding_changed(docker, image, session_root, monkeypatch):
    check_binding(docker, image, session_root, monkeypatch)
