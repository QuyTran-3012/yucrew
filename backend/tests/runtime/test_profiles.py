import hashlib
import os

import pytest

from aegisflow.runtime.profiles import (
    LINUX_CLAUDE_TOOLS,
    BinaryIdentity,
    IsolationReport,
    Profile,
    ProfileRejected,
    inspect_binary,
    known_profiles,
    negotiate,
)


def profile():
    return Profile(
        id="claude-linux",
        cli="claude",
        version="1",
        os="linux",
        backend="docker",
        binary_sha256="a" * 64,
        tools=LINUX_CLAUDE_TOOLS,
        model_hosts=("api.anthropic.com",),
    )


def report():
    return IsolationReport(
        profile_id="claude-linux",
        cli_version="1",
        os="linux",
        backend="docker",
        binary_sha256="a" * 64,
        status="certified",
        tools=LINUX_CLAUDE_TOOLS,
    )


def binary():
    return BinaryIdentity(path="/bin/cli", sha256="a" * 64, version="1")


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("no_report", "profile_not_certified"),
        ("failed", "profile_not_certified"),
        ("os", "profile_not_certified"),
        ("binary", "binary_changed"),
        ("version", "version_changed"),
        ("extra", "tools_changed"),
        ("missing", "tools_changed"),
        ("order", "profile_not_certified"),
    ],
)
def test_rejections(change, code):
    b, p, r, tools = binary(), profile(), report(), LINUX_CLAUDE_TOOLS
    if change in ("no_report", "order"):
        r = None
    if change == "failed":
        r = report().model_copy(update={"status": "failed"})
    if change == "os":
        r = report().model_copy(update={"os": "windows"})
    if change in ("binary", "order"):
        b = b.model_copy(update={"sha256": "b" * 64})
    if change == "version":
        b = b.model_copy(update={"version": "2"})
    if change == "extra":
        tools = (*tools, "extra")
    if change == "missing":
        tools = tools[:-1]
    if r is not None:
        r = r.model_copy(update={"tools": tools})
    with pytest.raises(ProfileRejected) as error:
        negotiate(b, p, tools, r)
    assert error.value.code == code


def test_certified_profile():
    assert negotiate(binary(), profile(), LINUX_CLAUDE_TOOLS, report()).tools == LINUX_CLAUDE_TOOLS
    assert {"claude-linux", "codex-linux", "claude-windows", "claude-wsl2", "agy-linux"} <= set(
        known_profiles()
    )


def test_codex_negotiates_without_live_tool_list():
    codex_tools = ("mcp__broker__read_file", "mcp__broker__run_command")
    p = Profile(
        id="codex-linux",
        cli="codex",
        version="1",
        os="linux",
        backend="docker",
        binary_sha256="a" * 64,
        tools=codex_tools,
        model_hosts=("api.openai.com",),
    )
    r = IsolationReport(
        profile_id="codex-linux",
        cli_version="1",
        os="linux",
        backend="docker",
        binary_sha256="a" * 64,
        status="certified",
        tools=codex_tools,
    )
    assert negotiate(binary(), p, None, r).tools == codex_tools
    with pytest.raises(ProfileRejected, match="tools_changed"):
        negotiate(binary(), profile(), None, report())


def test_inspect_symlink_and_permissions(tmp_path):
    path = tmp_path / "cli"
    path.write_bytes(b"fake executable")
    path.chmod(0o700)
    link = tmp_path / "link"
    link.symlink_to(path)
    identity = inspect_binary(link, lambda _: "1")
    assert identity.path == str(path.resolve())
    assert identity.sha256 == hashlib.sha256(b"fake executable").hexdigest()
    path.chmod(0o702)
    with pytest.raises(ValueError):
        inspect_binary(link, lambda _: "1")
    assert os.path.samefile(identity.path, path)


@pytest.mark.parametrize("profile_id", ["codex-linux", "claude-windows", "claude-wsl2", "agy-linux"])
def test_locked_profile(profile_id):
    p = profile().model_copy(update={"id": profile_id})
    r = report().model_copy(update={"profile_id": profile_id})
    with pytest.raises(ProfileRejected, match="profile_not_certified"):
        negotiate(binary(), p, LINUX_CLAUDE_TOOLS, r)


def test_replaced_binary_is_rejected(tmp_path):
    path = tmp_path / "cli"
    path.write_bytes(b"first")
    path.chmod(0o700)
    first = inspect_binary(path, lambda _: "1")
    p = profile().model_copy(update={"binary_sha256": first.sha256})
    r = report().model_copy(update={"binary_sha256": first.sha256})
    path.write_bytes(b"second")
    second = inspect_binary(path, lambda _: "1")
    with pytest.raises(ProfileRejected, match="binary_changed"):
        negotiate(second, p, LINUX_CLAUDE_TOOLS, r)
    with pytest.raises(ProfileRejected, match="binary_changed"):
        inspect_binary(path, lambda _: pytest.fail("ran"), expected_sha256=first.sha256)


@pytest.mark.parametrize("offered", [(*LINUX_CLAUDE_TOOLS, "Bash"), LINUX_CLAUDE_TOOLS[:-1]])
def test_offered_tools_must_match_even_with_a_good_report(offered):
    with pytest.raises(ProfileRejected, match="tools_changed"):
        negotiate(binary(), profile(), offered, report())


def test_submit_requires_new_certification():
    assert "mcp__broker__submit_output" in LINUX_CLAUDE_TOOLS
    old = tuple(tool for tool in LINUX_CLAUDE_TOOLS if not tool.endswith("submit_output"))
    with pytest.raises(ProfileRejected, match="tools_changed"):
        negotiate(binary(), profile(), LINUX_CLAUDE_TOOLS, report().model_copy(update={"tools": old}))


@pytest.mark.parametrize(
    "gid,primary,members,private",
    [
        (1000, 1000, [], True),
        (1000, 1000, ["me"], True),
        (1000, 1000, ["other"], False),
        (1001, 1001, [], False),
        (1000, 1001, [], False),
    ],
)
def test_group_writable_binary_needs_a_private_group(tmp_path, monkeypatch, gid, primary, members, private):
    from types import SimpleNamespace

    from aegisflow.runtime import profiles

    monkeypatch.setattr(profiles.pwd, "getpwuid", lambda _: SimpleNamespace(pw_name="me", pw_gid=primary))
    monkeypatch.setattr(profiles.grp, "getgrgid", lambda _: SimpleNamespace(gr_mem=members))
    decide = profiles._private_group
    assert decide(os.stat_result((0o100775, 0, 0, 1, 1000, gid, 0, 0, 0, 0))) == private
    path = tmp_path / "cli"
    path.write_bytes(b"cli")
    path.chmod(0o775)
    monkeypatch.setattr(profiles, "_private_group", lambda _: private)
    if private:
        assert inspect_binary(path, lambda _: "1").version == "1"
    else:
        with pytest.raises(ValueError, match="binary_unsafe"):
            inspect_binary(path, lambda _: "1")


def test_tool_host_is_part_of_the_certified_binary(tmp_path):
    from aegisflow.runtime.profiles import CODEX_TOOL_HOST

    path, host = tmp_path / "codex", tmp_path / CODEX_TOOL_HOST
    path.write_bytes(b"cli")
    path.chmod(0o700)
    alone = inspect_binary(path, lambda _: "1").sha256
    assert alone == hashlib.sha256(b"cli").hexdigest()
    host.write_bytes(b"host")
    host.chmod(0o700)
    both = inspect_binary(path, lambda _: "1").sha256
    assert both != alone
    host.write_bytes(b"other")
    for expected in (alone, both):
        with pytest.raises(ProfileRejected, match="binary_changed"):
            inspect_binary(path, lambda _: pytest.fail("ran"), expected_sha256=expected)
    host.chmod(0o702)
    with pytest.raises(ValueError, match="binary_unsafe"):
        inspect_binary(path, lambda _: pytest.fail("ran"))
    host.unlink()
    host.symlink_to(path)
    with pytest.raises(ValueError, match="binary_unsafe"):
        inspect_binary(path, lambda _: pytest.fail("ran"))


def test_certified_code_map_can_be_omitted_but_not_added():
    tool = "mcp__broker__code_map"
    certified = (*LINUX_CLAUDE_TOOLS, tool)
    p = profile().model_copy(update={"tools": certified})
    r = report().model_copy(update={"tools": certified})
    assert negotiate(binary(), p, LINUX_CLAUDE_TOOLS, r).tools == LINUX_CLAUDE_TOOLS
    with pytest.raises(ProfileRejected, match="tools_changed"):
        negotiate(binary(), profile(), certified, report())
