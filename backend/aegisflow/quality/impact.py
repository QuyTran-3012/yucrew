"""So giao diện và xác nhận nơi dùng giữa hai commit; không chạy mã nguồn."""

from __future__ import annotations

import ast
import hashlib
import os
import re
import subprocess
import time
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from difflib import SequenceMatcher
from functools import cache, cached_property
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal, Protocol, cast

from pydantic import BaseModel

from aegisflow.contracts.base import Contract
from aegisflow.contracts.impact import ImpactCounts, ImpactPlace, ImpactResult

if TYPE_CHECKING:
    from aegisflow.quality.scripts import CheckScript
    from aegisflow.runtime.code_graph import QueryKind, QueryResult


class Parameter(Contract):
    name: str | None
    kind: Literal["positional_only", "positional", "keyword_only", "args", "kwargs"]
    required: bool
    annotation: str | None = None


class Member(Contract):
    name: str
    shape: str
    line: int | None = None


class Signature(Contract):
    parameters: tuple[Parameter, ...]
    shape: str | None = None


class Interface(Contract):
    path: str
    name: str
    line: int
    kind: Literal["function", "method", "class", "type", "export"]
    parameters: tuple[Parameter, ...] = ()
    shape: str | None = None
    keyword_arguments: bool = True
    members: tuple[Member, ...] = ()
    inferred_shape: str | None = None
    overloads: tuple[Signature, ...] = ()
    identity: str | None = None
    binding: str | None = None
    exported: bool = False
    callable_known: bool = True


class InterfaceRename(Contract):
    before: Interface
    after: Interface
    reason: Literal["renamed", "moved"]


class InterfaceChange(Contract):
    before: Interface
    after: Interface | None
    reasons: tuple[str, ...]


class Unchecked(Contract):
    path: str
    code: str
    name: str | None = None


class InterfaceDelta(Contract):
    state: Literal["changed", "unchanged", "not_checked"]
    changes: tuple[InterfaceChange, ...]
    not_checked: tuple[Unchecked, ...]
    renames: tuple[InterfaceRename, ...] = ()


class SyntaxNode(BaseModel):
    # Không kế thừa Contract: validator bằng Python của nó chạy cho từng trường của hàng trăm nghìn nút.
    model_config = Contract.model_config

    """Biên parser nội bộ; text không được chuyển vào kết quả ảnh hưởng."""

    kind: str
    text: str | None
    line: int
    field: str | None = None
    error: bool = False
    failure: Literal["parser_limit", "parser_version"] | None = None
    children: tuple[SyntaxNode, ...] = ()

    def get(self, field: str) -> SyntaxNode | None:
        return next((child for child in self.children if child.field == field), None)


SyntaxParser = Callable[[Sequence[tuple[str, bytes]]], Sequence[SyntaxNode | None]]
_SingleParser = Callable[[str, bytes], SyntaxNode]


class _Issue(Contract):
    code: str
    name: str | None = None
    shape: str | None = None


class _Notes:
    def __init__(self) -> None:
        self.values: list[_Issue] = []
        self.name: str | None = None
        self.shape: Callable[[], str | None] | None = None
        self.facets: dict[str, str] = {}

    def append(self, code: str) -> None:
        self.values.append(
            _Issue(
                code=code,
                name=self.name,
                shape=self.facets.get(code) or (self.shape() if self.shape else None),
            )
        )

    def extend(self, issues: tuple[_Issue, ...]) -> None:
        self.values.extend(issues)

    def __iter__(self):
        return iter(self.values)


def _hash(value: object) -> str:
    return hashlib.sha256(repr(value).encode()).hexdigest()


def _ast_shape(node: ast.AST | None) -> str | None:
    return None if node is None else _hash(ast.dump(node, include_attributes=False))


def _python_parameters(args: ast.arguments) -> tuple[Parameter, ...]:
    positional = args.posonlyargs + args.args
    required = len(positional) - len(args.defaults)
    parameters = [
        Parameter(
            name=a.arg,
            kind="positional_only" if i < len(args.posonlyargs) else "positional",
            required=i < required,
            annotation=_ast_shape(a.annotation),
        )
        for i, a in enumerate(positional)
    ]
    parameters.extend(
        Parameter(name=a.arg, kind="keyword_only", required=d is None, annotation=_ast_shape(a.annotation))
        for a, d in zip(args.kwonlyargs, args.kw_defaults, strict=True)
    )
    for argument in (args.vararg, args.kwarg):
        if argument is not None:
            parameters.append(
                Parameter(
                    name=argument.arg,
                    kind="args" if argument is args.vararg else "kwargs",
                    required=False,
                    annotation=_ast_shape(argument.annotation),
                )
            )
    return tuple(parameters)


def _python(
    path: str,
    source: str,
    tree: ast.Module | None = None,
) -> tuple[tuple[Interface, ...], tuple[_Issue, ...]]:
    if tree is None:
        tree = ast.parse(source, type_comments=True)
    items: list[Interface] = []
    unknown = _Notes()
    imports = {
        alias.asname or alias.name: (node.module + "." + alias.name)
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module
        for alias in node.names
    }
    imports.update(
        {
            alias.asname or alias.name: alias.name
            for node in tree.body
            if isinstance(node, ast.Import)
            for alias in node.names
        }
    )

    def qualified(name: str) -> str:
        head, separator, tail = name.partition(".")
        return imports.get(name, imports.get(head, head) + separator + tail)

    exports: set[str] | None = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
        ):
            if isinstance(node.value, (ast.List, ast.Tuple)) and all(
                isinstance(v, ast.Constant) and isinstance(v.value, str) for v in node.value.elts
            ):
                exports = {
                    v.value
                    for v in node.value.elts
                    if isinstance(v, ast.Constant) and isinstance(v.value, str)
                }
            else:
                unknown.append("explicit_exports")

    class_nodes: dict[str, ast.ClassDef] = {}

    def identity(node: ast.AST) -> str:
        return _hash(
            (
                type(node).__name__,
                tuple(
                    (
                        field,
                        ast.dump(value)
                        if isinstance(value, ast.AST)
                        else tuple(ast.dump(v) if isinstance(v, ast.AST) else v for v in value)
                        if isinstance(value, list)
                        else value,
                    )
                    for field, value in ast.iter_fields(node)
                    if field != "name"
                ),
            )
        )

    def decorator_name(node: ast.expr) -> str:
        value = node.func if isinstance(node, ast.Call) else node
        name = ast.unparse(value)
        return qualified(name)

    def visit(body: list[ast.stmt], prefix: str = "", in_class: bool = False) -> None:
        saved = unknown.name, unknown.shape, unknown.facets
        for node in body:
            symbol = getattr(node, "name", None)
            if isinstance(symbol, ast.Name):
                symbol = symbol.id
            if isinstance(node, ast.Assign):
                symbol = next((t.id for t in node.targets if isinstance(t, ast.Name)), None)
            unknown.name = prefix + symbol if isinstance(symbol, str) else None
            unknown.shape = lambda node=node: _ast_shape(node)
            unknown.facets = {}
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                unknown.facets["decorator_semantics"] = _hash(
                    tuple(_ast_shape(d) for d in node.decorator_list)
                )
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = prefix + node.name
                decorators = tuple(decorator_name(d) for d in node.decorator_list)
                known = {
                    "staticmethod",
                    "classmethod",
                    "property",
                    "typing.overload",
                    "typing_extensions.overload",
                    "abc.abstractmethod",
                    "dataclasses.dataclass",
                    "dataclass",
                }
                if any(d not in known for d in decorators):
                    unknown.append("decorator_semantics")
                exported = (
                    node.name in exports
                    if exports is not None and not prefix
                    else not node.name.startswith("_")
                )
                if isinstance(node, ast.ClassDef):
                    class_nodes[name] = node
                    fields = tuple(
                        Member(
                            name=n.target.id,
                            line=n.lineno,
                            shape=_hash((_ast_shape(n.annotation), n.value is None)),
                        )
                        for n in node.body
                        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
                    )
                    constructor = next(
                        (
                            n
                            for n in node.body
                            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                            and n.name in {"__init__", "__new__"}
                        ),
                        None,
                    )
                    parameters = _python_parameters(constructor.args)[1:] if constructor else ()
                    if constructor is None and any(
                        d in {"dataclasses.dataclass", "dataclass"} for d in decorators
                    ):
                        keyword_only = any(
                            isinstance(d, ast.Call)
                            and any(
                                k.arg == "kw_only"
                                and isinstance(k.value, ast.Constant)
                                and k.value.value is True
                                for k in d.keywords
                            )
                            for d in node.decorator_list
                        )
                        parameters = tuple(
                            Parameter(
                                name=n.target.id,
                                kind="keyword_only" if keyword_only else "positional",
                                required=n.value is None,
                                annotation=_ast_shape(n.annotation),
                            )
                            for n in node.body
                            if isinstance(n, ast.AnnAssign)
                            and isinstance(n.target, ast.Name)
                            and not (
                                isinstance(n.annotation, ast.Subscript)
                                and ast.unparse(n.annotation.value).rsplit(".", 1)[-1] == "ClassVar"
                            )
                        )
                        if any(
                            isinstance(d, ast.Call)
                            and any(
                                k.arg == "init"
                                and isinstance(k.value, ast.Constant)
                                and k.value.value is False
                                for k in d.keywords
                            )
                            for d in node.decorator_list
                        ):
                            parameters = ()
                        if any(
                            isinstance(n, ast.AnnAssign) and isinstance(n.value, ast.Call) for n in node.body
                        ):
                            unknown.append("dataclass_field_semantics")
                    items.append(
                        Interface(
                            path=path,
                            name=name,
                            line=node.lineno,
                            kind="class",
                            parameters=parameters,
                            shape=_hash(
                                (
                                    tuple(_ast_shape(b) for b in node.bases),
                                    tuple((f.name, f.shape) for f in fields),
                                    tuple(_ast_shape(p) for p in node.type_params),
                                    tuple(_ast_shape(d) for d in node.decorator_list),
                                )
                            ),
                            members=fields,
                            identity=identity(node),
                            exported=exported,
                            callable_known=not node.keywords
                            and all(d in {"dataclasses.dataclass", "dataclass"} for d in decorators),
                        )
                    )
                    if node.keywords:
                        unknown.append("metaclass_semantics")
                    visit(node.body, name + ".", True)
                else:
                    parameters = _python_parameters(node.args)
                    shape = _hash(
                        (
                            _ast_shape(node.returns),
                            tuple(
                                d
                                for d in decorators
                                if d not in {"typing.overload", "typing_extensions.overload"}
                            ),
                            tuple(_ast_shape(p) for p in node.type_params),
                            node.type_comment,
                            isinstance(node, ast.AsyncFunctionDef),
                        )
                    )
                    overloaded = any(
                        d in {"typing.overload", "typing_extensions.overload"} for d in decorators
                    )
                    items.append(
                        Interface(
                            path=path,
                            name=name,
                            line=node.lineno,
                            kind="method" if in_class else "function",
                            parameters=parameters,
                            shape=shape,
                            overloads=(Signature(parameters=parameters, shape=shape),) if overloaded else (),
                            identity=identity(node),
                            exported=exported,
                            callable_known=all(
                                d
                                in {
                                    "classmethod",
                                    "staticmethod",
                                    "typing.overload",
                                    "typing_extensions.overload",
                                }
                                for d in decorators
                            ),
                        )
                    )
                    visit(node.body, name + ".", False)
            elif isinstance(node, ast.TypeAlias):
                items.append(
                    Interface(
                        path=path,
                        name=prefix + node.name.id,
                        line=node.lineno,
                        kind="type",
                        shape=_hash((_ast_shape(node.value), tuple(_ast_shape(p) for p in node.type_params))),
                        identity=identity(node),
                        exported=not node.name.id.startswith("_"),
                    )
                )
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                annotation = ast.unparse(node.annotation)
                if qualified(annotation) in {
                    "typing.TypeAlias",
                    "typing_extensions.TypeAlias",
                    "TypeAlias",
                }:
                    items.append(
                        Interface(
                            path=path,
                            name=prefix + node.target.id,
                            line=node.lineno,
                            kind="type",
                            shape=_ast_shape(node.value),
                            identity=_ast_shape(node.value),
                            exported=True,
                        )
                    )
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if not isinstance(target, ast.Name) or target.id == "__all__":
                        continue
                    if isinstance(node.value, ast.Lambda):
                        items.append(
                            Interface(
                                path=path,
                                name=prefix + target.id,
                                line=node.lineno,
                                kind="function",
                                parameters=_python_parameters(node.value.args),
                                identity=identity(node.value),
                            )
                        )
                    elif isinstance(node.value, ast.Name) and any(
                        i.name == prefix + node.value.id for i in items
                    ):
                        items.append(
                            Interface(
                                path=path,
                                name=prefix + target.id,
                                line=node.lineno,
                                kind="export",
                                binding="local::" + prefix + node.value.id,
                                shape=_ast_shape(node.value),
                            )
                        )
                    elif isinstance(node.value, ast.Call) and not target.id[0].isupper():
                        if prefix and not in_class:
                            continue
                        items.append(
                            Interface(
                                path=path,
                                name=prefix + target.id,
                                line=node.lineno,
                                kind="export",
                                inferred_shape=_ast_shape(node.value),
                            )
                        )
                    elif target.id[0].isupper():
                        if isinstance(node.value, (ast.Name, ast.Attribute, ast.Subscript)) or (
                            isinstance(node.value, ast.BinOp) and isinstance(node.value.op, ast.BitOr)
                        ):
                            items.append(
                                Interface(
                                    path=path,
                                    name=prefix + target.id,
                                    line=node.lineno,
                                    kind="type",
                                    shape=_ast_shape(node.value),
                                    identity=_ast_shape(node.value),
                                    exported=True,
                                )
                            )
                            if not isinstance(node.value, ast.Name):
                                unknown.append("legacy_type_alias")
                        elif isinstance(node.value, ast.Call):
                            unknown.append("type_factory_semantics")
            elif isinstance(node, ast.ImportFrom) and (
                PurePosixPath(path).name == "__init__.py"
                or exports is not None
                or any(a.asname and (node.level or a.asname == a.name) for a in node.names)
            ):
                for alias in node.names:
                    if alias.name == "*":
                        items.append(
                            Interface(
                                path=path,
                                name="*",
                                line=node.lineno,
                                kind="export",
                                binding="py:" + "." * node.level + (node.module or "") + "::*",
                                exported=True,
                            )
                        )
                    elif exports is None or (alias.asname or alias.name) in exports:
                        items.append(
                            Interface(
                                path=path,
                                name=alias.asname or alias.name,
                                line=node.lineno,
                                kind="export",
                                binding="py:" + "." * node.level + (node.module or "") + "::" + alias.name,
                                shape=_hash((node.level, node.module, alias.name)),
                                exported=True,
                            )
                        )
            elif isinstance(node, (ast.If, ast.Try, ast.TryStar, ast.For, ast.While, ast.With, ast.Match)):
                blocks = [
                    value
                    for _, value in ast.iter_fields(node)
                    if isinstance(value, list) and value and isinstance(value[0], ast.stmt)
                ]
                if any(
                    isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.TypeAlias))
                    for n in ast.walk(node)
                ):
                    unknown.facets["conditional_definition"] = _hash(
                        tuple(
                            (field, ast.dump(value) if isinstance(value, ast.AST) else value)
                            for field, value in ast.iter_fields(node)
                            if field not in {"body", "orelse", "finalbody", "handlers", "cases"}
                        )
                    )
                    unknown.append("conditional_definition")
                    for block in blocks:
                        visit(block, prefix, in_class)

        unknown.name, unknown.shape, unknown.facets = saved

    visit(tree.body)
    grouped = _group_interfaces(tuple(items), unknown)
    resolved = {i.name: i for i in grouped}

    def inherit(name: str, stack: tuple[str, ...] = ()) -> Interface:
        item = resolved[name]
        node = class_nodes[name]
        if not node.bases or any(
            isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in {"__init__", "__new__"}
            for n in node.body
        ):
            return item
        base = node.bases[0]
        parent_name = (
            (name.rpartition(".")[0] + "." if "." in name else "") + base.id
            if isinstance(base, ast.Name)
            else None
        )
        if (
            len(node.bases) != 1
            or parent_name not in class_nodes
            or parent_name in stack
            or node.decorator_list
        ):
            unknown.name = name
            unknown.shape = lambda: _hash(
                (tuple(_ast_shape(b) for b in node.bases), tuple(_ast_shape(d) for d in node.decorator_list))
            )
            unknown.facets = {}
            unknown.append("inherited_constructor")
            item = item.model_copy(update={"callable_known": False})
            resolved[name] = item
            return item
        parent = inherit(parent_name, stack + (name,))
        item = item.model_copy(
            update={
                "parameters": parent.parameters,
                "overloads": parent.overloads,
                "callable_known": item.callable_known and parent.callable_known,
            }
        )
        resolved[name] = item
        return item

    for name in class_nodes:
        inherit(name)
    return tuple(resolved.values()), tuple(unknown)


def _group_interfaces(items: tuple[Interface, ...], unknown: _Notes) -> tuple[Interface, ...]:
    groups: dict[str, list[Interface]] = {}
    for item in items:
        groups.setdefault(item.name, []).append(item)
    result: list[Interface] = []
    for variants in groups.values():
        declarations = [item for item in variants if item.kind != "export"]
        if declarations:
            variants = declarations
        else:
            variants = [i for i in variants if i.binding != "local::" + i.name] or variants
        last = variants[-1]
        if any(item.exported for item in groups[last.name]):
            last = last.model_copy(update={"exported": True})
        if len(variants) > 1:
            overloads = tuple(signature for item in variants for signature in item.overloads)
            if overloads:
                last = last.model_copy(update={"overloads": overloads})
            else:
                saved = unknown.name, unknown.shape
                unknown.name = last.name
                unknown.shape = lambda variants=variants: _hash(
                    tuple((i.parameters, i.shape, i.binding) for i in variants)
                )
                unknown.append("multiple_definitions")
                unknown.name, unknown.shape = saved
        result.append(last)
    by_name = {item.name: item for item in result}
    for i, item in enumerate(result):
        if item.kind != "class":
            continue
        constructor = next(
            (
                by_name.get(item.name + suffix)
                for suffix in (".__init__", ".__new__", ".constructor")
                if by_name.get(item.name + suffix) is not None
            ),
            None,
        )
        if constructor:
            offset = 1 if constructor.keyword_arguments else 0
            result[i] = item.model_copy(
                update={
                    "parameters": constructor.parameters[offset:],
                    "overloads": tuple(
                        Signature(parameters=s.parameters[offset:], shape=s.shape)
                        for s in constructor.overloads
                    ),
                }
            )
    return tuple(result)


def _shape(node: SyntaxNode | None) -> object:
    if node is None:
        return None
    children = tuple(
        _shape(c)
        for c in node.children
        if c.kind not in {"comment", "line_comment", "block_comment"}
        and not (node.kind in {"function_item", "method_definition"} and c.field == "body")
    )
    return (node.kind, children if node.children else node.text)


def _identity(node: SyntaxNode, *, root: bool = True) -> object:
    children = tuple(
        _identity(c, root=False)
        for c in node.children
        if c.kind not in {"comment", "line_comment", "block_comment"}
        and not (root and c.field in {"name", "property"})
    )
    return node.kind, children if node.children else node.text


def _name(node: SyntaxNode | None) -> str | None:
    if node is None or node.kind not in {
        "identifier",
        "property_identifier",
        "type_identifier",
        "field_identifier",
        "private_property_identifier",
    }:
        return None
    return node.text


def _parameters(node: SyntaxNode | None, unknown: _Notes) -> tuple[Parameter, ...]:
    if node is None:
        return ()
    parameters = []
    for child in node.children:
        if child.kind in {"(", ")", ",", "comment"}:
            continue
        pattern = child.get("pattern") or child.get("left") or child.get("name") or child
        if pattern.kind in {"mut_pattern", "ref_pattern", "reference_pattern"}:
            pattern = pattern.get("value") or next(
                (c for c in pattern.children if c.kind == "identifier"), pattern
            )
        rest = child.kind in {"rest_pattern", "rest_parameter"} or pattern.kind == "rest_pattern"
        if rest:
            pattern = next((c for c in pattern.children if c.kind == "identifier"), pattern)
        supported = pattern.kind in {
            "identifier",
            "self_parameter",
            "self",
            "required_parameter",
            "optional_parameter",
        }
        if not supported:
            unknown.append("parameter_pattern")
        name = ("self" if child.kind == "self_parameter" else pattern.text) if supported else None
        if child.kind == "self_parameter":
            annotation = _hash(_shape(child))
        else:
            annotation = _hash(_shape(child.get("type"))) if child.get("type") else None
        optional = (
            child.kind in {"optional_parameter", "assignment_pattern"} or child.get("value") is not None
        )
        parameters.append(
            Parameter(
                name=name,
                kind="args" if rest else "positional",
                required=not optional and not rest,
                annotation=annotation,
            )
        )
    return tuple(parameters)


def _tokens(node: SyntaxNode | None) -> str:
    if node is None:
        return ""
    return "".join(_tokens(c) for c in node.children) if node.children else (node.text or "")


def _module_name(node: SyntaxNode | None) -> str | None:
    if node is None:
        return None
    try:
        value = ast.literal_eval(_tokens(node))
    except (ValueError, SyntaxError):
        return None
    return value if isinstance(value, str) and not any(ord(c) < 32 for c in value) else None


def _type_name(node: SyntaxNode | None) -> str | None:
    if node is None:
        return None
    if node.kind in {"generic_type", "generic_type_with_turbofish"}:
        return _type_name(node.get("type"))
    if node.kind in {"scoped_type_identifier", "scoped_identifier"}:
        head = _type_name(node.get("path"))
        tail = _name(node.get("name"))
        return head + "::" + tail if head and tail else None
    return _name(node)


def _syntax(
    path: str, root: SyntaxNode, rust: bool, typed: bool = False
) -> tuple[tuple[Interface, ...], tuple[_Issue, ...]]:
    if root.failure:
        return (), (_Issue(code=root.failure),)
    items: list[Interface] = []
    unknown = _Notes()
    functions = {
        "function_declaration",
        "generator_function_declaration",
        "function_signature",
        "function_item",
        "function_signature_item",
        "method_definition",
        "method_signature",
        "abstract_method_signature",
        "function_expression",
        "generator_function",
        "arrow_function",
    }
    classes = {"class_declaration", "abstract_class_declaration", "class", "struct_item"}
    types = {
        "enum_item",
        "enum_declaration",
        "trait_item",
        "interface_declaration",
        "type_alias_declaration",
        "type_item",
        "associated_type",
    }

    def inferred(node: SyntaxNode) -> str | None:
        if not typed:
            return None
        parameters = node.get("parameters")
        defaults = (
            tuple(
                _shape(p.get("value"))
                for p in parameters.children
                if p.get("type") is None and p.get("value") is not None
            )
            if parameters
            else ()
        )
        body = node.get("body") if node.get("return_type") is None else None
        return _hash((_shape(body), defaults)) if body is not None or defaults else None

    def members(body: SyntaxNode | None) -> tuple[Member, ...]:
        result = []
        for child in body.children if body else ():
            name_node = child.get("name") or child.get("property")
            name = {
                "call_signature": "$call",
                "construct_signature": "$construct",
                "index_signature": "$index",
            }.get(child.kind) or _name(name_node)
            if name is not None:
                result.append(Member(name=name, shape=_hash(_shape(child)), line=child.line))
            elif name_node is not None:
                unknown.append("symbol_name")
        return tuple(result)

    def add(
        node: SyntaxNode,
        name: str,
        kind: Literal["function", "method", "class", "type", "export"],
        parameters: tuple[Parameter, ...] = (),
        shape: object = None,
        fields: tuple[Member, ...] = (),
        *,
        binding: str | None = None,
        exported: bool = False,
        infer: str | None = None,
        overload: bool = False,
        callable_known: bool = True,
    ) -> None:
        fingerprint = _hash(shape) if shape is not None else None
        identity = _hash(_identity(node))
        items.append(
            Interface(
                path=path,
                name=name,
                line=node.line,
                kind=kind,
                parameters=parameters,
                shape=fingerprint,
                keyword_arguments=False,
                members=fields,
                inferred_shape=infer,
                identity=identity,
                binding=binding,
                exported=exported,
                callable_known=callable_known and not any(c.kind == "decorator" for c in node.children),
                overloads=(Signature(parameters=parameters, shape=fingerprint),) if overload else (),
            )
        )

    def reexport(node: SyntaxNode, prefix: str, module: str = "") -> None:
        if node.kind in {"use_wildcard", "*"}:
            if node.kind == "use_wildcard":
                add(node, prefix + "*", "export", binding="rs:" + module + _tokens(node), exported=True)
            else:
                unknown.append("wildcard_export")
        elif node.kind == "scoped_use_list":
            head = _tokens(node.get("path"))
            listing = node.get("list")
            for child in listing.children if listing else ():
                reexport(child, prefix, module + head + "::")
        elif node.kind == "use_as_clause":
            name = _name(node.get("alias"))
            target = module + _tokens(node.get("path"))
            if name:
                add(node, prefix + name, "export", shape=target, binding="rs:" + target, exported=True)
        elif node.kind in {"scoped_identifier", "identifier", "self"}:
            target = module + _tokens(node)
            name = target.rsplit("::", 1)[-1]
            add(node, prefix + name, "export", shape=target, binding="rs:" + target, exported=True)
        elif node.kind == "use_list":
            for child in node.children:
                reexport(child, prefix, module)

    def walk(
        node: SyntaxNode,
        prefix: str = "",
        exported: bool = False,
        in_class: bool = False,
        forced_name: str | None = None,
        context: tuple[object, ...] = (),
    ) -> None:
        saved = unknown.name, unknown.shape, unknown.facets
        name = forced_name or _name(node.get("name") or node.get("property"))
        unknown.name = prefix + name if name else saved[0]

        @cache
        def node_shape() -> str:
            return _hash(_shape(node))

        unknown.shape = node_shape
        unknown.facets = {
            "decorator_semantics": _hash(tuple(_shape(c) for c in node.children if c.kind == "decorator")),
            "parameter_pattern": _hash(_shape(node.get("parameters") or node.get("parameter"))),
            "inherited_constructor": _hash(
                tuple(_shape(c) for c in node.children if c.kind == "class_heritage")
            ),
        }
        try:
            if (
                node.error
                and node.kind
                not in {"program", "source_file", "export_statement", "class_body", "declaration_list"}
                and not (
                    node.kind in classes and not any(c.error for c in node.children if c.field != "body")
                )
                and (name or node.kind == "ERROR")
            ):
                unknown.values.append(_Issue(code="syntax_error", name=unknown.name))
                return
            walk_node(node, prefix, exported, in_class, forced_name, context)
        finally:
            unknown.name, unknown.shape, unknown.facets = saved

    def walk_node(
        node: SyntaxNode,
        prefix: str = "",
        exported: bool = False,
        in_class: bool = False,
        forced_name: str | None = None,
        context: tuple[object, ...] = (),
    ) -> None:
        kind = node.kind
        name_node = node.get("name") or node.get("property")
        name = forced_name or _name(name_node)
        if any(c.kind == "decorator" for c in node.children):
            unknown.append("decorator_semantics")
        if kind == "export_statement":
            declaration = node.get("declaration") or node.get("value")
            default = any(c.kind == "default" for c in node.children)
            if declaration:
                declared = _name(declaration.get("name"))
                if default and declaration.kind == "identifier":
                    add(
                        node,
                        prefix + "default",
                        "export",
                        binding="local::" + prefix + str(declared or declaration.text),
                        exported=True,
                    )
                elif default and declared:
                    walk(declaration, prefix, False, in_class, context=context)
                    add(
                        node,
                        prefix + "default",
                        "export",
                        binding="local::" + prefix + declared,
                        exported=True,
                    )
                else:
                    walk(declaration, prefix, True, in_class, "default" if default else None, context)
                    if default and declaration.kind not in functions | classes | {"object"}:
                        unknown.append("dynamic_export")
            else:
                module = _module_name(node.get("source"))
                for clause in node.children:
                    if clause.kind == "export_clause":
                        for spec in clause.children:
                            if spec.kind == "export_specifier":
                                original = _name(spec.get("name"))
                                alias = _name(spec.get("alias")) or original
                                if alias and original:
                                    binding = (
                                        ("js:" + module if module is not None else "local")
                                        + "::"
                                        + prefix
                                        + original
                                    )
                                    add(
                                        spec,
                                        prefix + alias,
                                        "export",
                                        shape=binding,
                                        binding=binding,
                                        exported=True,
                                    )
                                else:
                                    unknown.append("symbol_name")
                    elif clause.kind == "*" and module:
                        add(node, prefix + "*", "export", binding="js:" + module + "::*", exported=True)
                    elif clause.kind in {"*", "namespace_export"}:
                        unknown.append("wildcard_export")
            return
        if kind == "import_statement":
            module = _module_name(node.get("source"))
            if module:
                for clause in node.children:
                    if clause.kind != "import_clause":
                        continue
                    for child in clause.children:
                        if child.kind == "identifier" and child.text:
                            add(child, prefix + child.text, "export", binding="js:" + module + "::default")
                        elif child.kind == "named_imports":
                            for spec in child.children:
                                if spec.kind != "import_specifier":
                                    continue
                                original = _name(spec.get("name"))
                                alias = _name(spec.get("alias")) or original
                                if alias and original:
                                    add(
                                        spec,
                                        prefix + alias,
                                        "export",
                                        binding="js:" + module + "::" + original,
                                    )
                        elif child.kind == "namespace_import":
                            unknown.append("namespace_import")
            return
        if kind == "use_declaration":
            if any(c.kind == "visibility_modifier" for c in node.children):
                argument = node.get("argument")
                if argument:
                    reexport(argument, prefix)
            return
        if name_node is not None and name is None:
            unknown.append("symbol_name")
            return
        if kind in functions and name:
            parameters = node.get("parameters")
            single = node.get("parameter")
            params = (
                (Parameter(name=_name(single), kind="positional", required=True),)
                if single
                else _parameters(parameters, unknown)
            )
            signature = context + tuple(
                _shape(c)
                for c in node.children
                if c.field not in {"name", "parameters", "parameter", "body"}
                and c.kind not in {"comment", "line_comment", "block_comment"}
            )
            add(
                node,
                prefix + name,
                "method" if in_class else "function",
                params,
                signature,
                exported=exported or any(c.kind == "visibility_modifier" for c in node.children),
                infer=inferred(node),
                overload=kind in {"function_signature", "method_signature", "abstract_method_signature"},
            )
            if any(c.kind == "decorator" for c in node.children):
                unknown.append("decorator_semantics")
            return
        if kind in classes and name:
            body = node.get("body")
            fields = members(body)
            constructor = (
                next((c for c in body.children if _name(c.get("name")) == "constructor"), None)
                if body
                else None
            )
            params = _parameters(constructor.get("parameters"), unknown) if constructor else ()
            if rust and body and body.kind == "ordered_field_declaration_list":
                params = tuple(
                    Parameter(name=str(i), kind="positional", required=True, annotation=_hash(_shape(c)))
                    for i, c in enumerate(c for c in body.children if c.field == "type")
                )
            field_shapes = (
                tuple(
                    (f.name, f.shape)
                    for f in fields
                    if not any(f.name == _name(c.get("name")) and c.kind in functions for c in body.children)
                )
                if body
                else ()
            )
            header = tuple(
                _shape(c)
                for c in node.children
                if c.field not in {"name", "body"}
                and c.kind not in {"comment", "line_comment", "block_comment"}
            )
            add(
                node,
                prefix + name,
                "class",
                params,
                (header, _shape(body) if rust else field_shapes),
                fields,
                exported=exported or any(c.kind == "visibility_modifier" for c in node.children),
                callable_known=constructor is not None
                or not any(c.kind == "class_heritage" for c in node.children),
            )
            if body:
                for child in body.children:
                    walk(child, prefix + name + ".", exported, True, context=context)
            if not constructor and any(c.kind == "class_heritage" for c in node.children):
                unknown.append("inherited_constructor")
            return
        if kind in types and name:
            body = node.get("body") or node.get("value") or node.get("type")
            add(
                node,
                prefix + name,
                "type",
                shape=_shape(node),
                fields=members(body),
                exported=exported or any(c.kind == "visibility_modifier" for c in node.children),
            )
            if kind == "trait_item" and body:
                for child in body.children:
                    walk(child, prefix + name + ".", True, True, context=context)
            return
        if kind == "object" and forced_name:
            fields = members(node)
            add(
                node,
                prefix + forced_name,
                "class",
                shape=tuple((f.name, f.shape) for f in fields),
                fields=fields,
                exported=exported,
            )
            for child in node.children:
                if child.kind == "pair":
                    key, value = _name(child.get("key")), child.get("value")
                    if key and value and value.kind in functions | {"object"}:
                        walk(value, prefix + forced_name + ".", exported, True, key)
                    elif value and value.kind == "spread_element":
                        unknown.append("dynamic_export")
                elif child.kind in functions:
                    walk(child, prefix + forced_name + ".", exported, True)
                elif child.kind == "spread_element":
                    unknown.append("dynamic_export")
            return
        if kind == "impl_item":
            target, trait = _type_name(node.get("type")), _type_name(node.get("trait"))
            body = node.get("body")
            header = tuple(_shape(c) for c in node.children if c.field != "body")
            if target and body:
                scope = prefix + target + "." + (trait + "." if trait else "")
                for child in body.children:
                    walk(child, scope, exported, True, context=header)
            else:
                unknown.append("impl_target")
            return
        if kind in {"variable_declarator", "field_definition", "public_field_definition"} and name:
            value = node.get("value")
            if (
                value
                and value.kind == "call_expression"
                and _name(value.get("function"))
                in {"defineProps", "defineEmits", "defineExpose", "withDefaults"}
                and path.endswith(".vue")
            ):
                walk(value, prefix, True)
                return
            if value and value.kind in functions:
                annotation = node.get("type")
                function_type = (
                    next((c for c in annotation.children if c.kind == "function_type"), None)
                    if annotation
                    else None
                )
                if function_type:
                    params = _parameters(function_type.get("parameters"), unknown)
                    add(
                        node,
                        prefix + name,
                        "method" if in_class else "function",
                        params,
                        _shape(function_type),
                        exported=exported,
                    )
                else:
                    walk(
                        value,
                        prefix,
                        exported,
                        in_class,
                        name,
                        context + ((_shape(annotation),) if annotation else ()),
                    )
                    if annotation:
                        unknown.append("callable_type_alias")
            elif value and value.kind == "identifier":
                add(
                    node,
                    prefix + name,
                    "export",
                    shape=_shape(value),
                    binding="local::" + prefix + str(value.text),
                    exported=exported,
                )
            elif exported or in_class:
                unknown.append("inferred_binding")
            return
        if kind == "call_expression" and path.endswith(".vue"):
            macro = _name(node.get("function"))
            if macro in {"defineProps", "defineEmits", "defineExpose"}:
                arguments = node.get("type_arguments") or node.get("arguments")
                body = (
                    next((c for c in arguments.children if c.kind in {"object_type", "object"}), None)
                    if arguments
                    else None
                )
                add(node, "$" + macro, "type", shape=_shape(arguments), fields=members(body), exported=True)
                return
            if macro == "withDefaults":
                arguments = node.get("arguments")
                for child in arguments.children if arguments else ():
                    if child.kind == "call_expression":
                        walk(child, prefix, True)
                unknown.append("vue_defaults")
                return
        if kind == "assignment_expression":
            left, right = node.get("left"), node.get("right")
            target = _tokens(left)
            if right and (target.startswith("exports.") or target.startswith("module.exports")):
                if target == "module.exports" and right.kind == "object":
                    for child in right.children:
                        if child.kind == "pair":
                            key, value = _name(child.get("key")), child.get("value")
                            if key and value:
                                walk(value, prefix, True, False, key)
                        else:
                            walk(child, prefix, True)
                else:
                    exported_name = target.rsplit(".", 1)[-1] if target != "module.exports" else "default"
                    if right.kind == "identifier":
                        add(
                            node,
                            prefix + exported_name,
                            "export",
                            binding="local::" + str(right.text),
                            exported=True,
                        )
                    elif right.kind in functions | classes:
                        walk(right, prefix, True, False, exported_name)
                    else:
                        unknown.append("dynamic_export")
            return
        if kind in {"internal_module", "module", "mod_item"}:
            body = node.get("body")
            if name and body:
                for child in body.children:
                    walk(child, prefix + name + ".", exported, False)
            return
        if kind in {"decorator", "macro_invocation", "macro_definition", "attribute_item"}:
            unknown.append(
                {
                    "decorator": "decorator_semantics",
                    "macro_invocation": "macro_semantics",
                    "macro_definition": "macro_semantics",
                    "attribute_item": "attribute_semantics",
                }[kind]
            )
            return
        if kind in {"statement_block", "block"}:
            return
        for child in node.children:
            walk(child, prefix, exported, in_class, context=context)

    walk(root)
    return _group_interfaces(tuple(items), unknown), tuple(unknown)


class _VueScripts(HTMLParser):
    def __init__(self, source: str):
        super().__init__(convert_charrefs=False)
        self.source = source
        self.scripts: list[tuple[str, str, int]] = []
        self.active: tuple[int, str, int] | None = None
        self.unknown = _Notes()
        self.section: str | None = None
        self.section_depth = 0

    def source_offset(self) -> int:
        line, column = self.getpos()
        return sum(len(s) for s in self.source.splitlines(keepends=True)[: line - 1]) + column

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.section is not None:
            if tag == self.section:
                self.section_depth += 1
            return
        self.section = tag
        self.section_depth = 1
        if tag == "script":
            attributes = dict(attrs)
            language = attributes.get("lang") or "js"
            if "src" in attributes or language not in {"ts", "tsx", "js", "jsx"}:
                self.unknown.append("vue_script_not_supported")
            else:
                start_tag = self.get_starttag_text()
                if start_tag is None:
                    self.unknown.append("syntax_error")
                    return
                start = self.source_offset() + len(start_tag)
                self.active = (start, language, self.source[:start].count("\n"))

    def handle_endtag(self, tag: str) -> None:
        if tag != self.section:
            return
        self.section_depth -= 1
        if self.section_depth:
            return
        if tag == "script" and self.active:
            start, language, line = self.active
            self.scripts.append((self.source[start : self.source_offset()], language, line))
            self.active = None
        self.section = None


def _extract(
    path: str,
    source: str,
    parser: _SingleParser,
    python_tree: ast.Module | None = None,
) -> tuple[tuple[Interface, ...], tuple[_Issue, ...]]:
    suffix = PurePosixPath(path).suffix
    if suffix == ".py":
        return _python(path, source, python_tree)
    languages = {
        ".ts": "typescript",
        ".tsx": "tsx",
        ".js": "javascript",
        ".jsx": "javascript",
        ".mjs": "javascript",
        ".cjs": "javascript",
        ".mts": "typescript",
        ".cts": "typescript",
        ".rs": "rust",
    }
    if suffix == ".vue":
        vue = _VueScripts(source)
        vue.feed(source)
        vue.close()
        if vue.active or vue.section is not None:
            vue.unknown.append("syntax_error")
        items: list[Interface] = []
        for script, language, offset in vue.scripts:
            root = parser(
                {"ts": "typescript", "tsx": "tsx", "js": "javascript", "jsx": "javascript"}[language],
                script.encode(),
            )
            found, reasons = _syntax(path, root, False, language in {"ts", "tsx"})
            items.extend(item.model_copy(update={"line": item.line + offset}) for item in found)
            vue.unknown.extend(reasons)
        grouped = _group_interfaces(tuple(items), vue.unknown)
        return grouped, tuple(vue.unknown)
    if suffix not in languages:
        return (), (_Issue(code="language_not_supported"),)
    return _syntax(
        path,
        parser(languages[suffix], source.encode()),
        suffix == ".rs",
        languages[suffix] in {"typescript", "tsx"},
    )


def _reasons(old: Interface, new: Interface) -> tuple[str, ...]:
    reasons: list[str] = []
    if old.kind != new.kind:
        reasons.append("kind_changed")
    if old.shape != new.shape:
        reasons.append("signature_changed")
    if old.overloads != new.overloads:
        reasons.append("overload_changed")
    if old.exported != new.exported:
        reasons.append("export_changed")

    def key(parameter: Parameter, index: int) -> str:
        if parameter.kind in {"args", "kwargs"}:
            return "$" + parameter.kind
        return (
            f"#{index}"
            if parameter.kind == "positional_only" or not old.keyword_arguments or parameter.name is None
            else parameter.name
        )

    before = {key(p, i): p for i, p in enumerate(old.parameters)}
    after = {key(p, i): p for i, p in enumerate(new.parameters)}
    removed = before.keys() - after.keys()
    added = after.keys() - before.keys()
    if removed:
        reasons.append("parameter_removed")
    if removed and added:
        reasons.append("parameter_renamed")
    if any(p.required and (name not in before or not before[name].required) for name, p in after.items()):
        reasons.append("required_parameter_added")
    shared = before.keys() & after.keys()
    if [n for n in before if n in shared and before[n].kind.startswith("positional")] != [
        n for n in after if n in shared and after[n].kind.startswith("positional")
    ]:
        reasons.append("parameter_reordered")
    old_order = [p.name for p in old.parameters if p.kind.startswith("positional")]
    new_order = [p.name for p in new.parameters if p.kind.startswith("positional")]
    if old_order != new_order and set(old_order) == set(new_order):
        reasons.append("parameter_reordered")
    elif old.keyword_arguments and any(
        n in new_order and new_order.index(n) != i for i, n in enumerate(old_order)
    ):
        reasons.append("parameter_reordered")
    if any(before[n].kind != after[n].kind for n in shared):
        reasons.append("parameter_kind_changed")
    if any(before[n].annotation != after[n].annotation for n in shared):
        reasons.append("annotation_changed")
    return tuple(dict.fromkeys(reasons))


class _Files(dict[str, str]):
    @cached_property
    def by_suffix(self) -> dict[str, tuple[str, ...]]:
        found: dict[str, list[str]] = {}
        for path in self:
            offset = path.find("/")
            while offset >= 0:
                found.setdefault(path[offset + 1 :], []).append(path)
                offset = path.find("/", offset + 1)
        return {suffix: tuple(paths) for suffix, paths in found.items()}


def _target(binding: str, origin: str, files: _Files) -> tuple[str, str] | None:
    module, _, symbol = binding.rpartition("::")
    if module == "local":
        return origin, symbol
    language, _, module = module.partition(":")
    base = PurePosixPath(origin).parent
    if language == "py":
        level = len(module) - len(module.lstrip("."))
        if level:
            for _ in range(level - 1):
                base = base.parent
            module = module[level:].replace(".", "/")
        else:
            base = PurePosixPath(".")
            module = module.replace(".", "/")
        stem = str(base / module)
        candidates = (stem + ".py", stem + "/__init__.py")
    elif language == "js":
        if not module.startswith("."):
            return None
        parts = list(base.parts)
        for part in module.split("/"):
            if part == "..":
                if not parts:
                    return None
                parts.pop()
            elif part not in {"", "."}:
                parts.append(part)
        stem = "/".join(parts)
        suffixes = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs", ".vue")
        if PurePosixPath(stem).suffix in suffixes:
            candidates = (stem,)
            if stem.endswith(".js") and stem not in files:
                candidates += (stem[:-3] + ".ts", stem[:-3] + ".tsx")
        else:
            candidates = tuple(stem + suffix for suffix in suffixes) + tuple(
                stem + "/index" + suffix for suffix in suffixes
            )
    elif language == "rs":
        segments = module.split("::")
        if segments and segments[0] == "crate":
            roots = [
                parent
                for parent in (base, *base.parents)
                if str(parent / "lib.rs") in files or str(parent / "main.rs") in files
            ]
            if not roots:
                return None
            base, segments = roots[0], segments[1:]
        elif segments and segments[0] == "self":
            segments = segments[1:]
        while segments and segments[0] == "super":
            base, segments = base.parent, segments[1:]
        stem = str(base.joinpath(*segments))
        candidates = (stem + ".rs", stem + "/mod.rs")
    else:
        return None
    found = tuple(p for p in candidates if p in files)
    if not found and language == "py" and not binding.startswith("py:."):
        found = tuple(path for p in candidates for path in files.by_suffix.get(p, ()))
    return (found[0], symbol) if len(found) == 1 else None


def compare_interfaces(
    before: Mapping[str, str], after: Mapping[str, str], *, syntax_parser: SyntaxParser | None = None
) -> InterfaceDelta:
    """So hai cây nội dung bất biến; không đọc Git, tra map hoặc chạy mã nguồn.

    Rename chỉ ghi khi ứng viên có cùng cấu trúc duy nhất; tên cũ vẫn nằm trong
    changes để không bỏ sót nơi dùng. Re-export chỉ nối theo đường dẫn tĩnh.
    """
    return _compare(_Files(before), _Files(after), syntax_parser)


def _compare(before: _Files, after: _Files, syntax_parser: SyntaxParser | None) -> InterfaceDelta:
    unchecked: list[Unchecked] = []
    changed_paths = tuple(
        path for path in sorted(before.keys() | after.keys()) if before.get(path) != after.get(path)
    )
    caches: tuple[dict[str, tuple[Interface, ...]], dict[str, tuple[Interface, ...]]] = ({}, {})
    issues: tuple[dict[str, tuple[_Issue, ...]], dict[str, tuple[_Issue, ...]]] = ({}, {})
    content: dict[tuple[str, str], tuple[tuple[Interface, ...], tuple[_Issue, ...]]] = {}
    syntax: dict[tuple[str, bytes], SyntaxNode | None] = {}
    relevant: dict[str, set[str]] = {}
    python_trees: dict[str, ast.Module] = {}

    def single(language: str, source: bytes) -> SyntaxNode:
        result = syntax.get((language, source))
        if result is None:
            raise ImportError("parser_unavailable")
        return result

    def prepare(paths: Sequence[str]) -> None:
        pending: dict[tuple[str, bytes], None] = {}

        def collect(language: str, source: bytes) -> SyntaxNode:
            if (language, source) not in syntax:
                pending[language, source] = None
            return SyntaxNode(kind="program", text=None, line=1)

        for path in paths:
            for tree in (before, after):
                if path not in tree or PurePosixPath(path).suffix == ".py":
                    continue
                try:
                    _extract(path, tree[path], collect)
                except Exception:
                    pass
        if not pending:
            return
        keys = tuple(pending)
        values: Sequence[SyntaxNode | None] = (None,) * len(keys)
        if syntax_parser is not None:
            try:
                values = syntax_parser(keys)
                if len(values) != len(keys):
                    values = (None,) * len(keys)
            except Exception:
                for path in paths:
                    issues[0][path] = issues[1][path] = (_Issue(code="parser_error"),)
        syntax.update(zip(keys, values, strict=True))

    def note(path: str, code: str, name: str | None = None) -> None:
        if name is not None and code.startswith("export_target"):
            left = next((i for i in caches[0].get(path, ()) if i.name == name), None)
            right = next((i for i in caches[1].get(path, ()) if i.name == name), None)
            if left and right and left.binding == right.binding and name not in relevant.get(path, set()):
                return
        reason = Unchecked(path=path, code=code, name=name)
        if reason not in unchecked:
            unchecked.append(reason)

    def extract(path: str, tree: _Files, cache: dict[str, tuple[Interface, ...]]) -> tuple[Interface, ...]:
        if path in cache:
            return cache[path]
        index = 0 if tree is before else 1
        if path not in tree:
            cache[path] = ()
            issues[index][path] = ()
            return ()
        suffix = PurePosixPath(path).suffix
        key = suffix + (":init" if PurePosixPath(path).name == "__init__.py" else ""), tree[path]
        if key not in content:
            prepare((path,))
            try:
                python_tree = None
                if suffix == ".py":
                    if tree[path] not in python_trees:
                        python_trees[tree[path]] = ast.parse(tree[path], type_comments=True)
                    python_tree = python_trees[tree[path]]
                items, codes = _extract(path, tree[path], single, python_tree)
            except SyntaxError:
                items, codes = (), (_Issue(code="syntax_error"),)
            except ImportError:
                items, codes = (), (_Issue(code="parser_unavailable"),)
            except Exception:
                items, codes = (), (_Issue(code="parser_error"),)
            content[key] = items, codes
        items, codes = content[key]
        items = tuple(i if i.path == path else i.model_copy(update={"path": path}) for i in items)
        cache[path] = items
        issues[index].setdefault(path, codes)
        return items

    def changed_symbols(path: str) -> set[str]:
        left = {i.name: i for i in caches[0].get(path, ())}
        right = {i.name: i for i in caches[1].get(path, ())}
        return (left.keys() ^ right.keys()) | {
            name for name in left.keys() & right.keys() if _reasons(left[name], right[name])
        }

    prepare(changed_paths)
    for path in changed_paths:
        extract(path, before, caches[0])
        extract(path, after, caches[1])
        relevant[path] = changed_symbols(path)

    # Chỉ dò văn bản re-export tới module và tên đang đổi, rồi mới phân tích.
    frontier = {p: names for p, names in relevant.items() if names}
    export_edges: dict[str, list[tuple[str, str]]] = {}
    for path in before.keys() | after.keys():
        if path in changed_paths:
            continue
        texts = (before.get(path, ""), after.get(path, ""))
        edges: list[tuple[str, str]] = []
        for text in set(texts):
            suffix = PurePosixPath(path).suffix
            if suffix == ".py":
                matches = re.findall(r"from\s+([.\w]+)\s+import\s+(\([^)]*\)|[^\n]+)", text)
                edges.extend(("py:" + module, names) for module, names in matches)
            elif (
                suffix in {".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs", ".vue"}
                and "export" in text
            ):
                matches = re.findall(
                    r"(?:export|import)\s+(?:type\s+)?(\{[^}]*\}|\*)\s+from\s*['\"]([^'\"]+)['\"]", text
                )
                edges.extend(("js:" + module, names) for names, module in matches)
            elif suffix == ".rs":
                for declaration in re.findall(r"pub\s+use\s+([^;]+);", text):
                    module, _, names = declaration.rpartition("::")
                    edges.append(("rs:" + module, names))
        if edges:
            export_edges[path] = edges
    while frontier:
        frontier_names = set().union(*frontier.values())
        selected = []
        for path, edges in export_edges.items():
            if path in caches[0]:
                continue
            for module, names in edges:
                if "*" not in names and not (set(re.findall(r"[\w$]+", names)) & frontier_names):
                    continue
                target = _target(module + "::*", path, before) or _target(module + "::*", path, after)
                if (
                    target
                    and target[0] in frontier
                    and ("*" in names or set(re.findall(r"[\w$]+", names)) & frontier[target[0]])
                ):
                    selected.append(path)
                    break
        if not selected:
            break
        prepare(selected)
        previous = frontier
        frontier = {}
        for path in selected:
            left = extract(path, before, caches[0])
            right = extract(path, after, caches[1])
            symbols: set[str] = set()
            for item in (*left, *right):
                if not item.binding:
                    continue
                target = _target(item.binding, path, before) or _target(item.binding, path, after)
                if (
                    target
                    and target[0] in previous
                    and (target[1] == "*" or target[1] in previous[target[0]])
                ):
                    symbols.add(item.name)
                    if target[1] == "*":
                        symbols.update(previous[target[0]])
            while True:
                aliases = {
                    i.name
                    for i in (*left, *right)
                    if i.binding and i.binding.startswith("local::") and i.binding[7:] in symbols
                }
                if aliases <= symbols:
                    break
                symbols.update(aliases)
            relevant[path] = symbols
            frontier[path] = symbols

    def resolve(tree: _Files, cache: dict[str, tuple[Interface, ...]]) -> dict[tuple[str, str], Interface]:
        resolved: dict[tuple[str, str], Interface] = {}
        expanded: set[str] = set()

        def expand(path: str, stack: tuple[str, ...] = ()) -> None:
            if path in expanded:
                return
            if path in stack or len(stack) >= 64:
                note(path, "export_resolution_cycle")
                return
            result: list[Interface] = []
            for item in extract(path, tree, cache):
                if path not in changed_paths and item.name not in relevant.get(path, set()):
                    result.append(item)
                    continue
                if not item.binding or not item.binding.endswith("::*"):
                    result.append(item)
                    continue
                target = _target(item.binding, path, tree)
                if target is None:
                    note(path, "export_target_unavailable", item.name)
                    continue
                expand(target[0], stack + (path,))
                for candidate in cache.get(target[0], ()):
                    if (
                        candidate.exported
                        and "." not in candidate.name
                        and candidate.name not in {"default", "*"}
                    ):
                        result.append(
                            item.model_copy(
                                update={
                                    "name": item.name[:-1] + candidate.name,
                                    "binding": item.binding[:-1] + candidate.name,
                                    "identity": None,
                                }
                            )
                        )
            codes = _Notes()
            cache[path] = _group_interfaces(tuple(result), codes)
            for code in codes:
                note(path, code.code, code.name)
            expanded.add(path)

        for path in tuple(cache):
            expand(path)

        def one(item: Interface, stack: tuple[tuple[str, str], ...] = ()) -> Interface:
            key = item.path, item.name
            if key in resolved:
                return resolved[key]
            if not item.binding:
                resolved[key] = item
                return item
            if key in stack or len(stack) >= 64:
                note(item.path, "export_resolution_cycle", item.name)
                return item
            target = _target(item.binding, item.path, tree)
            if item.binding.startswith("rs:"):
                symbol = item.binding[3:].replace("::", ".")
                local = next(
                    (i for i in cache.get(item.path, ()) if i.name == symbol and i.binding != item.binding),
                    None,
                )
                if local:
                    target = item.path, local.name
            if target is None:
                note(item.path, "export_target_unavailable", item.name)
                resolved[key] = item
                return item
            candidates = extract(target[0], tree, cache)
            candidate = next((i for i in candidates if i.name == target[1]), None)
            if candidate is None:
                note(item.path, "export_target_missing", item.name)
                resolved[key] = item
                return item
            referenced = one(candidate, stack + (key,))
            result = item.model_copy(
                update={
                    "parameters": referenced.parameters,
                    "kind": referenced.kind,
                    "shape": _hash((item.binding, referenced.shape)),
                    "keyword_arguments": referenced.keyword_arguments,
                    "members": referenced.members,
                    "overloads": referenced.overloads,
                    "inferred_shape": referenced.inferred_shape,
                    "callable_known": referenced.callable_known,
                }
            )
            resolved[key] = result
            return result

        for path in tuple(cache):
            for item in cache[path]:
                if path not in changed_paths and item.name not in relevant.get(path, set()):
                    continue
                if item.binding and item.binding.startswith("js:") and not item.exported:
                    continue
                one(item)
        return resolved

    old, new = resolve(before, caches[0]), resolve(after, caches[1])
    for index in (0, 1):
        for path, codes in issues[index].items():
            other = issues[1 - index].get(path, ())
            for issue in codes:
                if path not in changed_paths and issue.name not in relevant.get(path, set()):
                    continue
                if issue.shape is not None and issue in other:
                    continue
                note(path, issue.code, issue.name)
    invalid = {
        r.path
        for r in unchecked
        if r.name is None
        and (
            r.code in {"parser_error", "parser_unavailable"}
            or r.code == "syntax_error"
            and r.path.endswith(".py")
        )
    }
    invalid_names = {(r.path, r.name) for r in unchecked if r.code == "syntax_error"}
    uncertain_files = {r.path for r in unchecked if r.name is None and r.code == "syntax_error"}
    changes: list[InterfaceChange] = []
    for key, item in sorted(old.items()):
        if item.path in invalid or (item.path, item.name) in invalid_names:
            continue
        replacement = new.get(key)
        if replacement is None and item.path in uncertain_files:
            continue
        if replacement is not None and item.inferred_shape != replacement.inferred_shape:
            note(item.path, "inferred_signature", item.name)
        reasons = ("removed",) if replacement is None else _reasons(item, replacement)
        if reasons:
            changes.append(InterfaceChange(before=item, after=replacement, reasons=reasons))
    removed = [i for key, i in old.items() if key not in new and i.identity is not None]
    added = [i for key, i in new.items() if key not in old and i.identity is not None]
    renames = []
    for item in removed:
        candidates = [i for i in added if i.kind == item.kind and i.identity == item.identity]
        if (
            len(candidates) == 1
            and sum(i.identity == item.identity and i.kind == item.kind for i in removed) == 1
        ):
            replacement = candidates[0]
            renames.append(
                InterfaceRename(
                    before=item,
                    after=replacement,
                    reason="renamed" if item.path == replacement.path else "moved",
                )
            )
    return InterfaceDelta(
        state="not_checked" if unchecked else "changed" if changes else "unchanged",
        changes=tuple(changes),
        not_checked=tuple(sorted(unchecked, key=lambda r: (r.path, r.code, r.name or ""))),
        renames=tuple(sorted(renames, key=lambda r: (r.before.path, r.before.name))),
    )


class ImpactQuery(Protocol):
    def __call__(
        self,
        repo: Path,
        data_dir: Path,
        /,
        repository: str,
        commit: str,
        questions: Sequence[tuple[QueryKind, str | None]],
        *,
        install: str,
        stop: Callable[[], bool] | None = None,
        deadline_s: float = 20.0,
    ) -> tuple[QueryResult, ...]: ...


class _ImpactDeadline(Exception):
    pass


_CODE_SUFFIXES = frozenset(
    (
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".mts",
        ".cts",
        ".rs",
        ".vue",
        ".go",
        ".java",
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".hpp",
        ".cs",
        ".rb",
        ".php",
        ".swift",
        ".kt",
        ".kts",
        ".scala",
        ".lua",
        ".ex",
        ".exs",
        ".erl",
        ".hs",
        ".pl",
        ".sql",
        ".sh",
        ".bash",
        ".zsh",
        ".fish",
        ".ps1",
        ".dart",
        ".zig",
        ".ml",
        ".mli",
        ".clj",
        ".cljs",
        ".r",
        ".jl",
        ".fs",
        ".fsx",
        ".groovy",
        ".mm",
        ".asm",
        ".s",
        ".sol",
        ".sv",
        ".vhd",
        ".vhdl",
        ".f90",
        ".nim",
        ".pyi",
    )
)
_Ref = tuple[str, str]


def _impact_tree(repo: Path, commit: str, remaining: Callable[[], float]) -> dict[str, str]:
    from aegisflow.context.source_tree import is_protected

    if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        raise ValueError("invalid_commit")

    def git(*args: str, data: bytes | None = None) -> bytes:
        return subprocess.run(
            (
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "core.attributesFile=/dev/null",
                "-c",
                "core.fsmonitor=false",
                "-C",
                str(repo),
                *args,
            ),
            input=data,
            env={
                "PATH": os.defpath,
                "LC_ALL": "C",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_ATTR_NOSYSTEM": "1",
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_NO_REPLACE_OBJECTS": "1",
                "GIT_TERMINAL_PROMPT": "0",
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=remaining(),
        ).stdout

    entries = []
    for entry in git("ls-tree", "-r", "-z", commit).split(b"\0"):
        remaining()
        if not entry:
            continue
        metadata, raw_path = entry.split(b"\t", 1)
        path = raw_path.decode()
        mode, kind, oid = metadata.decode().split()
        if (
            kind == "blob"
            and mode in {"100644", "100755"}
            and PurePosixPath(path).suffix in _CODE_SUFFIXES
            and not is_protected(path)
            and not any(
                p.startswith(".") or p in {"node_modules", "__pycache__", "vendor"}
                for p in PurePosixPath(path).parts
            )
        ):
            entries.append((path, oid))
    if len(entries) > 20000:
        raise ValueError("repository_limit")
    sizes = (
        git(
            "cat-file",
            "--batch-check=%(objectsize)",
            data=("\n".join(oid for _, oid in entries) + "\n").encode(),
        ).splitlines()
        if entries
        else []
    )
    if len(sizes) != len(entries):
        raise ValueError("tree_read_failed")
    readable = []
    tree = {}
    total = 0
    for (path, oid), size in zip(entries, sizes, strict=True):
        remaining()
        if size.endswith(b" missing"):
            tree[path] = "\0" + oid
            continue
        count = int(size)
        if count > 1024 * 1024 or total + count > 32 * 1024 * 1024:
            tree[path] = "\0" + oid
            continue
        total += count
        readable.append((path, oid))
    raw = (
        git("cat-file", "--batch", data=("\n".join(oid for _, oid in readable) + "\n").encode())
        if readable
        else b""
    )
    offset = 0
    for path, oid in readable:
        remaining()
        end = raw.index(b"\n", offset)
        header = raw[offset:end].split()
        if header[-1] == b"missing":
            tree[path] = "\0" + oid
            offset = end + 1
            continue
        size = int(header[-1])
        try:
            tree[path] = raw[end + 1 : end + 1 + size].decode()
        except UnicodeDecodeError:
            tree[path] = "\0" + oid
        offset = end + size + 2
    return tree


def _call_fit(
    change: InterfaceChange, count: int, keywords: tuple[str, ...], dynamic: bool, bound: bool = False
) -> tuple[str, str]:
    new = change.after
    if new is None:
        return "broken", "removed"
    if not new.callable_known:
        return "unknown", "constructor_not_checked" if new.kind == "class" else "decorator_not_checked"
    if new.kind == "type":
        return "unknown", "type_call_not_checked"
    if dynamic:
        return "unknown", "dynamic_arguments"
    signatures = new.overloads or (Signature(parameters=new.parameters),)
    outcomes = []
    for signature in signatures:
        params = signature.parameters
        if (
            new.kind == "method"
            and params
            and (params[0].name == "cls" or (bound and params[0].name == "self"))
        ):
            params = params[1:]
        positional = [p for p in params if p.kind in {"positional", "positional_only"}]
        has_args = any(p.kind == "args" for p in params)
        has_kwargs = any(p.kind == "kwargs" for p in params)
        code = None
        if count > len(positional) and not has_args:
            code = "too_many_arguments"
        filled = {p.name for p in positional[:count]}
        named = {p.name for p in params if p.kind in {"positional", "keyword_only"}}
        if any(k not in named for k in keywords) and not has_kwargs:
            code = code or "unexpected_keyword"
        if filled.intersection(keywords).intersection(named):
            code = code or "duplicate_argument"
        if any(
            p.required and p.kind not in {"args", "kwargs"} and p.name not in filled.union(keywords)
            for p in params
        ):
            code = code or "missing_argument"
        outcomes.append(code)
    if all(outcomes):
        return "broken", str(outcomes[0])
    if "parameter_reordered" in change.reasons and count:
        return "unknown", "positional_reordered"
    if any(
        r in change.reasons
        for r in ("signature_changed", "annotation_changed", "overload_changed", "kind_changed")
    ):
        return "unknown", "signature_semantics"
    return "checked", "call_fits"


class _PythonUses:
    def __init__(
        self,
        files: _Files,
        remaining: Callable[[], float],
        previous: _PythonUses | None = None,
    ):
        self.files, self.remaining = files, remaining
        self.previous = previous
        self.trees: dict[str, ast.Module | None] = {}

    def tree(self, path: str) -> ast.Module | None:
        self.remaining()
        if path not in self.trees:
            try:
                self.trees[path] = ast.parse(self.files[path])
            except (SyntaxError, KeyError):
                self.trees[path] = None
        return self.trees[path]

    def canonical(self, ref: _Ref, seen: tuple[_Ref, ...] = ()) -> _Ref:
        if ref in seen or len(seen) > 20:
            return ref
        path, name = ref
        root, dot, tail = name.partition(".")
        tree = self.tree(path)
        if tree:
            for node in tree.body:
                if isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        if (alias.asname or alias.name) == root:
                            target = _target(
                                f"py:{'.' * node.level}{node.module or ''}::{alias.name}", path, self.files
                            )
                            if target:
                                target = (target[0], target[1] + (dot + tail if dot else ""))
                                return self.canonical(target, seen + (ref,))
        return ref

    def uses(self, path: str) -> list[tuple[int, _Ref, int | None, tuple[str, ...], bool, bool]]:
        tree = self.tree(path)
        if tree is None:
            return []
        found = []
        resolver = self

        class Visitor(ast.NodeVisitor):
            def __init__(self):
                self.bindings: dict[str, _Ref | None] = {}
                self.prefix = ""
                self.class_name: str | None = None
                self.instances: set[str] = set()

            def ref(self, node: ast.AST) -> _Ref | None:
                if isinstance(node, ast.Name):
                    return self.bindings.get(node.id)
                if isinstance(node, ast.Attribute):
                    parent = self.ref(node.value)
                    if parent:
                        return resolver.canonical(
                            (parent[0], (parent[1] + "." if parent[1] else "") + node.attr)
                        )
                if isinstance(node, ast.Call):
                    parent = self.ref(node.func)
                    if parent:
                        module = resolver.tree(parent[0])
                        if module and any(
                            isinstance(n, ast.ClassDef) and n.name == parent[1] for n in module.body
                        ):
                            return parent
                return None

            def imports(self, nodes):
                for node in nodes:
                    if isinstance(node, ast.ImportFrom):
                        for alias in node.names:
                            target = _target(
                                f"py:{'.' * node.level}{node.module or ''}::{alias.name}",
                                path,
                                resolver.files,
                            )
                            self.bindings[alias.asname or alias.name] = (
                                resolver.canonical(target) if target else None
                            )
                    elif isinstance(node, ast.Import):
                        for alias in node.names:
                            module = alias.name if alias.asname else alias.name.split(".")[0]
                            target = _target(f"py:{module}::", path, resolver.files)
                            self.bindings[alias.asname or module] = target
                    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        self.bindings[node.name] = (path, self.prefix + node.name)

            def body(self, nodes):
                self.imports(nodes)
                for node in nodes:
                    self.visit(node)

            def visit_Module(self, node):
                previous = resolver.previous.tree(path) if resolver.previous else None
                if previous:
                    for declaration in previous.body:
                        if isinstance(declaration, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                            self.bindings[declaration.name] = (path, declaration.name)
                self.body(node.body)

            def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef):
                saved = self.bindings.copy(), self.prefix, self.instances.copy()
                for default in (*node.args.defaults, *node.args.kw_defaults):
                    if default:
                        self.visit(default)
                for child in ast.walk(node):
                    if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                        self.bindings[child.id] = None
                for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
                    self.bindings[arg.arg] = None
                    self.instances.discard(arg.arg)
                for arg in (node.args.vararg, node.args.kwarg):
                    if arg:
                        self.bindings[arg.arg] = None
                        self.instances.discard(arg.arg)
                if self.class_name and node.args.args and node.args.args[0].arg in {"self", "cls"}:
                    self.bindings[node.args.args[0].arg] = (path, self.class_name)
                    self.instances.add(node.args.args[0].arg)
                self.prefix += node.name + "."
                self.body(node.body)
                self.bindings, self.prefix, self.instances = saved

            def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef):
                self.visit_FunctionDef(node)

            def visit_ClassDef(self, node):
                saved = self.bindings.copy(), self.prefix, self.class_name
                self.class_name = self.prefix + node.name
                self.prefix = self.class_name + "."
                self.body(node.body)
                self.bindings, self.prefix, self.class_name = saved

            def visit_Assign(self, node):
                self.visit(node.value)
                ref = self.ref(node.value)
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self.bindings[target.id] = ref
                        self.instances.discard(target.id)
                        if isinstance(node.value, ast.Call) and ref:
                            self.instances.add(target.id)

            def visit_Call(self, node):
                resolver.remaining()
                target = self.ref(node.func)
                if target:
                    found.append(
                        (
                            node.lineno,
                            resolver.canonical(target),
                            len(node.args),
                            tuple(k.arg for k in node.keywords if k.arg is not None),
                            any(isinstance(a, ast.Starred) for a in node.args)
                            or any(k.arg is None for k in node.keywords),
                            isinstance(node.func, ast.Attribute)
                            and (
                                isinstance(node.func.value, ast.Call)
                                or isinstance(node.func.value, ast.Name)
                                and node.func.value.id in self.instances
                            ),
                        )
                    )
                self.generic_visit(node)

            def visit_Name(self, node):
                if isinstance(node.ctx, ast.Load):
                    ref = self.ref(node)
                    if ref:
                        found.append((node.lineno, resolver.canonical(ref), None, (), False, False))

        Visitor().visit(tree)
        call_keys = {(line, ref) for line, ref, count, *_ in found if count is not None}
        return [u for u in found if u[2] is not None or (u[0], u[1]) not in call_keys]


class _SyntaxUses:
    def __init__(
        self,
        files: _Files,
        parser: SyntaxParser | None,
        remaining: Callable[[], float],
        previous: _SyntaxUses | None = None,
    ):
        self.files, self.parser, self.remaining = files, parser, remaining
        self.previous = previous
        self.roots: dict[str, tuple[tuple[SyntaxNode, int], ...]] = {}
        self.exports: dict[str, tuple[Interface, ...]] = {}

    def prepare(self, paths: Sequence[str]) -> None:
        requests: dict[tuple[str, bytes], None] = {}
        sources: dict[str, list[tuple[tuple[str, bytes], int]]] = {}
        for path in paths:
            self.remaining()
            if path.endswith(".py") or path not in self.files or path in self.roots:
                continue
            records = []

            def collect(language: str, source: bytes, records=records) -> SyntaxNode:
                requests[language, source] = None
                records.append(((language, source), 0))
                return SyntaxNode(kind="program", text=None, line=1)

            _extract(path, self.files[path], collect)
            if path.endswith(".vue"):
                vue = _VueScripts(self.files[path])
                vue.feed(self.files[path])
                records = [
                    (
                        (
                            {"ts": "typescript", "tsx": "tsx", "js": "javascript", "jsx": "javascript"}[
                                language
                            ],
                            source.encode(),
                        ),
                        line,
                    )
                    for source, language, line in vue.scripts
                ]
            sources[path] = records
        values = self.parser(tuple(requests)) if requests and self.parser else (None,) * len(requests)
        self.remaining()
        parsed = dict(zip(requests, values, strict=True))
        for path, records in sources.items():
            self.roots[path] = tuple(
                (root, line) for key, line in records if (root := parsed.get(key)) is not None
            )

    def interfaces(self, path: str) -> tuple[Interface, ...]:
        if path not in self.exports:
            self.prepare((path,))
            items = []
            for root, _ in self.roots.get(path, ()):
                found, _ = _syntax(path, root, path.endswith(".rs"), path.endswith((".ts", ".tsx", ".vue")))
                items.extend(found)
            self.exports[path] = tuple(items)
        return self.exports[path]

    def canonical(self, ref: _Ref, seen: tuple[_Ref, ...] = ()) -> _Ref:
        if ref in seen or len(seen) > 20:
            return ref
        path, name = ref
        head, dot, tail = name.partition(".")
        for item in self.interfaces(path):
            if item.name in {name, head} and item.binding:
                target = _target(item.binding, path, self.files)
                if target:
                    if item.name == head and dot:
                        target = (target[0], target[1] + dot + tail)
                    return self.canonical(target, seen + (ref,))
        return ref

    def uses(self, path: str) -> list[tuple[int, _Ref, int | None, tuple[str, ...], bool, bool]]:
        self.prepare((path,))
        found = []
        for root, offset in self.roots.get(path, ()):
            bindings: dict[str, _Ref | None] = {}
            if self.previous:
                for item in self.previous.interfaces(path):
                    if not item.binding:
                        bindings[item.name] = (path, item.name)
            for item in self.interfaces(path):
                bindings[item.name] = self.canonical((path, item.name))

            def ref(node: SyntaxNode | None, scope: dict[str, _Ref | None]) -> _Ref | None:
                if node is None:
                    return None
                if node.kind in {"identifier", "type_identifier", "this", "self"}:
                    return scope.get(str(node.text))
                if node.kind in {"member_expression", "field_expression", "scoped_identifier"}:
                    parent = ref(node.get("object") or node.get("value") or node.get("path"), scope)
                    name = _name(node.get("property") or node.get("field") or node.get("name"))
                    if parent and name:
                        return self.canonical((parent[0], (parent[1] + "." if parent[1] else "") + name))
                if node.kind == "new_expression":
                    return ref(node.get("constructor"), scope)
                return None

            def imported(node: SyntaxNode, scope: dict[str, _Ref | None]) -> None:
                if node.kind == "import_statement":
                    module = _module_name(node.get("source"))
                    if module:
                        for clause in node.children:
                            if clause.kind != "import_clause":
                                continue
                            for child in clause.children:
                                if child.kind == "namespace_import":
                                    alias = next(
                                        (c.text for c in child.children if c.kind == "identifier"), None
                                    )
                                    target = _target("js:" + module + "::", path, self.files)
                                    if alias:
                                        scope[alias] = target
                if node.kind == "use_declaration":
                    argument = node.get("argument")
                    if argument:
                        text = _tokens(argument)
                        target_text, _, alias = text.partition("as")
                        module, _, symbol = target_text.rpartition("::")
                        target = _target("rs:" + module + "::" + symbol, path, self.files)
                        # crate::name trỏ trực tiếp tới lib.rs.
                        if module == "crate":
                            roots = [
                                str(p / "lib.rs")
                                for p in (PurePosixPath(path).parent, *PurePosixPath(path).parents)
                                if str(p / "lib.rs") in self.files
                            ]
                            target = (roots[0], symbol) if roots else target
                        scope[alias or symbol] = self.canonical(target) if target else None

            def walk(
                node: SyntaxNode, scope: dict[str, _Ref | None], class_name: str | None = None, offset=offset
            ) -> None:
                self.remaining()
                if node.kind in {
                    "comment",
                    "line_comment",
                    "block_comment",
                    "string",
                    "string_literal",
                    "template_string",
                    "import_statement",
                    "use_declaration",
                    "export_clause",
                }:
                    return
                if node.kind == "ERROR":
                    return
                if node.kind in {"program", "source_file", "statement_block", "block"}:
                    scope = scope.copy()
                    for child in node.children:
                        imported(child, scope)
                if node.kind in {"class_declaration", "class"}:
                    class_name = _name(node.get("name"))
                    scope = {**scope, "this": (path, class_name)} if class_name else scope
                if node.kind in {
                    "function_declaration",
                    "function_item",
                    "method_definition",
                    "arrow_function",
                    "function_expression",
                }:
                    scope = scope.copy()
                    params = node.get("parameters")
                    for p in _parameters(params, _Notes()):
                        if p.name:
                            scope[p.name] = (path, class_name) if p.name == "self" and class_name else None
                    for parameter in params.children if params else ():
                        name = _name(parameter.get("pattern") or parameter.get("name"))
                        annotation = parameter.get("type")
                        if name and annotation:
                            annotated = next(
                                (c for c in annotation.children if c.kind == "type_identifier"), None
                            )
                            if annotated:
                                scope[name] = ref(annotated, scope)
                if node.kind in {"variable_declarator", "let_declaration"}:
                    name = _name(node.get("name") or node.get("pattern"))
                    if name:
                        scope[name] = ref(node.get("value"), scope)
                if node.kind in {"member_expression", "field_expression"}:
                    parent = ref(node.get("object") or node.get("value"), scope)
                    member = _name(node.get("property") or node.get("field"))
                    if parent and member:
                        found.append((node.line + offset, parent, None, (member,), False, False))
                if node.kind in {"call_expression", "new_expression"}:
                    target = ref(node.get("function") or node.get("constructor"), scope)
                    arguments = node.get("arguments")
                    if target and arguments:
                        args = [a for a in arguments.children if a.kind not in {"(", ")", ",", "comment"}]
                        found.append(
                            (
                                node.line + offset,
                                target,
                                len(args),
                                (),
                                any(a.kind in {"spread_element", "remaining_field_pattern"} for a in args),
                                False,
                            )
                        )
                for child in node.children:
                    walk(child, scope, class_name)

            walk(root, bindings)
        return found


def related_scripts(
    scripts: tuple[CheckScript, ...], tests: tuple[str, ...], *, root: Path | None = None
) -> tuple[CheckScript, ...]:
    """Chỉ thêm đối số file cho đúng runner đã được cấu hình tin cậy."""
    result = []
    for script in scripts:
        argv = script.argv
        if argv[:3] == ("python", "-m", "pytest"):
            suffixes = (".py",)
        elif argv[:2] == ("node", "--test"):
            suffixes = (".js", ".mjs", ".cjs")
        elif "node_modules/vitest/vitest.mjs" in argv and "run" in argv:
            suffixes = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")
        else:
            continue
        paths = tuple(
            dict.fromkeys(
                p
                for p in tests
                if p.endswith(suffixes)
                and not p.startswith(("/", "-"))
                and not any(c in p for c in "\\\x00\r\n{}")
                and all(part not in {"", ".", ".."} for part in p.split("/"))
            )
        )[:100]
        if root is not None:
            paths = tuple(p for p in paths if (root / p).is_file())
        if paths:
            result.append(
                script.model_copy(
                    update={
                        "id": "related-" + script.id,
                        "suite": "related-" + script.suite,
                        "argv": (*argv, *paths),
                    }
                )
            )
    return tuple(result)


def _cycle_key(paths: tuple[str, ...]) -> tuple[str, ...]:
    if len(paths) > 1 and paths[0] == paths[-1]:
        paths = paths[:-1]
    count = len(paths)
    if not count:
        return ()
    first, second, offset = 0, 1, 0
    while first < count and second < count and offset < count:
        left, right = paths[(first + offset) % count], paths[(second + offset) % count]
        if left == right:
            offset += 1
        elif left > right:
            first += offset + 1
            if first == second:
                first += 1
            offset = 0
        else:
            second += offset + 1
            if first == second:
                second += 1
            offset = 0
    start = min(first, second)
    return paths[start:] + paths[:start]


def _imports_changed(
    before: _Files,
    after: _Files,
    remaining: Callable[[], float],
    old_python: _PythonUses,
    new_python: _PythonUses,
) -> bool:
    for path in before.keys() | after.keys():
        remaining()
        if before.get(path) == after.get(path):
            continue
        if path not in before or path not in after:
            return True
        if path.endswith(".py"):

            def imports(python, path=path):
                tree = python.tree(path)
                return (
                    tuple(ast.dump(n) for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)))
                    if tree
                    else None
                )

            old_imports, new_imports = imports(old_python), imports(new_python)
            if old_imports is None or new_imports is None or old_imports != new_imports:
                return True
        else:
            return True
    return False


def _api_snapshot(
    files: _Files,
    python: _PythonUses,
    remaining: Callable[[], float],
    hints: re.Pattern[str] | None,
    include_types: tuple[_Ref, ...] = (),
):
    routes: dict[tuple[str, str], set[tuple[str, str]]] = {}
    types: set[_Ref] = set()
    classes: dict[str, dict[str, str]] = {}
    incomplete = False
    route_pattern = re.compile(r"\.(get|post|put|patch|delete|head|options|api_route)\s*\(")
    for path, source in files.items():
        remaining()
        if (
            not path.endswith(".py")
            or "@" not in source
            or not route_pattern.search(source)
            or (hints is not None and not hints.search(source))
        ):
            continue
        tree = python.tree(path)
        if tree is None:
            continue
        prefixes = {}
        for node in tree.body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                prefix = next(
                    (
                        k.value.value
                        for k in node.value.keywords
                        if k.arg == "prefix"
                        and isinstance(k.value, ast.Constant)
                        and isinstance(k.value.value, str)
                    ),
                    "",
                )
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        prefixes[target.id] = prefix
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                    continue
                method = decorator.func.attr.upper()
                if method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "API_ROUTE"}:
                    continue
                if not decorator.args or not isinstance(decorator.args[0], ast.Constant):
                    incomplete = True
                    continue
                url = decorator.args[0].value
                if not isinstance(url, str) or not url.startswith("/"):
                    incomplete = True
                    continue
                router = decorator.func.value
                url = prefixes.get(router.id, "") + url if isinstance(router, ast.Name) else url
                methods = (method,)
                if method == "API_ROUTE":
                    value = next((k.value for k in decorator.keywords if k.arg == "methods"), None)
                    try:
                        methods = tuple(ast.literal_eval(value)) if value is not None else ("GET",)
                    except (ValueError, TypeError):
                        incomplete = True
                        methods = ()
                routes.setdefault((path, node.name), set()).update((url, m) for m in methods)
                annotations = [
                    a.annotation for a in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
                ]
                annotations += [node.returns]
                annotations += [k.value for k in decorator.keywords if k.arg == "response_model"]
                types.update(
                    python.canonical((path, n.id))
                    for a in annotations
                    if a is not None
                    for n in ast.walk(a)
                    if isinstance(n, ast.Name)
                )
    pending = list(types | set(include_types))
    while pending:
        remaining()
        path, name = pending.pop()
        key = path + "::" + name
        if key in classes:
            continue
        tree = python.tree(path)
        node = (
            next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name), None)
            if tree
            else None
        )
        if node is None:
            continue
        fields = {}
        for base in node.bases:
            if isinstance(base, (ast.Name, ast.Attribute)):
                pending.append(python.canonical((path, ast.unparse(base))))
        for field in node.body:
            if not isinstance(field, ast.AnnAssign) or not isinstance(field.target, ast.Name):
                continue
            wire_name = field.target.id
            if isinstance(field.value, ast.Call):
                alias = next(
                    (
                        k.value.value
                        for k in field.value.keywords
                        if k.arg in {"alias", "serialization_alias"}
                        and isinstance(k.value, ast.Constant)
                        and isinstance(k.value.value, str)
                    ),
                    None,
                )
                wire_name = alias or wire_name
            fields[wire_name] = ast.dump(field.annotation)
            for n in ast.walk(field.annotation):
                if isinstance(n, ast.Name):
                    pending.append(python.canonical((path, n.id)))
        classes[key] = fields
    return routes, classes, incomplete, types


def _web_impact(
    before: _Files,
    after: _Files,
    syntax: _SyntaxUses,
    remaining: Callable[[], float],
    note: Callable,
    reasons: set[str],
    delta: InterfaceDelta,
    old_python: _PythonUses,
    new_python: _PythonUses,
) -> bool:
    changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
    unsupported = any(
        not p.endswith(".py")
        and any(part in {"api", "backend", "server", "routes"} for part in PurePosixPath(p).parts)
        for p in changed
    )
    route_changed = False
    for path in changed:
        if not path.endswith(".py"):
            continue
        source = before.get(path, "") + after.get(path, "")
        if "@" not in source or not re.search(
            r"\.(get|post|put|patch|delete|head|options|api_route)\s*\(", source
        ):
            continue
        for python in (old_python, new_python):
            tree = python.tree(path)
            if tree and any(
                isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and any(
                    isinstance(d, ast.Call)
                    and isinstance(d.func, ast.Attribute)
                    and d.func.attr
                    in {"get", "post", "put", "patch", "delete", "head", "options", "api_route"}
                    for d in n.decorator_list
                )
                for n in ast.walk(tree)
            ):
                route_changed = True
                break
    names = {c.before.name.split(".")[0] for c in delta.changes if c.before.kind in {"class", "type"}}
    names.update(r.name.split(".")[0] for r in delta.not_checked if r.name is not None)
    if not route_changed and not names:
        if unsupported:
            reasons.add("front_end_not_checked")
        return not unsupported
    names.update(PurePosixPath(p).stem for p in changed if p.endswith(".py"))
    hints = (
        None
        if route_changed
        else re.compile(r"\b(?:" + "|".join(re.escape(n) for n in sorted(names)) + r")\b")
    )
    old_routes, old_classes, old_incomplete, old_types = _api_snapshot(before, old_python, remaining, hints)
    for path in old_python.trees:
        if before.get(path) == after.get(path):
            new_python.trees.setdefault(path, old_python.trees[path])
    current = _PythonUses(after, remaining)
    current.trees.update({p: tree for p, tree in new_python.trees.items() if p in after})
    new_routes, new_classes, new_incomplete, new_types = _api_snapshot(
        after,
        current,
        remaining,
        hints,
        tuple((key.rsplit("::", 1)[0], key.rsplit("::", 1)[1]) for key in old_classes),
    )
    unsupported |= old_incomplete or new_incomplete or old_types != new_types
    removed_routes = set().union(*(v for v in old_routes.values())) if old_routes else set()
    removed_routes -= set().union(*(v for v in new_routes.values())) if new_routes else set()
    replacements = {
        new: old_routes[key] & removed_routes
        for key, values in new_routes.items()
        if key in old_routes
        for new in values - old_routes[key]
    }
    fields = {
        key: (old, new_classes.get(key, {}))
        for key, old in old_classes.items()
        if old != new_classes.get(key, {})
    }
    if not removed_routes and not fields:
        if unsupported:
            reasons.add("front_end_not_checked")
        return not unsupported
    paths = tuple(
        p
        for p in after
        if not p.endswith((".py", ".rs"))
        and any(
            part.lower() in {"web", "frontend", "front-end", "client", "ui", "src", "apps"}
            for part in PurePosixPath(p).parts[:-1]
        )
    )
    syntax.prepare(paths)
    complete = bool(paths) and not unsupported
    confirmed_routes: set[tuple[str, str]] = set()
    confirmed_fields: set[str] = set()
    for path in paths:
        remaining()
        roots = syntax.roots.get(path, ())
        if not roots or any(root.error or root.failure for root, _ in roots):
            complete = False
            continue
        for root, offset in roots:
            call_method: list[str | None] = [None]

            def walk(
                node: SyntaxNode,
                parent: SyntaxNode | None = None,
                *,
                path=path,
                offset=offset,
                call_method=call_method,
            ):
                nonlocal complete
                remaining()
                if node.kind in {"comment", "line_comment", "block_comment"}:
                    return
                if node.kind == "string":
                    url = _module_name(node)
                    for route, method in removed_routes | replacements.keys():
                        if url != route:
                            continue
                        # Chuỗi riêng chỉ là gợi ý; lời gọi mới xác nhận phương thức.
                        actual_method = None
                        if parent and parent.kind == "arguments":
                            actual_method = call_method[0]
                        state = "broken" if actual_method == method else "unknown"
                        if (route, method) in replacements and actual_method == method:
                            state = "fixed" if before.get(path) != after.get(path) else "checked"
                            confirmed_routes.update(replacements[route, method])
                        note(
                            path,
                            node.line + offset,
                            "api_route",
                            state,
                            "api_route_changed"
                            if state == "broken"
                            else "api_route_updated"
                            if state in {"fixed", "checked"}
                            else "api_method_unknown",
                        )
                        confirmed_routes.add((route, method))
                        if state == "unknown":
                            complete = False
                    return
                previous = call_method[0]
                if node.kind == "call_expression":
                    fn = node.get("function")
                    name = _tokens(fn)
                    if name == "fetch":
                        call_method[0] = "GET"
                        arguments = node.get("arguments")
                        for arg in arguments.children if arguments else ():
                            if arg.kind == "object":
                                for pair in arg.children:
                                    if _tokens(pair.get("key")) == "method":
                                        value = _module_name(pair.get("value"))
                                        call_method[0] = value.upper() if value else None
                                    elif pair.kind == "spread_element":
                                        call_method[0] = None
                    else:
                        call_method[0] = None
                for child in node.children:
                    walk(child, node)
                call_method[0] = previous

            walk(root)
        for line, ref, count, members, *_ in syntax.uses(path):
            if count is not None or not members:
                continue
            for key, (old, new) in fields.items():
                name = key.rsplit("::", 1)[1]
                member = members[0]
                if ref[1] != name or member not in old or old.get(member) == new.get(member):
                    continue
                declared = next((i for i in syntax.interfaces(ref[0]) if i.name == name), None)
                if declared is None or not any(m.name == member for m in declared.members):
                    continue
                state = (
                    "broken" if member not in new else "unknown" if old[member] != new[member] else "checked"
                )
                note(
                    path,
                    line,
                    name + "." + member,
                    state,
                    "api_field_removed"
                    if state == "broken"
                    else "api_field_semantics"
                    if state == "unknown"
                    else "api_field_fits",
                )
                confirmed_fields.add(key)
                if state == "unknown":
                    complete = False
    if removed_routes - confirmed_routes or fields.keys() - confirmed_fields:
        complete = False
    if not complete:
        reasons.add("front_end_not_checked")
    return complete


def _python_import_cycles(
    before: _Files, after: _Files, remaining: Callable[[], float]
) -> tuple[set[tuple[str, ...]], bool]:
    found: set[tuple[str, ...]] = set()
    try:
        complete = _scan_python_import_cycles(before, after, remaining, found)
    except Exception:
        complete = False
    return found, complete


def _scan_python_import_cycles(
    before: _Files, after: _Files, remaining: Callable[[], float], found: set[tuple[str, ...]]
) -> bool:
    parsed: dict[str, tuple[str, ...] | None] = {}

    same_paths = {p for p in before if p.endswith(".py")} == {p for p in after if p.endswith(".py")}
    previous_edges: dict[str, set[str]] = {}
    previous_invalid: set[str] = set()

    def graph(files: _Files) -> tuple[dict[str, set[str]], set[str]]:
        edges: dict[str, set[str]] = {p: set() for p in files if p.endswith(".py")}
        invalid: set[str] = set()
        targets: dict[tuple[str, str], tuple[str, str] | None] = {}
        for path in edges:
            remaining()
            if files is after and same_paths and before[path] == after[path]:
                edges[path] = previous_edges[path]
                if path in previous_invalid:
                    invalid.add(path)
                continue
            source = files[path]
            if source not in parsed:
                try:
                    tree = ast.parse(source)
                except (SyntaxError, ValueError, RecursionError):
                    parsed[source] = None
                else:
                    modules: list[str] = []
                    nodes: list[ast.AST] = list(tree.body)
                    while nodes:
                        node = nodes.pop()
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                            continue
                        if isinstance(node, ast.If) and (
                            isinstance(node.test, ast.Name)
                            and node.test.id == "TYPE_CHECKING"
                            or isinstance(node.test, ast.Attribute)
                            and isinstance(node.test.value, ast.Name)
                            and node.test.value.id == "typing"
                            and node.test.attr == "TYPE_CHECKING"
                        ):
                            nodes.extend(node.orelse)
                            continue
                        nodes.extend(
                            child
                            for child in ast.iter_child_nodes(node)
                            if isinstance(child, (ast.stmt, ast.ExceptHandler, ast.match_case))
                        )
                        if isinstance(node, ast.Import):
                            modules.extend(alias.name for alias in node.names)
                        elif isinstance(node, ast.ImportFrom):
                            prefix = "." * node.level + (node.module or "")
                            if node.module:
                                modules.append(prefix)
                            modules.extend(
                                prefix + ("." if node.module else "") + alias.name
                                for alias in node.names
                                if alias.name != "*"
                            )
                    parsed[source] = tuple(modules)
                    del tree
            imports = parsed[source]
            if imports is None:
                invalid.add(path)
                continue
            for module in imports:
                level = len(module) - len(module.lstrip("."))
                if level > len(PurePosixPath(path).parent.parts):
                    continue
                key = (module, str(PurePosixPath(path).parent) if level else "")
                if key not in targets:
                    targets[key] = _target("py:" + module + "::", path, files)
                target = targets[key]
                if target and target[0] in edges:
                    edges[path].add(target[0])
        return edges, invalid

    old, old_invalid = graph(before)
    previous_edges = old
    previous_invalid = old_invalid
    new, new_invalid = graph(after)
    invalid = old_invalid | new_invalid
    if all(new[path] <= old.get(path, set()) for path in new if path not in invalid):
        return not invalid
    # Chỉ tìm đường trong cùng thành phần liên thông mạnh.
    reverse: dict[str, set[str]] = {path: set() for path in new if path not in invalid}
    for source, targets in new.items():
        if source in invalid:
            continue
        for target in targets:
            if target in reverse:
                reverse[target].add(source)
    ordered = {path: tuple(sorted(new[path])) for path in reverse}
    order: list[str] = []
    visited: set[str] = set()
    for start in sorted(reverse):
        if start in visited:
            continue
        visited.add(start)
        stack: list[tuple[str, Iterator[str]]] = [(start, iter(ordered[start]))]
        while stack:
            remaining()
            node, children = stack[-1]
            target = next(children, None)
            if target is None:
                order.append(node)
                stack.pop()
            elif target in reverse and target not in visited:
                visited.add(target)
                stack.append((target, iter(ordered[target])))
    component: dict[str, int] = {}
    for start in reversed(order):
        if start in component:
            continue
        number = len(component)
        component[start] = number
        pending = [start]
        while pending:
            remaining()
            node = pending.pop()
            for target in reverse[node]:
                if target not in component:
                    component[target] = number
                    pending.append(target)
    members: dict[int, list[str]] = {}
    for node, number in component.items():
        members.setdefault(number, []).append(node)
    functional = {
        number
        for number, nodes in members.items()
        if all(sum(component.get(target) == number for target in new[node]) == 1 for node in nodes)
    }
    # Dừng an toàn nếu không thể hoàn tất trong số bước tuyến tính.
    work_left = 100 * (len(new) + sum(map(len, new.values())))
    groups: dict[str, list[str]] = {}
    for source in sorted(new):
        if source in invalid:
            continue
        for target in sorted(new[source] - old.get(source, set())):
            remaining()
            if target not in invalid and component[source] == component[target]:
                groups.setdefault(target, []).append(source)
    handled: set[int] = set()
    for target in sorted(groups, key=lambda path: (component[path] not in functional, path)):
        number = component[target]
        if number in functional:
            if number in handled:
                continue
            handled.add(number)
            route = [target]
            node = next(neighbor for neighbor in new[target] if component.get(neighbor) == number)
            while node != target:
                remaining()
                work_left -= 1
                if work_left < 0:
                    return False
                route.append(node)
                node = next(neighbor for neighbor in new[node] if component.get(neighbor) == number)
            found.add(_cycle_key(tuple(route)))
            if len(found) >= 100:
                return False
            continue
        queue = deque([target])
        parent: dict[str, str | None] = {target: None}
        pending = set(groups[target]) - {target}
        while queue and pending:
            remaining()
            node = queue.popleft()
            work_left -= len(new[node]) + 1
            if work_left < 0:
                return False
            for neighbor in ordered[node]:
                if neighbor not in parent and component.get(neighbor) == number:
                    parent[neighbor] = node
                    pending.discard(neighbor)
                    queue.append(neighbor)
        for source in groups[target]:
            remaining()
            if source not in parent:
                continue
            route = [source]
            while route[-1] != target:
                work_left -= 1
                if work_left < 0:
                    return False
                previous = parent[route[-1]]
                assert previous is not None
                route.append(previous)
            found.add(_cycle_key((source, *reversed(route[1:]))))
            if len(found) >= 100:
                return False
    return not invalid


def compare_import_cycles(
    repo: Path,
    data_dir: Path,
    repository: str,
    before_commit: str,
    after_commit: str,
    *,
    install: str,
    ask: ImpactQuery | None,
    remaining: Callable[[], float],
    stop: Callable[[], bool] | None = None,
) -> tuple[tuple[tuple[str, ...], ...], bool]:
    from aegisflow.context.projection import mask_secrets
    from aegisflow.runtime.code_graph import graph_access

    found: set[tuple[str, ...]] = set()
    map_complete = False
    if ask is not None:
        try:
            cycles = []
            with graph_access(data_dir, wait=False):
                for commit in (before_commit, after_commit):
                    seconds = remaining()
                    deadline = time.monotonic() + seconds
                    answers = ask(
                        repo,
                        data_dir,
                        repository,
                        commit,
                        (("cycles", None),),
                        install=install,
                        stop=lambda end=deadline: time.monotonic() >= end or (stop is not None and stop()),
                        deadline_s=seconds,
                    )
                    remaining()
                    if (
                        len(answers) != 1
                        or answers[0].state not in {"found", "none_found"}
                        or answers[0].truncated
                        or answers[0].incomplete
                    ):
                        break
                    cycles.append({_cycle_key(i.paths) for i in answers[0].items if i.paths})
            if len(cycles) == 2:
                found.update(cycles[1] - cycles[0])
                map_complete = True
        except Exception:
            pass
    complete = False
    try:
        before = _Files(_impact_tree(repo, before_commit, remaining))
        after = _Files(_impact_tree(repo, after_commit, remaining))
        python, complete = _python_import_cycles(before, after, remaining)
        found.update(python)
        if not map_complete and any(
            not p.endswith(".py") for p in before.keys() | after.keys() if before.get(p) != after.get(p)
        ):
            complete = False
    except Exception:
        complete = False
    masked = sorted(
        {_cycle_key(tuple(mask_secrets(path.encode()).decode() for path in cycle)) for cycle in found}
    )
    if len(masked) > 100:
        complete = False
    return tuple(masked[:100]), complete


def check_impact(
    repo: Path,
    data_dir: Path,
    repository: str,
    before_commit: str,
    after_commit: str,
    *,
    install: str,
    allowed_files: tuple[str, ...],
    ask: ImpactQuery | None = None,
    syntax_parser: SyntaxParser | None = None,
    stop: Callable[[], bool] | None = None,
    deadline_s: float = 60.0,
    defer_cycles: bool = False,
) -> ImpactResult:
    """Chỉ đọc hai commit; quyền sửa và vòng retry vẫn do bộ điều phối quyết định."""
    from aegisflow.context.globs import matches
    from aegisflow.context.projection import mask_secrets

    deadline = time.monotonic() + min(60.0, deadline_s)
    places: list[ImpactPlace] = []
    reasons: set[str] = set()
    mode: Literal["map", "without_map"] = "without_map"
    not_checked = 0
    completed = False
    fatal_query_error = False
    tests: set[str] = set()
    new_cycles: tuple[tuple[str, ...], ...] = ()

    def remaining() -> float:
        value = deadline - time.monotonic()
        if value <= 0 or (stop is not None and stop()):
            raise _ImpactDeadline
        return value

    def note(path: str, line: int, name: str, state: str, reason: str) -> None:
        state = state if state in {"fixed", "checked", "broken"} else "unknown"
        action = (
            ("repair" if any(matches(path, p) for p in allowed_files) else "ask_owner")
            if state == "broken"
            else None
        )
        clean_path, clean_name = (mask_secrets(v.encode()).decode() for v in (path, name))
        place = ImpactPlace(
            path=clean_path,
            line=line,
            name=clean_name,
            state=cast(Literal["fixed", "checked", "broken", "unknown"], state),
            reason=reason,
            action=action,
        )
        if place not in places:
            places.append(place)

    try:
        remaining()
        before = _Files(_impact_tree(repo, before_commit, remaining))
        after = _Files(_impact_tree(repo, after_commit, remaining))
        syntax_cache: dict[tuple[str, bytes], SyntaxNode | None] = {}

        def cached_parser(sources: Sequence[tuple[str, bytes]]) -> Sequence[SyntaxNode | None]:
            remaining()
            pending = tuple(dict.fromkeys(s for s in sources if s not in syntax_cache))
            values = syntax_parser(pending) if pending and syntax_parser else (None,) * len(pending)
            remaining()
            syntax_cache.update(zip(pending, values, strict=True))
            return tuple(syntax_cache[s] for s in sources)

        delta = compare_interfaces(before, after, syntax_parser=cached_parser)
        remaining()
        not_checked = len(delta.not_checked)
        reasons.update(r.code for r in delta.not_checked)
        changes = {(c.before.path, c.before.name): c for c in delta.changes}
        for issue in delta.not_checked:
            if issue.name is not None and (issue.path, issue.name) not in changes:
                # Không biết chữ ký vẫn phải ghi rõ nơi đang dùng tên đó.
                item = Interface(path=issue.path, name=issue.name, line=1, kind="export")
                changes[issue.path, issue.name] = InterfaceChange(
                    before=item, after=item, reasons=("interface_not_checked",)
                )
        candidates: dict[str, set[str]] = {}
        questions: tuple[tuple[QueryKind, str | None], ...] = tuple(
            dict.fromkeys((kind, c.before.name) for kind in ("callers", "tests") for c in changes.values())
        )
        if questions and ask is not None:
            from aegisflow.runtime.code_graph import graph_access

            available = True
            for start in range(0, len(questions), 64):
                batch = questions[start : start + 64]
                try:
                    # Giữ khóa đọc để truy vấn bên trong không phải đợi bên dựng map.
                    with graph_access(data_dir, wait=False):
                        answers = ask(
                            repo,
                            data_dir,
                            repository,
                            before_commit,
                            batch,
                            install=install,
                            stop=lambda: time.monotonic() >= deadline or (stop is not None and stop()),
                            deadline_s=remaining(),
                        )
                except OSError as exc:
                    available = False
                    reasons.add("graph_busy" if isinstance(exc, BlockingIOError) else "query_failed")
                    break
                except _ImpactDeadline:
                    raise
                except Exception:
                    available = False
                    fatal_query_error = True
                    not_checked += 1
                    reasons.add("internal_error")
                    break
                remaining()
                if len(answers) != len(batch):
                    available = False
                    fatal_query_error = True
                    not_checked += 1
                    reasons.add("internal_error")
                    break
                for (kind, name), answer in zip(batch, answers, strict=True):
                    if answer.state == "failed":
                        available = False
                    if kind == "tests" and (
                        answer.state == "failed" or answer.truncated or answer.incomplete
                    ):
                        reasons.add("tests_not_checked")
                    for item in answer.items:
                        if item.path and item.path in after:
                            if kind == "tests":
                                tests.add(item.path)
                            else:
                                candidates.setdefault(str(name), set()).add(item.path)
            mode = "map" if available else "without_map"
        if questions and mode == "without_map":
            reasons.add("without_map")
        # Luôn bổ sung dò tên: map có thể bỏ sót liên kết hoặc alias.
        files = _Files({**before, **after})
        resolver = _PythonUses(before, remaining)
        actual = _PythonUses(files, remaining, previous=_PythonUses(before, remaining))
        syntax_uses = _SyntaxUses(
            files, cached_parser, remaining, previous=_SyntaxUses(before, cached_parser, remaining)
        )
        syntax_resolver = _SyntaxUses(before, cached_parser, remaining)
        names = {
            c.before.name.rsplit(".", 1)[-1] for c in changes.values() if not c.before.path.endswith(".py")
        }
        syntax_paths = tuple(
            p
            for p, source in files.items()
            if not p.endswith(".py") and any(re.search(r"\b" + re.escape(n) + r"\b", source) for n in names)
        )
        syntax_uses.prepare(syntax_paths)
        syntax_resolver.prepare(syntax_paths)
        usage_cache: dict[str, list[tuple[int, _Ref, int | None, tuple[str, ...], bool, bool]]] = {}
        for change in changes.values():
            remaining()
            confirmed = False
            name = change.before.name.rsplit(".", 1)[-1]
            pattern = re.compile(r"\b" + re.escape(name) + r"\b")
            paths = candidates.get(change.before.name, set()) | {
                p
                for p, source in after.items()
                if p.endswith(".py") == change.before.path.endswith(".py") and pattern.search(source)
            }
            canonical = (
                resolver.canonical if change.before.path.endswith(".py") else syntax_resolver.canonical
            )
            target = canonical((change.before.path, change.before.name))
            for path in sorted(paths):
                remaining()
                if not path.endswith(".py") and (
                    not syntax_uses.roots.get(path)
                    or any(root.failure for root, _ in syntax_uses.roots[path])
                ):
                    not_checked += 1
                    reasons.add("usage_language_not_checked")
                    continue
                if path.endswith(".py") and actual.tree(path) is None:
                    not_checked += 1
                    reasons.add("syntax_error")
                    continue
                if path not in usage_cache:
                    usage_cache[path] = actual.uses(path) if path.endswith(".py") else syntax_uses.uses(path)
                uses = usage_cache[path]
                for line, ref, count, keywords, dynamic, bound in uses:
                    if ref != target:
                        continue
                    confirmed = True
                    if re.search(r"(?:^|/)(?:tests?/|test_[^/]+\.py$)|(?:[._](?:test|spec)\.)", path):
                        tests.add(path)
                    if count is None:
                        if change.after is None:
                            state, reason = "broken", "removed"
                        elif keywords:
                            member = keywords[0]
                            old_members = {m.name: m for m in change.before.members}
                            new_members = {m.name: m for m in change.after.members}
                            if member not in old_members:
                                continue
                            state, reason = (
                                ("broken", "member_removed")
                                if member not in new_members
                                else ("unknown", "member_semantics")
                                if old_members[member].shape != new_members[member].shape
                                else ("checked", "member_fits")
                            )
                        else:
                            state, reason = "unknown", "non_call_reference"
                    else:
                        state, reason = _call_fit(change, count, keywords, dynamic, bound)
                    if any(
                        r.path == change.before.path and r.name in {None, change.before.name}
                        for r in delta.not_checked
                    ):
                        state, reason = "unknown", "interface_not_checked"
                    if state == "checked" and before.get(path) != after.get(path):
                        # Dòng giữ nguyên không được nhận công đã sửa.
                        old_lines = before.get(path, "").splitlines()
                        new_lines = after[path].splitlines()
                        unchanged = any(
                            block.b <= line - 1 < block.b + block.size
                            for block in SequenceMatcher(
                                None, old_lines, new_lines, autojunk=False
                            ).get_matching_blocks()
                        )
                        if not unchanged:
                            state, reason = "fixed", "call_updated"
                    note(path, line, change.before.name, state, reason)
            if not confirmed and not any(
                r.path == change.before.path and r.name in {None, change.before.name}
                for r in delta.not_checked
            ):
                not_checked += 1
                reasons.add("no_confirmed_uses")
        if not _web_impact(before, after, syntax_uses, remaining, note, reasons, delta, resolver, actual):
            not_checked += 1
        if _imports_changed(before, after, remaining, resolver, actual):
            cycles = (
                compare_import_cycles(
                    repo,
                    data_dir,
                    repository,
                    before_commit,
                    after_commit,
                    install=install,
                    ask=ask,
                    remaining=remaining,
                    stop=stop,
                )
                if not defer_cycles
                else None
            )
            if cycles is not None:
                new_cycles, complete_cycles = cycles
            else:
                complete_cycles = False
            if not complete_cycles:
                reasons.add("cycles_not_checked")
                not_checked += 1
        if len(tests) > 100:
            reasons.add("tests_truncated")
        remaining()
        completed = not fatal_query_error
    except (_ImpactDeadline, subprocess.TimeoutExpired):
        not_checked += 1
        reasons.add("deadline")
    except Exception:
        not_checked += 1
        reasons.add("internal_error")
    counts = ImpactCounts(
        **{key: sum(p.state == key for p in places) for key in ("fixed", "checked", "broken", "unknown")},
        not_checked=not_checked,
    )
    places.sort(key=lambda p: (p.path, p.line, p.name, p.state, p.reason))
    if len(places) > 100:
        # Cắt bằng chứng phụ trước, giữ nơi agent cần xử lý.
        places.sort(key=lambda p: p.state != "broken")
    result_state: Literal["ok", "broken", "not_checked"] = "not_checked"
    if completed:
        if counts.broken:
            result_state = "broken"
        elif not (counts.unknown or counts.not_checked):
            result_state = "ok"
    return ImpactResult(
        state=result_state,
        mode=mode,
        counts=counts,
        places=tuple(places[:100]),
        truncated=len(places) > 100,
        reasons=tuple(sorted(reasons)),
        new_cycles=new_cycles,
        tests=tuple(mask_secrets(p.encode()).decode() for p in sorted(tests))[:100],
        code="impact_unresolved" if completed and counts.broken else None,
    )
