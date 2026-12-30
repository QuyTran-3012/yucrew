from aegisflow.design.keys import comparison_key, fixture_version, parse_key
from aegisflow.design.ui_config import UiState, UiTarget


def test_comparison_key_round_trips_percent_and_pipe() -> None:
    key = comparison_key("/a|b%", "ready", (1440, 900), "en-US", "light", "fixture")

    parts = parse_key(key)

    assert parts.route == "/a|b%"
    assert parts.viewport == "1440x900"
    assert parts.locale == "en-US"


def test_fixture_version_only_depends_on_state_fixture_inputs() -> None:
    state = UiState(ready=UiTarget(label="App"), query={"page": "1"}, env={"MODE": "ready"}, network=())
    changed = state.model_copy(update={"query": {"page": "2"}})

    assert fixture_version(state) != fixture_version(changed)


def test_comparison_key_distinguishes_locale_and_theme() -> None:
    first = comparison_key("/", "ready", (1024, 768), "en-US", "light", "v1")
    second = comparison_key("/", "ready", (1024, 768), "vi-VN", "dark", "v1")

    assert first != second
