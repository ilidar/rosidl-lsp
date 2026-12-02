import pytest
from lsprotocol import types as lsp
from pygls.workspace import TextDocument

from rosidl_lsp.parser import Document
from rosidl_lsp.validator import semantic_errors

ros_parser = pytest.importorskip("rosidl_adapter.parser")


@pytest.mark.parametrize(
    "filename,source",
    [
        ("Example.msg", "uint8 LEVEL=0xff\nint32 count -1\nfloat32 rate 1e-2\n"),
        ("Example.msg", "string<=4 name 'test'\nstring[] labels ['a,b', 'c']\n"),
        (
            "Example.msg",
            "int16[2] samples [0,-10]\nbool enabled TRUE\ngeometry_msgs/Pose[] poses\n",
        ),
        ("Example.srv", "string name\n---\nbool success\n"),
        ("Example.action", "uint8 goal\n---\nbool success\n---\nfloat32 progress\n"),
    ],
)
def test_valid_against_ros_adapter(tmp_path, filename, source):
    path = tmp_path / filename
    parsed = Document(TextDocument(path.as_uri(), source=source))
    assert not parsed.syntax_errors(path) + semantic_errors(parsed, path)
    parse = {
        ".msg": ros_parser.parse_message_string,
        ".srv": ros_parser.parse_service_string,
        ".action": ros_parser.parse_action_string,
    }[path.suffix]
    parse("example", path.stem, source)


@pytest.mark.parametrize(
    "source,exception",
    [
        ("uint8 value 256", ros_parser.InvalidValue),
        ("uint8 value -1", ros_parser.InvalidValue),
        ("bool value 2", ros_parser.InvalidValue),
        ("int8[2] values [1]", ros_parser.InvalidValue),
        ("int8[] values [1,2,]", ros_parser.InvalidValue),
        ("string<=2 name 'abc'", ros_parser.InvalidValue),
        ("uint8 invalid__name", NameError),
        ("uint8 value\nuint8 value", ValueError),
        ("uint8[2] VALUES=[1,2]", TypeError),
        ("Pose value 1", NotImplementedError),
    ],
)
def test_invalid_against_ros_adapter(tmp_path, source, exception):
    path = tmp_path / "Example.msg"
    parsed = Document(TextDocument(path.as_uri(), source=source))
    errors = parsed.syntax_errors(path) + semantic_errors(parsed, path)
    assert any(error.severity == lsp.DiagnosticSeverity.Error for error in errors)
    with pytest.raises(exception):
        ros_parser.parse_message_string("example", path.stem, source)
