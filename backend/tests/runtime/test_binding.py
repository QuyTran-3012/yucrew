import pytest

from aegisflow.contracts.execution import CommandBinding
from aegisflow.runtime.binding import (
    BindingError,
    BindingMismatch,
    CommandSpec,
    Environment,
    ExecutableIdentity,
    bind_command,
    spawn_bound,
)


def environment(links=None):
    return Environment(
        image_digest="a" * 64,
        policy_epoch=1,
        executables={"tool": ExecutableIdentity(path="/bin/tool", sha256="b" * 64)},
        env={"KEEP": "yes", "OTHER": "no"},
        links=links or {},
    )


def bound(cwd="/workspace", links=None):
    spec = CommandSpec(
        command_id="test", argv=("tool", "arg"), cwd=cwd, env_profile="safe", env_names=("KEEP",)
    )
    return bind_command("test", {"test": spec}, environment(links))


@pytest.mark.parametrize("field", tuple(CommandBinding.model_fields))
def test_each_field_blocks_spawn(field):
    original = bound().binding
    values = {
        "argv": ("/bin/other",),
        "executable_digest": "c" * 64,
        "cwd": "/build",
        "env_profile": "other",
        "image_digest": "d" * 64,
        "policy_epoch": 2,
    }
    calls = []
    with pytest.raises(BindingMismatch) as error:
        spawn_bound(original, original.model_copy(update={field: values[field]}), lambda: calls.append(1))
    assert error.value.fields == (field,)
    assert calls == []


def test_spawn_and_environment():
    result = bound()
    calls = []
    spawn_bound(result.binding, result.binding, lambda: calls.append(1))
    assert calls == [1]
    assert dict(result.env) == {"KEEP": "yes"}
    assert result.binding.argv == ("/bin/tool", "arg")


@pytest.mark.parametrize(
    ("cwd", "links"),
    [
        ("/workspace/out", {"/workspace/out": "/etc"}),
        ("/workspace/../../etc", {}),
        ("/workspace/a", {"/workspace/a": "/workspace/b", "/workspace/b": "/etc"}),
        ("/workspace/a", {"/workspace/a": "/workspace/b", "/workspace/b": "/workspace/a"}),
    ],
)
def test_unsafe_cwd(cwd, links):
    with pytest.raises(BindingError) as error:
        bound(cwd, links)
    assert error.value.code == "cwd_outside"


def test_changed_executable_digest_blocks_spawn():
    original = bound().binding
    other = original.model_copy(update={"executable_digest": "c" * 64})
    with pytest.raises(BindingMismatch):
        spawn_bound(original, other, lambda: pytest.fail("spawned"))


def test_binding_errors():
    spec = CommandSpec(
        command_id="test", argv=("missing",), cwd="/workspace", env_profile="safe", env_names=()
    )
    with pytest.raises(BindingError, match="command_unknown"):
        bind_command("absent", {}, environment())
    with pytest.raises(BindingError, match="executable_unknown"):
        bind_command("test", {"test": spec}, environment())
    spec = spec.model_copy(update={"argv": ("tool",), "env_names": ("MISSING",)})
    with pytest.raises(BindingError, match="env_missing"):
        bind_command("test", {"test": spec}, environment())


def test_safe_link_chain():
    assert (
        bound("/workspace/a", {"/workspace/a": "b", "/workspace/b": "/build/sub"}).binding.cwd == "/build/sub"
    )
