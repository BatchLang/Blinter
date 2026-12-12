"""Global style rules: indentation, pause, duplication, and casing.

S003 reads command starts from ``blinter.parsing.command_scan``.
"""

from collections import defaultdict
import re
from typing import (
    Dict,
    List,
    Optional,
    Set,
    Tuple,
)

from blinter.checkers.globals.label_flow import (
    _continuation_mask,
    _continued_line_starts_command,
)
from blinter.checkers.performance import (
    _exist_filename,
    _line_repeats_exist,
)
from blinter.logging_config import logger
from blinter.models import LintIssue
from blinter.parsing.command_scan import _collect_cmd_cases
from blinter.parsing.context import _is_blank_or_comment, _is_comment_line
from blinter.rules.registry import RULES

# All four extensions are four characters, including the dot. The cut is the
# last one in a whitespace-delimited token, which is what a greedy \S+
# before the extension used to match. str.find walks forward once.
_DUPLICATE_FILE_EXTS: Tuple[str, ...] = (".txt", ".log", ".bat", ".cmd")
_DUPLICATE_FILE_EXT_LEN = 4


def _check_redundant_operations(lines: List[str]) -> List[LintIssue]:
    """Check for redundant file operations."""
    issues: List[LintIssue] = []

    for i, line in enumerate(lines):
        filename = _exist_filename(line.strip().lower())
        if not filename:
            continue
        # Check subsequent lines for same file
        for j in range(i + 1, min(i + 5, len(lines))):
            if not _line_repeats_exist(lines, i, j, filename):
                continue
            issues.append(
                LintIssue(
                    line_number=j + 1,
                    rule=RULES["P001"],
                    context=f"Redundant existence check for {filename} "
                    f"(first check on line {i + 1})",
                )
            )
            break

    return issues


def _duplication_report_threshold(script_size: int) -> int:
    """Return minimum repeated-command count before flagging duplication."""
    if script_size < 100:
        return 3
    if script_size < 500:
        return 5
    if script_size < 2000:
        return 10
    return 20


def _duplicate_file_span(token: str) -> Optional[Tuple[int, int]]:
    """Return the span of the last ``name.ext`` in ``token``.

    A ``\\S+`` regex in front of the extension gives characters back when
    the extension is missing, so a line of dots is re-read from the end.
    """
    best_dot = -1
    for ext in _DUPLICATE_FILE_EXTS:
        start = 1
        found = token.find(ext, start)
        while found >= 0:
            best_dot = max(best_dot, found)
            start = found + 1
            found = token.find(ext, start)
    if best_dot < 1:
        return None
    return best_dot, best_dot + _DUPLICATE_FILE_EXT_LEN


def _normalize_duplicate_file_tokens(text: str) -> str:
    """Replace each whitespace-delimited ``name.ext`` with ``FILE``."""
    if "." not in text or not any(ext in text for ext in _DUPLICATE_FILE_EXTS):
        return text
    parts: List[str] = []
    index = 0
    length = len(text)
    while index < length:
        if text[index].isspace():
            parts.append(text[index])
            index += 1
            continue
        end = index + 1
        while end < length and not text[end].isspace():
            end += 1
        token = text[index:end]
        span = _duplicate_file_span(token)
        if span is None:
            parts.append(token)
        else:
            _dot, after = span
            parts.append("FILE")
            parts.append(token[after:])
        index = end
    return "".join(parts)


def _check_code_duplication(
    lines: List[str], skip_lines: Optional[Set[int]] = None
) -> List[LintIssue]:
    """Check for code duplication that could be refactored."""
    issues: List[LintIssue] = []

    # Simple heuristic: look for repeated command patterns
    command_blocks: Dict[str, List[int]] = defaultdict(list)

    # Commands that are commonly repeated for user interaction and don't need refactoring
    ui_commands = [
        r"timeout\s+/t\s+\d+",  # timeout commands
        r"pause\s*$",  # pause commands
        r"echo\s+\.?\s*$",  # echo blank lines
        r"^\s*echo\s+",  # echo commands in general
        r"^\s*if\s+",  # if statements
        r"^\s*set\s+",  # set commands
        r"^\s*call\s+",  # call commands
        r"^\s*goto\s+",  # goto commands
        r"^\s*for\s+",  # for loops
    ]

    ignored = skip_lines or set()
    for i, line in enumerate(lines):
        if i + 1 in ignored:
            continue
        stripped = line.strip().lower()
        if (
            stripped
            and not stripped.startswith(":")
            and not _is_blank_or_comment(stripped)
        ):
            # Skip common user interface commands that are legitimately repeated
            is_ui_command = any(re.search(pattern, stripped) for pattern in ui_commands)
            if is_ui_command:
                continue

            normalized = _normalize_duplicate_file_tokens(stripped)
            normalized = re.sub(r"%\w+%", "VAR", normalized)

            if (
                len(normalized) > 40
            ):  # Only consider substantial commands (increased from 20)
                command_blocks[normalized].append(i + 1)

    script_size = len(lines)
    threshold = _duplication_report_threshold(script_size)

    for _normalized_cmd, line_numbers in command_blocks.items():
        if len(line_numbers) >= threshold:  # Found threshold+ similar commands
            # Only flag if occurrences are close together (within 100 lines)
            # This catches actual duplication that should be refactored
            for i in range(len(line_numbers) - 1):
                if line_numbers[i + 1] - line_numbers[i] < 100:
                    # Found close duplicates, flag this group
                    issues.append(
                        LintIssue(
                            line_number=line_numbers[i + 1],
                            rule=RULES["P002"],
                            context=f"Similar command pattern repeated "
                            f"(also on lines {line_numbers[i]})",
                        )
                    )

    return issues


def _is_interactive_set_prompt(line: str) -> bool:
    """Return True when set /p prompts the user (not file input redirection)."""
    if not re.search(r"set\s+/p\s+", line, re.IGNORECASE):
        return False
    return not re.search(r"set\s+/p\s+\S+\s*=<", line, re.IGNORECASE)


def _executable_lines(lines: List[str]) -> List[str]:
    """Return the lines that can name a command, without REM and :: remarks.

    A line that a caret joined into the middle of a command is not the start
    of one, so a leading ``rem`` or ``::`` there is an argument of that
    command and anything after ``&`` still runs. Those lines stay in. A line
    joined after ``&``, ``&&``, or ``||`` starts a new command, so a leading
    ``rem`` or ``::`` there is a remark like any other.
    """
    continued = _continuation_mask(lines)
    code_lines: List[str] = []
    for index, line in enumerate(lines):
        is_remark = _is_comment_line(line) and (
            not continued[index]
            or _continued_line_starts_command(lines, index, continued)
        )
        if is_remark:
            logger.debug("W014 ignores the remark: %s", line.strip())
        else:
            code_lines.append(line)
    return code_lines


def _check_missing_pause(lines: List[str]) -> List[LintIssue]:
    """Check for missing PAUSE in interactive scripts (W014)."""
    issues: List[LintIssue] = []
    code_lines = _executable_lines(lines)

    has_user_input = any(
        _is_interactive_set_prompt(line) or re.search(r"choice\s+", line, re.IGNORECASE)
        for line in code_lines
    )

    has_pause = any(
        re.search(r"\bpause\b", line, re.IGNORECASE)
        or re.search(r"\btimeout\s+/t\b", line, re.IGNORECASE)
        for line in code_lines
    )

    if has_user_input and not has_pause:
        # Find an appropriate line number (near the end)
        for i in range(len(lines) - 1, -1, -1):
            if not _is_blank_or_comment(lines[i]):
                issues.append(
                    LintIssue(
                        line_number=i + 1,
                        rule=RULES["W014"],
                        context="Interactive script should include PAUSE to prevent window closing",
                    )
                )
                break

    return issues


def _collect_indented_lines(lines: List[str]) -> List[Tuple[int, str]]:
    """Collect all indented lines with their leading whitespace."""
    indented_lines = []
    for i, line in enumerate(lines, start=1):
        if line.startswith(("\t", " ")):
            leading_whitespace = ""
            for char in line:
                if char in ("\t", " "):
                    leading_whitespace += char
                else:
                    break
            indented_lines.append((i, leading_whitespace))
    return indented_lines


def _normalize_block_indent(whitespace: str) -> str:
    """Collapse tab + optional single space used before block commands.

    Professional batch files often indent IF/FOR bodies as tab then one space
    before the command (e.g. ``\\t SET ...``). That is not inconsistent mixing.
    """
    normalized: List[str] = []
    index = 0
    while index < len(whitespace):
        char = whitespace[index]
        if char == "\t":
            normalized.append("\t")
            index += 1
            if index < len(whitespace) and whitespace[index] == " ":
                index += 1
        else:
            normalized.append(char)
            index += 1
    return "".join(normalized)


def _leading_indent_uses_tabs(whitespace: str) -> bool:
    """Return True when normalized leading indent is tab-based."""
    return "\t" in _normalize_block_indent(whitespace)


def _leading_indent_uses_spaces(whitespace: str) -> bool:
    """Return True when normalized leading indent is space-based."""
    normalized = _normalize_block_indent(whitespace)
    return " " in normalized and "\t" not in normalized


def _find_single_line_mixed_indent(
    indented_lines: List[Tuple[int, str]],
) -> List[LintIssue]:
    """Check for mixed tabs and spaces within single lines."""
    issues: List[LintIssue] = []
    for line_num, whitespace in indented_lines:
        normalized = _normalize_block_indent(whitespace)
        if "\t" in normalized and " " in normalized:
            issues.append(
                LintIssue(
                    line_number=line_num,
                    rule=RULES["S012"],
                    context="Line mixes tabs and spaces for indentation",
                )
            )
    return issues


def _find_file_mixed_indent(
    indented_lines: List[Tuple[int, str]],
) -> Optional[LintIssue]:
    """Check for inconsistent indentation across the entire file."""
    uses_tabs = False
    uses_spaces = False
    first_tab_line = 0
    first_space_line = 0

    for line_num, whitespace in indented_lines:
        if _leading_indent_uses_tabs(whitespace):
            uses_tabs = True
            if first_tab_line == 0:
                first_tab_line = line_num
        if _leading_indent_uses_spaces(whitespace):
            uses_spaces = True
            if first_space_line == 0:
                first_space_line = line_num

    if uses_tabs and uses_spaces:
        later_line = max(first_tab_line, first_space_line)
        if first_tab_line < first_space_line:
            context = (
                f"File mixes tabs (line {first_tab_line}) and spaces "
                f"(line {first_space_line}) for indentation"
            )
        else:
            context = (
                f"File mixes spaces (line {first_space_line}) and tabs "
                f"(line {first_tab_line}) for indentation"
            )
        return LintIssue(line_number=later_line, rule=RULES["S012"], context=context)
    return None


def _check_inconsistent_indentation(
    lines: List[str],
) -> List[LintIssue]:
    """Check for inconsistent indentation patterns across the file (S012)."""
    issues: List[LintIssue] = []

    indented_lines = _collect_indented_lines(lines)
    if len(indented_lines) < 2:
        return issues

    single_line_issues = _find_single_line_mixed_indent(indented_lines)
    issues.extend(single_line_issues)

    file_issue = _find_file_mixed_indent(indented_lines)
    if file_issue is not None:
        issues.append(file_issue)

    return issues


def _check_missing_header_doc(lines: List[str]) -> List[LintIssue]:
    """Check for missing file header documentation (S013)."""
    issues: List[LintIssue] = []

    # Skip short files (under 30 lines) - likely simple utilities
    # Increased threshold to be less aggressive
    if len(lines) < 30:
        return issues

    # Check first 15 lines for meaningful comments (expanded from 10)
    meaningful_comments = 0
    general_comments = 0

    for line in lines[:15]:
        stripped = line.strip().lower()
        if _is_comment_line(line) and len(stripped) > 6:
            general_comments += 1
            # Look for formal documentation indicators (strict)
            if any(
                keyword in stripped
                for keyword in [
                    "script:",
                    "purpose:",
                    "author:",
                    "date:",
                    "description:",
                    "usage:",
                    "function:",
                    "does:",
                    "created:",
                    "modified:",
                    "version:",
                ]
            ):
                meaningful_comments += 1
            # Also accept descriptive comments about what the script does
            elif any(
                keyword in stripped
                for keyword in [
                    "this script",
                    "this batch",
                    "this file",
                    "repairs",
                    "fixes",
                    "cleans",
                    "updates",
                    "installs",
                    "configures",
                    "enables",
                    "disables",
                    "resets",
                    "restores",
                    "optimizes",
                    "removes",
                    "deletes",
                    "creates",
                    "sets up",
                    "flushes",
                ]
            ):
                meaningful_comments += 1

    # Only flag if there are NO meaningful comments AND very few general comments
    # Increased threshold to 3 to be even more lenient
    if meaningful_comments == 0 and general_comments < 3:
        issues.append(
            LintIssue(
                line_number=1,
                rule=RULES["S013"],
                context="Script lacks header documentation (purpose, author, date)",
            )
        )

    return issues


def _find_most_common_case(
    occurrences: List[Tuple[int, str]],
) -> Tuple[str, Dict[str, List[int]]]:
    """Find the most common case variant and return case counts."""
    case_counts: Dict[str, List[int]] = {}
    for line_num, actual_case in occurrences:
        if actual_case not in case_counts:
            case_counts[actual_case] = []
        case_counts[actual_case].append(line_num)

    def _get_count(case_variant: str) -> int:
        return len(case_counts[case_variant])

    most_common_case = max(case_counts.keys(), key=_get_count)
    return most_common_case, case_counts


def _check_cmd_case_consistency(lines: List[str]) -> List[LintIssue]:
    """Check for consistent command capitalization within the file (S003)."""
    issues: List[LintIssue] = []

    if len(lines) < 2:  # Skip very short files
        return issues

    command_cases = _collect_cmd_cases(lines)

    # Check for inconsistency within each command
    for _, occurrences in command_cases.items():
        if len(occurrences) < 2:  # Need at least 2 occurrences to check consistency
            continue

        most_common_case, case_counts = _find_most_common_case(occurrences)

        if len(case_counts) > 1:  # Inconsistent casing found
            # Report inconsistencies
            for case_variant, line_numbers in case_counts.items():
                if case_variant != most_common_case:
                    for line_num in line_numbers:
                        issues.append(
                            LintIssue(
                                line_number=line_num,
                                rule=RULES["S003"],
                                context=f"Command '{case_variant}' should be "
                                f"'{most_common_case}' for consistency "
                                f"(most common in this file)",
                            )
                        )

    return issues
