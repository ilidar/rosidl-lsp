import math
import re
import struct
from collections.abc import Iterator
from pathlib import Path

from lsprotocol import types as lsp
from tree_sitter import Node

from .index import INTERFACE_NAME, PACKAGE_NAME, InterfaceIndex, containing_package
from .parser import Document, walk

FIELD_NAME = PACKAGE_NAME
CONSTANT_NAME = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*")
INTEGER = re.compile(r"(u?)int(8|16|32|64)")


def integer_value(text: str) -> int:
    try:
        return int(text)
    except ValueError:
        return int(text, 0)


def scalar_error(kind: str, text: str, string_bound: int | None) -> str | None:
    if kind in {"string", "wstring"}:
        if text.startswith(('"', "'")) and text.endswith(text[0]):
            quote = text[0]
            text = text[1:-1].replace("\\" + quote, quote)
        if string_bound is not None and len(text) > string_bound:
            return f"String exceeds maximum length {string_bound}"
        return None
    if kind == "bool":
        return None if text.lower() in {"true", "false", "1", "0"} else "Expected a boolean"
    if kind in {"float32", "float64"}:
        try:
            value = float(text)
        except ValueError:
            return "Expected a floating-point number"
        if math.isinf(value) and text.lower().lstrip("+-") not in {"inf", "infinity"}:
            return f"Number exceeds {kind} range"
        if kind == "float32" and math.isfinite(value):
            try:
                struct.pack("!f", value)
            except OverflowError:
                return "Number exceeds float32 range"
        return None
    match = INTEGER.fullmatch(kind)
    if match or kind in {"byte", "char"}:
        unsigned, bits = (bool(match[1]), int(match[2])) if match else (True, 8)
        low = 0 if unsigned else -(2 ** (bits - 1))
        high = 2 ** (bits if unsigned else bits - 1) - 1
        try:
            value = integer_value(text)
        except ValueError:
            return "Expected an integer"
        if not low <= value <= high:
            return f"Integer must be between {low} and {high}"
        return None
    if kind in {"time", "duration"}:
        return f"Values for legacy {kind} types are not supported"
    return "Default values for message types are not supported"


def reference_errors(
    document: Document, path: Path, index: InterfaceIndex, warn_on_unknown_packages: bool
) -> list[lsp.Diagnostic]:
    diagnostics = []
    context = containing_package(path)
    for node in walk(document.root):
        if node.type != "message_type" or node.has_error:
            continue
        reference = document.text(node)
        if any(char.isspace() for char in reference):
            continue
        package = reference.split("/", 1)[0] if "/" in reference else context
        if not package or not PACKAGE_NAME.fullmatch(package):
            continue
        if index.has_package(package):
            if index.resolve(reference, context) is not None:
                continue
            message = f"Unknown message type: {reference}"
            severity = lsp.DiagnosticSeverity.Error
        elif warn_on_unknown_packages:
            message = f"Unknown ROS package: {package}; check workspace and installation prefixes"
            severity = lsp.DiagnosticSeverity.Warning
        else:
            continue
        diagnostics.append(
            lsp.Diagnostic(document.range(node), message, severity=severity, source="rosidl")
        )
    return diagnostics


def value_errors(
    document: Document,
    value: Node,
    kind: str,
    bound: int | None,
    array: Node | None,
    array_size: int | None,
) -> Iterator[tuple[Node, str]]:
    if array is not None:
        if value.type != "array":
            yield value, "Expected an array value"
            return
        elements = value.named_children
        if kind not in {"string", "wstring"}:
            children = value.children
            if len(children) >= 2 and children[-2].type == ",":
                yield children[-2], "Trailing comma in array value"
        if array_size is not None:
            upper = "<=" in document.text(array)
            if (upper and len(elements) > array_size) or (
                not upper and len(elements) != array_size
            ):
                qualifier = "at most" if upper else "exactly"
                yield value, f"Array must contain {qualifier} {array_size} elements"
    else:
        if value.type == "array":
            yield value, "Expected a scalar value"
            return
        elements = [value]
    for element in elements:
        error = scalar_error(kind, document.text(element).strip(), bound)
        if error:
            yield element, error


def semantic_errors(document: Document, path: Path) -> list[lsp.Diagnostic]:
    diagnostics = []

    def report(node: Node, message: str) -> None:
        diagnostics.append(
            lsp.Diagnostic(
                document.range(node),
                message,
                severity=lsp.DiagnosticSeverity.Error,
                source="rosidl",
            )
        )

    def positive_bound(node: Node | None, label: str) -> int | None:
        if node is None:
            return None
        try:
            value = int(document.text(node))
        except ValueError:
            report(node, f"{label} bound is too large")
            return None
        if value == 0:
            report(node, f"{label} bound must be greater than zero")
        return value

    if not INTERFACE_NAME.fullmatch(path.stem):
        report(document.root, "Interface names must be UpperCamelCase alphanumeric names")
    names = set()
    for node in document.root.named_children:
        if node.type == "separator":
            names.clear()
            line = document.text_lines[node.start_point.row].rstrip("\r")
            if line != "---":
                report(node, "Section separator must be on a line by itself")
            continue
        if node.type not in {"field", "constant"} or node.has_error:
            continue
        name = node.child_by_field_name("name")
        field_type = node.child_by_field_name("type")
        if name is None or field_type is None or not field_type.named_children:
            continue
        constant = node.type == "constant"
        value = node.child_by_field_name("value" if constant else "default")
        identifier = document.text(name)
        pattern = CONSTANT_NAME if constant else FIELD_NAME
        if not pattern.fullmatch(identifier):
            report(name, f"Invalid {'constant' if constant else 'field'} name: {identifier}")
        if identifier in names:
            report(name, f"Duplicate declaration: {identifier}")
        names.add(identifier)

        raw_type = document.text(field_type)
        if field_type.end_byte == name.start_byte or any(c.isspace() for c in raw_type):
            report(field_type, "Types cannot contain whitespace and must be separated from names")
        if not constant and value is not None and name.end_byte == value.start_byte:
            report(value, "Default value must be separated from the field name")
        base = field_type.named_children[0]
        kind = document.text(base).split("<=", 1)[0]
        if (
            base.type == "message_type"
            and "/" in kind
            and not PACKAGE_NAME.fullmatch(kind.split("/", 1)[0])
        ):
            report(base, "Invalid package name")
        string_size = next((child for child in base.named_children if child.type == "size"), None)
        bound = positive_bound(string_size, "String")
        array = next(
            (child for child in field_type.named_children if child.type == "array_bound"), None
        )
        array_size = None
        if array is not None:
            size = next((child for child in array.named_children if child.type == "size"), None)
            array_size = positive_bound(size, "Array")
        if constant and (
            array is not None or base.type == "message_type" or string_size is not None
        ):
            report(field_type, "Constants require an unbounded primitive scalar type")
            continue
        if value is None:
            continue
        if base.type == "message_type":
            report(value, "Default values for message types are not supported")
            continue
        for element, error in value_errors(document, value, kind, bound, array, array_size):
            report(element, error)
    return diagnostics
