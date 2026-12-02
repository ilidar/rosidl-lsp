import logging
import re
from pathlib import Path

from lsprotocol import types as lsp
from pygls.lsp.server import LanguageServer
from pygls.uris import to_fs_path

from . import __version__
from .index import CONFIG, RESOURCE_INDEX, InterfaceIndex, containing_package, parse_prefixes
from .parser import INTERFACE_SUFFIXES, PRIMITIVES, Document
from .validator import reference_errors, semantic_errors


class Server(LanguageServer):
    def __init__(self):
        super().__init__("rosidl-lsp", __version__)
        self.index = InterfaceIndex()
        self._prefixes: list[Path] = []
        self._warn_on_unknown_packages = True
        self._workspace_folders_active = False

    def configure(self, params: lsp.InitializeParams) -> None:
        options = params.initialization_options
        if not isinstance(options, dict):
            options = {}
        self._prefixes = parse_prefixes(options.get("prefixes"))
        self._warn_on_unknown_packages = options.get("warnOnUnknownPackages") is not False
        self._workspace_folders_active = bool(params.workspace_folders)
        self.refresh()

    def refresh(self, folders_changed: bool = False) -> None:
        if folders_changed:
            self._workspace_folders_active = True
        roots = [to_fs_path(folder.uri) for folder in self.workspace.folders.values()]
        if not roots and not self._workspace_folders_active:
            roots = [self.workspace.root_path]
        self.index.refresh([Path(root) for root in roots if root], self._prefixes)

    def diagnostics(self, document: Document, path: Path) -> list[lsp.Diagnostic]:
        return (
            document.syntax_errors(path)
            + semantic_errors(document, path)
            + reference_errors(document, path, self.index, self._warn_on_unknown_packages)
        )


server = Server()


def interface_path(uri: str) -> Path | None:
    path = to_fs_path(uri)
    if path and Path(path).suffix in INTERFACE_SUFFIXES:
        return Path(path)
    return None


def get_document(uri: str) -> Document:
    return Document(server.workspace.get_text_document(uri))


def target_at(params: lsp.DefinitionParams | lsp.HoverParams) -> tuple[Path, lsp.Range] | None:
    uri = params.text_document.uri
    path = interface_path(uri)
    if path is None:
        return None
    document = get_document(uri)
    node = document.reference_at(params.position)
    if node is None:
        return None
    target = server.index.resolve(document.text(node), containing_package(path))
    return (target, document.range(node)) if target else None


@server.feature(lsp.INITIALIZE)
def initialize(params: lsp.InitializeParams):
    server.configure(params)


@server.feature(lsp.INITIALIZED)
def initialized(_params: lsp.InitializedParams):
    workspace = server.client_capabilities.workspace
    watched = workspace.did_change_watched_files if workspace else None
    if not watched or not watched.dynamic_registration:
        return
    patterns = (
        "**/*.msg",
        "**/{package.xml,COLCON_IGNORE,AMENT_IGNORE}",
        f"**/{CONFIG}",
        f"**/{RESOURCE_INDEX}/*",
    )
    registration = lsp.Registration(
        id="rosidl-files",
        method=lsp.WORKSPACE_DID_CHANGE_WATCHED_FILES,
        register_options=lsp.DidChangeWatchedFilesRegistrationOptions(
            watchers=[lsp.FileSystemWatcher(glob_pattern=pattern) for pattern in patterns]
        ),
    )
    server.client_register_capability(lsp.RegistrationParams(registrations=[registration]))


def publish(uri: str) -> None:
    path = interface_path(uri)
    if path is None:
        return
    document = get_document(uri)
    server.text_document_publish_diagnostics(
        lsp.PublishDiagnosticsParams(
            uri=uri,
            diagnostics=server.diagnostics(document, path),
            version=document.version,
        )
    )


@server.feature(lsp.TEXT_DOCUMENT_DID_OPEN)
@server.feature(lsp.TEXT_DOCUMENT_DID_CHANGE)
def changed(params: lsp.DidOpenTextDocumentParams | lsp.DidChangeTextDocumentParams):
    publish(params.text_document.uri)


@server.feature(lsp.TEXT_DOCUMENT_DID_CLOSE)
def closed(params: lsp.DidCloseTextDocumentParams):
    uri = params.text_document.uri
    if interface_path(uri) is None:
        return
    server.text_document_publish_diagnostics(
        lsp.PublishDiagnosticsParams(
            uri=params.text_document.uri,
            diagnostics=[],
        )
    )


@server.feature(lsp.TEXT_DOCUMENT_DID_SAVE)
@server.feature(lsp.WORKSPACE_DID_CHANGE_WATCHED_FILES)
@server.feature(lsp.WORKSPACE_DID_CHANGE_WORKSPACE_FOLDERS)
def files_changed(params):
    if isinstance(params, lsp.DidSaveTextDocumentParams):
        path = to_fs_path(params.text_document.uri)
        if not path or not affects_index(Path(path)):
            return
        file = Path(path)
        if (
            file.suffix == ".msg"
            and server.index.resolve(file.stem, containing_package(file)) == file
        ):
            return
    elif isinstance(params, lsp.DidChangeWatchedFilesParams) and not any(
        (path := to_fs_path(change.uri))
        and affects_index(Path(path))
        and not (Path(path).suffix == ".msg" and change.type == lsp.FileChangeType.Changed)
        for change in params.changes
    ):
        return
    server.refresh(folders_changed=isinstance(params, lsp.DidChangeWorkspaceFoldersParams))
    for document in server.workspace.text_documents.values():
        publish(document.uri)


def affects_index(path: Path) -> bool:
    return (
        path.suffix == ".msg"
        or path.name in {"package.xml", "COLCON_IGNORE", "AMENT_IGNORE", CONFIG}
        or path.parent.as_posix().endswith(f"/{RESOURCE_INDEX}")
    )


@server.feature(lsp.TEXT_DOCUMENT_DEFINITION)
def definition(params: lsp.DefinitionParams):
    result = target_at(params)
    if result:
        target, _ = result
        return lsp.Location(target.as_uri(), lsp.Range(lsp.Position(0, 0), lsp.Position(0, 0)))
    return None


@server.feature(lsp.TEXT_DOCUMENT_HOVER)
def hover(params: lsp.HoverParams):
    result = target_at(params)
    if not result:
        return None
    target, span = result
    try:
        source = server.workspace.get_text_document(target.as_uri()).source
    except (OSError, UnicodeError):
        return None
    capabilities = server.client_capabilities.text_document
    formats = capabilities.hover.content_format if capabilities and capabilities.hover else None
    if formats and formats[0] == lsp.MarkupKind.PlainText:
        return lsp.Hover(lsp.MarkupContent(lsp.MarkupKind.PlainText, source), span)
    fence = "`" * max(3, max((len(match) + 1 for match in re.findall(r"`+", source)), default=0))
    return lsp.Hover(
        lsp.MarkupContent(lsp.MarkupKind.Markdown, f"{fence}rosidl\n{source}\n{fence}"), span
    )


@server.feature(lsp.TEXT_DOCUMENT_COMPLETION, lsp.CompletionOptions(trigger_characters=["/"]))
def completion(params: lsp.CompletionParams):
    path = interface_path(params.text_document.uri)
    if path is None:
        return []
    document = get_document(params.text_document.uri)
    result = document.completion_range(params.position)
    if result is None:
        return []
    prefix, span = result
    context = containing_package(path)
    candidates = server.index.message_types(context, prefix)
    return [
        lsp.CompletionItem(
            label=name,
            kind=lsp.CompletionItemKind.Keyword
            if name in PRIMITIVES
            else lsp.CompletionItemKind.Struct,
            text_edit=lsp.TextEdit(span, name),
        )
        for name in [*PRIMITIVES, *candidates]
        if name.startswith(prefix)
    ]


@server.feature(lsp.TEXT_DOCUMENT_DOCUMENT_SYMBOL)
def symbols(params: lsp.DocumentSymbolParams):
    path = interface_path(params.text_document.uri)
    if path is None:
        return []
    uri = params.text_document.uri
    result = get_document(uri).symbols(path)
    capabilities = server.client_capabilities.text_document
    symbol_caps = capabilities.document_symbol if capabilities else None
    if symbol_caps and symbol_caps.hierarchical_document_symbol_support:
        return result
    flat = []
    for symbol in result:
        children = symbol.children
        if children is not None:
            flat.extend(
                lsp.SymbolInformation(
                    name=child.name,
                    kind=child.kind,
                    location=lsp.Location(uri, child.range),
                    container_name=symbol.name,
                )
                for child in children
            )
        else:
            flat.append(
                lsp.SymbolInformation(
                    name=symbol.name, kind=symbol.kind, location=lsp.Location(uri, symbol.range)
                )
            )
    return flat


def main():
    logging.basicConfig(level=logging.WARNING)
    server.start_io()
