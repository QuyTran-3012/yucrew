from collections.abc import Callable, Mapping

from aegisflow.contracts.base import Contract, Counter, FrozenMap, Sha256
from aegisflow.contracts.execution import CommandBinding, binding_matches


class CommandSpec(Contract):
    command_id: str
    argv: tuple[str, ...]
    cwd: str
    env_profile: str
    env_names: tuple[str, ...]


class ExecutableIdentity(Contract):
    path: str
    sha256: Sha256


class Environment(Contract):
    image_digest: Sha256
    policy_epoch: Counter
    executables: FrozenMap[str, ExecutableIdentity]
    env: FrozenMap[str, str]
    links: FrozenMap[str, str]


class BoundCommand(Contract):
    command_id: str
    binding: CommandBinding
    env: FrozenMap[str, str]


class BindingError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class BindingMismatch(ValueError):
    def __init__(self, fields: tuple[str, ...]):
        self.fields = fields
        super().__init__(", ".join(fields))


def _cwd(path: str, links: Mapping[str, str]) -> str:
    if not path.startswith("/") or path.startswith("//") or "\x00" in path:
        raise BindingError("cwd_outside")
    pending = path.split("/")
    parts: list[str] = []
    followed = 0
    while pending:
        part = pending.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                raise BindingError("cwd_outside")
            parts.pop()
        else:
            parts.append(part)
            current = "/" + "/".join(parts)
            if current in links:
                followed += 1
                if followed > 40:
                    raise BindingError("cwd_outside")
                target = links[current]
                if "\x00" in target or not target:
                    raise BindingError("cwd_outside")
                parts.pop()
                if target.startswith("/"):
                    parts.clear()
                pending = target.split("/") + pending
    result = "/" + "/".join(parts)
    if not any(result == root or result.startswith(root + "/") for root in ("/workspace", "/build")):
        raise BindingError("cwd_outside")
    return result


def bind_command(
    command_id: str, manifest: Mapping[str, CommandSpec], environment: Environment
) -> BoundCommand:
    spec = manifest.get(command_id)
    if spec is None or spec.command_id != command_id:
        raise BindingError("command_unknown")
    executable = environment.executables.get(spec.argv[0]) if spec.argv else None
    if executable is None:
        raise BindingError("executable_unknown")
    cwd = _cwd(spec.cwd, environment.links)
    if any(name not in environment.env for name in spec.env_names):
        raise BindingError("env_missing")
    return BoundCommand(
        command_id=command_id,
        binding=CommandBinding(
            argv=(executable.path, *spec.argv[1:]),
            executable_digest=executable.sha256,
            cwd=cwd,
            env_profile=spec.env_profile,
            image_digest=environment.image_digest,
            policy_epoch=environment.policy_epoch,
        ),
        env={name: environment.env[name] for name in spec.env_names},
    )


def verify_binding(approved: CommandBinding, actual: CommandBinding) -> None:
    fields = binding_matches(approved, actual)
    if fields:
        raise BindingMismatch(tuple(fields))


def spawn_bound[T](approved: CommandBinding, actual: CommandBinding, spawn: Callable[[], T]) -> T:
    verify_binding(approved, actual)
    return spawn()
