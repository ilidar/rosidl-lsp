from pathlib import Path

import pytest

from rosidl_lsp.index import InterfaceIndex


def package(root: Path, name: str, message: str) -> Path:
    root.mkdir(parents=True)
    (root / "package.xml").write_text(f"<package><name>{name}</name></package>")
    target = root / "msg" / f"{message}.msg"
    target.parent.mkdir()
    target.write_text("float64 value\n")
    return target


def installed(prefix: Path, name: str, message: str) -> Path:
    target = package(prefix / "share" / name, name, message)
    resource = prefix / "share/ament_index/resource_index/rosidl_interfaces" / name
    resource.parent.mkdir(parents=True, exist_ok=True)
    resource.write_text(f"msg/{message}.msg\nmsg/{message}.idl\n")
    return target


def test_overlay_and_source_precedence(tmp_path):
    overlay = installed(tmp_path / "overlay", "example", "Pose")
    installed(tmp_path / "underlay", "example", "Old")
    root = tmp_path / "workspace"
    root.mkdir()
    index = InterfaceIndex()
    index.refresh([root], [tmp_path / "overlay", tmp_path / "underlay"])
    assert index.resolve("example/Pose", None) == overlay
    assert index.resolve("example/Old", None) is None

    source = package(root / "src" / "example", "example", "Pose")
    ignored = root / "ignored"
    package(ignored / "hidden", "hidden", "Hidden")
    (ignored / "COLCON_IGNORE").touch()
    index.refresh([root], [tmp_path / "overlay", tmp_path / "underlay"])
    assert index.resolve("Pose", "example") == source
    assert index.resolve("example/Pose", None) == source
    assert [name for name in index.message_types("example") if "/" not in name] == ["Pose"]
    assert index.resolve("hidden/Hidden", None) is None


def test_pixi_environment_precedence(tmp_path, caplog):
    first = installed(tmp_path / ".pixi/envs/a", "example", "Pose")
    second = installed(tmp_path / ".pixi/envs/b", "example", "Pose")
    index = InterfaceIndex()
    index.refresh([tmp_path], [])
    assert index.resolve("example/Pose", None) == first
    second.write_text("float32 value\n")
    index.refresh([tmp_path], [])
    assert index.resolve("example/Pose", None) == first
    assert "Ignoring duplicate installed package example" in caplog.text
    (tmp_path / "rosidl-lsp.json").write_text('{"prefixes": [".pixi/envs/b"]}')
    index.refresh([tmp_path], [])
    assert index.resolve("example/Pose", None) == second
    index.refresh([tmp_path], [tmp_path / ".pixi/envs/a"])
    assert index.resolve("example/Pose", None) == first


def test_discover_colcon_overlay(tmp_path):
    overlay = installed(tmp_path / "install/example", "example", "Pose")
    installed(tmp_path / ".pixi/envs/ros", "example", "Old")
    underlay = installed(tmp_path / ".pixi/envs/ros2", "other", "Point")
    index = InterfaceIndex()
    index.refresh([tmp_path], [])
    assert index.resolve("example/Pose", None) == overlay
    assert index.resolve("example/Old", None) is None
    assert index.resolve("other/Point", None) == underlay


def test_environment_precedence(tmp_path, monkeypatch):
    installed(tmp_path / ".pixi/envs/ros", "example", "Old")
    prefix = tmp_path / ".active"
    active = installed(prefix, "example", "Pose")
    monkeypatch.setenv("AMENT_PREFIX_PATH", str(prefix))
    index = InterfaceIndex()
    index.refresh([tmp_path], [])
    assert index.resolve("example/Pose", None) == active
    assert index.resolve("example/Old", None) is None


def test_configured_isolated_install_base(tmp_path):
    base = tmp_path / ".build/install"
    source = installed(base / "example", "example", "Pose")
    (tmp_path / "rosidl-lsp.json").write_text('{"prefixes": [".build/install"]}')
    index = InterfaceIndex()
    index.refresh([tmp_path], [])
    assert index.resolve("example/Pose", None) == source


def test_overlapping_roots_and_duplicate_source_packages(tmp_path, caplog):
    first = package(tmp_path / "one" / "example", "example", "Pose")
    index = InterfaceIndex()
    index.refresh([tmp_path, tmp_path / "one"], [])
    assert index.resolve("example/Pose", None) == first
    assert "Ignoring duplicate source package" not in caplog.text

    second = package(tmp_path / "two" / "example", "example", "Pose")
    index.refresh([tmp_path], [])
    assert index.resolve("example/Pose", None) == first
    assert "Ignoring duplicate source package example" in caplog.text

    (first.parent.parent / "AMENT_IGNORE").touch()
    index.refresh([tmp_path], [])
    assert index.resolve("example/Pose", None) == second


@pytest.mark.parametrize(
    "invalid", [b"{", b"\xff", b'{"prefixes": [null]}', b'{"prefixes": [""]}']
)
def test_bad_config_does_not_prevent_source_discovery(tmp_path, invalid):
    target = package(tmp_path / "example", "example", "Pose")
    (tmp_path / "rosidl-lsp.json").write_bytes(invalid)
    index = InterfaceIndex()
    index.refresh([tmp_path], [])
    assert index.resolve("example/Pose", None) == target


def test_only_valid_messages_are_completion_candidates(tmp_path):
    target = package(tmp_path / "example", "example", "Pose")
    for kind in ("srv", "action"):
        directory = target.parent.parent / kind
        directory.mkdir()
        (directory / f"Task.{kind}").write_text("---\n")
    for name in ("invalid.msg", "Bad_Name.msg"):
        (target.parent / name).touch()
    package(tmp_path / "bad", "bad__pkg", "Point")
    index = InterfaceIndex()
    index.refresh([tmp_path], [])
    candidates = index.message_types("example")
    assert candidates == ["Pose"]
    assert index.message_types("example", "P") == ["Pose"]
    assert index.message_types("example", "example/P") == ["example/Pose"]
    assert index.message_types(None, "example/P") == ["example/Pose"]
    assert index.resolve("example/Task", None) is None


def test_prefix_order_across_workspace_roots(tmp_path):
    first = tmp_path / "first"
    first.mkdir()
    second = tmp_path / "second"
    preferred = installed(second / ".prefix", "example", "Pose")
    fallback = tmp_path / "fallback"
    installed(fallback, "example", "Old")
    index = InterfaceIndex()
    index.refresh([first, second], [Path(".prefix"), fallback])
    assert index.resolve("example/Pose", None) == preferred
    assert index.resolve("example/Old", None) is None


def test_custom_install_directory_is_not_scanned_as_source(tmp_path):
    target = package(tmp_path / "src" / "example", "example", "Pose")
    installed(tmp_path / "custom-prefix", "example", "Old")
    index = InterfaceIndex()
    index.refresh([tmp_path], [Path("custom-prefix")])
    assert index.resolve("example/Pose", None) == target
    assert index.resolve("example/Old", None) is None


def test_corrupt_manifest_and_resource_are_skipped(tmp_path):
    good = package(tmp_path / "good", "example", "Pose")
    bad = tmp_path / "broken"
    package(bad, "broken", "Pose")
    (bad / "package.xml").write_text(
        '<?xml version="1.0" encoding="unknown"?><package><name>broken</name></package>'
    )
    prefix = tmp_path / ".prefix"
    other = installed(prefix, "other", "Point")
    installed(prefix, "corrupt", "Pose")
    resource = prefix / "share/ament_index/resource_index/rosidl_interfaces/corrupt"
    resource.write_bytes(b"msg/Pose.msg\n\xff")
    index = InterfaceIndex()
    index.refresh([tmp_path], [prefix])
    assert index.resolve("example/Pose", None) == good
    assert index.resolve("other/Point", None) == other
    assert index.resolve("broken/Pose", None) is None
    assert index.resolve("corrupt/Pose", None) is None


def test_symlinked_workspace_root_is_not_a_duplicate(tmp_path):
    root = tmp_path / "workspace"
    target = package(root / "example", "example", "Pose")
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(root, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks are unavailable")
    index = InterfaceIndex()
    index.refresh([root, alias], [])
    assert index.resolve("example/Pose", None) == target
