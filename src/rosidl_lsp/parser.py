import re
from collections.abc import Iterator
from pathlib import Path

from lsprotocol import types as lsp
from pygls.workspace import TextDocument
from tree_sitter import Language, Node, Parser, Point
from tree_sitter_rosidl import language

LANGUAGE = Language(language())
SECTIONS = {
    ".msg": ("Message",),
    ".srv": ("Request", "Response"),
    ".action": ("Goal", "Result", "Feedback"),
}
INTERFACE_SUFFIXES = frozenset(SECTIONS)
PRIMITIVES = (
    "bool",
    "byte",
    "char",
    "float32",
    "float64",
    "int8",
    "uint8",
    "int16",
    "uint16",
    "int32",
    "uint32",
    "int64",
    "uint64",
    "string",
    "wstring",
    "time",
    "duration",
)


def walk(node: Node) -> Iterator[Node]:
    yield node
    for child in node.children:
        yield from walk(child)


class Document:
    def __init__(self, document: TextDocument):
        self.version = document.version
        self._codec = document.position_codec
        source = document.source
        self._source = source.encode("utf-8")
        self._lines = self._source.split(b"\n")
        self.text_lines = source.split("\n")
        self.root = Parser(LANGUAGE).parse(self._source).root_node

    def text(self, node: Node) -> str:
        return self._source[node.start_byte : node.end_byte].decode("utf-8")

    def range(self, node: Node) -> lsp.Range:
        def position(point: Point) -> lsp.Position:
            text = self._lines[point.row][: point.column].decode("utf-8")
            return lsp.Position(point.row, self._codec.client_num_units(text))

        return lsp.Range(position(node.start_point), position(node.end_point))

    def reference_at(self, position: lsp.Position) -> Node | None:
        if not 0 <= position.line < len(self._lines):
            return None
        column = self._codec.position_from_client_units(self.text_lines, position).character
        point = Point(position.line, len(self.text_lines[position.line][:column].encode("utf-8")))

        def reference(point: Point) -> Node | None:
            node = self.root.descendant_for_point_range(point, point)
            while node is not None:
                if node.type == "message_type" and not node.has_error:
                    return node
                node = node.parent
            return None

        node = reference(point)
        if node is None and point.column > 0:
            previous = reference(Point(point.row, point.column - 1))
            if previous is not None and previous.end_point == point:
                return previous
        return node

    def completion_range(self, position: lsp.Position) -> tuple[str, lsp.Range] | None:
        if not 0 <= position.line < len(self.text_lines):
            return None
        line = self.text_lines[position.line]
        codec = self._codec
        column = codec.position_from_client_units(self.text_lines, position).character
        match = re.match(r"[ \t]*([A-Za-z0-9_/]*)", line)
        if match is None or not match.start(1) <= column <= match.end(1):
            return None
        if line.lstrip().startswith(("#", "-")):
            return None
        start = codec.position_to_client_units(
            self.text_lines, lsp.Position(position.line, match.start(1))
        )
        end = codec.position_to_client_units(
            self.text_lines, lsp.Position(position.line, match.end(1))
        )
        return line[match.start(1) : column], lsp.Range(start, end)

    def syntax_errors(self, path: Path) -> list[lsp.Diagnostic]:
        errors = []

        def collect(node: Node) -> None:
            if node.is_error or node.is_missing:
                expected = {"\n": "a newline"}.get(node.type, node.type)
                errors.append(
                    lsp.Diagnostic(
                        self.range(node),
                        f"Expected {expected}" if node.is_missing else "Invalid interface syntax",
                        severity=lsp.DiagnosticSeverity.Error,
                        source="rosidl",
                    )
                )
                return
            for child in node.children:
                if child.has_error:
                    collect(child)

        collect(self.root)
        sections = SECTIONS.get(path.suffix)
        expected = len(sections) - 1 if sections is not None else None
        separators = [node for node in self.root.named_children if node.type == "separator"]
        if expected is not None and len(separators) != expected:
            errors.append(
                lsp.Diagnostic(
                    self.range(separators[expected])
                    if len(separators) > expected
                    else lsp.Range(lsp.Position(0, 0), lsp.Position(0, 0)),
                    f"Expected {expected} section separator(s)",
                    severity=lsp.DiagnosticSeverity.Error,
                    source="rosidl",
                )
            )
        return errors

    def symbols(self, path: Path) -> list[lsp.DocumentSymbol]:
        sections = SECTIONS.get(path.suffix, ())
        separators = [node for node in self.root.named_children if node.type == "separator"]
        grouped = len(sections) > 1 and len(separators) == len(sections) - 1
        groups: list[list[lsp.DocumentSymbol]] = [[]]
        for node in self.root.named_children:
            if node.type == "separator" and grouped:
                groups.append([])
            if node.type not in {"field", "constant"}:
                continue
            name = node.child_by_field_name("name")
            field_type = node.child_by_field_name("type")
            if name is None or field_type is None:
                continue
            groups[-1].append(
                lsp.DocumentSymbol(
                    self.text(name),
                    lsp.SymbolKind.Constant if node.type == "constant" else lsp.SymbolKind.Field,
                    self.range(node),
                    self.range(name),
                    detail=self.text(field_type),
                )
            )
        if not grouped:
            return groups[0]
        boundaries = [lsp.Position(0, 0)] + [self.range(node).start for node in separators]
        boundaries.append(self.range(self.root).end)
        return [
            lsp.DocumentSymbol(
                label,
                lsp.SymbolKind.Namespace,
                lsp.Range(boundaries[i], boundaries[i + 1]),
                children[0].selection_range
                if children
                else lsp.Range(boundaries[i], boundaries[i]),
                children=children,
            )
            for i, (label, children) in enumerate(zip(sections, groups, strict=True))
        ]
