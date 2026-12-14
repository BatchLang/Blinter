"""Exit statements and unreachable-code detection."""

from dataclasses import dataclass, field
import re
from typing import (
    Dict,
    List,
    Optional,
    Set,
)

from blinter.models import LintIssue
from blinter.parsing.context import (
    _is_blank_or_comment,
    goto_operand,
    jump_lookup_key,
)
from blinter.parsing.structure import (
    _paren_depth_deltas,
    _update_paren_depth,
    label_key_from_line,
)
from blinter.rules.registry import RULES


@dataclass(frozen=True)
class _ScriptLayout:
    """First meaningful executable and label positions in a script."""

    has_meaningful_code: bool
    first_executable_line: int
    first_label_line: int


def _analyze_script_layout(lines: List[str]) -> _ScriptLayout:
    """Scan lines for the first executable command and label."""
    has_meaningful_code = False
    first_executable_line = -1
    first_label_line = -1

    for index, line in enumerate(lines):
        stripped = line.strip().lower()
        if _is_blank_or_comment(stripped):
            continue
        if stripped.startswith(":") and not stripped.startswith("::"):
            if first_label_line == -1:
                first_label_line = index
            continue
        if _is_truly_executable_command(stripped):
            if first_executable_line == -1:
                first_executable_line = index
            if not re.match(r"^@?echo\s+(off|on)$", stripped):
                has_meaningful_code = True

    return _ScriptLayout(
        has_meaningful_code=has_meaningful_code,
        first_executable_line=first_executable_line,
        first_label_line=first_label_line,
    )


def _find_last_executable_line(lines: List[str]) -> int:
    """Return the 1-based line number of the last executable command."""
    for index in range(len(lines) - 1, -1, -1):
        stripped = lines[index].strip().lower()
        if _is_truly_executable_command(stripped):
            return index + 1
    return -1


def _is_subroutine_library(layout: _ScriptLayout) -> bool:
    """Return True when labels precede all executable code."""
    return (
        layout.first_label_line != -1
        and layout.first_executable_line != -1
        and layout.first_label_line < layout.first_executable_line
    )


def _check_missing_exit_statement(lines: List[str]) -> List[LintIssue]:
    """Check if script can reach EOF without an explicit EXIT statement (W001).

    This function performs control flow analysis to determine if the main execution
    path can fall through to end-of-file without encountering an EXIT statement.

    Smart detection includes:
    - Allows scripts where all paths lead to EXIT or GOTO :EOF
    - Allows pure subroutine libraries (scripts that start with a label before any executable code)
    - Allows scripts with only @echo off and comments (essentially setup-only scripts)
    - Flags scripts where main execution can fall through to EOF
    - Understands GOTO, labels, and conditional branches
    """
    issues: List[LintIssue] = []
    layout = _analyze_script_layout(lines)

    if not layout.has_meaningful_code or _is_subroutine_library(layout):
        return issues

    if _can_execution_reach_eof(lines):
        last_executable_line = _find_last_executable_line(lines)
        if last_executable_line > 0:
            issues.append(
                LintIssue(
                    line_number=last_executable_line,
                    rule=RULES["W001"],
                    context="Script can reach end of file without explicit EXIT statement",
                )
            )

    return issues


def _has_executable_after(lines: List[str], start_index: int) -> bool:
    """Return True when executable commands appear after start_index."""
    for line in lines[start_index + 1 :]:
        if _is_truly_executable_command(line.strip().lower()):
            return True
    return False


def _is_else_transition(stripped: str) -> bool:
    """Return True when a line closes a block and opens an ELSE branch."""
    close_match = re.match(r"^\)(?:\s*(?:>>|[12]>|[<>]))?", stripped)
    if not close_match:
        return False
    remainder = stripped[close_match.end() :].strip()
    return bool(re.match(r"else\b", remainder, re.IGNORECASE))


def _if_else_block_exits_reach_eof(
    previous_depth: int,
    paren_depth: int,
    branch_state: tuple[bool, bool],
    lines: List[str],
    index: int,
) -> bool:
    """Return True when a completed IF/ELSE always exits and has no code after."""
    if_branch_exited, else_branch_exited = branch_state
    return (
        previous_depth == 1
        and paren_depth == 0
        and if_branch_exited
        and else_branch_exited
        and not _has_executable_after(lines, index)
    )


def _build_label_index(lines: List[str]) -> Dict[str, int]:
    """Map normalized label names to zero-based line indices."""
    labels: Dict[str, int] = {}
    for index, line in enumerate(lines):
        label = label_key_from_line(line.strip())
        if label is not None:
            labels[label] = index
    return labels


def _normalize_goto_target(target: str) -> str:
    """Normalize a GOTO target to lowercase label form ``:name``."""
    key = jump_lookup_key(target)
    if not key:
        return ""
    return f":{key}"


_LEADING_EXIT_RE = re.compile(r"exit(?:\s|$|/b\b)", re.IGNORECASE)


def _parse_goto_target(stripped: str) -> Optional[str]:
    """Extract and normalize the label target from a GOTO line."""
    operand = goto_operand(stripped)
    if operand is None:
        return None
    return _normalize_goto_target(operand)


def _line_has_exit_command(stripped: str) -> bool:
    """Return True when the line runs ``exit`` outside quotes."""
    if _LEADING_EXIT_RE.match(stripped):
        return True
    in_quotes = False
    index = 0
    length = len(stripped)
    while index < length:
        char = stripped[index]
        if not in_quotes and char == "^" and index + 1 < length:
            index += 2
            continue
        if char == '"':
            in_quotes = not in_quotes
            index += 1
            continue
        if (
            not in_quotes
            and char == "&"
            and _LEADING_EXIT_RE.match(stripped[index + 1 :].lstrip())
        ):
            return True
        index += 1
    return False


def _unreachable_boundary(stripped: str) -> Optional[str]:
    """Return EXIT or GOTO when the line ends the current path."""
    if goto_operand(stripped) is not None:
        return "GOTO"
    if _line_has_exit_command(stripped):
        return "EXIT"
    return None


def _is_goto_eof_target(target: str) -> bool:
    """Return True when GOTO targets the implicit end-of-file label."""
    return target.lstrip(":") == "eof"


def _apply_exit_to_branch_state(
    paren_depth: int,
    in_else_branch: bool,
    if_branch_exited: bool,
    else_branch_exited: bool,
) -> tuple[bool, bool, Optional[bool]]:
    """Update branch exit flags; return (if_exited, else_exited, stop_result)."""
    if paren_depth != 0:
        if in_else_branch:
            return if_branch_exited, True, None
        return True, else_branch_exited, None
    return if_branch_exited, else_branch_exited, False


def _follow_goto_target(
    stripped: str,
    labels: Dict[str, int],
    visiting_labels: Set[str],
    lines: List[str],
    deltas: List[int],
) -> Optional[bool]:
    """Follow a GOTO target when resolvable; None when the line is not GOTO."""
    if goto_operand(stripped) is None:
        return None
    target = _parse_goto_target(stripped)
    if target is None or _is_goto_eof_target(target):
        return False
    if target in visiting_labels:
        return False
    label_index = labels.get(target)
    if label_index is None:
        return False
    visiting_labels.add(target)
    return _can_execution_reach_eof(
        lines,
        start_index=label_index,
        visiting_labels=visiting_labels,
        deltas=deltas,
    )


@dataclass
class _ReachabilityScanState:  # pylint: disable=too-many-instance-attributes
    """Mutable state while scanning for paths that reach EOF."""

    reachable: bool = True
    paren_depth: int = 0
    if_branch_exited: bool = False
    else_branch_exited: bool = False
    in_else_branch: bool = False
    lines: List[str] = field(default_factory=list)
    deltas: List[int] = field(default_factory=list)
    labels: Dict[str, int] = field(default_factory=dict)
    visiting_labels: Set[str] = field(default_factory=set)


def _update_reachability_for_line(
    state: _ReachabilityScanState,
    stripped: str,
    previous_depth: int,
) -> None:
    """Update branch-tracking state for the current line.

    ``previous_depth`` is the depth before this line's parenthesis delta.
    The caller applies that delta first, including on remarks, so a ``)``
    that only looks like a comment still closes the block it belongs to.
    """
    if state.paren_depth > previous_depth and re.search(
        r"\bif\b", stripped, re.IGNORECASE
    ):
        state.if_branch_exited = False
        state.else_branch_exited = False
        state.in_else_branch = False
    elif _is_else_transition(stripped):
        state.in_else_branch = True


def _scan_line_for_reachability(
    state: _ReachabilityScanState,
    stripped: str,
    index: int,
) -> Optional[bool]:
    """Process one line; return True/False to stop, or None to continue scanning."""
    previous_depth = state.paren_depth
    state.paren_depth += state.deltas[index]
    if _is_blank_or_comment(stripped):
        return None

    if stripped.startswith(":") and not stripped.startswith("::"):
        state.reachable = True
        return None

    _update_reachability_for_line(state, stripped, previous_depth)

    if _line_has_exit_command(stripped):
        state.if_branch_exited, state.else_branch_exited, stop_result = (
            _apply_exit_to_branch_state(
                state.paren_depth,
                state.in_else_branch,
                state.if_branch_exited,
                state.else_branch_exited,
            )
        )
        return stop_result

    if _if_else_block_exits_reach_eof(
        previous_depth,
        state.paren_depth,
        (state.if_branch_exited, state.else_branch_exited),
        state.lines,
        index,
    ):
        return False

    if state.paren_depth == 0:
        return _follow_goto_target(
            stripped, state.labels, state.visiting_labels, state.lines, state.deltas
        )

    return None


def _can_execution_reach_eof(
    lines: List[str],
    start_index: int = 0,
    visiting_labels: Optional[Set[str]] = None,
    deltas: Optional[List[int]] = None,
) -> bool:
    """Determine if execution from start_index can reach EOF without EXIT."""
    if visiting_labels is None:
        visiting_labels = set()
    if deltas is None:
        deltas = _paren_depth_deltas(lines)

    labels = _build_label_index(lines)
    state = _ReachabilityScanState(
        lines=lines,
        deltas=deltas,
        labels=labels,
        visiting_labels=visiting_labels,
    )

    for index in range(start_index, len(lines)):
        stripped = lines[index].strip().lower()
        scan_result = _scan_line_for_reachability(state, stripped, index)
        if scan_result is not None:
            return scan_result

    return state.reachable


def _check_nested_paren_mismatch(
    lines: List[str],
    skip_lines: Optional[Set[int]] = None,
) -> List[LintIssue]:
    """Check for mismatched IF/FOR parenthesis blocks (E001).

    Lines in ``skip_lines`` are embedded script, not batch parentheses.
    """
    issues: List[LintIssue] = []
    depth = 0
    last_open_line = 0
    ignored = skip_lines or set()
    # A skipped opener must not stay open for a later batch line. Blank a copy
    # so the caller's list and the paren-scan cache keep their identity.
    scanned = lines
    if ignored:
        scanned = [
            "" if index in ignored else line
            for index, line in enumerate(lines, start=1)
        ]

    for i, delta in enumerate(_paren_depth_deltas(scanned), start=1):
        if i in ignored:
            continue
        previous_depth = depth
        depth += delta
        if depth > previous_depth:
            last_open_line = i

        if depth < 0:
            issues.append(
                LintIssue(
                    line_number=i,
                    rule=RULES["E001"],
                    context="Unmatched closing parenthesis in IF/FOR block",
                )
            )
            depth = 0

    if depth > 0:
        issues.append(
            LintIssue(
                line_number=last_open_line or len(lines),
                rule=RULES["E001"],
                context=f"{depth} unclosed parenthesis block(s) in IF/FOR structure",
            )
        )

    return issues


def _paren_depths_after_lines(lines: List[str]) -> List[int]:
    """Return the parenthesis depth after each line, in one forward pass."""
    depth = 0
    depths: List[int] = []
    for line in lines:
        depth = _update_paren_depth(line.strip().lower(), depth)
        depths.append(depth)
    return depths


def _check_unreachable_code(
    lines: List[str], skip_lines: Optional[Set[int]] = None
) -> List[LintIssue]:
    """Check for unreachable code after EXIT or GOTO statements."""
    issues: List[LintIssue] = []
    depths = _paren_depths_after_lines(lines)
    ignored = skip_lines or set()

    for i, line in enumerate(lines):
        if i + 1 in ignored:
            continue
        stripped = line.strip().lower()
        command = _unreachable_boundary(stripped)
        if command is not None:
            unreachable_line = _find_truly_unreachable_code(
                lines, i, depths[i], ignored
            )
            if unreachable_line is not None:
                issues.append(
                    LintIssue(
                        line_number=unreachable_line + 1,
                        rule=RULES["E008"],
                        context=(
                            f"Code after {command} on line {i + 1} will never execute"
                        ),
                    )
                )

    return issues


def _find_truly_unreachable_code(
    lines: List[str],
    exit_line_index: int,
    exit_paren_depth: Optional[int] = None,
    skip_lines: Optional[Set[int]] = None,
) -> Optional[int]:
    """Find truly unreachable code, considering batch file control flow properly."""
    if exit_paren_depth is None:
        exit_paren_depth = _calculate_exit_paren_depth(lines, exit_line_index)
    return _scan_for_unreachable_code(
        lines, exit_line_index, exit_paren_depth, skip_lines
    )


def _calculate_exit_paren_depth(lines: List[str], exit_line_index: int) -> int:
    """Calculate the parentheses depth at the EXIT statement."""
    if exit_line_index < 0 or not lines:
        return 0
    depths = _paren_depths_after_lines(lines)
    if exit_line_index >= len(depths):
        return depths[-1]
    return depths[exit_line_index]


def _scan_for_unreachable_code(
    lines: List[str],
    exit_line_index: int,
    exit_paren_depth: int,
    skip_lines: Optional[Set[int]] = None,
) -> Optional[int]:
    """Scan forward from EXIT to find unreachable code."""
    current_paren_depth = exit_paren_depth
    ignored = skip_lines or set()

    for j in range(exit_line_index + 1, len(lines)):
        if j + 1 in ignored:
            continue
        line = lines[j].strip().lower()

        # Skip empty lines and comments
        if _is_blank_or_comment(line):
            continue

        # Check if this line makes code reachable again
        if _line_makes_code_reachable(line):
            return None

        # Update parentheses depth
        current_paren_depth = _update_paren_depth(line, current_paren_depth)

        # EXIT/GOTO inside a block: code after the block closes is reachable.
        if exit_paren_depth > 0 and current_paren_depth < exit_paren_depth:
            return None

        # Handle closing parentheses specially
        if line == ")" or line.startswith(")"):
            if current_paren_depth < exit_paren_depth:
                return None
            continue

        # Skip certain structural elements
        if line in {"endlocal", "setlocal"}:
            continue

        # Check for executable code
        if _is_truly_executable_command(line):
            if exit_paren_depth == 0 or current_paren_depth >= exit_paren_depth:
                return j
            return None

    return None


def _line_makes_code_reachable(line: str) -> bool:
    """Check if a line makes code reachable again."""
    # Labels make code reachable
    if line.startswith(":") and not line.startswith("::"):
        return True

    # ') else' creates a new reachable path
    if re.match(r"^\)\s*else\b", line):
        return True

    return False


def _is_truly_executable_command(line: str) -> bool:
    """Check if a line is truly executable code (not structural)."""
    line = line.strip().lower()

    # Skip empty, comments, labels
    if _is_blank_or_comment(line) or line.startswith(":"):
        return False

    # Skip pure structural elements
    if line in {")", "endlocal", "setlocal"}:
        return False

    # Skip ') else' patterns
    if re.match(r"^\)\s*(else\b.*)?$", line):
        return False

    # Skip closing parenthesis with redirection operators
    # These are part of block I/O redirection, not executable code
    # Examples: ) >>file.txt 2>&1, ) >output.log, ) 2>nul
    if re.match(r"^\)\s*(?:>>?|<|[12]>&?[12]?)", line):
        return False

    return True
