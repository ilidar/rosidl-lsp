import asyncio
import sys
from pathlib import Path

import pytest
import pytest_lsp
from lsprotocol import types as lsp
from pytest_lsp import ClientServerConfig, LanguageClient


@pytest_lsp.fixture(
    config=ClientServerConfig(
        server_command=[
            sys.executable,
            "-c",
            "from rosidl_lsp.server import main; main()",
        ]
    )
)
async def client(lsp_client: LanguageClient, tmp_path: Path, request):
    legacy = getattr(request, "param", False)
    options = {"prefixes": [".prefix"]}
    if legacy:
        options["warnOnUnknownPackages"] = False
    for package in ("local", "geometry_msgs"):
        root = tmp_path / package
        (root / "msg").mkdir(parents=True)
        (root / "package.xml").write_text(f"<package><name>{package}</name></package>")
    (tmp_path / "geometry_msgs/msg/Pose.msg").write_text("float64 x\n")
    (tmp_path / "local/msg/Point.msg").write_text("float64 value\n")
    prefix = tmp_path / ".prefix"
    target = prefix / "share/std_msgs/msg/Header.msg"
    target.parent.mkdir(parents=True)
    target.write_text("string frame_id\n")
    resource = prefix / "share/ament_index/resource_index/rosidl_interfaces/std_msgs"
    resource.parent.mkdir(parents=True)
    resource.write_text("msg/Header.msg\n")
    await lsp_client.initialize_session(
        lsp.InitializeParams(
            capabilities=lsp.ClientCapabilities(
                workspace=lsp.WorkspaceClientCapabilities(workspace_folders=True),
                text_document=lsp.TextDocumentClientCapabilities(
                    hover=lsp.HoverClientCapabilities(content_format=[lsp.MarkupKind.PlainText]),
                    document_symbol=lsp.DocumentSymbolClientCapabilities(
                        hierarchical_document_symbol_support=not legacy
                    ),
                ),
            ),
            root_uri=tmp_path.as_uri(),
            workspace_folders=[lsp.WorkspaceFolder(tmp_path.as_uri(), "test")],
            initialization_options=options,
        )
    )
    try:
        yield lsp_client
    finally:
        await lsp_client.shutdown_session()


async def wait_for_diagnostics(client, uri, version=None):
    notification = await asyncio.wait_for(
        client.protocol.wait_for_notification_async(lsp.TEXT_DOCUMENT_PUBLISH_DIAGNOSTICS), 5
    )
    assert notification.uri == uri
    if version is not None:
        assert notification.version == version


async def open_document(client, uri, source):
    client.text_document_did_open(
        lsp.DidOpenTextDocumentParams(lsp.TextDocumentItem(uri, "rosidl", 1, source))
    )
    await wait_for_diagnostics(client, uri, 1)


async def replace_document(client, uri, version, source):
    client.text_document_did_change(
        lsp.DidChangeTextDocumentParams(
            lsp.VersionedTextDocumentIdentifier(version, uri),
            [lsp.TextDocumentContentChangeWholeDocument(source)],
        )
    )
    await wait_for_diagnostics(client, uri, version)


@pytest.mark.asyncio
async def test_language_features(client: LanguageClient, tmp_path: Path):
    uri = (tmp_path / "local/msg/Test.msg").as_uri()
    source = "# Unicode comment \U0001f600\ngeometry_msgs/Pose pose\nPoint point\nuint8 OK=1\n"
    await open_document(client, uri, source)
    assert not client.diagnostics[uri]
    doc = lsp.TextDocumentIdentifier(uri)
    position = lsp.Position(1, 15)
    definition = await client.text_document_definition_async(lsp.DefinitionParams(doc, position))
    assert definition.uri == (tmp_path / "geometry_msgs/msg/Pose.msg").as_uri()
    local = await client.text_document_definition_async(
        lsp.DefinitionParams(doc, lsp.Position(2, 2))
    )
    assert local.uri == (tmp_path / "local/msg/Point.msg").as_uri()
    hover = await client.text_document_hover_async(lsp.HoverParams(doc, position))
    assert "float64 x" in hover.contents.value
    assert hover.contents.kind == lsp.MarkupKind.PlainText
    completions = await client.text_document_completion_async(lsp.CompletionParams(doc, position))
    assert [item.label for item in completions] == ["geometry_msgs/Pose"]
    assert completions[0].text_edit.range == lsp.Range(lsp.Position(1, 0), lsp.Position(1, 18))
    symbols = await client.text_document_document_symbol_async(lsp.DocumentSymbolParams(doc))
    assert [symbol.name for symbol in symbols] == ["pose", "point", "OK"]

    await replace_document(client, uri, 2, "geometry_msgs/Missing pose\n")
    assert "Unknown message type" in client.diagnostics[uri][0].message
    await replace_document(client, uri, 3, "uint8 value 999")
    assert "between 0 and 255" in client.diagnostics[uri][0].message
    assert client.diagnostics[uri][0].range == lsp.Range(lsp.Position(0, 12), lsp.Position(0, 15))
    client.text_document_did_close(lsp.DidCloseTextDocumentParams(doc))
    await wait_for_diagnostics(client, uri)
    assert not client.diagnostics[uri]


@pytest.mark.asyncio
@pytest.mark.parametrize("notify_on_save", [False, True], ids=["watcher", "save"])
async def test_installed_and_incomplete_documents(
    client: LanguageClient, tmp_path: Path, notify_on_save: bool
):
    uri = (tmp_path / "local/srv/Test.srv").as_uri()
    doc = lsp.TextDocumentIdentifier(uri)
    await open_document(client, uri, "std_msgs/Header header\n")
    assert any("separator" in error.message for error in client.diagnostics[uri])
    definition = await client.text_document_definition_async(
        lsp.DefinitionParams(doc, lsp.Position(0, 10)),
    )
    assert definition.uri == (tmp_path / ".prefix/share/std_msgs/msg/Header.msg").as_uri()
    await replace_document(client, uri, 2, "std_msgs/\n---\n")
    completions = await client.text_document_completion_async(
        lsp.CompletionParams(doc, lsp.Position(0, 9)),
    )
    assert [item.label for item in completions] == ["std_msgs/Header"]
    await replace_document(client, uri, 3, "New result\n---\n")
    assert "Unknown message type" in client.diagnostics[uri][0].message
    new = tmp_path / "local/msg/New.msg"
    new.write_text("float64 value\n")
    if notify_on_save:
        client.text_document_did_save(
            lsp.DidSaveTextDocumentParams(lsp.TextDocumentIdentifier(new.as_uri()))
        )
    else:
        client.workspace_did_change_watched_files(
            lsp.DidChangeWatchedFilesParams(
                [lsp.FileEvent(new.as_uri(), lsp.FileChangeType.Created)]
            )
        )
    await wait_for_diagnostics(client, uri)
    assert not client.diagnostics[uri]
    definition = await client.text_document_definition_async(
        lsp.DefinitionParams(doc, lsp.Position(0, 1)),
    )
    assert definition.uri == new.as_uri()


@pytest.mark.asyncio
async def test_incremental_edits_and_package_warnings(client: LanguageClient, tmp_path: Path):
    uri = (tmp_path / "local/msg/with space/Test.msg").as_uri()
    doc = lsp.TextDocumentIdentifier(uri)
    await open_document(client, uri, "missing_pkg/Pose pose\n")
    errors = client.diagnostics[uri]
    assert len(errors) == 1
    assert errors[0].severity == lsp.DiagnosticSeverity.Warning
    assert "Unknown ROS package" in errors[0].message

    client.text_document_did_change(
        lsp.DidChangeTextDocumentParams(
            lsp.VersionedTextDocumentIdentifier(2, uri),
            [
                lsp.TextDocumentContentChangePartial(
                    range=lsp.Range(lsp.Position(0, 0), lsp.Position(0, 11)), text="geometry_msgs"
                )
            ],
        )
    )
    await wait_for_diagnostics(client, uri)
    assert not client.diagnostics[uri]
    definition = await client.text_document_definition_async(
        lsp.DefinitionParams(doc, lsp.Position(0, 18))
    )
    assert definition.uri == (tmp_path / "geometry_msgs/msg/Pose.msg").as_uri()

    (tmp_path / "geometry_msgs/msg/Pose.msg").unlink()
    client.workspace_did_change_watched_files(
        lsp.DidChangeWatchedFilesParams(
            [
                lsp.FileEvent(
                    (tmp_path / "geometry_msgs/msg/Pose.msg").as_uri(), lsp.FileChangeType.Deleted
                )
            ]
        )
    )
    await wait_for_diagnostics(client, uri)
    assert "Unknown message type" in client.diagnostics[uri][0].message
    assert client.diagnostics[uri][0].severity == lsp.DiagnosticSeverity.Error


@pytest.mark.asyncio
async def test_workspace_folder_changes_and_section_outline(
    client: LanguageClient, tmp_path: Path
):
    extra = tmp_path / ".extra"
    package = extra / "example"
    message = package / "msg" / "Pose.msg"
    message.parent.mkdir(parents=True)
    message.write_text("float64 x\n")
    (package / "package.xml").write_text("<package><name>example</name></package>")
    uri = (tmp_path / "local/srv/Test.srv").as_uri()
    doc = lsp.TextDocumentIdentifier(uri)
    await open_document(client, uri, "example/Pose pose\n---\nbool success\n")
    assert "Unknown ROS package" in client.diagnostics[uri][0].message
    sections = await client.text_document_document_symbol_async(lsp.DocumentSymbolParams(doc))
    assert [section.name for section in sections] == ["Request", "Response"]
    assert [section.children[0].name for section in sections] == ["pose", "success"]

    folder = lsp.WorkspaceFolder(extra.as_uri(), "extra")
    client.workspace_did_change_workspace_folders(
        lsp.DidChangeWorkspaceFoldersParams(
            lsp.WorkspaceFoldersChangeEvent(added=[folder], removed=[])
        )
    )
    await wait_for_diagnostics(client, uri)
    assert not client.diagnostics[uri]
    definition = await client.text_document_definition_async(
        lsp.DefinitionParams(doc, lsp.Position(0, 9))
    )
    assert definition.uri == message.as_uri()

    client.workspace_did_change_workspace_folders(
        lsp.DidChangeWorkspaceFoldersParams(
            lsp.WorkspaceFoldersChangeEvent(added=[], removed=[folder])
        )
    )
    await wait_for_diagnostics(client, uri)
    assert "Unknown ROS package" in client.diagnostics[uri][0].message


@pytest.mark.asyncio
@pytest.mark.parametrize("client", [True], indirect=True, ids=["legacy-client"])
async def test_client_options(client: LanguageClient, tmp_path: Path):
    uri = (tmp_path / "local/srv/Test.srv").as_uri()
    doc = lsp.TextDocumentIdentifier(uri)
    await open_document(client, uri, "missing/Pose pose\n---\nbool success\n")
    assert not client.diagnostics[uri]
    symbols = await client.text_document_document_symbol_async(lsp.DocumentSymbolParams(doc))
    assert [(symbol.name, symbol.container_name) for symbol in symbols] == [
        ("pose", "Request"),
        ("success", "Response"),
    ]
    assert all(symbol.location.uri == uri for symbol in symbols)
    await replace_document(client, uri, 2, "bad__pkg/Pose pose\n---\n")
    errors = client.diagnostics[uri]
    assert len(errors) == 1
    assert errors[0].severity == lsp.DiagnosticSeverity.Error
    assert "Invalid package name" in errors[0].message
