from __future__ import annotations

import re
from typing import Any

import tree_sitter_java
from tree_sitter import Language, Node, Parser

from app.kb.languages.base import LanguagePlugin
from app.kb.models import ParsedFile, ParsedImport, ParsedRelation, ParsedSymbol
from app.models.enums import RelationType, SymbolKind

_parser: Parser | None = None


def _load_language() -> Language:
    raw = tree_sitter_java.language()
    try:
        return Language(raw)
    except Exception:
        return raw  # type: ignore[return-value]


def get_parser() -> Parser:
    global _parser
    if _parser is None:
        language = _load_language()
        try:
            _parser = Parser(language)
        except TypeError:
            _parser = Parser()
            _parser.set_language(language)
    return _parser


def _text(node: Node, src: bytes) -> str:
    return src[node.start_byte : node.end_byte].decode("utf-8", "replace")


def _strip_generics(value: str) -> str:
    return re.sub(r"<[^<>]*>", "", value).strip()


def _collapse(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def package_or_path(path: str) -> str:
    normalized = path.replace("\\", "/")
    for marker in ("src/main/java/", "src/test/java/", "src/"):
        if marker in normalized:
            normalized = normalized.split(marker, 1)[1]
            break
    if normalized.endswith(".java"):
        normalized = normalized[:-5]
    parts = normalized.split("/")
    return ".".join(parts[:-1]) if len(parts) > 1 else ""


class JavaLanguage(LanguagePlugin):
    name = "java"
    extensions = (".java",)
    comment_prefix = "//"
    test_command = ("mvn", "-B", "test")
    sandbox_image = "codehive-sandbox-java:latest"

    def is_test_file(self, path: str) -> bool:
        normalized = path.replace("\\", "/")
        return "/src/test/" in f"/{normalized}" or normalized.endswith("Test.java")

    def parse(self, path: str, source: str) -> ParsedFile:
        src = source.encode("utf-8")
        line_count = max(1, source.count("\n") + (0 if source.endswith("\n") else 1))
        parsed = ParsedFile(
            path=path,
            language=self.name,
            module_name=package_or_path(path),
            line_count=line_count,
        )
        try:
            tree = get_parser().parse(src)
        except Exception as exc:  # pragma: no cover - defensive
            parsed.error = f"parse error: {exc}"
            return parsed

        if tree.root_node.has_error:
            parsed.error = "syntax error in file"

        package = ""
        body_members: list[Node] = []
        for child in tree.root_node.named_children:
            if child.type == "package_declaration":
                package = _text(child, src).replace("package", "").strip().rstrip(";").strip()
            elif child.type == "import_declaration":
                parsed.imports.append(self._parse_import(child, src))
            else:
                body_members.append(child)

        parsed.module_name = package or parsed.module_name
        for member in body_members:
            if member.type in (
                "class_declaration",
                "interface_declaration",
                "enum_declaration",
                "record_declaration",
            ):
                self._handle_type(member, [], package, src, parsed)
        return parsed

    # -- type declarations -------------------------------------------------
    def _handle_type(
        self,
        node: Node,
        scope: list[str],
        package: str,
        src: bytes,
        parsed: ParsedFile,
    ) -> None:
        name_node = node.child_by_field_name("name")
        if name_node is None:
            return
        name = _text(name_node, src)
        kind = {
            "class_declaration": SymbolKind.CLASS.value,
            "interface_declaration": SymbolKind.INTERFACE.value,
            "enum_declaration": SymbolKind.ENUM.value,
            "record_declaration": SymbolKind.CLASS.value,
        }.get(node.type, SymbolKind.CLASS.value)
        qualified = ".".join(p for p in [package, *scope, name] if p)
        body = node.child_by_field_name("body")
        parsed.symbols.append(
            ParsedSymbol(
                name=name,
                qualified_name=qualified,
                kind=kind,
                start_line=node.start_point[0] + 1,
                end_line=node.end_point[0] + 1,
                start_byte=node.start_byte,
                end_byte=node.end_byte,
                signature=self._signature(node, src),
                docstring=self._docstring(node, src),
                parent_qualified_name=".".join(p for p in [package, *scope] if p) or package,
                meta={"is_record": node.type == "record_declaration"},
            )
        )

        for base in self._extends(node, src):
            parsed.relations.append(
                ParsedRelation(
                    source_qualified_name=qualified,
                    target_name=base,
                    type=RelationType.EXTENDS.value,
                    line=node.start_point[0] + 1,
                    column=node.start_point[1] + 1,
                )
            )
        for iface in self._implements(node, src):
            parsed.relations.append(
                ParsedRelation(
                    source_qualified_name=qualified,
                    target_name=iface,
                    type=RelationType.IMPLEMENTS.value,
                    line=node.start_point[0] + 1,
                    column=node.start_point[1] + 1,
                )
            )

        if body is None:
            return
        for member in body.named_children:
            if member.type in (
                "class_declaration",
                "interface_declaration",
                "enum_declaration",
                "record_declaration",
            ):
                self._handle_type(member, [*scope, name], package, src, parsed)
            elif member.type in ("method_declaration", "constructor_declaration"):
                self._handle_callable(member, [*scope, name], package, src, parsed)

    # -- methods / constructors -------------------------------------------
    def _handle_callable(
        self,
        node: Node,
        scope: list[str],
        package: str,
        src: bytes,
        parsed: ParsedFile,
    ) -> None:
        name_node = node.child_by_field_name("name")
        if name_node is None:
            return
        name = _text(name_node, src)
        qualified = ".".join(p for p in [package, *scope, name] if p)
        body = node.child_by_field_name("body")
        params = node.child_by_field_name("parameters")
        param_count = len(params.named_children) if params is not None else 0
        is_override = self._has_annotation(node, src, "Override")
        parsed.symbols.append(
            ParsedSymbol(
                name=name,
                qualified_name=qualified,
                kind=(
                    SymbolKind.CONSTRUCTOR.value
                    if node.type == "constructor_declaration"
                    else SymbolKind.METHOD.value
                ),
                start_line=node.start_point[0] + 1,
                end_line=node.end_point[0] + 1,
                start_byte=node.start_byte,
                end_byte=node.end_byte,
                signature=self._signature(node, src),
                docstring=self._docstring(node, src),
                parent_qualified_name=".".join(p for p in [package, *scope] if p),
                meta={"param_count": param_count, "override": is_override},
            )
        )
        if is_override:
            parsed.relations.append(
                ParsedRelation(
                    source_qualified_name=qualified,
                    target_name=name,
                    type=RelationType.OVERRIDES.value,
                    line=node.start_point[0] + 1,
                    column=node.start_point[1] + 1,
                    meta={"via": "annotation"},
                )
            )
        if body is not None:
            parsed.relations.extend(
                self._collect_calls(body, qualified, src, node.start_point[0] + 1)
            )

    # -- helpers -----------------------------------------------------------
    def _signature(self, node: Node, src: bytes) -> str | None:
        body = node.child_by_field_name("body")
        end = body.start_byte if body is not None else node.end_byte
        raw = _collapse(src[node.start_byte : end].decode("utf-8", "replace"))
        return raw[:500] or None

    def _docstring(self, node: Node, src: bytes) -> str | None:
        sibling = node.prev_named_sibling
        if sibling is None or sibling.type != "block_comment":
            return None
        text = _text(sibling, src)
        if not text.startswith("/**"):
            return None
        cleaned = text.removeprefix("/**").removesuffix("*/")
        lines = [line.strip().lstrip("*").strip() for line in cleaned.splitlines()]
        return "\n".join(line for line in lines if line)[:2000] or None

    def _navigation_child(self, node: Node, types: tuple[str, ...]) -> Node | None:
        for child in node.children:
            if child.type in types:
                return child
        return None

    def _type_texts(self, node: Node, src: bytes) -> list[str]:
        result: list[str] = []
        for child in node.named_children:
            targets = child.named_children if child.type == "type_list" else [child]
            for target in targets:
                value = _strip_generics(_text(target, src))
                value = re.sub(r"^(extends|implements)\s+", "", value).strip()
                if value:
                    result.append(value)
        return result

    def _extends(self, node: Node, src: bytes) -> list[str]:
        superclass = self._navigation_child(node, ("superclass",))
        if superclass is not None:
            return self._type_texts(superclass, src)
        interfaces = self._navigation_child(node, ("extends_interfaces",))
        if interfaces is not None:
            return self._type_texts(interfaces, src)
        return []

    def _implements(self, node: Node, src: bytes) -> list[str]:
        interfaces = node.child_by_field_name("interfaces")
        if interfaces is not None:
            return self._type_texts(interfaces, src)
        super_interfaces = self._navigation_child(node, ("super_interfaces",))
        if super_interfaces is not None:
            return self._type_texts(super_interfaces, src)
        return []

    def _has_annotation(self, node: Node, src: bytes, name: str) -> bool:
        modifiers = node.child_by_field_name("modifiers")
        if modifiers is None:
            modifiers = self._navigation_child(node, ("modifiers",))
        if modifiers is None:
            return False
        stack = [modifiers]
        while stack:
            current = stack.pop()
            if current.type in ("marker_annotation", "annotation"):
                inner = current.child_by_field_name("name")
                if inner is not None and _text(inner, src).endswith(name):
                    return True
            stack.extend(current.named_children)
        return False

    def _collect_calls(
        self,
        body: Node,
        source_qualified: str,
        src: bytes,
        start_line: int,
    ) -> list[ParsedRelation]:
        relations: list[ParsedRelation] = []
        seen: set[tuple[str, int, int]] = set()

        def add(
            target: str,
            line: int,
            column: int,
            receiver: str | None = None,
        ) -> None:
            target = _strip_generics(target)
            if not target or (target, line, column) in seen:
                return
            seen.add((target, line, column))
            meta: dict[str, Any] = {"line": line}
            if receiver:
                meta["receiver"] = receiver[:120]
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

        def visit(node: Node) -> None:
            if node.type in (
                "method_declaration",
                "constructor_declaration",
                "class_declaration",
                "interface_declaration",
                "enum_declaration",
                "record_declaration",
                "lambda_expression",
            ):
                return
            if node.type == "method_invocation":
                name_node = node.child_by_field_name("name")
                obj = node.child_by_field_name("object")
                if name_node is not None:
                    add(
                        _text(name_node, src),
                        node.start_point[0] + 1,
                        node.start_point[1] + 1,
                        _text(obj, src) if obj is not None else None,
                    )
            elif node.type == "object_creation_expression":
                type_node = node.child_by_field_name("type")
                if type_node is not None:
                    raw = _text(type_node, src)
                    add(
                        raw.split(".")[-1],
                        node.start_point[0] + 1,
                        node.start_point[1] + 1,
                        None,
                    )
            for child in node.named_children:
                visit(child)

        visit(body)
        return relations

    def _parse_import(self, node: Node, src: bytes) -> ParsedImport:
        raw = _text(node, src)
        value = raw.replace("import", "", 1).replace("static", "", 1).strip().rstrip(";").strip()
        name = value.split(".")[-1] if value else value
        return ParsedImport(
            module=value,
            name=None,
            line=node.start_point[0] + 1,
            local_name=name,
        )
