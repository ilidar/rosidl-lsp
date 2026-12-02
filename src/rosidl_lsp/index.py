import json
import logging
import os
import re
from collections.abc import Iterator
from pathlib import Path
from xml.etree import ElementTree

LOG = logging.getLogger(__name__)
RESOURCE_INDEX = "share/ament_index/resource_index/rosidl_interfaces"
CONFIG = "rosidl-lsp.json"
PACKAGE_NAME = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")
INTERFACE_NAME = re.compile(r"[A-Z][A-Za-z0-9]*")


def package_name(directory: Path) -> str | None:
    try:
        name = ElementTree.parse(directory / "package.xml").getroot().findtext("name")
        return name.strip() if name else None
    except (OSError, ElementTree.ParseError, LookupError, ValueError) as error:
        LOG.warning("Cannot read package manifest %s: %s", directory / "package.xml", error)
        return None


def containing_package(path: Path) -> str | None:
    for parent in path.parents:
        try:
            if (parent / "package.xml").is_file():
                return package_name(parent)
        except OSError as error:
            LOG.warning("Cannot inspect package directory %s: %s", parent, error)
    return None


def prefix_paths(roots: list[Path], values: list[Path]) -> list[Path]:
    paths = []
    for value in values:
        try:
            path = value.expanduser()
        except (OSError, RuntimeError, ValueError) as error:
            LOG.warning("Invalid ROS prefix %s: %s", value, error)
            continue
        paths.extend(root / path for root in roots)
    return list(dict.fromkeys(paths))


def parse_prefixes(values: object) -> list[Path]:
    if not isinstance(values, list):
        return []
    return [
        Path(value)
        for value in values
        if isinstance(value, str) and value.strip() and "\0" not in value
    ]


def configured_prefixes(roots: list[Path]) -> list[Path]:
    prefixes = []
    for root in roots:
        path = root / CONFIG
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
            prefixes.extend(prefix_paths([root], parse_prefixes(config["prefixes"])))
        except FileNotFoundError:
            continue
        except (OSError, ValueError, KeyError, TypeError) as error:
            LOG.warning("Invalid %s: %s", path, error)
    return prefixes


def indexed_prefixes(directory: Path) -> list[Path]:
    try:
        if (directory / RESOURCE_INDEX).is_dir():
            return [directory]
        if directory.is_dir():
            return sorted(path for path in directory.iterdir() if (path / RESOURCE_INDEX).is_dir())
    except OSError as error:
        LOG.warning("Cannot inspect ROS installation %s: %s", directory, error)
    return []


def installed_packages(prefix: Path) -> dict[str, dict[str, Path]]:
    packages = {}
    resources = prefix / RESOURCE_INDEX
    try:
        if not resources.is_dir():
            return packages
        registered = sorted(resources.iterdir())
    except OSError as error:
        LOG.warning("Cannot read ROS resource index %s: %s", resources, error)
        return packages
    for resource in registered:
        share = prefix / "share" / resource.name
        entries = {}
        try:
            if not resource.is_file():
                continue
            lines = resource.read_text(encoding="utf-8").splitlines()
            for line in lines:
                relative = Path(line)
                if (
                    len(relative.parts) == 2
                    and relative.parts[0] == "msg"
                    and relative.suffix == ".msg"
                    and (share / relative).is_file()
                ):
                    entries[relative.stem] = share / relative
        except (OSError, UnicodeError) as error:
            LOG.warning("Cannot read ROS resource %s: %s", resource, error)
            continue
        packages[resource.name] = entries
    return packages


def discover_installed(roots: list[Path], prefixes: list[Path]) -> dict[str, dict[str, Path]]:
    explicit = (
        prefix_paths(roots or [Path.cwd()], prefixes) if prefixes else configured_prefixes(roots)
    )
    environment = prefix_paths(
        [Path.cwd()],
        [
            Path(value)
            for value in os.environ.get("AMENT_PREFIX_PATH", "").split(os.pathsep)
            if value
        ],
    )
    if explicit or environment:
        configured = []
        for path in explicit:
            candidates = indexed_prefixes(path)
            if not candidates:
                LOG.warning("No ROS interface index at %s", path)
            configured.extend(candidates)
        locations = configured + environment
    else:
        overlays = [prefix for root in roots for prefix in indexed_prefixes(root / "install")]
        pixi = [prefix for root in roots for prefix in indexed_prefixes(root / ".pixi/envs")]
        system = indexed_prefixes(Path("/opt/ros")) + [Path("/usr")]
        locations = overlays + (pixi or system)

    packages: dict[str, dict[str, Path]] = {}
    for prefix in dict.fromkeys(locations):
        for name, entries in installed_packages(prefix).items():
            if name in packages:
                if not explicit and not environment:
                    LOG.warning(
                        "Ignoring duplicate installed package %s at %s; configure prefixes to select it",
                        name,
                        prefix,
                    )
                continue
            packages[name] = entries
    return packages


def source_packages(roots: list[Path]) -> Iterator[tuple[str, Path]]:
    for root in roots:
        for directory, dirs, files in os.walk(
            root, onerror=lambda error: LOG.warning("Cannot scan workspace: %s", error)
        ):
            dirs[:] = sorted(
                name
                for name in dirs
                if not name.startswith(".")
                and name not in {"build", "install", "log", "__pycache__"}
            )
            path = Path(directory)
            try:
                ignored = (
                    "COLCON_IGNORE" in files
                    or "AMENT_IGNORE" in files
                    or ("share" in dirs and (path / RESOURCE_INDEX).is_dir())
                )
            except OSError as error:
                LOG.warning("Cannot inspect workspace directory %s: %s", path, error)
                ignored = True
            if ignored:
                dirs.clear()
                continue
            if "package.xml" in files:
                dirs.clear()
                name = package_name(path)
                if name:
                    yield name, path


def source_interfaces(path: Path) -> dict[str, Path]:
    try:
        return {
            interface.stem: interface
            for interface in (path / "msg").glob("*.msg")
            if interface.is_file()
        }
    except OSError as error:
        LOG.warning("Cannot scan ROS package %s: %s", path, error)
        return {}


class InterfaceIndex:
    def __init__(self):
        self._packages: dict[str, dict[str, Path]] = {}

    def refresh(self, roots: list[Path], prefixes: list[Path]) -> None:
        roots = list(dict.fromkeys(root.absolute() for root in roots))
        sources: dict[str, dict[str, Path]] = {}
        seen: dict[str, Path] = {}
        for name, path in source_packages(roots):
            if name in seen:
                try:
                    same = path.samefile(seen[name])
                except OSError:
                    same = path == seen[name]
                if not same:
                    LOG.warning("Ignoring duplicate source package %s at %s", name, path)
                continue
            seen[name] = path
            sources[name] = source_interfaces(path)
        self._packages = discover_installed(roots, prefixes) | sources

    def has_package(self, name: str) -> bool:
        return name in self._packages

    def resolve(self, reference: str, context: str | None) -> Path | None:
        package, separator, name = reference.partition("/")
        if not separator:
            package, name = context or "", package
        return self._packages.get(package, {}).get(name)

    def message_types(self, context: str | None, prefix: str = "") -> list[str]:
        candidates = []
        for package, interfaces in self._packages.items():
            if not PACKAGE_NAME.fullmatch(package):
                continue
            for name in interfaces:
                if not INTERFACE_NAME.fullmatch(name):
                    continue
                if package == context:
                    candidates.append(name)
                    if prefix:
                        candidates.append(f"{package}/{name}")
                else:
                    candidates.append(f"{package}/{name}")
        return sorted(name for name in candidates if name.startswith(prefix))
