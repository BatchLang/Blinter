"""Follow-calls processing for scripts reached from a primary batch file."""

from pathlib import Path
from typing import List, Optional, Tuple

from blinter.constants import MAX_FOLLOW_CALL_DEPTH, MAX_FOLLOW_CALL_FILES
from blinter.engine.dependencies import _extract_called_scripts
from blinter.engine.lines_cache import get_cached_lines
from blinter.engine.linter import lint_batch_file
from blinter.io.discovery import (
    container_escapes,
    is_path_under_root,
    refuses_open,
    symlink_chain_blocks,
)
from blinter.logging_config import logger
from blinter.models import BlinterConfig, ProcessingState

_FILE_PROCESSING_ERRORS: Tuple[type[BaseException], ...] = (
    FileNotFoundError,
    PermissionError,
    OSError,
    ValueError,
    TypeError,
)


def _record_skipped_file(
    skipped_files: List[Tuple[str, str]],
    batch_file: Path,
    reason: str,
) -> None:
    """Record a file that could not be processed."""
    skipped_files.append((str(batch_file), reason))
    logger.warning("Could not process '%s': %s", batch_file, reason)


def _resolved_called_script(
    called_script: Path,
    config: BlinterConfig,
    state: ProcessingState,
) -> Optional[Path]:
    """Return a called script's resolved path, or None when it is not linted."""
    if (
        refuses_open(called_script)
        or symlink_chain_blocks(called_script, config.scan_root)
        or container_escapes(called_script)
    ):
        logger.debug(
            "Skipping called script that must not be opened: %s", called_script
        )
        return None
    try:
        resolved_called = called_script.resolve()
    except _FILE_PROCESSING_ERRORS as resolve_error:
        _record_skipped_file(state.skipped_files, called_script, str(resolve_error))
        return None
    if resolved_called in state.processed_files:
        return None
    if len(state.processed_files) >= MAX_FOLLOW_CALL_FILES:
        logger.warning(
            "Follow-calls file limit (%d) reached; skipping %s",
            MAX_FOLLOW_CALL_FILES,
            called_script,
        )
        return None
    if config.scan_root is not None and not is_path_under_root(
        called_script, Path(config.scan_root)
    ):
        logger.debug("Skipping called script outside scan root: %s", called_script)
        return None
    return resolved_called


def _process_single_called_script(
    called_script: Path,
    config: BlinterConfig,
    state: ProcessingState,
    parent_path: str,
) -> Tuple[int, int]:
    """
    Process a single called script.

    A called script that cannot be read is recorded in ``state.skipped_files``
    so the CLI exits 1. A path that must not be opened is skipped without that.

    Returns:
        Tuple of (files_processed, files_with_errors)
    """
    resolved_called = _resolved_called_script(called_script, config, state)
    if resolved_called is None:
        return (0, 0)

    try:
        called_issues = lint_batch_file(
            str(called_script),
            config=config,
            lines_cache=state.lines_cache,
        )
        state.file_results[str(called_script)] = called_issues
        state.all_issues.extend(called_issues)
        state.processed_files.add(resolved_called)

        existing_paths = {path for path, _parent in state.processed_file_paths}
        called_path_str = str(called_script)
        if called_path_str not in existing_paths:
            state.processed_file_paths.append((called_path_str, parent_path))

        has_fatal = any(
            config.is_fatal_severity(issue.rule.severity) for issue in called_issues
        )
        return (1, 1 if has_fatal else 0)

    except _FILE_PROCESSING_ERRORS as called_error:
        _record_skipped_file(state.skipped_files, called_script, str(called_error))
        return (0, 0)
    except Exception as internal_error:
        logger.exception(
            "Internal error linting called script '%s'",
            called_script,
        )
        _record_skipped_file(
            state.skipped_files,
            called_script,
            f"internal lint error: {internal_error}",
        )
        return (0, 0)


def _process_called_scripts(
    batch_file: Path,
    config: BlinterConfig,
    state: ProcessingState,
    depth: int = 0,
) -> Tuple[int, int]:
    """
    Process all called scripts for a batch file.

    Args:
        batch_file: The batch file to extract called scripts from
        config: Configuration settings
        state: Processing state container

    Returns:
        Tuple of (files_processed, files_with_errors)
    """
    if (
        refuses_open(batch_file)
        or symlink_chain_blocks(batch_file, config.scan_root)
        or container_escapes(batch_file)
    ):
        logger.debug("Skipping called script that must not be opened: %s", batch_file)
        return 0, 0
    try:
        resolved_file = batch_file.resolve()
    except _FILE_PROCESSING_ERRORS as resolve_error:
        _record_skipped_file(state.skipped_files, batch_file, str(resolve_error))
        return 0, 0
    if resolved_file in state.expanded_files:
        logger.debug("Skipping already-expanded called script: %s", batch_file)
        return 0, 0

    if depth > MAX_FOLLOW_CALL_DEPTH:
        logger.warning(
            "Follow-calls depth limit (%d) reached at %s",
            MAX_FOLLOW_CALL_DEPTH,
            batch_file,
        )
        return 0, 0

    state.expanded_files.add(resolved_file)

    files_processed = 0
    files_with_errors = 0
    called_scripts = _extract_called_scripts(
        batch_file,
        scan_root=config.scan_root,
        lines=get_cached_lines(state.lines_cache, batch_file),
        skipped_files=state.skipped_files,
    )

    for called_script in called_scripts:
        if len(state.processed_files) >= MAX_FOLLOW_CALL_FILES:
            logger.warning(
                "Follow-calls file limit (%d) reached; stopping at %s",
                MAX_FOLLOW_CALL_FILES,
                batch_file,
            )
            break
        result = _process_single_called_script(
            called_script,
            config,
            state,
            str(batch_file),
        )
        files_processed += result[0]
        files_with_errors += result[1]
        nested = _process_called_scripts(
            called_script,
            config,
            state,
            depth + 1,
        )
        files_processed += nested[0]
        files_with_errors += nested[1]

    return files_processed, files_with_errors
