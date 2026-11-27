from __future__ import annotations

import ast as pyast
import re
from typing import Any

import tree_sitter_python
from tree_sitter import Language, Node, Parser

from app.kb.languages.base import LanguagePlugin
from app.kb.models import ParsedFile, ParsedImport, ParsedRelation, ParsedSymbol
from app.models.enums import RelationType, SymbolKind

_parser: Parser | None = None


def _load_language() -> Language:
    raw = tree_sitter_python.language()
    try:
        return Language(raw)
    except Exception:  # already a Language instance on newer bindings
        return raw  # type: ignore[return-value]


def get_parser() -> Parser:
    global _parser
    if _parser is None:
        language = _load_language()
        try:
            _parser = Parser(language)
        except TypeError:  # tree-sitter < 0.22
            _parser = Parser()
            _parser.set_language(language)
    return _parser


def _text(node: Node, src: bytes) -> str:
    return src[node.start_byte : node.end_byte].decode("utf-8", "replace")


def module_name_for(path: str) -> str:
    normalized = path.replace("\\", "/")
    for prefix in ("src/", "lib/"):
        if normalized.startswith(prefix):
            normalized = normalized[len(prefix) :]
    if normalized.endswith(".py"):
        normalized = normalized[:-3]
    if normalized.endswith("/__init__"):
        normalized = normalized[: -len("/__init__")]
    return normalized.replace("/", ".") or "module"


class PythonLanguage(LanguagePlugin):
    name = "python"
    extensions = (".py",)
    comment_prefix = "#"
    test_command = ("python", "-m", "pytest", "-q")
    sandbox_image = "codehive-sandbox-python:latest"

    def is_test_file(self, path: str) -> bool:
        normalized = path.replace("\\", "/")
        return "/tests/" in f"/{normalized}" or normalized.startswith("tests/")

    def parse(self, path: str, source: str) -> ParsedFile:
        src = source.encode("utf-8")
        module = module_name_for(path)
        line_count = max(1, source.count("\n") + (0 if source.endswith("\n") else 1))
        parsed = ParsedFile(
            path=path,
            language=self.name,
            module_name=module,
            line_count=line_count,
        )
        parsed.symbols.append(
            ParsedSymbol(
                name=module.split(".")[-1],
                qualified_name=module,
                kind=SymbolKind.MODULE.value,
                start_line=1,
                end_line=line_count,
                end_byte=len(src),
            )
        )
        try:
            tree = get_parser().parse(src)
        except Exception as exc:  # pragma: no cover - defensive
            parsed.error = f"parse error: {exc}"
            return parsed

        if tree.root_node.has_error:
            parsed.error = "syntax error in file"

        _walk(
            tree.root_node,
            scope=[],
            module=module,
            src=src,
            parsed=parsed,
        )
        return parsed


def _walk(
    node: Node,
    scope: list[str],
    module: str,
    src: bytes,
    parsed: ParsedFile,
) -> None:
    for child in node.named_children:
        node_type = child.type
        if node_type == "decorated_definition":
            inner = child.child_by_field_name("definition")
            if inner is not None:
                _handle_definition(inner, child, scope, module, src, parsed)
        elif node_type in ("class_definition", "function_definition"):
            _handle_definition(child, None, scope, module, src, parsed)
        elif node_type == "import_statement":
            parsed.imports.extend(_parse_imports(child, src))
        elif node_type == "import_from_statement":
            parsed.imports.extend(_parse_imports(child, src))
        else:
            _walk(child, scope, module, src, parsed)


def _handle_definition(
    node: Node,
    wrapper: Node | None,
    scope: list[str],
    module: str,
    src: bytes,
    parsed: ParsedFile,
) -> None:
    name_node = node.child_by_field_name("name")
    if name_node is None:
        return
    name = _text(name_node, src)
    is_class = node.type == "class_definition"
    kind = (
        SymbolKind.CLASS.value
        if is_class
        else (SymbolKind.METHOD.value if scope else SymbolKind.FUNCTION.value)
    )
    qualified = ".".join([module, *scope, name])
    body = node.child_by_field_name("body")
    start_line = (wrapper or node).start_point[0] + 1
    end_line = node.end_point[0] + 1
    meta: dict[str, Any] = {}
    if wrapper is not None:
        decorators = [
            _text(c, src).strip() for c in wrapper.named_children if c.type == "decorator"
        ]
        if decorators:
            meta["decorators"] = decorators[:10]

    parsed.symbols.append(
        ParsedSymbol(
            name=name,
            qualified_name=qualified,
            kind=kind,
            start_line=start_line,
            end_line=end_line,
            start_byte=(wrapper or node).start_byte,
            end_byte=node.end_byte,
            signature=_signature(node, src),
            docstring=_docstring(body, src),
            parent_qualified_name=".".join([module, *scope]) if scope else module,
            meta=meta,
        )
    )

    if is_class:
        for base in _superclasses(node, src):
            parsed.relations.append(
                ParsedRelation(
                    source_qualified_name=qualified,
                    target_name=base,
                    type=RelationType.EXTENDS.value,
                    line=node.start_point[0] + 1,
                    column=node.start_point[1] + 1,
                )
            )
        if body is not None:
            _walk(body, [*scope, name], module, src, parsed)
    else:
        if body is not None:
            parsed.relations.extend(_collect_calls(body, qualified, src, node.start_point[0] + 1))
            _walk(body, [*scope, name], module, src, parsed)


def _superclasses(node: Node, src: bytes) -> list[str]:
    sup = node.child_by_field_name("superclasses")
    if sup is None:
        return []
    result: list[str] = []
    for child in sup.named_children:
        text = _text(child, src)
        for part in text.split(","):
            part = part.strip()
            if part:
                result.append(part)
    return result


def _signature(node: Node, src: bytes) -> str | None:
    body = node.child_by_field_name("body")
    end = body.start_byte if body is not None else node.end_byte
    raw = src[node.start_byte : end].decode("utf-8", "replace")
    raw = re.sub(r"\s+", " ", raw).strip().rstrip(":").strip()
    return raw[:500] or None


def _docstring(body: Node | None, src: bytes) -> str | None:
    if body is None:
        return None
    first = body.named_children[0] if body.named_children else None
    if first is None or first.type != "expression_statement" or not first.named_children:
        return None
    string_node = first.named_children[0]
    if string_node.type != "string":
        return None
    try:
        value = pyast.literal_eval(_text(string_node, src))
        return str(value)[:2000]
    except Exception:
        return _text(string_node, src)[:2000]


def _collect_calls(
    body: Node,
    source_qualified: str,
    src: bytes,
    start_line: int,
) -> list[ParsedRelation]:
    relations: list[ParsedRelation] = []
    seen: set[tuple[str, int, int]] = set()

    def visit(node: Node) -> None:
        if node.type in (
            "function_definition",
            "class_definition",
            "lambda",
            "decorated_definition",
        ):
            return
        if node.type == "call":
            func = node.child_by_field_name("function")
            if func is not None:
                target, receiver = _call_target(func, src)
                if target:
                    line = node.start_point[0] + 1
                    column = node.start_point[1] + 1
                    key = (target, line, column)
                    if key not in seen:
                        seen.add(key)
                        meta: dict[str, Any] = {"line": line}
                        if receiver:
                            meta["receiver"] = receiver
                        relations.append(
                            ParsedRelation(
                                source_qualified_name=source_qualified,
                                target_name=target,
                                type=RelationType.CALLS.value,
                                line=line,
                                column=column,
                                meta=meta,
                            )
                        )
        for child in node.named_children:
            visit(child)

    visit(body)
    return relations


def _call_target(func: Node, src: bytes) -> tuple[str | None, str | None]:
    if func.type == "identifier":
        return _text(func, src), None
    if func.type == "attribute":
        attr = func.child_by_field_name("attribute")
        obj = func.child_by_field_name("object")
        if attr is None:
            return None, None
        return _text(attr, src), _text(obj, src)[:120] if obj is not None else None
    return None, None


def _parse_imports(node: Node, src: bytes) -> list[ParsedImport]:
    line = node.start_point[0] + 1
    result: list[ParsedImport] = []
    if node.type == "import_statement":
        for child in node.named_children:
            if child.type == "dotted_name":
                result.append(ParsedImport(module=_text(child, src), line=line))
            elif child.type == "aliased_import":
                name_node = child.child_by_field_name("name")
                alias_node = child.child_by_field_name("alias")
                if name_node is not None:
                    result.append(
                        ParsedImport(
                            module=_text(name_node, src),
                            alias=_text(alias_node, src) if alias_node is not None else None,
                            line=line,
                        )
                    )
        return result

    module_node = node.child_by_field_name("module_name")
    module = _text(module_node, src) if module_node is not None else ""
    skip_id = module_node.id if module_node is not None else -1
    for child in node.named_children:
        if child.id == skip_id:
            continue
        if child.type == "dotted_name":
            result.append(ParsedImport(module=module, name=_text(child, src), line=line))
        elif child.type == "aliased_import":
            name_node = child.child_by_field_name("name")
            alias_node = child.child_by_field_name("alias")
            if name_node is not None:
                result.append(
                    ParsedImport(
                        module=module,
                        name=_text(name_node, src),
                        alias=_text(alias_node, src) if alias_node is not None else None,
                        line=line,
                    )
                )
        elif child.type == "wildcard_import":
            result.append(ParsedImport(module=module, name="*", line=line))
    return result
