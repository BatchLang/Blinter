"""Embedded script block detection within batch files."""

from dataclasses import dataclass
import re
from typing import (
    Dict,
    List,
    Optional,
    Set,
    Tuple,
)

from blinter.logging_config import logger
from blinter.parsing.structure import label_key_from_line
from blinter.patterns import (
    BATCH_INDICATORS,
    CSHARP_PATTERNS,
    JSCRIPT_PATTERNS,
    POWERSHELL_PATTERNS,
    VBSCRIPT_PATTERNS,
)

_SCRIPT_TYPE_LABELS = {
    "powershell": "PowerShell",
    "vbscript": "VBScript",
    "csharp": "C#",
    "jscript": "JScript",
}

_SCRIPT_LANGUAGE_PATTERNS: Dict[str, List[str]] = {
    "powershell": POWERSHELL_PATTERNS,
    "vbscript": VBSCRIPT_PATTERNS,
    "csharp": CSHARP_PATTERNS,
    "jscript": JSCRIPT_PATTERNS,
}

# Keep an open block alive. Never used to start a new block, so batch
# ``if exist`` / ``for %i`` still terminate other script types.
_SCRIPT_CONTINUATION_PATTERNS: Dict[str, List[str]] = {
    "powershell": [
        r"^\s*\)",
        r"^\s*\}",
        r"^\s*#",
    ],
    "jscript": [
        r"^\s*if\s*\(",
        r"^\s*for\s*\(",
    ],
    "csharp": [
        r"^\s*if\s*\(",
        r"^\s*for\s*\(",
    ],
}

_ECHO_COMMAND_RE = re.compile(r"^@?echo(?:\s|\(|:)", re.IGNORECASE)
_SET_BATCH_RE = re.compile(
    r'^set(?:\s+/[aApP])?\s+"?[A-Za-z_][A-Za-z0-9_]*\s*=',
    re.IGNORECASE,
)
# ``set name=value`` and ``set "name=value"``. A space before ``=`` is
# VBScript ``Set name = expr``, which must not end an embedded block.
_SET_BATCH_GLUED_RE = re.compile(
    r'^set(?:\s+/[aApP])?\s+"?[A-Za-z_][A-Za-z0-9_]*=',
    re.IGNORECASE,
)
_PS_CMDLET_RE = re.compile(
    r"(?<![\w.\\/:-])(?:Get|Set|New|Write|Add|Remove|Test|Start|Stop|Invoke|"
    r"Where|ForEach|Out|Join|Split|Select|Convert|Import|Export|Format|"
    r"Update|Clear|Copy|Move|Rename|Enter|Exit|Wait|Receive|Send|Measure|"
    r"Sort|Group|Compare|Resolve|Push|Pop|Enable|Disable)"
    r"-[A-Za-z][A-Za-z0-9]*\b(?!\.)",
    re.IGNORECASE,
)
_PS_BLOCK_START_RE = re.compile(
    r"\b(?:if|for|foreach)\s*\(\s*(?:\$|-not\b)",
    re.IGNORECASE,
)
_PS_SCOPE_VAR_RE = re.compile(r"\$\w+:\w+")
_PS_DOLLAR_RE = re.compile(r"\$\w+")
_PS_HERE_OPEN_RE = re.compile(r"""@(['"])\s*$""")


def _powershell_starts_block(stripped: str) -> bool:
    """Return True when a line is PowerShell rather than a batch command.

    ``echo`` payloads stay batch. ``set name=$value`` stays batch. ``if ($x)``,
    ``$script:name``, ``param(``, and cmdlets such as ``Set-StrictMode`` do not.
    """
    if _ECHO_COMMAND_RE.match(stripped) or _SET_BATCH_RE.match(stripped):
        return False
    if _PS_BLOCK_START_RE.search(stripped) or _PS_SCOPE_VAR_RE.search(stripped):
        return True
    if re.match(r"param\s*\(", stripped, re.IGNORECASE):
        return True
    return _PS_CMDLET_RE.search(stripped) is not None


def _powershell_here_quote(stripped: str) -> str:
    """Return the quote of a here-string opener at the end of the line.

    ``echo @'`` stays batch. ``$src = @'`` and ``$src = @"`` open a string
    whose body is data until a line that is only the matching closer.
    """
    if _ECHO_COMMAND_RE.match(stripped):
        return ""
    match = _PS_HERE_OPEN_RE.search(stripped)
    if match is None:
        return ""
    return match.group(1)


def _powershell_continues_block(stripped: str) -> bool:
    """Return True when an open PowerShell block should keep this line."""
    if _SET_BATCH_GLUED_RE.match(stripped):
        return False
    if _powershell_starts_block(stripped) or _PS_DOLLAR_RE.search(stripped):
        return True
    return _PS_CMDLET_RE.search(stripped) is not None


def _opens_powershell_comment(stripped: str, *, in_powershell: bool) -> bool:
    """Return True when ``<#`` starts a comment cmd.exe will not run as batch.

    ``echo Use <# here`` still runs the following line. ``<# :batch`` is a
    label line whose body also runs. A lone ``<#`` aborts the file, and a
    ``<#`` inside an open PowerShell block is a comment.
    """
    if "<#" not in stripped or _ECHO_COMMAND_RE.match(stripped):
        return False
    if in_powershell:
        return True
    return stripped == "<#"


def _empty_block_states() -> Dict[str, bool]:
    """Return a fresh language-block map with every type inactive."""
    return {name: False for name in _SCRIPT_TYPE_LABELS}


def _active_script_type(block_states: Dict[str, bool]) -> Optional[str]:
    """Return the active embedded-script type, if any."""
    for script_type, is_active in block_states.items():
        if is_active:
            return script_type
    return None


def _is_script_language_line(line: str, patterns: List[str]) -> bool:
    """
    Check if a line matches any pattern from a script language.

    Args:
        line: The line to check
        patterns: List of regex patterns to match against

    Returns:
        True if the line matches any pattern
    """
    for pattern in patterns:
        if re.search(pattern, line, re.IGNORECASE):
            return True
    return False


def _is_batch_code_line(
    line: str,
    stripped: str,
    *,
    active_script_type: Optional[str] = None,
) -> bool:
    """
    Check if a line looks like batch code rather than embedded script.

    ``echo`` and ``echo(`` payloads stay batch even when the text mentions a
    cmdlet such as ``Set-Acl``.

    Args:
        line: The full line to check
        stripped: The stripped version of the line
        active_script_type: Open embedded-script type, if any

    Returns:
        True if the line appears to be batch code
    """
    if _ECHO_COMMAND_RE.match(stripped) or _SET_BATCH_GLUED_RE.match(stripped):
        return True
    for pattern in BATCH_INDICATORS:
        if re.match(pattern, stripped, re.IGNORECASE):
            if active_script_type == "powershell" and _powershell_continues_block(
                stripped
            ):
                return False
            if active_script_type is not None:
                language_patterns = _SCRIPT_LANGUAGE_PATTERNS[active_script_type]
                continuation = _SCRIPT_CONTINUATION_PATTERNS.get(active_script_type, [])
                if _is_script_language_line(
                    line, language_patterns
                ) or _is_script_language_line(line, continuation):
                    return False
            elif _is_script_language_line(line, POWERSHELL_PATTERNS):
                return False
            return True
    return False


@dataclass
class ScriptBlockState:
    """State information for script block detection."""

    is_script_line: bool
    in_current_block: bool
    in_other_blocks: bool
    script_type: str
    line_num: int
    last_label_line: int


def _handle_script_block_start(state: ScriptBlockState) -> Tuple[bool, int]:
    """
    Handle the start of a script block.

    Args:
        state: Script block state information

    Returns:
        Tuple of (should_enter_block, block_start_line)
    """
    if state.is_script_line and not state.in_other_blocks:
        if not state.in_current_block:
            logger.debug(
                "Detected %s block starting at line %d (after label on line %d)",
                state.script_type,
                state.line_num,
                state.last_label_line,
            )
            return True, state.line_num
    return state.in_current_block, 0


def _handle_script_block_end(
    is_batch_line: bool,
    block_type: str,
    line_num: int,
    block_start: int,
) -> bool:
    """
    Handle the end of a script block.

    Args:
        is_batch_line: Whether the current line looks like batch code
        block_type: Type of block being ended
        line_num: Current line number
        block_start: Line where the block started

    Returns:
        True if the block remains active, False if it ended
    """
    if is_batch_line:
        logger.debug(
            "%s block ended at line %d (lasted %d lines)",
            block_type,
            line_num - 1,
            line_num - block_start,
        )
        return False
    return True


def _process_heredoc_block(
    stripped: str,
    i: int,
    in_heredoc: bool,
    block_start: int,
    skip_lines: Set[int],
) -> Tuple[bool, int, bool]:
    """
    Process PowerShell heredoc blocks (<# ... #>).

    Returns:
        Tuple of (in_heredoc, block_start, should_continue)
    """
    # Check for heredoc start
    if re.search(r"<#", stripped) and not in_heredoc:
        skip_lines.add(i)
        logger.debug("Detected PowerShell heredoc block starting at line %d", i)
        return True, i, True

    # Check for heredoc end
    if in_heredoc:
        skip_lines.add(i)
        if re.search(r"#>", stripped):
            logger.debug(
                "PowerShell heredoc block ended at line %d (lasted %d lines)",
                i,
                i - block_start + 1,
            )
            return False, 0, True
        return True, block_start, True

    return False, block_start, False


@dataclass
class ScriptProcessingContext:
    """Context information for script block processing."""

    line: str
    stripped: str
    line_num: int
    last_label_line: int
    block_states: Dict[str, bool]
    block_start_line: int
    skip_lines: Set[int]


def _matches_batch_indicator(stripped: str) -> bool:
    """Return True when ``stripped`` begins with a batch command keyword."""
    for pattern in BATCH_INDICATORS:
        if re.match(pattern, stripped, re.IGNORECASE):
            return True
    return False


def _should_not_start_script(ctx: ScriptProcessingContext) -> bool:
    """Return True when this line must not be treated as embedded script.

    Echo payloads stay batch. Before a block is open, a batch ``if``/``set``/``for``
    does not open one, except a PowerShell ``if ($x)``, ``if (-not``, or cmdlet.
    """
    if _ECHO_COMMAND_RE.match(ctx.stripped) or _SET_BATCH_GLUED_RE.match(ctx.stripped):
        return True
    if any(ctx.block_states.values()):
        return False
    if _powershell_starts_block(ctx.stripped):
        return False
    return _matches_batch_indicator(ctx.stripped)


def _process_script_blocks(
    ctx: ScriptProcessingContext,
) -> Tuple[Dict[str, bool], int, bool]:
    """
    Process script language blocks (PowerShell, VBScript, C#, JScript).

    Args:
        ctx: Script processing context

    Returns:
        Tuple of (updated_block_states, block_start_line, should_continue)
    """
    # Check for script patterns
    script_patterns = {
        script_type: _is_script_language_line(ctx.line, patterns)
        for script_type, patterns in _SCRIPT_LANGUAGE_PATTERNS.items()
    }
    # WScript. is in both VBScript and JScript. Prefer JScript so a block
    # that starts with WScript.Echo(...) keeps if ( / for ( continuation.
    if script_patterns["vbscript"] and script_patterns["jscript"]:
        script_patterns["vbscript"] = False
    if _powershell_starts_block(ctx.stripped):
        script_patterns["powershell"] = True
    if _should_not_start_script(ctx):
        for script_type in script_patterns:
            script_patterns[script_type] = False

    # Handle block starts for each script type
    for script_type, is_script_line in script_patterns.items():
        other_blocks = any(
            ctx.block_states[other]
            for other in ctx.block_states
            if other != script_type
        )
        ctx.block_states[script_type], start = _handle_script_block_start(
            ScriptBlockState(
                is_script_line,
                ctx.block_states[script_type],
                other_blocks,
                _SCRIPT_TYPE_LABELS[script_type],
                ctx.line_num,
                ctx.last_label_line,
            )
        )
        if start:
            ctx.skip_lines.add(ctx.line_num)
            return ctx.block_states, start, True

    # Handle block ends if in any block
    if any(ctx.block_states.values()):
        is_batch_line = _is_batch_code_line(
            ctx.line,
            ctx.stripped,
            active_script_type=_active_script_type(ctx.block_states),
        )
        for script_type in ctx.block_states:
            if ctx.block_states[script_type]:
                still_in_block = _handle_script_block_end(
                    is_batch_line,
                    _SCRIPT_TYPE_LABELS[script_type],
                    ctx.line_num,
                    ctx.block_start_line,
                )
                ctx.block_states[script_type] = still_in_block
        if not is_batch_line:
            ctx.skip_lines.add(ctx.line_num)

    return ctx.block_states, ctx.block_start_line, False


def _detect_embedded_script_blocks(  # pylint: disable=too-many-locals
    lines: List[str],
) -> Set[int]:
    """
    Detect embedded PowerShell, VBScript, C#, JScript, or other script blocks
    within batch files.

    These embedded scripts are common in advanced batch files and should be skipped
    during batch-specific linting to avoid false positives.

    Detection strategies:
    1. PowerShell blocks: Lines with $variable syntax, PowerShell cmdlets, operators
    2. VBScript blocks: Lines with VBScript syntax (Dim, Set, WScript, etc.)
    3. C# blocks: Lines with C# syntax (foreach with types, int/uint, using statements)
    4. JScript blocks: Polyglot @if/@end /* header, */ closer, var/ActiveXObject
    5. Context-based: Script blocks typically appear after labels

    Echo-to-temp payloads (echo Dim x) stay batch and are not skipped. JScript
    /* */ polyglots skip only the header and the body after */; the batch
    interior is still linted.

    Args:
        lines: List of lines from the batch file

    Returns:
        Set of line numbers (1-indexed) that should be skipped during linting
    """
    skip_lines: Set[int] = set()
    block_states = _empty_block_states()
    in_powershell_heredoc = False
    here_quote = ""
    block_start_line = 0
    last_label_line = 0

    for i, line in enumerate(lines, start=1):
        stripped = line.strip()

        # A PowerShell here-string body is data, including lines that look like
        # batch ``if`` or ``::`` remarks. The closer is a line that is only '@.
        if here_quote:
            skip_lines.add(i)
            if stripped == f"{here_quote}@":
                here_quote = ""
            continue

        # Skip empty lines and batch comments
        if (
            not stripped
            or stripped.startswith("::")
            or stripped.upper().startswith("REM ")
        ):
            continue

        # ``<#`` skips lines only when cmd.exe does not run them as batch.
        in_powershell = bool(block_states.get("powershell"))
        if in_powershell_heredoc or _opens_powershell_comment(
            stripped, in_powershell=in_powershell
        ):
            in_powershell_heredoc, block_start_line, should_continue = (
                _process_heredoc_block(
                    stripped, i, in_powershell_heredoc, block_start_line, skip_lines
                )
            )
            if should_continue:
                continue

        # Any cmd label ends an embedded block. The key may contain ., =, or
        # parentheses, and a later colon or space is not part of the key.
        if label_key_from_line(stripped) is not None:
            last_label_line = i
            block_states = _empty_block_states()
            continue

        # Process script blocks
        block_states, block_start_line, should_continue = _process_script_blocks(
            ScriptProcessingContext(
                line,
                stripped,
                i,
                last_label_line,
                block_states,
                block_start_line,
                skip_lines,
            )
        )
        if block_states.get("powershell") and not here_quote:
            here_quote = _powershell_here_quote(stripped)
        if should_continue:
            continue

    if skip_lines:
        logger.info(
            "Detected and skipping %d lines of embedded "
            "PowerShell/VBScript/C#/JScript code",
            len(skip_lines),
        )

    return skip_lines
