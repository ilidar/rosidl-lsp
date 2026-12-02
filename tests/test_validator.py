from pathlib import Path

import pytest
from lsprotocol import types as lsp
from pygls.workspace import TextDocument

from rosidl_lsp.parser import Document
from rosidl_lsp.validator import semantic_errors


def diagnostics(source: str, filename: str = "Example.msg"):
    path = Path("/example") / filename
    document = Document(TextDocument(path.as_uri(), source=source))
    return document.syntax_errors(path) + semantic_errors(document, path)


@pytest.mark.parametrize(
    "source",
    [
        "string label 123 abc",
        "string label true story",
        "string label hello, world",
        "string NAME=",
        "string label [hello]",
        'string[] labels [123 abc, true story, "a,b"]',
        'string<=3 label "a\\"b"',
        "float32 X=Infinity",
        "float32 NEG=-inf",
        "float32 NOT_A_NUMBER=nan",
        "float32 value 3.4028235e38",
        "float64 value -1.2e-3",
        "float64 value 1.7976931348623157e308",
        "string[] labels [one, two,]",
        "uint8[] values []",
        "bool enabled TRUE",
        "uint64 value 18446744073709551615",
        "int8 low -128",
        "uint8 magic 0xff",
        "uint8[2] arr [1,2]",
        "uint8[<=2] arr [1]",
        "geometry_msgs/Pose[] poses",
    ],
)
def test_valid_declarations(source):
    assert not diagnostics(source)


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("uint8 value 999", "between 0 and 255"),
        ("int8 value -129", "between -128 and 127"),
        ("uint8 value -1", "between 0 and 255"),
        ("uint8 value 1.5", "Expected an integer"),
        ("bool value 2", "Expected a boolean"),
        ("float32 value true", "Expected a floating-point number"),
        ("float32 value 3.5e38", "exceeds float32 range"),
        ("float32 value 1e1000", "exceeds float32 range"),
        ("float64 value -1e1000", "exceeds float64 range"),
        ("uint8[] values [1,2,]", "Trailing comma"),
        ("time stamp 0", "legacy time"),
        ("duration interval 1", "legacy duration"),
        ("uint8[0] values", "Array bound must be greater than zero"),
        ("string<=0 value", "String bound must be greater than zero"),
        ('string<=2 value "abc"', "String exceeds maximum length 2"),
        ("uint8[2] values [1]", "exactly 2 elements"),
        ("uint8[<=2] values [1,2,3]", "at most 2 elements"),
        ("string<=10 NAME=foo", "Constants require"),
        ("uint8 InvalidFieldName", "Invalid field name"),
        ("uint8 bad__name", "Invalid field name"),
        ("uint8 BAD_name=1", "Invalid constant name"),
        ("uint8 same\nuint8 same", "Duplicate declaration"),
        ("uint8[2]values", "must be separated"),
        ("pkg / Pose value", "Types cannot contain whitespace"),
        ("bad__pkg/Pose value", "Invalid package name"),
        ("uint8[] values 1", None),
        ("uint8 value [1]", None),
        ("uint8[2] VALUES=[1,2]", None),
        ("Pose value 1", None),
    ],
)
def test_invalid_declarations(source, message):
    errors = diagnostics(source)
    assert any(
        error.severity == lsp.DiagnosticSeverity.Error
        and (message is None or message in error.message)
        for error in errors
    ), errors


def test_sections():
    assert not diagnostics("uint8 value\n---\nuint8 value", "Example.srv")
    assert not diagnostics("---\n---\nuint8 value", "Example.action")
    assert not diagnostics("uint8 x\r\n---\r\nuint8 x\r\n", "Example.srv")
    assert not diagnostics("# line\u2028break\n---\n", "Example.srv")
    assert any("separator" in error.message for error in diagnostics("---", "Example.msg"))
    assert any(
        "on a line by itself" in error.message
        for error in diagnostics("--- # comment", "Example.srv")
    )
