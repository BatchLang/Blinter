"""Syntax error checks (E-prefix rules)."""

# pylint: disable=too-many-lines

from contextvars import ContextVar
import re
from typing import (
    Dict,
    List,
    Optional,
    Set,
)

from blinter.checkers.advanced.set_a import (
    _cut_set_a_separator,
    _set_a_tails,
    _unquoted_set_a_has_special,
)
from blinter.checkers.cmd_extended import check_extended_syntax_line
from blinter.checkers.globals.label_flow import (
    _continuation_body,
    _for_in_is_glued,
    _for_in_set_open,
)
from blinter.checkers.warnings import (
    _strip_double_quoted_strings,
)
from blinter.constants import MAX_LINE_LENGTH
from blinter.logging_config import logger
from blinter.models import LintIssue
from blinter.parsing.context import (
    _double_quote_open_at_end,
    _is_blank_or_comment,
    _is_caret_escaped,
    _is_comment_line,
    _rem_remark_consumes_paren,
    _rem_verb_owns_line,
    _split_tokens,
    _step_double_quote,
    caret_joins_next_physical_line,
    goto_operand,
    grouped_if_has_no_condition,
    jump_lookup_key,
)
from blinter.parsing.structure import (
    _delayed_expansion_state_for_lines,
    _line_is_in_for_set,
    _paren_depth_before_line,
)
from blinter.patterns import (
    _COMPILED_IF_PATTERN,
    BUILTIN_COMMANDS,
    COMMON_COMMAND_TYPOS,
    COMMON_EXTERNAL_TOOLS,
)
from blinter.rules.expansion_data import VALID_MODIFIERS
from blinter.rules.helpers import (
    PERCENT_TILDE_TOKEN_RE,
    strip_for_metavar_tilde_tokens,
    strip_percent_expansions,
)
from blinter.rules.registry import RULES


def _check_goto_labels(
    stripped: str, line_num: int, labels: Dict[str, int]
) -> List[LintIssue]:
    """Check for GOTO label issues (E002, E015)."""
    issues: List[LintIssue] = []
    operand = goto_operand(stripped)
    if operand is None:
        return issues

    label_text = operand
    target_key = jump_lookup_key(label_text)

    # E015: GOTO EOF must use colon (GOTO :EOF is required, GOTO EOF is invalid)
    if target_key == "eof" and not label_text.startswith(":"):
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E015"],
                context="GOTO EOF should be GOTO :EOF (colon is mandatory for EOF)",
            )
        )
    elif target_key == "eof" and label_text.startswith(":"):
        # :eof is a built-in construct, always valid with colon
        pass
    elif not target_key or _is_dynamic_jump_target(target_key):
        # Dynamic labels like "label.%errorlevel%", ":%1", or "%~1" can't be
        # statically validated. A colon after the key is not part of the search.
        pass
    else:
        # Static label - check if it exists
        target_label = ":" + target_key
        if target_label not in labels:
            issues.append(
                LintIssue(
                    line_number=line_num,
                    rule=RULES["E002"],
                    context=f"GOTO points to non-existent label '{label_text}'",
                )
            )
    return issues


_DYNAMIC_JUMP_RE = re.compile(
    r"%[^%\s]+%|!\w+!|%(?:~[fdpnxsatz$]*)?(?:\d|\*)",
    re.IGNORECASE,
)


def _is_dynamic_jump_target(target: str) -> bool:
    """Return True when a GOTO/CALL target is expanded at runtime."""
    body = target[1:] if target.startswith(":") else target
    return _DYNAMIC_JUMP_RE.search(body) is not None


def _is_known_command(name: str) -> bool:
    """Return True when ``name`` is a stock command or a common external tool.

    E012 and E014 use this so a label that shares a command name is not treated
    as a subroutine call. Stock commands and third-party tools stay separate sets.
    """
    return name in BUILTIN_COMMANDS or name in COMMON_EXTERNAL_TOOLS


def _check_call_labels(
    stripped: str, line_num: int, labels: Dict[str, int]
) -> List[LintIssue]:
    """Check for CALL label issues (E014)."""
    issues: List[LintIssue] = []
    call_match = re.match(r"call\s+(:?\S+)", stripped, re.IGNORECASE)
    if not call_match:
        return issues

    call_label_text: str = call_match.group(1)
    if call_label_text.startswith(":"):
        return issues
    call_name = jump_lookup_key(call_label_text)
    if not call_name or _is_dynamic_jump_target(call_name):
        return issues
    # An external name is only a missing-colon label when that label exists.
    if (
        f":{call_name}" in labels
        and not _is_known_command(call_name)
        and not re.search(r"[\\/]|\.(?:bat|cmd|exe|com)$", call_name)
    ):
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E014"],
                context=(
                    f"CALL to label '{call_label_text}' should use colon: "
                    f"CALL :{call_label_text}"
                ),
            )
        )
    return issues


_SET_P_VALID_RE = re.compile(
    r'^set\s+/p\s+(?:"[A-Za-z_#][\w#]*=|[A-Za-z_#][\w#]*=)',
    re.IGNORECASE,
)


def _check_set_p_syntax(stripped: str, line_num: int) -> List[LintIssue]:
    """Flag SET /P lines missing variable=[promptString] (E041)."""
    if not re.match(r"set\s+/p\b", stripped, re.IGNORECASE):
        return []
    if _SET_P_VALID_RE.match(stripped):
        return []
    return [
        LintIssue(
            line_number=line_num,
            rule=RULES["E041"],
            context="SET /P requires variable=[promptString] per SET /?",
        )
    ]


def _check_if_exists_typo(stripped: str, line_num: int) -> List[LintIssue]:
    """Flag IF EXISTS / EXIT / EXITS typos (E036). cmd.exe requires IF EXIST."""
    match = re.search(
        r"\bif\s+(?:/i\s+)?(not\s+)?exi(sts|t|ts)\b",
        stripped,
        re.IGNORECASE,
    )
    if match is None:
        return []
    negation = "NOT " if match.group(1) else ""
    typo = f"EXI{match.group(2)}".upper()
    return [
        LintIssue(
            line_number=line_num,
            rule=RULES["E036"],
            context=f"IF {negation}{typo} is invalid; use IF {negation}EXIST",
        )
    ]


def _check_if_statement_formatting(
    stripped: str, line_num: int, lines: List[str] | None = None
) -> List[LintIssue]:
    """Check for IF statement formatting issues (E003)."""
    issues: List[LintIssue] = []
    if re.search(r"\belse\(", stripped, re.IGNORECASE):
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E003"],
                context="ELSE requires a space before (",
            )
        )
    typos = _check_if_exists_typo(stripped, line_num)
    if typos:
        return [*issues, *typos]
    bare_if = _check_grouped_bare_if(stripped, line_num, lines)
    if bare_if:
        return [*issues, *bare_if]
    if _wrapping_paren_has_interior_space(stripped):
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E003"],
                context="Space immediately inside IF parentheses is a syntax error",
            )
        )
        return issues
    if re.match(r'if(?=["\'%!])', stripped, re.IGNORECASE):
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E003"],
                context="IF keyword must be followed by a space before the condition",
            )
        )
        return issues

    if_match = _COMPILED_IF_PATTERN.match(stripped)
    if_group_result = if_match.group(1) if if_match is not None else None
    if not isinstance(if_group_result, str):
        return issues

    if_content: str = if_group_result.strip()

    # Valid IF patterns to check for:
    valid_if_patterns = [
        r"exist\s+",  # IF EXIST
        r"defined\s+",  # IF DEFINED
        r"errorlevel\s+\d+",  # IF ERRORLEVEL n
        r"/i\s+",  # IF /I (case insensitive)
        r"not\s+",  # IF NOT
        # == may be glued (1==1). EQU and the other compare-ops are words,
        # so 1equ1 is not a comparison.
        r"(==|\b(?:equ|neq|lss|leq|gtr|geq)\b)",
    ]

    # Check if this IF statement matches any valid pattern
    is_valid_if = any(
        re.search(pattern, if_content, re.IGNORECASE) for pattern in valid_if_patterns
    )

    # ``if 1equ1 echo`` is not a comparison: EQU is a word, and cmd.exe
    # reports the following command as unexpected. ``if 1 equ 1`` still matches.
    glued_compare = not is_valid_if and re.search(
        r"equ|neq|lss|leq|gtr|geq", if_content, re.IGNORECASE
    )
    if glued_compare:
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E003"],
                context="IF comparison operator must be a separate word",
            )
        )
    # If it doesn't match any valid pattern and seems incomplete, flag it
    if (
        not is_valid_if and not glued_compare and not re.search(r"[&|()]", if_content)
    ):  # Not a complex conditional
        # Only flag if it looks like an incomplete comparison (has words but no operators)
        if re.match(r"[\"']?%?\w+%?[\"']?\s*$", if_content):
            issues.append(
                LintIssue(
                    line_number=line_num,
                    rule=RULES["E003"],
                    context=(
                        "IF statement appears to be missing comparison operator "
                        "or condition"
                    ),
                )
            )
    issues.extend(_check_if_equals_paren(stripped, line_num))
    return issues


def _wrapping_paren_has_interior_space(text: str) -> bool:
    """Return True for ``if ( 1==1 )``, ``if( 1==1)``, and ``if(1==1 )``.

    ``if(1)==(1)`` and ``if (1==1)`` glue the parentheses to the operands and
    cmd.exe keeps running. A space or tab immediately inside either wrapping
    parenthesis is a syntax error when the pair is closed.
    """
    match = re.match(r"@?if\b", text, re.IGNORECASE)
    if match is None:
        return False
    rest = text[match.end() :]
    index = 0
    while index < len(rest) and rest[index] in " \t":
        index += 1
    if index >= len(rest) or rest[index] != "(":
        return False
    close_at = _matching_paren(rest, index)
    if close_at is None or close_at <= index:
        return False
    return rest[index + 1] in " \t" or rest[close_at - 1] in " \t"


def _matching_paren(text: str, open_at: int) -> Optional[int]:
    """Return the index of the ``)`` that closes ``text[open_at]``."""
    depth = 0
    quote = False
    cursor = open_at
    length = len(text)
    while cursor < length:
        char = text[cursor]
        if quote:
            if char == '"':
                quote = False
            cursor += 1
            continue
        if char == "^" and cursor + 1 < length:
            cursor += 2
            continue
        if char == '"':
            quote = True
            cursor += 1
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return cursor
        cursor += 1
    return None


def _check_grouped_bare_if(
    stripped: str, line_num: int, lines: List[str] | None
) -> List[LintIssue]:
    """Flag ``(if)`` and ``if)`` inside a group (E003).

    The ``)`` closes a group that is already open, so IF stays the keyword
    and cmd.exe rejects the missing condition. ``if)`` with no group open is
    not IF. ``echo (if)`` prints its argument.
    """
    depth_before = 0
    if lines is not None:
        depth_before = _paren_depth_before_line(lines, line_num)
    if not grouped_if_has_no_condition(stripped, depth_before=depth_before):
        return []
    return [
        LintIssue(
            line_number=line_num,
            rule=RULES["E003"],
            context=(
                "IF with no condition is a syntax error; ')' closes the IF keyword"
            ),
        )
    ]


_IF_PREFIX_TOKENS = frozenset({"/i", "not"})
_IF_CONDITION_OPERATORS = frozenset(
    {"==", "=", "equ", "neq", "lss", "leq", "gtr", "geq"}
)


def _if_condition_text(stripped: str) -> str:
    """Return the IF condition, excluding the command that follows it."""
    body = stripped[1:].lstrip() if stripped.startswith("@") else stripped
    tokens = _split_tokens(body)
    if not tokens or tokens[0].lower() != "if":
        return ""
    index = 1
    while index < len(tokens) and tokens[index].lower() in _IF_PREFIX_TOKENS:
        index += 1
    if index >= len(tokens):
        return ""
    operator_index = index + 1
    if (
        operator_index + 1 < len(tokens)
        and tokens[operator_index].lower() in _IF_CONDITION_OPERATORS
    ):
        return " ".join(tokens[index : operator_index + 2])
    return tokens[index]


def _closed_paren_operand(text: str) -> bool:
    """Return True when ``text`` opens with a balanced ``(...)`` operand."""
    if not text.startswith("("):
        return False
    depth = 0
    for char in text:
        if char == "(":
            depth += 1
            continue
        if char == ")":
            depth -= 1
            if depth == 0:
                return True
    return False


def _if_comparison_glued_to_paren(condition: str) -> bool:
    """Return True when a block ``(`` is glued to an IF comparison.

    ``if 1==1(echo hi)`` never runs the echo. ``if (a)==(a) echo YES`` is a
    comparison of two parenthesized operands, and so is ``if 1==(1) echo NO``
    when the strings differ.
    """
    match = re.search(
        r"(?:==|\b(?:equ|neq|lss|leq|gtr|geq)\b)",
        condition,
        re.IGNORECASE,
    )
    if match is None:
        return False
    rest = condition[match.end() :]
    if rest.startswith("("):
        return not _closed_paren_operand(rest)
    return re.match(r"[^\s()]+?\(", rest) is not None


_LEADING_UNARY_IF_RE = re.compile(
    r"@?if\s+(?:/i\s+)?(?:not\s+)?(?:exist|defined|errorlevel|cmdextversion)\s+\S+\s+(.*)$",
    re.IGNORECASE,
)


def _after_leading_unary_if(text: str) -> str:
    """Return the command after a leading unary IF, which has no ``==``."""
    current = text.strip()
    while True:
        match = _LEADING_UNARY_IF_RE.match(current)
        if match is None:
            return current
        rest = match.group(1)
        if not isinstance(rest, str):
            return current
        current = rest.strip()


def _check_if_equals_paren(stripped: str, line_num: int) -> List[LintIssue]:
    """E003: single ``=`` where ``==`` is required, or ``IF a==b(`` glued paren."""
    if not re.match(r"@?if\b", stripped, re.IGNORECASE):
        return []
    # ``if exist file echo a=b`` is not a comparison. A later ``if 1=1`` is.
    stripped = _after_leading_unary_if(stripped)
    if not re.match(r"@?if\b", stripped, re.IGNORECASE):
        return []
    condition = _if_condition_text(stripped)
    unquoted = _strip_double_quoted_strings(condition)
    issues: List[LintIssue] = []
    if _if_comparison_glued_to_paren(_strip_double_quoted_strings(stripped)):
        logger.debug("E003 glued parenthesis after IF comparison on line %s", line_num)
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E003"],
                context="IF comparison must have a space before (",
            )
        )
    without_expansions = strip_percent_expansions(unquoted)
    without_double_equals = re.sub(r"==", "", without_expansions)
    if re.search(r"=", without_double_equals) and not re.search(
        r"\b(equ|neq|lss|leq|gtr|geq)\b", unquoted, re.IGNORECASE
    ):
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E003"],
                context="IF string comparison requires ==, not a single =",
            )
        )
    return issues


def _check_if_block_paren_next_line(lines: list[str], line_num: int) -> List[LintIssue]:
    """IF block open parenthesis must be on the same line as IF (E039)."""
    if line_num < 1 or line_num > len(lines):
        return []
    current = lines[line_num - 1].strip()
    if not re.match(r"@?if\b", current, re.IGNORECASE):
        return []
    if "(" in current:
        return []
    if re.search(r"\b(if\s+)?(exist|defined|errorlevel)\b", current, re.IGNORECASE):
        # IF EXIST/ DEFINED / ERRORLEVEL forms may run a command without a block
        return []
    next_index = line_num
    while next_index < len(lines):
        nxt = lines[next_index].strip()
        if _is_blank_or_comment(nxt):
            next_index += 1
            continue
        if nxt.startswith("("):
            if _caret_escapes_line(lines, next_index):
                break
            return [
                LintIssue(
                    line_number=line_num,
                    rule=RULES["E039"],
                    context="IF block open parenthesis must be on the same line as IF",
                )
            ]
        break
    return []


def _check_for_do_paren_next_line(lines: list[str], line_num: int) -> List[LintIssue]:
    """FOR block open parenthesis must be on the same line as DO (E040)."""
    if line_num < 1 or line_num > len(lines):
        return []
    current = lines[line_num - 1].strip()
    if not re.match(r"@?for\b", current, re.IGNORECASE):
        return []
    do_match = re.search(r"\bdo\b(.*)$", current, re.IGNORECASE)
    if not do_match:
        return []
    if "(" in do_match.group(1):
        return []
    next_index = line_num
    while next_index < len(lines):
        nxt = lines[next_index].strip()
        if _is_blank_or_comment(nxt):
            next_index += 1
            continue
        if nxt.startswith("("):
            if _caret_escapes_line(lines, next_index):
                break
            return [
                LintIssue(
                    line_number=line_num,
                    rule=RULES["E040"],
                    context="FOR block open parenthesis must be on the same line as DO",
                )
            ]
        break
    return []


def _check_errorlevel_syntax(stripped: str, line_num: int) -> List[LintIssue]:
    """Check for invalid errorlevel comparison syntax (E016)."""
    issues: List[LintIssue] = []
    errorlevel_if_match = _COMPILED_IF_PATTERN.match(stripped)
    if not errorlevel_if_match:
        return issues

    errorlevel_group_result = errorlevel_if_match.group(1)
    if errorlevel_group_result is None:
        return issues

    errorlevel_content: str = errorlevel_group_result.strip()

    if re.match(r"%errorlevel%\s+\d+\b", errorlevel_content, re.IGNORECASE):
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E016"],
                context=(
                    "Invalid 'IF %ERRORLEVEL% number' syntax - "
                    "missing comparison operator (use EQU, NEQ, GEQ, etc.)"
                ),
            )
        )
        return issues

    # Check for invalid "if not %errorlevel% number" pattern (missing operator)
    if re.match(r"not\s+%errorlevel%\s+\d+", errorlevel_content, re.IGNORECASE):
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E016"],
                context=(
                    "Invalid 'IF NOT %ERRORLEVEL% number' syntax - "
                    "missing comparison operator"
                ),
            )
        )
    # Check for other invalid errorlevel patterns
    elif re.match(
        r"not\s+%errorlevel%\s+[^\s]+(?:\s|$)", errorlevel_content, re.IGNORECASE
    ):
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E016"],
                context=(
                    "Invalid 'IF NOT %ERRORLEVEL%' syntax - use 'IF NOT ERRORLEVEL n' "
                    "or add comparison operator"
                ),
            )
        )
    return issues


def _check_if_exist_mixing(stripped: str, line_num: int) -> List[LintIssue]:
    """Check for IF EXIST syntax mixing (E004)."""
    issues: List[LintIssue] = []
    exist_to_equals = re.search(r"if\s+exist\s+(\S+)\s+==", stripped, re.IGNORECASE)
    if exist_to_equals is None:
        return issues
    between_text = exist_to_equals.group(1)
    if re.search(r"\bif\b", between_text, re.IGNORECASE):
        return issues
    issues.append(
        LintIssue(
            line_number=line_num,
            rule=RULES["E004"],
            context="Mixing IF EXIST with comparison operators",
        )
    )
    return issues


_SCRIPT_COMMAND_PATTERN = re.compile(
    r"(for\s+|powershell\s+|cscript\s+|wscript\s+|msiexec\s+|%ps[c]?%|%powershell%)",
    re.IGNORECASE,
)

_SCRIPT_INDICATOR_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\$\w+\s*=",  # PowerShell variable assignment
        r"-match\s+",  # PowerShell match operator
        r"\.Matches\(",  # Regex.Matches
        r"IndexOf\(",  # Array.IndexOf
        r"foreach\s*\(",  # foreach loops
        r"\[regex\]::",  # PowerShell [regex]::
        r"\[System\.",  # .NET class references
        r"Get-Content",  # PowerShell cmdlets
        r"ToArray\(\)",  # .ToArray() method calls
        r"Write-Output\s+",  # PowerShell Write-Output
        r"Write-Host\s+",  # PowerShell Write-Host
        r"^echo\s+",  # echo command at line start
        r"^\s*\$\w+",  # PowerShell variable at line start
    )
)

_XML_OR_MARKUP_PATTERN = re.compile(
    r"<\?xml|^\s*<\w+[\s>]|['\"]<\w+\s",
    re.IGNORECASE,
)

_QUOTED_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r'"([^"]*[<>|*?][^"]*)",'),
    re.compile(r"'([^']*[<>|*?][^']*)'"),
)

_SCRIPT_STRING_SKIP_PATTERN = re.compile(
    r"(::|scriptblock|split\s|regex)",
    re.IGNORECASE,
)


def _line_has_script_command(stripped: str) -> bool:
    """Return True when the line invokes an external scripting runtime."""
    return _SCRIPT_COMMAND_PATTERN.search(stripped) is not None


def _line_looks_like_embedded_script(stripped: str) -> bool:
    """Return True when the line resembles embedded PowerShell or .NET code."""
    return any(pattern.search(stripped) for pattern in _SCRIPT_INDICATOR_PATTERNS)


def _line_has_xml_or_markup_prefix(stripped: str) -> bool:
    """Return True when the line starts XML/HTML-like markup."""
    return _XML_OR_MARKUP_PATTERN.search(stripped) is not None


def _quoted_path_has_invalid_chars(stripped: str) -> bool:
    """Return True when a quoted path segment contains invalid redirection chars."""
    for pattern in _QUOTED_PATH_PATTERNS:
        match = pattern.search(stripped)
        if not match:
            continue
        path_content = match.group(1)
        escaped_content = re.sub(r"\^[<>|]", "", path_content)
        if _SCRIPT_STRING_SKIP_PATTERN.search(escaped_content):
            continue
        if re.search(r"[<>|]", escaped_content):
            return True
    return False


def _unquoted_path_has_invalid_chars(stripped: str) -> bool:
    """Return True when an unquoted path token contains invalid path characters."""
    if _line_has_script_command(stripped):
        return False
    for token in stripped.split():
        if token.lower() == "rem":
            break
        if re.search(r"[a-zA-Z]:\\[^\"']*[<>|][^\"'\s]*", token):
            return True
        if re.search(r"\\\\[^\\]+\\[^\"'\s]*[<>|]", token):
            return True
    return False


def _check_path_syntax(stripped: str, line_num: int) -> List[LintIssue]:
    """Check for invalid path syntax (E005)."""
    if _line_has_script_command(stripped):
        return []
    if _line_looks_like_embedded_script(stripped):
        return []
    if _line_has_xml_or_markup_prefix(stripped):
        return []
    if _quoted_path_has_invalid_chars(stripped) or _unquoted_path_has_invalid_chars(
        stripped
    ):
        return [
            LintIssue(
                line_number=line_num,
                rule=RULES["E005"],
                context="Path contains invalid characters",
            )
        ]
    return []


def _should_skip_e009_quote_check(stripped: str) -> bool:
    """Return True when odd quote counts are expected on this line."""
    if re.match(r'^\s*"@\s*$', stripped):
        return True

    if re.match(r"\s*echo\s+", stripped, re.IGNORECASE):
        quote_count = stripped.count('"')
        if quote_count == 1 and re.match(r'\s*echo\s+"\s+\S', stripped, re.IGNORECASE):
            return True
        percent_vars: list[str] = re.findall(r"%[A-Za-z@][\w]*%", stripped)
        if len(percent_vars) >= 2:
            return True
        if re.search(r'\becho\b.*![^!]+!"\s*$', stripped, re.IGNORECASE):
            return True

    return False


def _count_unmatched_batch_quotes(line: str) -> int:
    """Return 1 when a double quote is still open, else 0.

    A caret outside quotes escapes the next character, including a quote.
    A caret inside quotes is text, so ``echo "hello^"`` is balanced and
    ``echo hello^^"`` leaves the quote open. ``""`` inside a quote does not
    close it.
    """
    return 1 if _double_quote_open_at_end(line) else 0


def _is_e009_special_case_exemption(stripped: str, line: str) -> bool:
    """Return True when E009 should not fire despite odd quoting.

    cmd.exe accepts ``set X=!Y!"unbalanced`` and ``call :sub "unbalanced``
    (both exit 0), so those forms are not syntax errors.
    """
    if "!" in line and re.search(r"\bset\s", stripped, re.IGNORECASE):
        return True
    if re.search(r"call\s*:[^:]+", stripped, re.IGNORECASE):
        return True
    if re.search(r"![^!]+:[^=]*\"[^=]*=[^!]*!", line) or re.search(
        r"![^!]+:[^=]*=[^!]*\"[^!]*!", line
    ):
        return True
    if re.search(r"%[^%]+:[^=]*\"[^=]*=[^%]*%", line) or re.search(
        r"%[^%]+:[^=]*=[^%]*\"[^%]*%", line
    ):
        return True
    if re.search(r"\bfor\s+/f\b", stripped, re.IGNORECASE) and re.search(
        r"\(\^\"",
        stripped,
    ):
        return True
    return False


def _check_quotes(
    line: str, line_num: int, lines: List[str] | None = None
) -> List[LintIssue]:
    """Check for mismatched quotes (E009)."""
    issues: List[LintIssue] = []
    if (
        lines is not None
        and _caret_escapes_line(lines, line_num - 1)
        and line[:1] == '"'
    ):
        line = "X" + line[1:]

    stripped = line.strip()
    if _is_comment_line(stripped):
        return issues

    if re.match(r"\s*echo\s+.*\.\.\.\.", stripped, re.IGNORECASE) or re.match(
        r"\s*echo\s+.*represents", stripped, re.IGNORECASE
    ):
        return issues

    if _should_skip_e009_quote_check(stripped):
        return issues

    quote_count = _count_unmatched_batch_quotes(line)

    if quote_count % 2 != 0 and not caret_joins_next_physical_line(line):
        if not _is_e009_special_case_exemption(stripped, line):
            issues.append(
                LintIssue(
                    line_number=line_num,
                    rule=RULES["E009"],
                    context="Unmatched double quotes detected",
                )
            )
    return issues


_FOR_COMMAND_RE = re.compile(r"@?for\s", re.IGNORECASE)
_FOR_DO_RE = re.compile(r"\bdo(?:\s|\()", re.IGNORECASE)
# cmd.exe accepts ``do`` only as its own token. ``do(`` is one unexpected
# token, and ``echo do`` after the set is not the keyword.
_FOR_DO_TOKEN_RE = re.compile(r"do(?:\s|$)", re.IGNORECASE)
_FOR_TRAILING_OPEN_RE = re.compile(r"\(\s*$")
# The caret that joins a line escapes the next line's first character. A word
# character is not a delimiter and does not open a block, so ``do^`` / `` echo``
# and ``do^`` / ``(`` stay one token instead of the DO keyword.
_ESCAPED_JOIN_MARK = "X"
_caret_join_cache_var: ContextVar[
    Optional[Dict[int, tuple[object, tuple[List[bool], List[bool]]]]]
] = ContextVar("caret_join_cache", default=None)


def _begin_caret_join_pass() -> None:
    """Start a per-file cache of caret-continuation flags."""
    _caret_join_cache_var.set({})


def _line_may_own_rem(parts: List[str], text: str) -> bool:
    """Return True when this line could be where REM becomes the verb.

    ``rem`` may be split across more than one caret, so the last two
    characters can span earlier fragments than ``parts[-1]``.
    """
    if "rem" in text.lower():
        return True
    tail = ""
    if parts:
        tail = parts[-1]
        if len(tail) < 2 and len(parts) > 1:
            tail = parts[-2] + tail
        tail = tail[-2:]
    return "rem" in (tail + text[:3]).lower()


def _joined_rem_owns(command: str, *, command_depth: int) -> bool:
    """Return True when REM is the command verb in the joined text.

    Parentheses inside a FOR set do not nest, so the DO body is whatever
    follows the first closing ')'. ``_rem_verb_owns_line`` would keep
    looking for a nested group and miss ``do rem``. A remark that merely
    mentions ``in (...)`` is already REM, and that mention is not a set.
    A quoted ``) do rem`` inside the set is a value, so the quote-aware
    set scan decides before the remark scan.
    """
    if _FOR_COMMAND_RE.match(command.lstrip()) is not None:
        return _for_command_rem_owns(command, command_depth=command_depth)
    return _rem_verb_owns_line(command, depth_before=command_depth)


def _for_command_rem_owns(command: str, *, command_depth: int) -> bool:
    """Return True when a FOR command's DO body is REM."""
    open_paren = _for_in_set_open(command)
    if open_paren is None:
        return _rem_verb_owns_line(command, depth_before=command_depth)
    after_set = _for_set_end(command, open_paren)
    if after_set is None:
        return False
    body = command[after_set:].lstrip()
    return _rem_verb_owns_line(f"for %%A in (x) {body}", depth_before=command_depth)


def _caret_line_joins(  # pylint: disable=too-many-arguments
    line: str,
    *,
    depth: int,
    in_continuation: bool,
    parts: List[str],
    command_depth: int,
    joined_length: int,
) -> bool:
    """Return True when ``line`` joins, using the command built so far.

    ``do rem`` can sit on a continued line, including when ``do`` is split as
    ``d^`` / ``o rem``. REM is visible only in that whole command. Past
    ``MAX_LINE_LENGTH`` the caret still joins, without rereading the command.
    """
    quote_aware_rem = bool(parts) or _FOR_COMMAND_RE.match(line.lstrip()) is not None
    if not caret_joins_next_physical_line(
        line,
        depth_before=depth,
        in_continuation=in_continuation,
        skip_rem=quote_aware_rem,
    ):
        return False
    if not quote_aware_rem or (parts and joined_length > MAX_LINE_LENGTH):
        return True
    text = line.rstrip("\r\n")
    if not parts:
        return not _joined_rem_owns(text, command_depth=command_depth)
    text = _continuation_body(text)
    if not _line_may_own_rem(parts, text):
        return True
    return not _joined_rem_owns("".join(parts) + text, command_depth=command_depth)


class _JoinBoundary:  # pylint: disable=too-few-public-methods
    """Whether the next continued line starts after ``&``, ``&&``, or ``||``."""

    __slots__ = ("at_boundary", "escaped", "prev", "quote")

    def __init__(self) -> None:
        self.at_boundary = True
        self.escaped = False
        self.prev = ""
        self.quote = ""

    def reset(self) -> None:
        """Start a new command."""
        self.at_boundary = True
        self.escaped = False
        self.prev = ""
        self.quote = ""

    def feed(self, text: str) -> None:
        """Account for one joined piece, without its joining caret."""
        index = 0
        length = len(text)
        while index < length:
            index = self._feed_character(text, index)

    def _feed_character(self, text: str, index: int) -> int:
        """Advance one character and return the next index."""
        char = text[index]
        if self.escaped:
            return self._feed_escaped(char, index)
        if self.quote or char in '^"':
            return self._feed_quote_or_caret(char, index)
        return self._feed_separator(text, index, char)

    def _feed_quote_or_caret(self, char: str, index: int) -> int:
        """Advance through a quote or a caret escape."""
        if self.quote:
            if char == self.quote:
                self.quote = ""
            return index + 1
        if char == "^":
            self.escaped = True
            return index + 1
        self.quote = '"'
        self.prev = char
        self.at_boundary = False
        return index + 1

    def _feed_separator(self, text: str, index: int, char: str) -> int:
        """Advance through whitespace or a command separator."""
        if char in " \t":
            return index + 1
        pair = text[index : index + 2]
        if pair in ("&&", "||"):
            self.prev = pair
            self.at_boundary = True
            return index + 2
        if char == "|" or (char == "&" and self.prev not in "><"):
            self.prev = char
            self.at_boundary = True
            return index + 1
        self.prev = char
        self.at_boundary = False
        return index + 1

    def _feed_escaped(self, char: str, index: int) -> int:
        """Treat ``char`` as data escaped by the previous caret."""
        self.escaped = False
        self.prev = "X"
        if char not in " \t":
            self.at_boundary = False
        return index + 1


def _build_caret_join_info(lines: List[str]) -> tuple[List[bool], List[bool]]:
    """Return join flags and which continued lines start a new command."""
    flags: List[bool] = []
    starts: List[bool] = []
    boundary = _JoinBoundary()
    continuation = False
    parts: List[str] = []
    command_depth = 0
    joined_length = 0
    for cursor, line in enumerate(lines):
        depth = _paren_depth_before_line(lines, cursor + 1)
        if not continuation:
            command_depth = depth
            joined_length = 0
            parts.clear()
            boundary.reset()
        starts.append(continuation and boundary.at_boundary)
        joins = _caret_line_joins(
            line,
            depth=depth,
            in_continuation=continuation,
            parts=parts,
            command_depth=command_depth,
            joined_length=joined_length,
        )
        flags.append(joins)
        body = line.rstrip("\r\n")
        if continuation:
            body = _continuation_body(body)
        if joins:
            piece = body[:-1]
            parts.append(piece)
            joined_length += len(piece)
            boundary.feed(piece)
            continuation = True
            continue
        continuation = False
        parts.clear()
    return flags, starts


def _caret_join_info(lines: List[str]) -> tuple[List[bool], List[bool]]:
    """Return cached join flags and command-start flags for ``lines``."""
    cache = _caret_join_cache_var.get()
    if cache is not None:
        cached = cache.get(id(lines))
        if cached is not None and cached[0] is lines:
            return cached[1]
    built = _build_caret_join_info(lines)
    if cache is not None:
        cache[id(lines)] = (lines, built)
    return built


def _line_joins_next(lines: List[str], index: int) -> bool:
    """Return True when physical line ``index`` is joined onto the next one."""
    if index < 0 or index >= len(lines):
        return False
    return _caret_join_info(lines)[0][index]


def _line_starts_command(lines: List[str], index: int) -> bool:
    """Return True when continued line ``index`` begins a new command."""
    if index < 0 or index >= len(lines):
        return False
    return _caret_join_info(lines)[1][index]


def _caret_escapes_line(lines: List[str], index: int) -> bool:
    """Return True when a caret on the previous line escapes this line."""
    return _line_joins_next(lines, index - 1)


def _caret_continuation_starts_command(lines: List[str], line_num: int) -> bool:
    """Return True when this continued line follows ``&``, ``&&``, or ``||``.

    The caret still escapes the first character of the line. A separator in
    the joined prefix means the rest is a new command, so a FOR there is
    checked on its own. ``echo ready & ^`` then ``for %%A in (a) echo`` is
    that FOR. ``echo ready & ^`` then `` for`` is the command `` for``.
    ``2>&1`` is a redirection, not a separator. The answer is recorded while
    the caret flags are built, so a long run of joined lines stays linear.
    """
    return _line_starts_command(lines, line_num - 1)


def _prior_caret_joins(lines: List[str], line_num: int) -> bool:
    """Return True when the previous physical line is joined onto this one."""
    if line_num <= 1:
        return False
    return _line_joins_next(lines, line_num - 2)


def _neutralize_escaped_continuation_character(text: str) -> str:
    """Make the first character non-syntactic when a prior caret escaped it.

    An escaped space does not separate ``DO`` from the next word. An escaped
    parenthesis, quote, or caret does not close the IN set or escape the next
    character. A letter is unchanged, so ``d^`` followed by ``o echo`` is
    still the DO keyword.
    """
    if text and (text[0].isspace() or text[0] in '()"^'):
        return _ESCAPED_JOIN_MARK + text[1:]
    return text


def _could_be_for_keyword(text: str) -> bool:
    """Return True when ``text`` may be FOR, including ``f^`` followed by ``or``."""
    body = text.lstrip()
    if body.startswith("@") and len(body) > 1 and not body[1].isspace():
        body = body[1:]
    if not body or body[0].lower() != "f":
        return False
    head: List[str] = []
    for char in body:
        if char.isspace() or char == "^":
            break
        head.append(char)
        if len(head) > 3:
            return False
    word = "".join(head).lower()
    return word != "" and "for".startswith(word)


def _caret_joined_for_command(lines: List[str], line_num: int) -> Optional[str]:
    """Return the FOR command cmd reads starting at this line.

    None means this physical line continues the previous caret, so it is not
    its own command. A line after ``&``, ``&&``, ``||``, or ``|`` is its own
    command. The caret still escapes that line's first character. Only the
    caret that escapes the newline is removed. A caret inside an open quote
    or a REM remark does not join.
    """
    if line_num < 1 or line_num > len(lines):
        logger.debug("E010 caret join ignored out-of-range line %s", line_num)
        return None
    escape_next = False
    if _prior_caret_joins(lines, line_num):
        if not _caret_continuation_starts_command(lines, line_num):
            return None
        escape_next = True
    head = lines[line_num - 1].rstrip("\r\n")
    if escape_next:
        head = _neutralize_escaped_continuation_character(head)
    if not _could_be_for_keyword(head):
        return None
    parts: List[str] = []
    index = line_num - 1
    while index < len(lines):
        if index > line_num - 1 and _line_starts_command(lines, index):
            break
        text = lines[index].rstrip("\r\n")
        if escape_next:
            text = _neutralize_escaped_continuation_character(text)
        if _line_joins_next(lines, index):
            parts.append(text[:-1])
            logger.debug("E010 caret joins line %s onto the next line", index + 1)
            escape_next = True
            index += 1
            continue
        parts.append(text)
        break
    return "".join(parts).strip()


def _step_inside_set_quote(command: str, index: int, quote: str) -> tuple[int, str]:
    """Advance one character inside a set quote."""
    if quote == '"' and command[index] == '"':
        if index + 1 < len(command) and command[index + 1] == '"':
            return index + 2, quote
        return index + 1, ""
    if command[index] == quote:
        return index + 1, ""
    return index + 1, quote


def _for_set_end(command: str, open_paren: int) -> Optional[int]:
    """Return the index after the ')' that closes the IN set.

    The first unescaped ')' closes the set. ``(`` does not nest. An apostrophe
    or backtick is a character, including at the start of a classic set and
    inside a FOR /F command string. Double quotes hide ')', so ``"a)b"`` and
    ``"a""b)c"`` stay one value.
    """
    quote = ""
    index = open_paren + 1
    length = len(command)
    while index < length:
        if quote:
            index, quote = _step_inside_set_quote(command, index, quote)
            continue
        if command[index] == "^" and index + 1 < length:
            index += 2
            continue
        if command[index] == '"':
            quote = '"'
            index += 1
            continue
        if command[index] == ")":
            return index + 1
        index += 1
    return None


def _for_set_is_open(command: str) -> bool:
    """Return True when the FOR IN set has no closing parenthesis yet."""
    open_paren = _for_in_set_open(command)
    if open_paren is None:
        return False
    return _for_set_end(command, open_paren) is None


def _for_loop_has_do(command: str) -> bool:
    """Return True when DO follows the IN set.

    ``do`` inside the set is a value. ``for %%A in (do this) echo %%A`` has
    no DO keyword. A set that is still open has not reached DO yet.
    """
    open_paren = _for_in_set_open(command)
    if open_paren is None:
        return _FOR_DO_RE.search(command) is not None
    after_set = _for_set_end(command, open_paren)
    if after_set is None:
        return False
    return _FOR_DO_TOKEN_RE.match(command[after_set:].lstrip()) is not None


def _check_for_loop_syntax(
    stripped: str,
    line_num: int,
    lines: List[str] | None = None,
) -> List[LintIssue]:
    """Check for malformed FOR loop (E010).

    A line that ends in an odd caret is one command with the following
    physical lines. DO on one of those lines is present. A line that only
    continues an earlier caret is not checked again.
    """
    command = stripped
    if lines is not None:
        joined = _caret_joined_for_command(lines, line_num)
        if joined is None:
            if _FOR_COMMAND_RE.match(stripped):
                logger.debug(
                    "E010 skipped on line %s; it continues a caret-joined command",
                    line_num,
                )
            return []
        command = joined
    if _FOR_COMMAND_RE.match(command) is None:
        return []
    if _for_in_is_glued(command):
        logger.debug("E010 FOR IN is glued to '(' at line %s", line_num)
        return [
            LintIssue(
                line_number=line_num,
                rule=RULES["E010"],
                context="FOR IN requires a space before (",
            )
        ]
    if _for_loop_has_do(command):
        if not _for_loop_has_do(stripped):
            logger.debug(
                "E010 skipped; FOR at line %s has DO after caret joining: %s",
                line_num,
                command,
            )
        return []
    # ``for %%A in (`` continues on later lines without a caret. ``for %%A
    # in (a) (`` already closed the set and is still missing DO.
    if _for_set_is_open(command) and _FOR_TRAILING_OPEN_RE.search(command):
        return []
    logger.debug("E010 FOR at line %s is missing DO: %s", line_num, command)
    return [
        LintIssue(
            line_number=line_num,
            rule=RULES["E010"],
            context="FOR loop is missing required DO keyword",
        )
    ]


def _has_indirect_bang_expansion(stripped: str) -> bool:
    """Return True for !%var%! or !%~n1! without backtracking across the line."""
    start = 0
    while True:
        open_at = stripped.find("!", start)
        if open_at < 0:
            return False
        close_at = stripped.find("!", open_at + 1)
        if close_at < 0:
            return False
        inner = stripped[open_at + 1 : close_at]
        if "%" in inner or re.fullmatch(r"%~?[a-z0-9]+", inner, re.IGNORECASE):
            return True
        start = close_at


def _has_special_variable_patterns(stripped: str) -> bool:
    """Check if line contains special variable patterns that should skip E011 checks."""
    if _has_indirect_bang_expansion(stripped):
        return True

    # Check for dynamic variable assignment like set "%1=value" or set "%%~a=value"
    if re.search(r'set\s+"[^"]*%%?~?[a-z0-9][^"]*=', stripped, re.IGNORECASE):
        return True

    # Check for wildcard patterns with variables
    if re.search(
        r"(?:\*+%%?[A-Z0-9_@-]+(?::[^%]*=[^%]*)?%%?|\b%%?[A-Z0-9_@-]+(?::[^%]*=[^%]*)?%%?\*+)",
        stripped,
        re.IGNORECASE,
    ):
        return True

    # Check for escaped percent signs, string replacement, or variables with suffixes
    return "%%%%" in stripped or bool(
        re.search(r"%%?[A-Z0-9_@-]+:.+=.+%%?", stripped, re.IGNORECASE)
    )


def _check_variable_expansion(
    stripped: str,
    line_num: int,
    *,
    lines: List[str] | None = None,
    delayed_expansion_state: List[bool] | None = None,
) -> List[LintIssue]:
    """Check for invalid variable expansion syntax (E011)."""
    issues: List[LintIssue] = []

    # Skip checking if line has special patterns
    if _has_special_variable_patterns(stripped):
        return issues

    # ``%VAR%\path`` and ``%VAR%0`` are complete expansions plus a suffix.
    # Remove those spans, then still look for a later unclosed percent.
    stripped = re.sub(
        r"%[A-Z0-9_@-]+%[\w.*\\/:]+",
        " ",
        stripped,
        flags=re.IGNORECASE,
    )

    # Remove FOR loop variables with modifiers (%%~a, %%~nx1, etc.)
    temp_stripped = re.sub(r"%%~[a-zA-Z]+", "", stripped)
    temp_stripped = re.sub(r"%%[a-zA-Z]", "", temp_stripped)

    # Remove command-line parameters with modifiers (%~nx1, %~dp0, etc.)
    temp_stripped = re.sub(
        r"%~?[fdpnxsatz]*[0-9*](?![0-9])", "", temp_stripped, flags=re.IGNORECASE
    )

    # Remove all valid percent expansion patterns (including @ prefix)
    temp_no_percent = re.sub(
        r"%[A-Z0-9_~@]+[^%]*%", "", temp_stripped, flags=re.IGNORECASE
    )

    # Look for incomplete percent patterns that suggest mismatched delimiters
    if re.search(r"%[A-Z0-9_@]+(?:[^%]|$)", temp_no_percent, re.IGNORECASE):
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E011"],
                context="Variable reference may have mismatched % delimiters",
            )
        )

    de_state = delayed_expansion_state
    if de_state is None and lines is not None:
        de_state = _delayed_expansion_state_for_lines(lines)
    de_active = (
        de_state is not None
        and 1 <= line_num <= len(de_state)
        and de_state[line_num - 1]
    )
    if de_active:
        temp_no_exclaim = re.sub(r"![^!]+!", "", temp_stripped, flags=re.IGNORECASE)
        if re.search(r"![A-Z0-9_@]+(?:[^!]|$)", temp_no_exclaim, re.IGNORECASE):
            issues.append(
                LintIssue(
                    line_number=line_num,
                    rule=RULES["E011"],
                    context=(
                        "Delayed expansion variable may have mismatched ! delimiters"
                    ),
                )
            )
    return issues


def _check_subroutine_call(
    stripped: str, line_num: int, labels: Dict[str, int]
) -> List[LintIssue]:
    """Check for missing CALL for subroutine invocation (E012).

    Detects when a user tries to invoke a defined label/subroutine without using
    CALL or GOTO, which won't work in batch files.

    Example:
        :MyFunction         <- Label definition
        MyFunction arg1     <- ERROR: Should be CALL :MyFunction arg1
    """
    issues: List[LintIssue] = []

    # Skip empty lines, comments, and label definitions
    if _is_blank_or_comment(stripped) or stripped.startswith(":"):
        return issues

    # Skip lines that already use CALL or GOTO
    if re.match(r"^(call|goto)\s+", stripped, re.IGNORECASE):
        return issues

    # Extract the first word (command/potential label invocation)
    first_word_match = re.match(r"^([a-z0-9_-]+)\b", stripped, re.IGNORECASE)
    if not first_word_match:
        return issues

    first_word: str = first_word_match.group(1).lower()

    # Skip a stock command or a common external tool such as docker or git.
    if _is_known_command(first_word):
        return issues

    # Skip if it looks like a file path or has an extension
    if re.search(r"[\\/.:]|\.(?:bat|cmd|exe|com|ps1)$", first_word):
        return issues

    # Check if this word matches any defined label (case-insensitive)
    # Labels are stored with colon prefix in lowercase (e.g., ":mylabel")
    potential_label = ":" + first_word

    if potential_label in labels:
        remainder = stripped[first_word_match.end() :].strip()
        context = f"Attempting to invoke label '{first_word}' without CALL or GOTO"
        if remainder:
            context = f"Attempting to call label '{first_word}' " "without CALL or GOTO"
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E012"],
                context=context,
            )
        )

    return issues


def _check_command_typos(stripped: str, line_num: int) -> List[LintIssue]:
    """Check for invalid command syntax / typos (E013).

    The map is an exact match on the first token. Edit distance is not used:
    cmd names are only a few letters long, so a one-character guess collides
    with real commands, and an unknown executable is not a typo.
    """
    issues: List[LintIssue] = []
    first_word = stripped.split()[0].lower() if stripped.split() else ""
    if first_word in COMMON_COMMAND_TYPOS:
        correct_command = COMMON_COMMAND_TYPOS[first_word]
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E013"],
                context=(
                    f"Command '{first_word}' appears to be a typo, "
                    f"did you mean '{correct_command}'?"
                ),
            )
        )
    return issues


def _invalid_percent_tilde_modifier_chars(interior: str) -> set[str]:
    valid_modifiers: Set[str] = set(VALID_MODIFIERS)
    invalid: set[str] = set()
    index = 0
    while index < len(interior):
        char = interior[index]
        lowered = char.lower()
        if char == "$" or lowered in valid_modifiers:
            index += 1
            continue
        if char.isalpha():
            invalid.add(lowered)
            index += 1
            continue
        break
    parameter = interior[index:]
    prefix_match = re.match(r"^([a-z]+)(\d.*)$", parameter, re.IGNORECASE)
    if prefix_match:
        for char in str(prefix_match.group(1)).lower():
            if char not in valid_modifiers:
                invalid.add(char)
    return invalid


def _check_parameter_modifiers(stripped: str, line_num: int) -> List[LintIssue]:
    """Check for invalid parameter modifier combinations (E024, E025)."""
    issues: List[LintIssue] = []
    scan_line = strip_for_metavar_tilde_tokens(stripped)

    for match in PERCENT_TILDE_TOKEN_RE.finditer(scan_line):
        interior = match.group(1)
        invalid_chars = _invalid_percent_tilde_modifier_chars(interior)
        if invalid_chars:
            issues.append(
                LintIssue(
                    line_number=line_num,
                    rule=RULES["E024"],
                    context=(
                        f"Invalid parameter modifier characters: "
                        f"{', '.join(sorted(invalid_chars))} in %~{interior}%"
                    ),
                )
            )

    # E025: Parameter modifier on wrong context
    temp_stripped = strip_for_metavar_tilde_tokens(stripped)
    temp_stripped = re.sub(r"%~[a-zA-Z]+[0-9]", "", temp_stripped)
    wrong_context_match: List[str] = re.findall(
        r"%~[a-zA-Z]+([^0-9%\s][^%\s]*|[A-Z_][A-Z0-9_]*)%", temp_stripped
    )
    if wrong_context_match:
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E025"],
                context="Parameter modifiers should only be used with batch parameters "
                "(%1, %2, etc.) or FOR variables (%%i)",
            )
        )
    return issues


def _check_unc_path(stripped: str, line_num: int) -> List[LintIssue]:
    """Check for UNC path used as working directory (E027)."""
    issues: List[LintIssue] = []
    if re.match(
        r"^(?:@?(?:cd|chdir))\b(?:\s+/d\b)?\s+\"?\\\\[^\\\s\"]+\\",
        stripped,
        re.IGNORECASE,
    ):
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E027"],
                context="CD command cannot use UNC paths as working directory",
            )
        )
    return issues


def _is_legitimate_quote_pattern(stripped: str) -> bool:
    """
    Check if a line contains legitimate quote patterns that should be excluded.

    Args:
        stripped: The stripped line to check

    Returns:
        True if the line contains legitimate quote patterns, False otherwise
    """
    # Check all legitimate patterns
    legitimate_patterns = [
        # ECHO statements displaying documentation/help text
        # Pattern: ECHO followed by spaces and text containing "Represents" or "...."
        re.match(r"\s*echo\s+.*\.\.\.\.", stripped, re.IGNORECASE) is not None,
        re.match(r"\s*echo\s+.*represents", stripped, re.IGNORECASE) is not None,
        # Comparisons with empty string: neq "", equ "", == "", != ""
        re.search(r'\b(neq|equ|==|!=|lss|leq|gtr|geq)\s+""', stripped, re.IGNORECASE)
        is not None,
        # START command with triple-quote escaping: start ... /c ""!var!" ...
        re.search(r'\bstart\b.*\s+/c\s+""[^"]+!"', stripped, re.IGNORECASE) is not None,
        # START command with empty window title: start "" command
        re.search(r'\bstart\s+""\s+', stripped, re.IGNORECASE) is not None,
        # Properly formatted triple-quote patterns: """text"""
        re.match(r'.*"""[^"]*""".*', stripped) is not None,
        # Empty string as function/subroutine parameter: CALL :label param1 "" param2
        re.search(r'\bcall\s+:[^\s]+.*\s+""\s+', stripped, re.IGNORECASE) is not None,
        # Empty string as command parameter (not just in CALL): command param "" param
        re.search(r'\s+""\s+[^\s]', stripped) is not None,
        # Empty argument, including find /v "" inside a FOR /F ('...') command
        re.search(r'(?:^|[\s=])""(?:$|[\s\')|&<>])', stripped) is not None,
        # cmd /c ""program" args" is the documented way to quote the /c command
        re.search(r'(?:^|\s)/c\s+""[^"]*"', stripped, re.IGNORECASE) is not None,
        # if "%%#"=="""" compares with one quote. An empty FOR item matches it.
        re.search(r'(?:==|equ)\s*""""', stripped, re.IGNORECASE) is not None,
    ]

    return any(legitimate_patterns)


def _check_quote_escaping(stripped: str, line_num: int) -> List[LintIssue]:
    """Check for complex quote escaping errors (E028)."""
    issues: List[LintIssue] = []
    if '"""' not in stripped and not re.search(r'["\s]""[^"]', stripped):
        return issues

    if _is_legitimate_quote_pattern(stripped):
        return issues

    # Look for potentially problematic quote patterns
    quote_context = ""
    if '"""' in stripped:
        quote_context = "Triple quote pattern found"
    elif re.search(r'["\s]""[^"]', stripped):
        quote_context = "Complex quote escaping detected"

    issues.append(
        LintIssue(line_number=line_num, rule=RULES["E028"], context=quote_context)
    )
    return issues


def _set_a_before_block_close(expression: str) -> str:
    """Return SET /A text before the ``)`` that closes an outer block.

    Inside ``( )``, the first unquoted ``)`` ends the block, so
    ``set /a n=(1+2)`` is the unbalanced expression ``n=(1+2``.
    """
    quote = False
    index = 0
    length = len(expression)
    while index < length:
        char = expression[index]
        if quote:
            if char == '"':
                quote = False
            index += 1
            continue
        if char == '"':
            quote = True
            index += 1
            continue
        if char == "^" and index + 1 < length:
            index += 2
            continue
        if char == ")":
            return expression[:index]
        index += 1
    return expression


def _set_a_line_is_in_block(lines: List[str] | None, line_num: int) -> bool:
    """Return True when this SET /A sits in a parenthesized block, not a FOR set."""
    if lines is None:
        return False
    return _paren_depth_before_line(lines, line_num) > 0 and not _line_is_in_for_set(
        lines, line_num
    )


def _first_unbalanced_set_a_parens(tails: List[str], *, in_block: bool) -> int:
    """Return the parenthesis delta of the first unbalanced SET /A tail."""
    for raw in tails:
        expression = _cut_set_a_separator(raw).strip()
        if in_block:
            expression = _set_a_before_block_close(expression)
        paren_count = expression.count("(") - expression.count(")")
        if paren_count != 0:
            return paren_count
    return 0


def _check_set_a_expression(
    stripped: str, line_num: int, lines: List[str] | None = None
) -> List[LintIssue]:
    """Check for complex SET /A expression errors (E029)."""
    tails = _set_a_tails(stripped)
    if not tails:
        return []
    in_block = _set_a_line_is_in_block(lines, line_num)
    issues: List[LintIssue] = []
    if any(_unquoted_set_a_has_special(tail) for tail in tails):
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E029"],
                context="SET /A expression with special characters should be quoted",
            )
        )
    paren_count = _first_unbalanced_set_a_parens(tails, in_block=in_block)
    if paren_count != 0:
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E029"],
                context=f"Unbalanced parentheses in SET /A expression: {paren_count} unclosed",
            )
        )
    return issues


def _check_empty_variable_syntax(stripped: str, line_num: int) -> List[LintIssue]:
    """Check IF comparisons with unquoted variables that may be empty (E007)."""
    issues: List[LintIssue] = []
    if not stripped.lower().startswith("if "):
        return issues

    if re.search(
        r'if\s+(?:(?:not)\s+)?(?![\'"])(%[^%]+%)\s*==\s*""',
        stripped,
        re.IGNORECASE,
    ):
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E007"],
                context=(
                    "Unquoted empty-variable comparison breaks when the variable is unset"
                ),
            )
        )
        return issues

    if re.search(
        r"if\s+(?:(?:not)\s+)?(?![\'\"])(%[^%]+%)\s*==(?:\s|$)",
        stripped,
        re.IGNORECASE,
    ):
        issues.append(
            LintIssue(
                line_number=line_num,
                rule=RULES["E007"],
                context=(
                    "IF comparison with unquoted variable and empty right-hand side "
                    "will break when the variable is unset"
                ),
            )
        )
    return issues


_SMART_QUOTE_CHARS = ("\u201c", "\u201d", "\u2018", "\u2019")


def _check_smart_quotes(line: str, line_num: int) -> List[LintIssue]:
    """Check for curly/smart quote characters (E035)."""
    if any(char in line for char in _SMART_QUOTE_CHARS):
        return [
            LintIssue(
                line_number=line_num,
                rule=RULES["E035"],
                context="Smart/curly quote characters are not valid batch delimiters",
            )
        ]
    return []


_VALID_AFTER_CLOSE_PAREN_RE = re.compile(
    r"^(?:[&|<>)]|\d*>|else\b|do\b)",
    re.IGNORECASE,
)
_REM_COMMENT_RE = re.compile(r"^@?rem(?:\s|$)", re.IGNORECASE)
_DO_BLOCK_OPEN_RE = re.compile(r"\bdo\s*\(", re.IGNORECASE)
_ELSE_BLOCK_OPEN_RE = re.compile(r"\belse\s*\(", re.IGNORECASE)
_LEADING_GROUP_OPEN_RE = re.compile(r"^@?\(")
_IF_LINE_RE = re.compile(r"^@?if\b", re.IGNORECASE)


_IF_TOKEN_BREAKS = frozenset(" \t&|<>")
_IF_UNARY_PREDICATES = frozenset({"defined", "exist", "errorlevel", "cmdextversion"})
_IF_COMPARISON_OPERATORS = frozenset({"==", "equ", "neq", "lss", "leq", "gtr", "geq"})


def _skip_if_ws(text: str, index: int) -> int:
    """Return the index after spaces and tabs."""
    while index < len(text) and text[index] in " \t":
        index += 1
    return index


def _read_if_operand(text: str, index: int) -> int:
    """Return the index after one IF operand.

    A quoted operand keeps its spaces. Parentheses glued to a name stay in
    the operand, as in ``PROGRAMFILES(X86)``.
    """
    index = _skip_if_ws(text, index)
    if index >= len(text):
        return index
    if text[index] == '"':
        closing = text.find('"', index + 1)
        return len(text) if closing < 0 else closing + 1
    while index < len(text) and text[index] not in _IF_TOKEN_BREAKS:
        if text[index] == "^":
            index = min(index + 2, len(text))
            continue
        index += 1
    return index


def _read_if_word(text: str, index: int) -> tuple[str, int]:
    """Return the next IF token and the index after it."""
    start = _skip_if_ws(text, index)
    end = _read_if_operand(text, start)
    return text[start:end], end


def _index_after_if_condition(text: str, index: int) -> int:
    """Return the index of the command after one IF condition at ``index``."""
    token, index = _read_if_word(text, index)
    while token.lower() in {"/i", "not"}:
        token, index = _read_if_word(text, index)
    lowered = token.lower()
    if lowered in _IF_UNARY_PREDICATES:
        return _read_if_operand(text, index)
    if "==" in lowered and lowered != "==":
        return index
    operator, after_operator = _read_if_word(text, index)
    if operator.lower() in _IF_COMPARISON_OPERATORS:
        return _read_if_operand(text, after_operator)
    if "==" in operator:
        return after_operator
    return index


def _if_group_open_at(stripped: str) -> Optional[int]:
    """Return the '(' that begins the IF command group, if that command is one."""
    match = _IF_LINE_RE.match(stripped)
    if match is None:
        return None
    cursor = match.end()
    while cursor < len(stripped):
        command_at = _skip_if_ws(stripped, _index_after_if_condition(stripped, cursor))
        if command_at <= cursor or command_at >= len(stripped):
            return None
        if stripped[command_at] == "(" and not _is_caret_escaped(stripped, command_at):
            return command_at
        if stripped[command_at : command_at + 2].lower() != "if":
            return None
        after_if = command_at + 2
        if after_if < len(stripped) and (
            stripped[after_if].isalnum() or stripped[after_if] == "_"
        ):
            return None
        cursor = after_if
    return None


def _invalid_token_after_close_paren(
    text: str, *, depth_before: int = 0
) -> Optional[str]:
    """Return the unexpected token after an inner ')' if cmd.exe would reject it.

    A caret inside quotes does not escape the closing quote, so
    ``(echo "say ^" junk) extra`` still has text after the group.
    """
    in_quote = False
    index = 0
    length = len(text)
    while index < length:
        if not in_quote and text[index] == ")":
            if _rem_remark_consumes_paren(text, index, depth_before):
                # (rem) note is a remark: ')' is comment text, not a group closer.
                return None
            remainder = text[index + 1 :].lstrip()
            if remainder and not _VALID_AFTER_CLOSE_PAREN_RE.match(remainder):
                token = remainder.split()[0]
                return token
        index, in_quote = _step_double_quote(text, index, in_quote)
    return None


def _regions_inside_paren_blocks(stripped: str, depth_before: int) -> List[str]:
    """Return line slices that cmd.exe parses with block grouping rules."""
    if depth_before > 0:
        return [stripped]
    regions: List[str] = []
    if _LEADING_GROUP_OPEN_RE.match(stripped):
        group_open_at = stripped.find("(")
        regions.append(stripped[group_open_at + 1 :])
    for match in _DO_BLOCK_OPEN_RE.finditer(stripped):
        regions.append(stripped[match.end() :])
    for match in _ELSE_BLOCK_OPEN_RE.finditer(stripped):
        regions.append(stripped[match.end() :])
    if_open_at = _if_group_open_at(stripped)
    if if_open_at is not None:
        regions.append(stripped[if_open_at + 1 :])
    return regions


def _check_text_after_close_paren_in_block(
    stripped: str,
    line_num: int,
    lines: List[str] | None,
) -> List[LintIssue]:
    """Flag leftover text after ')' inside a parenthesized block (E042)."""
    if not stripped or _REM_COMMENT_RE.match(stripped):
        return []
    depth_before = 0
    if lines is not None:
        depth_before = _paren_depth_before_line(lines, line_num)
    unexpected: Optional[str] = None
    for region in _regions_inside_paren_blocks(stripped, depth_before):
        region_depth = depth_before if depth_before > 0 else 1
        unexpected = _invalid_token_after_close_paren(region, depth_before=region_depth)
        if unexpected is not None:
            break
    if unexpected is None:
        return []
    if (
        unexpected == "^"
        and lines is not None
        and caret_joins_next_physical_line(lines[line_num - 1])
    ):
        logger.debug("Caret after ')' on line %s continues the command", line_num)
        return []
    return [
        LintIssue(
            line_number=line_num,
            rule=RULES["E042"],
            context=(
                f"{unexpected!r} after ')' is a cmd.exe syntax error inside a "
                "parenthesized block; escape parentheses as ^(...^) or remove "
                "the trailing text"
            ),
        )
    ]


def _check_syntax_errors(
    line: str,
    line_num: int,
    labels: Dict[str, int],
    *,
    lines: List[str] | None = None,
) -> List[LintIssue]:
    """Check for syntax error level issues."""
    issues: List[LintIssue] = []
    stripped = line.strip()

    # Use helper functions to check for various syntax errors
    issues.extend(_check_goto_labels(stripped, line_num, labels))
    issues.extend(_check_call_labels(stripped, line_num, labels))
    issues.extend(_check_if_statement_formatting(stripped, line_num, lines))
    issues.extend(_check_errorlevel_syntax(stripped, line_num))
    issues.extend(_check_if_exist_mixing(stripped, line_num))
    issues.extend(_check_path_syntax(stripped, line_num))
    issues.extend(_check_quotes(line, line_num, lines))
    issues.extend(_check_for_loop_syntax(stripped, line_num, lines))
    issues.extend(
        _check_variable_expansion(
            stripped,
            line_num,
            lines=lines,
        )
    )
    issues.extend(_check_subroutine_call(stripped, line_num, labels))
    issues.extend(_check_command_typos(stripped, line_num))
    issues.extend(_check_parameter_modifiers(stripped, line_num))
    issues.extend(_check_unc_path(stripped, line_num))
    issues.extend(_check_quote_escaping(stripped, line_num))
    issues.extend(_check_set_a_expression(stripped, line_num, lines))
    issues.extend(_check_set_p_syntax(stripped, line_num))
    issues.extend(_check_text_after_close_paren_in_block(stripped, line_num, lines))
    issues.extend(_check_empty_variable_syntax(stripped, line_num))
    issues.extend(_check_smart_quotes(line, line_num))
    issues.extend(check_extended_syntax_line(line, line_num, lines))

    return issues
