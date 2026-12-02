from pathlib import Path

import pytest
from lsprotocol import types as lsp
from pygls.workspace import TextDocument
from pygls.workspace.position_codec import PositionCodec

from rosidl_lsp.parser import Document
from rosidl_lsp.validator import semantic_errors

PATH = Path("/example/Test.msg")


def document(source, encoding=lsp.PositionEncodingKind.Utf16):
    return Document(
        TextDocument(PATH.as_uri(), source=source, position_codec=PositionCodec(encoding))
    )


@pytest.mark.parametrize(
    "encoding, end",
    [
        (lsp.PositionEncodingKind.Utf8, 26),
        (lsp.PositionEncodingKind.Utf16, 22),
        (lsp.PositionEncodingKind.Utf32, 20),
    ],
)
def test_position_encodings(encoding, end):
    parsed = document('string<=1 label "😀😀"', encoding)
    errors = parsed.syntax_errors(PATH) + semantic_errors(parsed, PATH)
    assert len(errors) == 1
    assert errors[0].range == lsp.Range(lsp.Position(0, 16), lsp.Position(0, end))


def test_reference_at_type_boundary_and_after_unicode_comment():
    parsed = document("# Unicode 😀\r\ngeometry_msgs/Pose[] poses\n")
    for column in (0, 13, 17, 18):
        node = parsed.reference_at(lsp.Position(1, column))
        assert node is not None
        assert parsed.text(node) == "geometry_msgs/Pose"
    assert parsed.reference_at(lsp.Position(1, 20)) is None
    assert parsed.reference_at(lsp.Position(2, 0)) is None


@pytest.mark.parametrize(
    "source,column",
    [
        ("  # comment", 2),
        ("---", 0),
        ("uint8 value", 8),
    ],
)
def test_completion_only_in_type_position(source, column):
    assert document(source).completion_range(lsp.Position(0, column)) is None


def test_completion_replaces_whole_type_and_handles_empty_final_line():
    parsed = document("  geometry_msgs/Pose[] poses\n")
    prefix, span = parsed.completion_range(lsp.Position(0, 16))
    assert prefix == "geometry_msgs/"
    assert span == lsp.Range(lsp.Position(0, 2), lsp.Position(0, 20))
    position = lsp.Position(1, 0)
    assert parsed.completion_range(position) == ("", lsp.Range(position, position))
    assert parsed.completion_range(lsp.Position(2, 0)) is None


def test_nested_syntax_errors_are_not_duplicated():
    parsed = document('string label "unterminated')
    errors = parsed.syntax_errors(PATH)
    assert len(errors) == 1
    assert errors[0].severity == lsp.DiagnosticSeverity.Error


def test_section_symbols():
    parsed = document("uint8 value\n---\n---\nfloat32 progress\n")
    groups = parsed.symbols(PATH.with_suffix(".action"))
    assert [group.name for group in groups] == ["Goal", "Result", "Feedback"]
    assert [[child.name for child in group.children] for group in groups] == [
        ["value"],
        [],
        ["progress"],
    ]
    assert groups[0].range.end == groups[1].range.start == lsp.Position(1, 0)
    assert groups[1].range.end == groups[2].range.start == lsp.Position(2, 0)
    assert groups[2].range.end == lsp.Position(4, 0)
    assert [symbol.name for symbol in parsed.symbols(PATH.with_suffix(".srv"))] == [
        "value",
        "progress",
    ]
