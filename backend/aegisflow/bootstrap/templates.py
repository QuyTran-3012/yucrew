"""Nạp và dựng cây file template tĩnh."""

import hashlib
import json
import posixpath
import re
import stat
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse

import yaml
from pydantic import ValidationError

from aegisflow.bootstrap.contracts import Boundary, Template, TemplateRegistry, TreeFile, TreeManifest
from aegisflow.context.source_tree import is_protected
from aegisflow.contracts.base import canonical_json
from aegisflow.orchestration.registry import _Loader

_VARIABLE = re.compile(r"\{\{([a-z_]+)\}\}")
_WINDOWS_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$", re.I)
_INPUTS = {"project_name", "package_name", "description", "integrations", "domains"}
_SCRIPTS = (".ts", ".tsx", ".js", ".jsx", ".mjs")
_VARIABLE_NAMES = _INPUTS | {"integration", "domain"}


def _inside_double_string(content: str, stop: int) -> bool:
    state = "code"
    escaped = False
    index = 0
    while index < stop:
        char = content[index]
        following = content[index + 1] if index + 1 < stop else ""
        if state == "line_comment":
            if char == "\n":
                state = "code"
        elif state == "block_comment":
            if char == "*" and following == "/":
                state = "code"
                index += 1
        elif state in {'"', "'", "`"}:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == state:
                state = "code"
        elif char == "/" and following == "/":
            state = "line_comment"
            index += 1
        elif char == "/" and following == "*":
            state = "block_comment"
            index += 1
        elif char in {'"', "'", "`"}:
            state = char
        index += 1
    return state == '"'


class TemplateError(ValueError):
    def __init__(self, code: str, path: str = "template") -> None:
        self.code = code
        self.path = path
        super().__init__(f"{code}: {path}")


def _safe_path(value: str) -> bool:
    if not value or "\\" in value or any(ord(char) < 32 or ord(char) == 127 for char in value):
        return False
    path = PurePosixPath(value)
    return not path.is_absolute() and all(
        part not in {"", ".", ".."} and not _WINDOWS_RESERVED.match(part) and not is_protected(part)
        for part in path.parts
    )


def _read_template(directory: Path) -> Template:
    yaml_path = directory / "template.yaml"
    try:
        data = yaml.load(yaml_path.read_text(encoding="utf-8"), Loader=_Loader)
        if not isinstance(data, dict):
            raise TemplateError("invalid_yaml", "template.yaml")
        model = Template.model_validate({**data, "files": {}})
    except TemplateError:
        raise
    except (OSError, UnicodeError, yaml.YAMLError, ValidationError, ValueError):
        raise TemplateError("invalid_template", "template.yaml") from None
    files: dict[str, str] = {}
    seen: set[str] = set()
    file_root = directory / "files"
    if file_root.is_symlink() or not file_root.is_dir():
        raise TemplateError("missing_files", "files")
    for path in sorted(file_root.rglob("*")):
        relative = path.relative_to(file_root).as_posix()
        if not _safe_path(relative):
            raise TemplateError("unsafe_path", "files")
        if relative.casefold() in seen:
            raise TemplateError("case_conflict", "files")
        seen.add(relative.casefold())
        if path.is_symlink():
            raise TemplateError("symlink", "files")
        if path.is_dir():
            continue
        if not path.is_file():
            raise TemplateError("invalid_file", "files")
        mode = path.stat().st_mode
        if mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH):
            raise TemplateError("executable_file", "files")
        raw = path.read_bytes()
        if len(raw) > (1024 * 1024 if relative == model.lockfile else 256 * 1024):
            raise TemplateError("file_too_large", "files")
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise TemplateError("invalid_utf8", "files") from None
        for match in _VARIABLE.finditer(content):
            name = match.group(1)
            if (
                name not in _VARIABLE_NAMES
                or (name == "integration" and "{integration}" not in relative)
                or (name == "domain" and "{domain}" not in relative)
            ):
                raise TemplateError("unknown_variable", relative)
            quoted = relative.endswith((*_SCRIPTS, ".json"))
            if quoted and not _inside_double_string(content, match.start()):
                raise TemplateError("variable_context", relative)
            if not quoted and not relative.endswith(".md"):
                raise TemplateError("variable_context", relative)
        if relative == "package.json":
            try:
                package = json.loads(content)
            except json.JSONDecodeError:
                raise TemplateError("invalid_package", relative) from None
            scripts = package.get("scripts", {}) if isinstance(package, dict) else {}
            if (
                isinstance(scripts, dict)
                and {"preinstall", "install", "postinstall", "prepare"} & scripts.keys()
            ):
                raise TemplateError("lifecycle_script", relative)
        files[relative] = content
    if any(
        p.casefold() in {".aegisflow", ".aegisflow/template.json"}
        or p.casefold().startswith(".aegisflow/template.json/")
        for p in files
    ):
        raise TemplateError("reserved_path", "files")
    if "eslint.boundaries.mjs" in files:
        raise TemplateError("reserved_path", "files")
    if model.lockfile not in files:
        raise TemplateError("missing_lockfile", "files")
    package = json.loads(files.get("package.json", "{}"))
    try:
        lock = json.loads(files[model.lockfile])
    except json.JSONDecodeError:
        raise TemplateError("invalid_lockfile", model.lockfile) from None
    lock_root = lock.get("packages", {}).get("", {}) if isinstance(lock, dict) else {}
    for dependency_type in ("dependencies", "devDependencies", "optionalDependencies"):
        if package.get(dependency_type, {}) != lock_root.get(dependency_type, {}):
            raise TemplateError("lockfile_mismatch", model.lockfile)
    hostnames = set(model.hosts)

    def check_resolved(node: Any) -> bool:
        if isinstance(node, dict):
            resolved = node.get("resolved")
            if isinstance(resolved, str):
                parsed = urlparse(resolved)
                if parsed.scheme != "https" or parsed.hostname not in hostnames:
                    return False
            return all(check_resolved(value) for value in node.values())
        if isinstance(node, list):
            return all(check_resolved(value) for value in node)
        return True

    if not check_resolved(lock):
        raise TemplateError("lockfile_host", model.lockfile)
    return model.model_copy(update={"files": files})


def load_templates(root: Path) -> TemplateRegistry:
    base = root / "config/templates"
    templates: dict[str, dict[str, Template]] = {}
    if not base.is_dir():
        raise TemplateError("missing_templates", "config/templates")
    for id_path in sorted(base.iterdir()):
        if id_path.is_symlink() or not id_path.is_dir() or not _safe_path(id_path.name):
            raise TemplateError("unsafe_path", "config/templates")
        versions: dict[str, Template] = {}
        for version_path in sorted(id_path.iterdir()):
            if version_path.is_symlink() or not version_path.is_dir() or not _safe_path(version_path.name):
                raise TemplateError("unsafe_path", "config/templates")
            template = _read_template(version_path)
            if template.id != id_path.name or template.version != version_path.name:
                raise TemplateError("identity_mismatch", "template.yaml")
            versions[template.version] = template
        templates[id_path.name] = versions
    return TemplateRegistry(templates=templates)


_IMPORTS = re.compile(r"(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)['\"]([^'\"]+)['\"]")

# Cùng luật với `_check_boundaries`, chạy trên mọi file người dùng thêm sau này.
_ESLINT_BOUNDARIES = """import path from "node:path";

const boundaries = __BOUNDARIES__;

const inside = (target, directory) => target === directory || target.startsWith(`${directory}/`);
const child = (target, directory) => target.slice(directory.length + 1).split("/")[0];

function resolveImport(file, specifier) {
  if (specifier.startsWith("@/")) return path.posix.normalize(`src/${specifier.slice(2)}`);
  if (specifier.startsWith(".")) return path.posix.join(path.posix.dirname(file), specifier);
  return null;
}

const imports = {
  meta: {
    type: "problem",
    schema: [],
    messages: { forbidden: "{{from}} may not import {{target}}." },
  },
  create(context) {
    const file = path.relative(context.cwd, context.filename).split(path.sep).join("/");
    const rules = boundaries.filter((rule) => inside(file, rule.from));
    function check(node) {
      if (!node || typeof node.value !== "string") return;
      const target = resolveImport(file, node.value);
      if (target === null) return;
      for (const rule of rules) {
        const crossing =
          rule.isolateChildren &&
          inside(target, rule.from) &&
          child(target, rule.from) !== child(file, rule.from);
        if (crossing || rule.mayNotImport.some((directory) => inside(target, directory))) {
          context.report({ node, messageId: "forbidden", data: { from: rule.from, target } });
          return;
        }
      }
    }
    return {
      ImportDeclaration: (node) => check(node.source),
      ExportNamedDeclaration: (node) => check(node.source),
      ExportAllDeclaration: (node) => check(node.source),
      ImportExpression: (node) => check(node.source),
      CallExpression: (node) => {
        if (node.callee.type === "Identifier" && node.callee.name === "require") {
          check(node.arguments[0]);
        }
      },
    };
  },
};

const config = [
  {
    files: ["src/**/*.{js,jsx,mjs,cjs,ts,tsx,mts,cts}"],
    plugins: { boundaries: { rules: { imports } } },
    rules: { "boundaries/imports": "error" },
  },
];

export default config;
"""


def _inside(path: str, directory: str) -> bool:
    return path == directory or path.startswith(directory + "/")


def _child(path: str, directory: str) -> str:
    return path[len(directory) + 1 :].split("/")[0]


def import_targets(source: TreeFile) -> tuple[str, ...]:
    targets = []
    for specifier in _IMPORTS.findall(source.content):
        if specifier.startswith("@/"):
            targets.append(posixpath.normpath("src/" + specifier[2:]))
        elif specifier.startswith("."):
            targets.append(posixpath.normpath(posixpath.join(posixpath.dirname(source.path), specifier)))
    return tuple(targets)


def _check_boundaries(files: tuple[TreeFile, ...], boundaries: tuple[Boundary, ...]) -> None:
    for source in files:
        rules = [rule for rule in boundaries if _inside(source.path, rule.from_)]
        for target in import_targets(source) if rules else ():
            for rule in rules:
                crossing = (
                    rule.isolate_children
                    and _inside(target, rule.from_)
                    and _child(target, rule.from_) != _child(source.path, rule.from_)
                )
                if crossing or any(_inside(target, denied) for denied in rule.may_not_import):
                    raise TemplateError("boundary_violation", source.path)


def _eslint_boundaries(boundaries: tuple[Boundary, ...]) -> str:
    rules = [
        {
            "from": rule.from_,
            "mayNotImport": list(rule.may_not_import),
            "isolateChildren": rule.isolate_children,
        }
        for rule in boundaries
    ]
    return _ESLINT_BOUNDARIES.replace("__BOUNDARIES__", json.dumps(rules, indent=2))


def _render(content: str, values: Mapping[str, str], path: str) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        value = values[name]
        if name == "package_name":
            return value
        if name in {"integration", "domain"}:
            return value
        if path.endswith((*_SCRIPTS, ".json")):
            return json.dumps(value, ensure_ascii=False)[1:-1]
        value = value.replace("{{", "&#123;&#123;").replace("}}", "&#125;&#125;")
        if path.endswith(".md"):
            value = value.replace("<", "&lt;").replace(">", "&gt;")
            value = re.sub(r"([\[\]])", r"\\\1", value)
        return value

    return _VARIABLE.sub(replace, content)


def render_tree(template: Template, options: Any) -> TreeManifest:
    if template.status != "approved":
        raise TemplateError("template_withdrawn")
    return _render_tree(template, options)


def render_old_template(template: Template, options: Any) -> TreeManifest:
    return _render_tree(template, options)


def _render_tree(template: Template, options: Any) -> TreeManifest:
    values: dict[str, Any] = options if isinstance(options, dict) else options.model_dump()
    if set(values) - (_INPUTS | {"profile"}):
        raise TemplateError("unknown_option")
    # Trang chỉ gửi danh sách mà profile dùng tới: danh sách không gửi là rỗng.
    values = {name: () for name, spec in template.inputs.items() if spec.value_type == "list"} | values
    for name, spec in template.inputs.items():
        value = values.get(name)
        is_list = spec.value_type == "list"
        if is_list != isinstance(value, (tuple, list)):
            raise TemplateError("invalid_option", name)
        if name in {"integrations", "domains"} and isinstance(value, (tuple, list)):
            if len(value) > 20 or len(set(value)) != len(value):
                raise TemplateError("invalid_option", name)
        values_to_check = value if isinstance(value, (tuple, list)) else (value,)
        if (not is_list and not isinstance(value, str)) or any(
            not isinstance(item, str)
            or len(item) > spec.max_length
            or re.fullmatch(spec.pattern, item) is None
            for item in values_to_check
        ):
            raise TemplateError("invalid_option", name)
    profile = values.get("profile", "P1")
    if profile not in template.profiles:
        raise TemplateError("invalid_profile")
    selected = template.profiles[profile]
    if profile == "P2" and not values.get("integrations"):
        selected = template.profiles["P1"]
    if profile == "P3" and not values.get("domains"):
        raise TemplateError("domains_required")
    output: list[TreeFile] = []
    for path, source in template.files.items():
        allowed = any(
            path == item or path.startswith(item.rstrip("*").rstrip("/") + "/")
            for item in selected
            if "{" not in item
        )
        dynamic_allowed = any(
            path == item or path.startswith(item.rstrip("/") + "/")
            for item in selected
            if "{" in item
            and bool(values.get("integrations", ()) if "{integration}" in item else values.get("domains", ()))
        )
        if path.startswith("src/") and not (allowed or dynamic_allowed):
            continue
        names = (
            values.get("integrations", ())
            if "{integration}" in path
            else values.get("domains", ())
            if "{domain}" in path
            else (None,)
        )
        for name in names:
            target = path.replace("{integration}", name or "").replace("{domain}", name or "")
            if name is None and ("{integration}" in path or "{domain}" in path):
                continue
            scoped_values = {
                key: value for key, value in values.items() if isinstance(key, str) and isinstance(value, str)
            }
            if name is not None and "{integration}" in path:
                scoped_values["integration"] = name
            if name is not None and "{domain}" in path:
                scoped_values["domain"] = name
            if not _safe_path(target):
                raise TemplateError("unsafe_path", "rendered")
            content = _render(source, scoped_values, target)
            raw = content.encode("utf-8")
            output.append(
                TreeFile(path=target, content=content, size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
            )
    files = tuple(sorted(output, key=lambda file: file.path))
    rendered_names: set[str] = set()
    for file in files:
        if not _safe_path(file.path):
            raise TemplateError("unsafe_path", "rendered")
        folded = file.path.casefold()
        if folded in rendered_names:
            raise TemplateError("case_conflict", "rendered")
        rendered_names.add(folded)
    if template.boundaries:
        eslint = _eslint_boundaries(template.boundaries)
        raw = eslint.encode()
        output.append(
            TreeFile(
                path="eslint.boundaries.mjs",
                content=eslint,
                size=len(raw),
                sha256=hashlib.sha256(raw).hexdigest(),
            )
        )
    files = tuple(sorted(output, key=lambda file: file.path))
    _check_boundaries(files, template.boundaries)
    digest_options = {
        key: list(value) if isinstance(value, tuple) else value for key, value in values.items()
    }
    digest = hashlib.sha256(
        canonical_json(
            {
                "id": template.id,
                "version": template.version,
                "options": digest_options,
                "files": [[file.path, file.sha256] for file in files],
                "commands": {key: list(value) for key, value in template.commands.items()},
                "hosts": list(template.hosts),
                "rules": list(template.rules),
                "skills": list(template.skills),
            }
        )
    ).hexdigest()
    record = canonical_json(
        {
            "schema_version": 1,
            "template_id": template.id,
            "version": template.version,
            "options": digest_options,
            "digest": digest,
            "files": {file.path: file.sha256 for file in files},
        }
    )
    output.append(
        TreeFile(
            path=".aegisflow/template.json",
            content=record.decode("utf-8"),
            size=len(record),
            sha256=hashlib.sha256(record).hexdigest(),
        )
    )
    files = tuple(sorted(output, key=lambda file: file.path))
    digest = hashlib.sha256(
        canonical_json({"tree_digest": digest, "record_sha256": hashlib.sha256(record).hexdigest()})
    ).hexdigest()
    return TreeManifest(
        files=files,
        commands=template.commands,
        hosts=template.hosts,
        rules=template.rules,
        skills=template.skills,
        digest=digest,
    )
