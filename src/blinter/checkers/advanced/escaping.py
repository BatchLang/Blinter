"""Advanced caret and percent escaping rules (E030-E033)."""

import re
from typing import List

from blinter.logging_config import logger
from blinter.models import LintIssue
from blinter.parsing.context import (
    _double_quote_open_at_end,
    _is_echo_statement,
    _split_command_separators,
    line_continues_glued_rem,
)
from blinter.rules.helpers import strip_percent_expansions
from blinter.rules.registry import RULES


def _span_contains(match: re.Match[str] | None, caret_pos: int) -> bool:
    """Return True when ``caret_pos`` falls inside the match's first group."""
    if match is None:
        return False
    return match.start(1) <= caret_pos < match.end(1)


def _caret_inside_for_command(stripped: str, caret_pos: int) -> bool:
    """True when the caret is inside a FOR /F command string that needs one caret."""
    if not re.search(r"\bfor\s+", stripped, re.IGNORECASE):
        return False
    for quoted in re.finditer(r"\bin\s*\('([^']*)'\)", stripped, re.IGNORECASE):
        if _span_contains(quoted, caret_pos):
            return True
    if re.search(r"usebackq?\b", stripped, re.IGNORECASE) is None:
        return False
    for ticked in re.finditer(r"\bin\s*\(`([^`]*)`\)", stripped, re.IGNORECASE):
        if _span_contains(ticked, caret_pos):
            return True
    return False


def _should_flag_caret_escape(stripped: str, caret_pos: int, line: str = "") -> bool:
    """Check if a caret escape sequence should be flagged as improper."""
    # 'command 2^>nul' and usebackq `command 2^>nul` use one caret correctly.
    if _caret_inside_for_command(stripped, caret_pos):
        return False

    # ECHO text uses one caret for a metacharacter, including echo(, echo. and echo:
    if _is_echo_statement(stripped):
        return False

    # Check if this is a SET statement (storing escaped commands)
    # SET commands often store command strings with escaped special characters
    # Example: SET @PRINT_IF_DEBUG=ECHO:^& SET @^& ECHO:^& TIMEOUT 5
    # Also check for SET inside IF statements: IF ... (SET VAR=value^&...)
    if re.search(r"\bset\s+", stripped, re.IGNORECASE):
        # SET statements commonly use single carets to store command strings - don't flag these
        return False

    # Check if this line is within a parenthesized command block (FOR DO block, IF block, etc.)
    # Lines inside blocks are typically indented and need carets for proper redirection
    # Pattern: line starts with whitespace/tabs (indented) and contains command with redirection
    if line and re.match(r"^\s+", line):
        # This is an indented line, likely inside a block
        # Carets for redirection (2^>NUL, ^|, etc.) are necessary in blocks
        # to prevent premature evaluation
        return False

    # Check if this line is a DO block on the same line as FOR
    # Pattern: FOR ... DO ( command with carets )
    if re.search(r"\bdo\s*\(", stripped, re.IGNORECASE):
        # This is a FOR DO block, carets are necessary
        return False

    return True


def _check_improper_caret_escape(
    stripped: str, line_number: int, line: str = ""
) -> List[LintIssue]:
    """Check for E030: Improper caret escape sequence."""
    issues: List[LintIssue] = []
    # Look for single caret attempting to escape special chars
    # But exclude FOR loop command strings, ECHO statements (ASCII art), and SET commands
    caret_matches = re.finditer(r"\^[&|><](?!\^)", stripped)
    for match in caret_matches:
        caret_pos = match.start()
        if _should_flag_caret_escape(stripped, caret_pos, line):
            issues.append(LintIssue(line_number, RULES["E030"], context=stripped))
    return issues


def _caret_target_sequences(text: str) -> List[str]:
    """Return each caret run that escapes ``&``, ``|``, ``>``, or ``<``.

    One left-to-right pass. A pattern that lets ``\\^+`` give characters back
    re-reads a line of carets from every position.
    """
    if not any(char in text for char in "&|><"):
        return []
    sequences: List[str] = []
    index = 0
    length = len(text)
    while index < length:
        if text[index] != "^":
            index += 1
            continue
        start = index
        index += 1
        while index < length and text[index] == "^":
            index += 1
        if index < length and text[index] in "&|><":
            sequences.append(text[start : index + 1])
            index += 1
    return sequences


def _check_multilevel_escaping(stripped: str, line_number: int) -> List[LintIssue]:
    """Check for E031: Invalid multilevel escaping."""
    issues: List[LintIssue] = []
    caret_sequences = _caret_target_sequences(stripped)
    for seq in caret_sequences:
        caret_count = len(seq) - 1  # -1 for the target character
        # Valid counts follow 2^n-1 pattern: 1, 3, 7, 15...
        valid_counts: List[int] = [1, 3, 7, 15, 31]  # 2^n-1 pattern for n=1 to 5
        if caret_count > 0 and caret_count not in valid_counts:
            issues.append(LintIssue(line_number, RULES["E031"], context=seq))
    return issues


def _check_continuation_spaces(
    line: str, stripped: str, line_number: int
) -> List[LintIssue]:
    """Check for E032: Continuation character with trailing spaces."""
    issues: List[LintIssue] = []
    if "^" not in stripped:
        return issues
    line_no_newline = line.rstrip("\r\n")
    trimmed = line_no_newline.rstrip(" \t")
    if trimmed == line_no_newline:
        return issues
    if _double_quote_open_at_end(trimmed):
        logger.debug("E032 skipped; caret is inside an open quote: %s", trimmed)
        return issues
    # An even caret run is a literal caret. Only an odd run continues,
    # and whitespace after it escapes a space instead of joining the next line.
    caret_count = len(trimmed) - len(trimmed.rstrip("^"))
    if caret_count % 2 == 1:
        issues.append(
            LintIssue(line_number, RULES["E032"], context="Caret with trailing spaces")
        )
    return issues


_IF_UNARY_PREFIX_RE = re.compile(
    r"if\s+(?:/i\s+)?(?:not\s+)?(?:exist|defined|errorlevel|cmdextversion)\s+\S+\s+(.*)$",
    re.IGNORECASE,
)
_IF_COMPARE_PREFIX_RE = re.compile(
    r"if\s+(?:/i\s+)?(?:not\s+)?\S+\s*(?:==|equ|neq|lss|leq|gtr|geq)\s*\S+\s+(.*)$",
    re.IGNORECASE,
)


def _if_remainder(match: re.Match[str]) -> str:
    """Return the command text captured after an IF predicate."""
    captured = match.group(1)
    return "" if not isinstance(captured, str) else captured.strip()


def _command_after_if(body: str) -> str:
    """Return the command after a leading IF predicate, if there is one."""
    current = body.strip()
    while True:
        lowered = current.lower()
        if not lowered.startswith("if ") and not lowered.startswith("if\t"):
            return current
        unary = _IF_UNARY_PREFIX_RE.match(current)
        if unary is not None:
            current = _if_remainder(unary)
            continue
        compared = _IF_COMPARE_PREFIX_RE.match(current)
        if compared is not None:
            current = _if_remainder(compared)
            continue
        glued = re.match(r"if\s+(\S+)\s+(.*)$", current, re.IGNORECASE)
        if glued is not None and "==" in _if_remainder(glued):
            rest = glued.group(2)
            current = "" if not isinstance(rest, str) else rest.strip()
            continue
        return current


def _echo_commands(stripped: str) -> List[str]:
    """Return ECHO statements on the line, including ``@echo`` and ``if ... echo``."""
    commands: List[str] = []
    for part in _split_command_separators(stripped):
        body = part.strip().lstrip("(").strip()
        if body.startswith("@"):
            body = body[1:].lstrip()
        body = _command_after_if(body)
        if _is_echo_statement(body):
            commands.append(body)
    return commands


def _check_double_percent_escaping(stripped: str, line_number: int) -> List[LintIssue]:
    """Check for E033: Double percent escaping error."""
    issues: List[LintIssue] = []
    # A caret does not escape %. ``100^%`` still swallows the percent.
    for command in _echo_commands(stripped):
        if "%" not in command:
            continue
        line_without_vars = strip_percent_expansions(command)
        if re.search(r"\b\d+\^*+%(?!%)", line_without_vars):
            issues.append(
                LintIssue(
                    line_number,
                    RULES["E033"],
                    context="Percentage needs double escaping",
                )
            )
            return issues
    return issues


def _check_advanced_escaping_rules(
    line: str, line_number: int, lines: List[str] | None = None
) -> List[LintIssue]:
    """Check for advanced escaping technique issues."""
    # Multiple escaping rules (E030-E033) require checking various patterns
    issues: List[LintIssue] = []
    stripped = line.strip()

    # E030: Improper caret escape sequence
    issues.extend(_check_improper_caret_escape(stripped, line_number, line))

    # E031: Invalid multilevel escaping
    issues.extend(_check_multilevel_escaping(stripped, line_number))

    # E032: Continuation character with trailing spaces
    issues.extend(_check_continuation_spaces(line, stripped, line_number))

    # E033: Double percent escaping error. A glued rem. caret swallows the line.
    if lines is None or not line_continues_glued_rem(lines, line_number):
        issues.extend(_check_double_percent_escaping(stripped, line_number))

    return issues
