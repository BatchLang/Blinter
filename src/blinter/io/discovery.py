"""Batch file discovery in directories and paths."""

import os
from pathlib import Path
import stat
import threading
from typing import List, Optional, Union

from blinter.constants import MAX_SCAN_FILES
from blinter.logging_config import logger

_BATCH_SUFFIXES = frozenset({".bat", ".cmd"})
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_FILE_ATTRIBUTE_DIRECTORY = 0x10
_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
_RESERVED_DOS_DEVICES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        "conin$",
        "conout$",
        *(f"com{number}" for number in range(1, 10)),
        *(f"lpt{number}" for number in range(1, 10)),
    }
)


def _path_text(path: Path | str) -> str:
    """Return a path string with forward slashes folded to backslashes."""
    return os.fspath(path).replace("/", "\\")


def is_unc_path(path: Path | str) -> bool:
    """Return True for a UNC path, including ``\\\\?\\UNC\\`` forms.

    The ``UNC`` prefix is matched case-insensitively. ``Path.resolve`` on
    Windows calls ``GetFinalPathNameByHandle``, which opens the path. Callers
    must reject these strings before resolve or exists.
    """
    lower = _path_text(path).lower()
    if lower.startswith("\\\\?\\unc\\") or lower.startswith("\\\\.\\unc\\"):
        return True
    if lower.startswith("\\\\?\\") or lower.startswith("\\\\.\\"):
        return False
    return lower.startswith("\\\\")


def is_device_path(path: Path | str) -> bool:
    """Return True for ``\\\\.\\`` devices and non-drive ``\\\\?\\`` paths.

    ``\\\\?\\C:\\`` is an extended drive path and may be resolved. ``\\\\.\\pipe``
    and ``\\\\?\\Volume{...}`` must not be opened.
    """
    if is_unc_path(path):
        return False
    text = _path_text(path)
    lower = text.lower()
    if lower.startswith("\\\\.\\"):
        return True
    if not lower.startswith("\\\\?\\"):
        return False
    rest = text[4:]
    return not (len(rest) >= 2 and rest[0].isalpha() and rest[1] == ":")


def is_reserved_device_name(path: Path | str) -> bool:
    """Return True when the final component is a DOS device such as ``NUL.bat``.

    Windows opens ``C:\\scan\\NUL.bat`` as ``\\\\.\\NUL``. ``COM1.bat`` can
    block on the serial port. The check uses the name only.
    """
    text = _path_text(path).rstrip("\\")
    name = text.split("\\")[-1].rstrip(" .")
    if ":" in name:
        name = name.split(":", 1)[0]
    stem = name.split(".", 1)[0].lower()
    return bool(stem) and stem in _RESERVED_DOS_DEVICES


def refuses_open(path: Path | str) -> bool:
    """Return True when the path must not be resolved or tested for existence."""
    return is_unc_path(path) or is_device_path(path) or is_reserved_device_name(path)


_MAX_SYMLINK_HOPS = 40


_LEXICAL_LOCK = threading.Lock()
_LEXICAL_LONG_PATHS: dict[str, str] = {}


def _expanded_prefix(path: Path) -> Path:
    """Return the long form of one existing non-reparse prefix."""
    key = os.path.normcase(os.fspath(path))
    with _LEXICAL_LOCK:
        cached = _LEXICAL_LONG_PATHS.get(key)
    if cached is not None:
        return Path(cached)
    try:
        expanded = os.fspath(path.resolve())
    except OSError as resolve_error:
        logger.debug("Could not expand %s: %s", path, resolve_error)
        expanded = os.fspath(path)
    with _LEXICAL_LOCK:
        _LEXICAL_LONG_PATHS[key] = expanded
    return Path(expanded)


def _next_long_component(
    current: Path, part: str, hit_reparse: bool
) -> tuple[Path, bool]:
    """Expand one 8.3 component, and stop once a reparse point is reached."""
    nxt = current / part
    if hit_reparse or "~" not in part:
        return nxt, hit_reparse
    if _is_reparse_directory(nxt):
        logger.debug("Leaving 8.3 expansion at reparse point %s", nxt)
        return nxt, True
    return _expanded_prefix(nxt), False


def _windows_long_lexical(absolute: str) -> str:
    """Expand 8.3 names without following a symlink or junction.

    ``Path.resolve`` on a short name such as ``RUNNER~1`` is the long name.
    Doing that through a reparse point would hide the link, so expansion
    stops at the first one. Only a component that contains ``~`` is expanded.
    Shared prefixes are expanded once per process.
    """
    parts = Path(absolute).parts
    if len(parts) < 2:
        return absolute
    current = Path(parts[0])
    hit_reparse = False
    for part in parts[1:]:
        current, hit_reparse = _next_long_component(current, part, hit_reparse)
    return os.fspath(current)


def _lexical_path(path: Path) -> Path:
    """Return an absolute path with ``.`` and ``..`` collapsed and links intact."""
    absolute = os.path.abspath(os.fspath(path))
    if os.name == "nt" and not refuses_open(absolute):
        absolute = _windows_long_lexical(absolute)
    return Path(os.path.normcase(os.path.normpath(absolute)))


def _is_prefix_of(prefix: Path, full: Path) -> bool:
    """Return True when ``prefix`` is ``full`` or a lexical parent of it."""
    try:
        _lexical_path(full).relative_to(_lexical_path(prefix))
    except ValueError:
        return False
    return True


def _substitute_root_alias(absolute: str, other: Path) -> Optional[str]:
    """Follow one ancestor link whose target is a prefix of ``other``.

    macOS ``/var`` points at ``/private/var``. A scan root from ``resolve()``
    uses the private spelling, so the original path looks outside it. Only a
    link that names that spelling is followed. A link that merely lands inside
    the root stays unread, and the final component is never stat'd.
    """
    parts = Path(absolute).parts
    if len(parts) < 3:
        return None
    walked = Path(parts[0])
    for index, part in enumerate(parts[1:-1], start=1):
        walked = walked / part
        try:
            target = _symlink_target(walked)
        except OSError as link_error:
            logger.debug("Could not read ancestor link %s: %s", walked, link_error)
            return None
        if target is None or refuses_open(target) or not _is_prefix_of(target, other):
            continue
        rest = parts[index + 1 :]
        return os.fspath(_lexical_path(target.joinpath(*rest)))
    return None


def _aliased_lexical(path: Path, other: Path) -> Path:
    """Return ``path`` after ancestor aliases of ``other`` are spelled the same."""
    current = _lexical_path(path)
    for _hop in range(_MAX_SYMLINK_HOPS):
        replaced = _substitute_root_alias(os.fspath(current), other)
        if replaced is None:
            return current
        current = Path(replaced)
    logger.debug("Ancestor alias chain exceeded %s hops at %s", _MAX_SYMLINK_HOPS, path)
    return current


def _containment_paths(path: Path, root: Path) -> Optional[tuple[Path, Path]]:
    """Return lexical path and root when ``path`` is inside ``root``.

    The pair uses one spelling when the only difference is an ancestor symlink
    such as ``/var`` and ``/private/var``. ``None`` means ``path`` is outside.
    """
    root_lexical = _lexical_path(root)
    path_lexical = _lexical_path(path)
    try:
        path_lexical.relative_to(root_lexical)
    except ValueError:
        path_lexical = _aliased_lexical(path, root_lexical)
        root_lexical = _aliased_lexical(root, path_lexical)
        try:
            path_lexical.relative_to(root_lexical)
        except ValueError:
            return None
    return path_lexical, root_lexical


def _lexically_inside(path: Path, root: Path) -> bool:
    """Return True when ``path`` is ``root`` or a lexical child of it."""
    return _containment_paths(path, root) is not None


def _without_extended_prefix(path: Path) -> Path:
    """Strip ``\\\\?\\`` from a drive path so it can be compared with the root."""
    text = _path_text(path)
    if text.lower().startswith("\\\\?\\") and len(text) > 6:
        rest = text[4:]
        if rest[0].isalpha() and rest[1] == ":":
            return Path(rest)
    return path


def _joined_target(target: Path, link: Path) -> Path:
    """Return an absolute link target without opening it.

    A UNC or device target is not absolute on POSIX, where ``\\`` is just
    another character. Joining it onto the link's parent would hide the
    refusal. Keep that string as read from the link.
    """
    if refuses_open(target):
        return target
    opened = _without_extended_prefix(target)
    if opened.is_absolute():
        return opened
    return link.parent / opened


def _read_junction_target(path: Path) -> Optional[Path]:
    """Return a directory junction's target, or None when ``path`` is not one.

    ``lstat`` and ``readlink`` do not open the target. ``Path.is_junction`` is
    not used because it is missing on Python 3.11.
    """
    stat_result = path.lstat()
    tag_obj: object = getattr(stat_result, "st_reparse_tag", None)
    if tag_obj != _IO_REPARSE_TAG_MOUNT_POINT:
        return None
    return path.readlink()


def _symlink_target(path: Path) -> Optional[Path]:
    """Return a symlink or junction target, or None when ``path`` is neither.

    ``readlink`` does not open the target. A symlink that cannot be read raises
    ``OSError``. A path that cannot be classified is treated as not a link so
    a parent directory we cannot stat does not reject the scan. ``is_symlink()
    is not True`` is not enough to ignore a junction: cmd.exe follows those.
    """
    try:
        is_link = path.is_symlink()
    except OSError as link_error:
        logger.debug("Could not stat %s: %s", path, link_error)
        return None
    target: Optional[Path]
    if is_link is True:
        target = path.readlink()
    else:
        try:
            target = _read_junction_target(path)
        except (FileNotFoundError, PermissionError) as missing:
            logger.debug("Could not stat %s: %s", path, missing)
            return None
        if target is None:
            return None
    return _joined_target(target, path)


def _chain_from(start: Path, root: Optional[Path]) -> bool:
    """Return True when the link chain at ``start`` must not be opened."""
    current = start
    seen: set[str] = set()
    for _hop in range(_MAX_SYMLINK_HOPS):
        try:
            target = _symlink_target(current)
        except OSError as link_error:
            logger.debug("Could not read symlink %s: %s", current, link_error)
            return True
        if target is None:
            return False
        if refuses_open(target):
            logger.debug("Symlink target must not be opened: %s -> %s", current, target)
            return True
        if root is not None and not _lexically_inside(target, root):
            logger.debug("Symlink target leaves scan root: %s -> %s", current, target)
            return True
        key = os.path.normcase(os.path.normpath(os.fspath(target)))
        if key in seen:
            logger.debug("Symlink loop at %s", current)
            return True
        seen.add(key)
        current = Path(key)
    logger.debug("Symlink chain exceeded %s hops at %s", _MAX_SYMLINK_HOPS, start)
    return True


def _components_from_anchor(path: Path) -> tuple[Path, ...]:
    """Return ``path`` and each ancestor, starting at the drive or UNC anchor.

    ``..`` is collapsed first. cmd.exe does that before it follows a junction,
    so ``junction\\..\\inside.bat`` does not name the junction.
    """
    parts = _lexical_path(path).parts
    if not parts:
        return ()
    current = Path(parts[0])
    built: list[Path] = [current]
    for part in parts[1:]:
        current = current / part
        built.append(current)
    return tuple(built)


def _ancestor_chain_blocks(path: Path) -> bool:
    """Return True when ``path`` or an ancestor is a link that must not be opened.

    The walk starts at the anchor. An escaping junction returns before any
    component nested under it is stated.
    """
    for component in _components_from_anchor(path):
        if refuses_open(component) or _link_leaves_parent(component):
            return True
        if _chain_from(component, None):
            return True
    return False


def _chain_under_root(path: Path, root: Path) -> bool:
    """Return True when ``path`` leaves ``root``.

    ``..`` is collapsed first. cmd.exe does that before it follows a junction,
    so ``junction\\..\\inside.bat`` still names ``inside.bat``. A junction on the
    collapsed path is read with ``readlink`` before ``resolve``. A path that is
    already outside the root is refused before it is stat'd.
    """
    contained = _containment_paths(path, root)
    if contained is None:
        logger.debug("Path is lexically outside scan root: %s", path)
        return True
    path_lexical, root_lexical = contained
    if container_escapes(root_lexical):
        return True
    relative = path_lexical.relative_to(root_lexical)
    current = root_lexical
    for part in relative.parts:
        current = current / part
        if refuses_open(current) or _link_leaves_parent(current):
            return True
        if _chain_from(current, root):
            return True
    return False


def _link_leaves_parent(path: Path) -> bool:
    """True when ``path`` is a link whose target sits outside its parent.

    ``lstat`` and ``readlink`` do not open the target. A junction from
    ``Application Data`` to ``AppData\\Roaming`` stays inside the parent.
    """
    try:
        target = _symlink_target(path)
    except OSError as link_error:
        logger.debug("Could not read link %s: %s", path, link_error)
        return True
    if target is None:
        return False
    parent = path.parent
    if parent == path:
        return False
    inside = _lexically_inside(target, parent)
    if not inside:
        logger.debug("Link target leaves parent: %s -> %s", path, target)
    return not inside


def container_escapes(path: Path | str) -> bool:
    """True when a directory from the anchor through ``path`` leaves via a junction.

    The walk stops at the first escaping link or reserved device name, so a
    nested file is not stated. ``..`` is collapsed first.
    """
    for component in _components_from_anchor(Path(path)):
        if refuses_open(component) or _link_leaves_parent(component):
            return True
    return False


def _is_directory_link(path: Path) -> bool:
    """True when ``path`` is a directory symlink or junction."""
    try:
        target = _symlink_target(path)
    except OSError as link_error:
        logger.debug("Could not classify %s: %s", path, link_error)
        return True
    if target is None:
        return False
    try:
        stat_result = path.lstat()
    except OSError as link_error:
        logger.debug("Could not stat %s: %s", path, link_error)
        return True
    attributes: object = getattr(stat_result, "st_file_attributes", 0)
    if isinstance(attributes, int) and not isinstance(attributes, bool):
        return bool(attributes & _FILE_ATTRIBUTE_DIRECTORY)
    return stat.S_ISDIR(stat_result.st_mode)


def lexical_link_root(path: Path | str) -> Optional[Path]:
    """Return the lexical directory when ``path`` is reached through a directory link.

    ``None`` means there is no directory junction on the last step, so the
    caller may resolve a normal path or a file symlink.
    """
    lexical = _lexical_path(Path(path))
    if _is_directory_link(lexical):
        return lexical
    parent = lexical.parent
    if parent != lexical and _is_directory_link(parent):
        return parent
    return None


def symlink_chain_blocks(path: Path, root: Path | str | None = None) -> bool:
    """Return True when ``path`` must not be resolved or tested for existence.

    A symlink or directory junction is inspected with ``readlink`` before
    ``resolve`` or ``exists``. A UNC or device target is refused. When ``root``
    is set, a path or link target that is lexically outside that directory is
    refused as well. An escaping junction above ``root`` is refused before a
    file under that root is stat'd.
    """
    root_path = Path(root) if isinstance(root, str) else root
    if refuses_open(path):
        return True
    if root_path is None:
        return _ancestor_chain_blocks(path)
    if refuses_open(root_path):
        return True
    return _chain_under_root(path, root_path)


def _raise_scan_error(error: OSError) -> None:
    """Re-raise a directory listing error so an unreadable scan is not empty."""
    raise error


def _is_reparse_directory(path: Path) -> bool:
    """Return True for a symlink, junction, or other directory reparse point."""
    try:
        if path.is_symlink():
            return True
        junction_attr: object = getattr(path, "is_junction", None)
        junction_result: object = False
        if callable(junction_attr):
            junction_result = junction_attr()
        if junction_result is True:
            return True
        stat_result = path.lstat()
    except PermissionError:
        raise
    except OSError:
        return True
    attributes_obj: object = getattr(stat_result, "st_file_attributes", 0)
    if isinstance(attributes_obj, int) and not isinstance(attributes_obj, bool):
        return bool(attributes_obj & _FILE_ATTRIBUTE_REPARSE_POINT)
    return False


def _resolved_is_under_root(resolved: Path, root_resolved: Path) -> bool:
    """Return True when resolved is inside root_resolved."""
    try:
        resolved.relative_to(root_resolved)
        return True
    except ValueError:
        return False


def _symlink_target_inside(path: Path, root_resolved: Path) -> bool:
    """Return True when a symlink's target stays inside ``root_resolved``."""
    link_target = path.readlink()
    resolved_target = (
        link_target if link_target.is_absolute() else path.parent / link_target
    )
    if refuses_open(resolved_target) or symlink_chain_blocks(
        resolved_target, root_resolved
    ):
        logger.debug("Not resolving symlink target %s", resolved_target)
        return False
    try:
        resolved_target = resolved_target.resolve()
    except OSError:
        return False
    return _resolved_is_under_root(resolved_target, root_resolved)


def is_path_under_root(path: Path, root: Path) -> bool:
    """Return True when path resolves inside root without symlink escape."""
    try:
        if refuses_open(path) or refuses_open(root):
            raise ValueError("path was not opened")
        candidate = path if path.is_absolute() else Path.cwd() / path
        if symlink_chain_blocks(root) or symlink_chain_blocks(candidate, root):
            logger.debug("Not resolving symlink chain for %s", candidate)
            return False
        root_resolved = root.resolve()
        resolved = candidate.resolve()

        if not _resolved_is_under_root(resolved, root_resolved):
            return False

        try:
            relative = resolved.relative_to(root_resolved)
        except ValueError:
            return False

        # Only inspect symlinks on the path from root to the candidate. Ancestor
        # symlinks (e.g. macOS /var -> /private/var) must not fail containment.
        current = root_resolved
        for part in relative.parts:
            next_path = current / part
            if next_path.is_symlink() and not _symlink_target_inside(
                next_path, root_resolved
            ):
                return False
            current = next_path

        return True
    except (OSError, ValueError) as path_error:
        logger.debug("Path %s is not under root %s: %s", path, root, path_error)
        return False


def find_batch_files(
    path: Union[str, Path],
    recursive: bool = True,
    root: Optional[Path] = None,
    max_scan_files: int = MAX_SCAN_FILES,
) -> List[Path]:
    """
    Find all batch files (.bat and .cmd) in a directory or return single file.

    Args:
        path: Path to file or directory to search
        recursive: Whether to search subdirectories recursively (default: True)
        root: When set, only return files that resolve inside this directory
        max_scan_files: Maximum batch files returned from a directory scan (default: 1000)

    Returns:
        List of Path objects representing batch files found

    Raises:
        FileNotFoundError: If the path doesn't exist
        ValueError: If path is not a file or directory, or must not be opened
        OSError: If a directory in the scan cannot be listed
    """
    path_obj = Path(path)

    if refuses_open(path_obj):
        raise ValueError(
            f"Path was not opened: '{path}'. UNC and device paths are not scanned."
        )
    if root is not None and symlink_chain_blocks(path_obj, root):
        return []
    if container_escapes(path_obj) or symlink_chain_blocks(path_obj):
        raise ValueError(
            f"Path was not opened: '{path}'. UNC and device paths are not scanned."
        )

    if not path_obj.exists():
        raise FileNotFoundError(f"Path not found: {path}")

    if path_obj.is_file():
        # Return single file if it's a batch file
        if path_obj.suffix.lower() in _BATCH_SUFFIXES:
            if root is not None and not is_path_under_root(path_obj, root):
                return []
            return [path_obj]
        raise ValueError(f"File '{path}' is not a batch file (.bat or .cmd)")

    if path_obj.is_dir():
        batch_files = _collect_batch_files(path_obj, recursive=recursive)

        if root is not None:
            batch_files = [
                batch_file
                for batch_file in batch_files
                if is_path_under_root(batch_file, root)
            ]

        if len(batch_files) > max_scan_files:
            raise ValueError(
                f"Directory scan found {len(batch_files)} batch files, "
                f"exceeding the limit of {max_scan_files}. "
                "Use a narrower path, disable recursive scanning, "
                "or increase max_scan_files in blinter.ini."
            )

        # Sort for consistent output
        batch_files.sort()
        return batch_files

    raise ValueError(f"Path '{path}' is neither a file nor a directory")


def _is_batch_file(path: Path) -> bool:
    """Return True for a real batch file, not a symlink to one."""
    if path.suffix.lower() not in _BATCH_SUFFIXES:
        return False
    if refuses_open(path):
        logger.debug("Skipping device path %s", path)
        return False
    try:
        if path.is_symlink():
            return False
        return path.is_file()
    except PermissionError:
        logger.debug("Cannot stat %s", path)
        raise
    except FileNotFoundError:
        logger.debug("Batch path disappeared before it could be classified: %s", path)
        return False
    except OSError:
        logger.warning("Cannot classify batch path %s", path)
        raise


def _collect_batch_files(root: Path, *, recursive: bool) -> List[Path]:
    """Return batch files under root without following symlinks or junctions."""
    batch_files: List[Path] = []
    if not recursive:
        children = list(root.iterdir())
        for candidate in children:
            if _is_reparse_directory(candidate):
                continue
            if _is_batch_file(candidate):
                batch_files.append(candidate)
        return batch_files

    for dirpath, dirnames, filenames in os.walk(
        root, followlinks=False, onerror=_raise_scan_error
    ):
        current = Path(dirpath)
        kept: List[str] = []
        for name in dirnames:
            child = current / name
            if _is_reparse_directory(child):
                logger.debug("Skipping reparse directory %s", child)
                continue
            kept.append(name)
        dirnames[:] = kept
        for name in filenames:
            candidate = current / name
            if _is_batch_file(candidate):
                batch_files.append(candidate)
    return batch_files
