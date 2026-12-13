"""Extra cmd.exe checks kept out of syntax.py and warnings.py so those stay smaller."""

# The PATH value scan puts this spillover module a few lines over the cap.
# pylint: disable=too-many-lines

from __future__ import annotations

from functools import lru_cache
import re
from typing import Dict, List, NamedTuple, Optional, Set

from blinter.constants import MAX_LINE_LENGTH, SYSTEM_ENV_VARS
from blinter.logging_config import logger
from blinter.models import LintIssue
from blinter.parsing.context import (
    _ECHO_SEPARATORS,
    _command_body,
    _command_segments,
    _is_caret_escaped,
    _is_comment_line,
    _is_echo_statement,
    _split_command_separators,
    _split_pipe_stages,
    _split_tokens,
    _split_unquoted,
    caret_joins_next_physical_line,
)
from blinter.parsing.structure import (
    _apply_one_scope_segment,
    _delayed_expansion_active_at_line,
    _delayed_stack_before_line,
    _line_is_in_for_set,
    _paren_depth_before_line,
    _paren_depth_deltas,
)
from blinter.rules.registry import RULES

_USER_ARG_PERCENT_RE = re.compile(
    r"(?<!%)%~?[fdpnxsatz]*[1-9]|(?<!%)%\*",
    re.IGNORECASE,
)
_USER_ARG_DELAYED_RE = re.compile(
    r"!~?[fdpnxsatz]*[1-9]!|!\*!",
    re.IGNORECASE,
)
_CD_EXPANSION_RE = re.compile(
    r"%__CD__%|%CD%|!CD!",
    re.IGNORECASE,
)
_ALLUSERPROFILE_RE = re.compile(
    r"%ALLUSERPROFILE%|!ALLUSERPROFILE!|A\+L\+USERPROFILE",
    re.IGNORECASE,
)
_TIME_RAW_PERCENT_RE = re.compile(r"%TIME%", re.IGNORECASE)
_TIME_RAW_DELAYED_RE = re.compile(r"!TIME!", re.IGNORECASE)
_TIME_SAFE_RE = re.compile(r"[%!]TIME: =0[%!]", re.IGNORECASE)
_DEVICE_COLON_RE = re.compile(r"(?<![A-Za-z])(NUL|CON|PRN):", re.IGNORECASE)
_MALFORMED_REDIR_RE = re.compile(
    r"[12]\s*(?:>>|>|<)\s+&",
)
_STREAM_MERGE_RE = re.compile(r"[12]>&[12]")
_SET_NAME_RE = re.compile(
    r'set\s+(?:/[a-z]\s+)?"?([A-Za-z_][\w]*)\s*=',
    re.IGNORECASE,
)
_SET_P_NAME_RE = re.compile(
    r'set\s+/p\s+"?([A-Za-z_][\w]*)\s*=',
    re.IGNORECASE,
)
_FOR_F_HEAD_RE = re.compile(r"for\s+/f\b", re.IGNORECASE)
_FOR_F_IN_WORD_RE = re.compile(r"\bin\b", re.IGNORECASE)
_FOR_F_SINGLE_QUOTE_BODY_RE = re.compile(r"\s*\(\s*'([^']*)'")
_FOR_F_USEBACKQ_WORD_RE = re.compile(r"usebackq?\b", re.IGNORECASE)
_FOR_F_BACKTICK_IN_RE = re.compile(r"\bin\s*\(\s*`([^`]*)`", re.IGNORECASE)
_UNARY_IF_RE = re.compile(
    r"\bif\s+(?:/i\s+)?(?:not\s+)?(?:exist|defined|errorlevel|cmdextversion)\b",
    re.IGNORECASE,
)
_IF_COMPARE_OP_RE = re.compile(r"==|equ|neq|lss|leq|gtr|geq", re.IGNORECASE)
_ECHO_OFF_ON_RE = re.compile(r"echo\s+(off|on)\s*$", re.IGNORECASE)
# Possessive digits: a run of digits that is not a handle must not be
# given back one character at a time. Callers also skip this when the
# line has no < or >.
_REDIR_TOKEN_RE = re.compile(r"\d*+(?:>>|>|<)(?:&\d++|\S++)")
_SWITCH_TOKEN_RE = re.compile(r"^/[A-Za-z0-9]+$")
_PLAIN_SET_RE = re.compile(r"^set\s+(?!/)", re.IGNORECASE)
_PATH_CMD_RE = re.compile(r"^path(?:\s|$)", re.IGNORECASE)
_PROMPT_CMD_RE = re.compile(r"^prompt(?:\s|$)", re.IGNORECASE)
_TITLE_RE = re.compile(r"^title(?:\s|$)", re.IGNORECASE)
_SYSTEM_VAR_ALT = "|".join(
    sorted((re.escape(name) for name in SYSTEM_ENV_VARS), key=len, reverse=True)
)
_SET_SYSTEM_RE = re.compile(
    rf'set\s+(?:/[a-z]\s+)*"?({_SYSTEM_VAR_ALT})\s*=',
    re.IGNORECASE,
)
# A slice such as ``%PATH:~0,5%`` is not a full expansion. A reference
# keeps the search path only when it is a whole PATH entry.
_PATH_ENTRY_RE = re.compile(r"(?:^|;)%PATH%(?:;|$)", re.IGNORECASE)
_PATH_DELAYED_ENTRY_RE = re.compile(r"(?:^|;)!PATH!(?:;|$)", re.IGNORECASE)

_ALLOWED_SWITCHES: Dict[str, Optional[frozenset[str]]] = {
    "if": frozenset({"i"}),
    "for": frozenset({"d", "f", "l", "r"}),
    "set": frozenset({"a", "p"}),
    "exit": frozenset({"b"}),
    "cd": frozenset({"d"}),
    "chdir": frozenset({"d"}),
    "date": frozenset({"t"}),
    "time": frozenset({"t"}),
    "shift": None,
}
_NO_SWITCH_COMMANDS = frozenset(
    {
        "goto",
        "md",
        "mkdir",
        "setlocal",
        "endlocal",
        "cls",
        "pause",
        "ver",
        "popd",
    }
)
_NO_ARG_COMMANDS = frozenset({"cls", "pause", "ver", "popd", "endlocal"})
_EXTENDED_RULES = {
    "E043": RULES["E043"],
    "E044": RULES["E044"],
    "E045": RULES["E045"],
    "E046": RULES["E046"],
    "E047": RULES["E047"],
    "S029": RULES["S029"],
    "S030": RULES["S030"],
    "SEC001": RULES["SEC001"],
    "SEC025": RULES["SEC025"],
    "W064": RULES["W064"],
    "W065": RULES["W065"],
    "W066": RULES["W066"],
    "W067": RULES["W067"],
    "W068": RULES["W068"],
    "W069": RULES["W069"],
    "W070": RULES["W070"],
    "W071": RULES["W071"],
    "W072": RULES["W072"],
    "E048": RULES["E048"],
    "E049": RULES["E049"],
}
_SPECIALS_IN_FOR_F = frozenset("&<>|")


def _strip_double_quoted_strings(text: str) -> str:
    """Replace double-quoted spans with empty quotes so unquoted forms remain."""
    return re.sub(r'"[^"]*"', '""', text)


def _split_amp_commands(text: str) -> List[str]:
    """Split on unquoted ``&`` / ``&&`` / ``||`` without breaking ``2>&1``."""
    return _split_unquoted(text, andand_only=False)


def _split_andand_pairs(text: str) -> List[tuple[str, str]]:
    """Return (left, right) pairs for each unquoted ``&&`` chain."""
    parts = _split_unquoted(text, andand_only=True)
    stripped_parts = [part.strip() for part in parts]
    return [
        (left, right) for left, right in zip(stripped_parts, stripped_parts[1:]) if left
    ]


def _strip_redirections(text: str) -> str:
    """Remove redirection tokens so leftover words are real arguments.

    A line with no redirect operator cannot match. Searching it anyway
    makes the digit prefix rescan the whole line.
    """
    if ">" not in text and "<" not in text:
        return text.strip()
    return _REDIR_TOKEN_RE.sub(" ", text).strip()


def _issue(line_num: int, code: str, context: str) -> LintIssue:
    """Build a lint issue and log the decision point."""
    logger.debug("Rule %s on line %s: %s", code, line_num, context)
    return LintIssue(line_number=line_num, rule=_EXTENDED_RULES[code], context=context)


def _skip_comment_or_echo(stripped: str) -> bool:
    """True for REM/:: comments or ECHO output lines."""
    return _is_comment_line(stripped) or _is_echo_statement(stripped)


def check_extended_syntax_line(
    line: str, line_num: int, lines: Optional[List[str]] = None
) -> List[LintIssue]:
    """Line-level extra syntax errors (E043-E047)."""
    stripped = line.strip()
    if stripped.startswith("::"):
        return _check_e043_colon_block(stripped, line_num, lines)
    issues: List[LintIssue] = []
    if not stripped or _is_comment_line(stripped):
        return issues
    issues.extend(_check_e044_else_newline(stripped, line_num, lines))
    issues.extend(_check_e045_switches(stripped, line_num, lines))
    issues.extend(_check_e046_malformed_redir(stripped, line_num))
    issues.extend(_check_e047_for_f_unescaped(stripped, line_num))
    issues.extend(_check_e047_echo_parens(stripped, line_num, lines))
    issues.extend(_check_e049_trailing_bang(line, line_num, lines))
    return issues


_FOR_LOOP_VAR_RE = re.compile(
    r"\bfor\b(?:\s+/[a-z]\b)?(?:\s+\"[^\"]*\")?\s+%%([a-zA-Z])\b",
    re.IGNORECASE,
)
_CONFUSED_PARAM_RE = re.compile(r"(?<!%)%~n0\b", re.IGNORECASE)


def _trailing_bang_is_escaped(text: str, *, quoted: bool) -> bool:
    """Return True when the carets before a final ``!`` keep that mark.

    Inside quotes, an odd caret run keeps it (``set "X=hello^!"``). Outside
    quotes, a run whose length mod 4 is 2 or 3 keeps it (``set X=hello^^!``).
    One unquoted caret does not.
    """
    if not text.endswith("!"):
        return False
    carets = 0
    index = len(text) - 2
    while index >= 0 and text[index] == "^":
        carets += 1
        index -= 1
    if carets == 0:
        return False
    if quoted:
        return carets % 2 == 1
    return carets % 4 in (2, 3)


def _set_value_is_quoted(segment: str) -> bool:
    """Return True when the SET name itself is inside double quotes."""
    return (
        re.match(r'set(?:\s+/[a-z])?\s+"', segment.strip(), re.IGNORECASE) is not None
    )


def _next_delimiter_bang(text: str, start: int, *, quoted: bool) -> int:
    """Return the next ``!`` that opens or closes a delayed variable.

    Inside quotes, an odd caret run makes ``!`` literal (``C^!d!``). That
    mark does not pair with the bang cmd still strips from the end.
    """
    index = start
    length = len(text)
    while index < length:
        if text[index] != "!":
            index += 1
            continue
        carets = 0
        cursor = index - 1
        while cursor >= 0 and text[cursor] == "^":
            carets += 1
            cursor -= 1
        if quoted and carets % 2 == 1:
            index += 1
            continue
        return index
    return -1


def _literal_trailing_bang(value: str, *, quoted: bool = False) -> bool:
    """Return True when a SET value ends in a literal delayed-expansion bang.

    Delimiters pair from the left. ``hello!NAME!`` closes. ``hello!NAME!world!``
    leaves the final bang unmatched. A caret run keeps a trailing bang only
    in the forms cmd.exe actually stores.
    """
    text = value.strip()
    if text.endswith('"'):
        text = text[:-1]
    if not text.endswith("!"):
        return False
    if _trailing_bang_is_escaped(text, quoted=quoted):
        logger.debug("Trailing bang is escaped (quoted=%s): %s", quoted, text)
        return False
    index = 0
    while index < len(text):
        found = _next_delimiter_bang(text, index, quoted=quoted)
        if found < 0:
            return False
        close = _next_delimiter_bang(text, found + 1, quoted=quoted)
        if close < 0:
            return True
        index = close + 1
    return False


def _check_e049_trailing_bang(
    line: str, line_num: int, lines: Optional[List[str]]
) -> List[LintIssue]:
    """E049: a SET value ending in ! is stripped while delayed expansion is on.

    The flag is the state before that SET, not the state after the line.
    ``set X=hello!& endlocal`` still discards the bang. ``set X=hello!&
    setlocal EnableDelayedExpansion`` does not, because SETLOCAL runs after.
    """
    if lines is None:
        return []
    stack = _delayed_stack_before_line(lines, line_num)
    issues: List[LintIssue] = []
    for segment in _command_segments(line):
        parsed = _parse_set_command(segment)
        delayed_on = bool(stack) and stack[-1]
        if (
            parsed is not None
            and parsed.kind == "plain"
            and delayed_on
            and _literal_trailing_bang(
                parsed.value, quoted=_set_value_is_quoted(segment)
            )
        ):
            issues.append(
                _issue(
                    line_num,
                    "E049",
                    "SET value ends with ! and delayed expansion will discard it",
                )
            )
        _apply_one_scope_segment(stack, segment, pop_endlocal=True)
    return issues


def _check_e043_colon_block(
    stripped: str, line_num: int, lines: Optional[List[str]]
) -> List[LintIssue]:
    """E043: ``::`` used as a comment inside a parenthesized block."""
    if not stripped.startswith("::"):
        return []
    if lines is None:
        return []
    if _paren_depth_before_line(lines, line_num) <= 0:
        return []
    # ``::`` inside ``FOR ... IN (`` is set text. It does not break the loop.
    if _line_is_in_for_set(lines, line_num):
        return []
    return [
        _issue(
            line_num,
            "E043",
            "Double-colon comments inside parentheses are parsed as labels and break the block",
        )
    ]


def _else_continues_previous_caret(lines: Optional[List[str]], line_num: int) -> bool:
    """Return True when the previous line's caret joins this ELSE."""
    if lines is None or line_num < 2:
        return False
    previous = lines[line_num - 2]
    if not caret_joins_next_physical_line(previous):
        return False
    logger.debug(
        "ELSE on line %s continues from the caret on line %s",
        line_num,
        line_num - 1,
    )
    return True


def _check_e044_else_newline(
    stripped: str, line_num: int, lines: Optional[List[str]] = None
) -> List[LintIssue]:
    """E044: ELSE as the first token on a new line is not paired with IF."""
    body = _command_body(stripped)
    if not body:
        return []
    tokens = _split_tokens(body.lstrip(")").lstrip())
    if not tokens:
        tokens = _split_tokens(body)
    first = tokens[0].lower() if tokens else ""
    # A valid close is ") ELSE"; a bare ELSE (optionally after stray whitespace) is the bug.
    if stripped.lower().startswith(")") and re.search(
        r"\)\s*else\b", stripped, re.IGNORECASE
    ):
        return []
    if first != "else" or _else_continues_previous_caret(lines, line_num):
        return []
    if lines is not None and _line_is_in_for_set(lines, line_num):
        logger.debug("ELSE on line %s is a FOR set value", line_num)
        return []
    return [
        _issue(
            line_num,
            "E044",
            "ELSE must share the line with the closing parenthesis of the IF block",
        )
    ]


def _leading_switch_tokens(tokens: List[str]) -> List[str]:
    """Return slash-switches that appear immediately after the command word."""
    switches: List[str] = []
    for token in tokens[1:]:
        if token == "/?":
            continue
        if _SWITCH_TOKEN_RE.match(token):
            switches.append(token)
            continue
        break
    return switches


def _shift_switch_is_invalid(token: str) -> bool:
    """True when SHIFT uses a non-digit switch (numeric range is W050)."""
    body = token[1:]
    return not body.isdigit()


def _e045_switch_issues(
    command: str, leading: List[str], line_num: int
) -> List[LintIssue]:
    """Return E045 issues for invalid leading slash-switches."""
    issues: List[LintIssue] = []
    if command in _NO_SWITCH_COMMANDS:
        for token in leading:
            issues.append(
                _issue(
                    line_num,
                    "E045",
                    f"{command.upper()} does not accept switch {token}",
                )
            )
        return issues
    if command not in _ALLOWED_SWITCHES:
        return issues
    allowed = _ALLOWED_SWITCHES[command]
    for token in leading:
        if command == "shift":
            if _shift_switch_is_invalid(token):
                issues.append(
                    _issue(
                        line_num,
                        "E045",
                        f"SHIFT does not accept switch {token}",
                    )
                )
            continue
        if allowed is None:
            continue
        if token[1:].lower() not in allowed:
            issues.append(
                _issue(
                    line_num,
                    "E045",
                    f"{command.upper()} does not accept switch {token}",
                )
            )
    return issues


_SIMPLE_EXPANSION_RE = re.compile(r"^%([A-Za-z_][\w]*)%$|^!([A-Za-z_][\w]*)!$")


def _unquoted_stored_set_value(value: str) -> str:
    """Return the text an unquoted SET stores before a redirect.

    ``set name=1>nul`` and ``set name=1<nul`` store nothing. ``set
    name=12>nul`` stores ``12``. ``set name=1^>nul`` stores ``1>nul``.
    """
    stored: List[str] = []
    index = 0
    length = len(value)
    while index < length:
        char = value[index]
        if char == "^" and index + 1 < length:
            stored.append(value[index + 1])
            index += 2
            continue
        if char in "><":
            if len(stored) == 1 and stored[0].isdigit():
                stored.clear()
            break
        stored.append(char)
        index += 1
    return "".join(stored)


def _stored_plain_set_value(raw: str) -> str:
    """Return the text a plain SET actually stores.

    A quoted assignment keeps the characters inside the quotes. An unquoted
    assignment stops at a redirect, so ``set name=1>nul`` stores nothing and
    ``set name=12>nul`` stores ``12``.
    """
    text = raw.strip()
    if text.endswith('"'):
        return text[:-1].strip()
    return _unquoted_stored_set_value(text)


def _redirection_only(value: str) -> bool:
    """True when stored text is only redirections, such as ``1>nul``."""
    text = value.strip()
    if ">" not in text and "<" not in text:
        return False
    return not _strip_redirections(text).strip()


def _latest_plain_set_value(
    lines: List[str], line_num: int, name: str
) -> Optional[str]:
    """Return the latest plain SET value of ``name`` before this line.

    A later ``SET /A`` or ``SET /P`` of the same name hides an earlier
    redirection. No assignment means the expansion is not known.
    """
    for earlier in range(line_num - 2, -1, -1):
        for parsed in reversed(_set_commands_on_line(lines[earlier])):
            if parsed.name.lower() != name:
                continue
            if parsed.kind != "plain":
                logger.debug(
                    "E045 %s on line %d is assigned by SET /%s on line %d",
                    name,
                    line_num,
                    parsed.kind,
                    earlier + 1,
                )
                return None
            return _stored_plain_set_value(parsed.value)
    return None


def _stored_value_is_not_an_argument(
    value: Optional[str], token: str, line_num: int, *, delayed: bool
) -> bool:
    """True when a known SET value adds no argument to CLS, VER, and the rest.

    ``!name!`` expands after redirection is parsed, so a stored ``1>nul`` is
    literal argument text. ``%name%`` expands first, so that same text is a
    redirection.
    """
    if value is None:
        return False
    if value == "":
        logger.debug("E045 %s on line %d expands to empty", token, line_num)
        return True
    if delayed:
        logger.debug(
            "E045 %s on line %d expands after redirection is parsed",
            token,
            line_num,
        )
        return False
    if not _redirection_only(value):
        return False
    logger.debug(
        "E045 treating %s on line %d as a redirection (%s)",
        token,
        line_num,
        value.strip(),
    )
    return True


def _known_redirection_expansion(
    token: str, lines: Optional[List[str]], line_num: int
) -> bool:
    """True when ``token`` expands to nothing or to a stored redirection.

    An empty expansion is not an argument: ``set name=1>nul`` never defines
    ``name``. ``set name=1^>nul`` and ``set "name=1>nul"`` store ``1>nul``.
    """
    if lines is None:
        return False
    match = _SIMPLE_EXPANSION_RE.match(token)
    if match is None:
        return False
    percent_name = _regex_group(match, 1)
    delayed_name = _regex_group(match, 2)
    if delayed_name:
        stack = _delayed_stack_before_line(lines, line_num)
        if not stack or not stack[-1]:
            logger.debug(
                "E045 !%s! is literal text because delayed expansion is off",
                delayed_name,
            )
            return False
    name = percent_name or delayed_name
    if not name:
        return False
    return _stored_value_is_not_an_argument(
        _latest_plain_set_value(lines, line_num, name.lower()),
        token,
        line_num,
        delayed=bool(delayed_name),
    )


def _e045_argument_token(token: str, lines: Optional[List[str]], line_num: int) -> bool:
    """True when ``token`` is an argument rather than a switch or redirection."""
    if _SWITCH_TOKEN_RE.match(token) or token == "/?":
        return False
    return not _known_redirection_expansion(token, lines, line_num)


def _check_e045_switches(
    stripped: str, line_num: int, lines: Optional[List[str]] = None
) -> List[LintIssue]:
    """E045: unknown slash-switches or extra args on internals."""
    if _skip_comment_or_echo(stripped):
        return []
    issues: List[LintIssue] = []
    body = _command_body(stripped) or stripped
    for raw_segment in _split_amp_commands(body):
        for raw_stage in _split_pipe_stages(raw_segment):
            _collect_e045_stage_issues(raw_stage, line_num, issues, lines)
    return issues


def _collect_e045_stage_issues(
    raw_stage: str,
    line_num: int,
    issues: List[LintIssue],
    lines: Optional[List[str]] = None,
) -> None:
    """Record E045 findings for one pipe stage."""
    segment = _strip_redirections(raw_stage).strip().lstrip("@").lstrip("(").strip()
    if not segment:
        return
    tokens = _split_tokens(segment)
    if not tokens:
        return
    command = tokens[0].lower()
    issues.extend(
        _e045_switch_issues(command, _leading_switch_tokens(tokens), line_num)
    )
    if command not in _NO_ARG_COMMANDS:
        return
    remainder = [
        tok for tok in tokens[1:] if _e045_argument_token(tok, lines, line_num)
    ]
    if not remainder:
        return
    issues.append(
        _issue(
            line_num,
            "E045",
            f"{command.upper()} does not take arguments",
        )
    )


def _check_e046_malformed_redir(stripped: str, line_num: int) -> List[LintIssue]:
    """E046: space between ``>``/``>>``/``<`` and ``&`` splits handle duplication."""
    if _MALFORMED_REDIR_RE.search(_strip_double_quoted_strings(stripped)):
        return [
            _issue(
                line_num,
                "E046",
                "Malformed stream merge; write 2>&1 or 1>&2 with no space before &",
            )
        ]
    return []


def _unescaped_specials(command_text: str) -> bool:
    """True when ``& < > |`` appear unescaped in a FOR /F command string."""
    for index, char in enumerate(command_text):
        if char in _SPECIALS_IN_FOR_F and not _is_caret_escaped(command_text, index):
            return True
    return False


def _for_f_single_quote_commands(text: str) -> List[str]:
    """Return ``IN ('command')`` bodies of each FOR /F, scanning once.

    Each FOR /F is paired with the first following ``in`` word, as in
    ``for /f ... in ('cmd')``. A single forward pass keeps this linear on long
    lines, where a lazy ``.*`` pattern would rescan the line for every FOR /F.
    """
    commands: List[str] = []
    position = 0
    while True:
        head = _FOR_F_HEAD_RE.search(text, position)
        if head is None:
            break
        in_word = _FOR_F_IN_WORD_RE.search(text, head.end())
        if in_word is None:
            break
        body = _FOR_F_SINGLE_QUOTE_BODY_RE.match(text, in_word.end())
        if body is None:
            position = in_word.end()
            continue
        if _usebackq_option_before(text, head.end(), in_word.start()):
            position = body.end()
            continue
        commands.append(body.group(1))
        position = body.end()
    return commands


def _usebackq_option_before(text: str, head_end: int, in_start: int) -> bool:
    """True when ``usebackq`` is an option before ``IN``, not command text."""
    return _FOR_F_USEBACKQ_WORD_RE.search(text, head_end, in_start) is not None


def _for_f_usebackq_commands(text: str) -> List[str]:
    """Return the backtick ``IN (`command`)`` body that follows ``usebackq``.

    Mirrors one greedy match per FOR /F: the last ``in (`...`)`` after the first
    ``usebackq`` that follows the FOR /F keyword, found without nested scans.
    """
    commands: List[str] = []
    position = 0
    while True:
        head = _FOR_F_HEAD_RE.search(text, position)
        if head is None:
            break
        option = _FOR_F_USEBACKQ_WORD_RE.search(text, head.end())
        if option is None:
            break
        bodies = list(_FOR_F_BACKTICK_IN_RE.finditer(text, option.end()))
        if not bodies:
            break
        commands.append(bodies[-1].group(1))
        position = bodies[-1].end()
    return commands


def _check_e047_for_f_unescaped(stripped: str, line_num: int) -> List[LintIssue]:
    """E047: unescaped specials inside FOR /F ``IN ('command')`` / usebackq ticks."""
    snippets: List[str] = []
    snippets.extend(_for_f_single_quote_commands(stripped))
    snippets.extend(_for_f_usebackq_commands(stripped))
    for snippet in snippets:
        if _unescaped_specials(snippet):
            return [
                _issue(
                    line_num,
                    "E047",
                    "Unescaped & < > | inside FOR /F IN ('command'); escape as ^& ^< ^> ^|",
                )
            ]
    return []


def _echo_body(stripped: str) -> Optional[str]:
    """Return ECHO output text, or None when the line is not ECHO.

    Text after a command separator is a later command. ``echo hi | find x &&
    (call :label)`` does not put that ``)`` in the ECHO text.
    """
    if not _is_echo_statement(stripped):
        return None
    prefix_at = stripped.lower().find("echo")
    separator_at = prefix_at + 4
    payload_at = separator_at
    if separator_at < len(stripped) and stripped[separator_at] in " \t.:(/":
        payload_at = separator_at + 1
    payload = stripped[payload_at:]
    segments = _split_command_separators(payload)
    if not segments:
        return payload
    return _cut_echo_at_pipe(segments[0])


def _cut_echo_at_pipe(text: str) -> str:
    """Return ECHO text before an unquoted pipe.

    ``||`` is already removed as a command separator. A single ``|`` runs
    the rest in another command, so ``echo hi | (echo INNER)`` is not an
    ECHO parenthesis.
    """
    quote = ""
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if quote:
            if char == quote:
                quote = ""
            index += 1
            continue
        if char == "^":
            index += 2 if index + 1 < length else 1
            continue
        if char == '"':
            quote = char
            index += 1
            continue
        if char == "|" and not text.startswith("||", index):
            logger.debug("ECHO payload ends at a pipe: %s", text[:index])
            return text[:index]
        index += 1
    return text


def _echo_has_unescaped_paren(body: str) -> bool:
    """True when ECHO text has an unquoted, unescaped closing parenthesis.

    An opening parenthesis in ECHO text does not end a parenthesized block.
    Only an unescaped ``)`` does. A ``)`` inside an unclosed double quote
    stays in that quote, so ``echo "hello)`` does not end the block.
    """
    unquoted = _strip_double_quoted_strings(body)
    open_quote = unquoted.find('"')
    if open_quote >= 0:
        unquoted = unquoted[:open_quote]
    for index, char in enumerate(unquoted):
        if char == ")" and not _is_caret_escaped(unquoted, index):
            return True
    return False


def _first_unescaped_close(text: str) -> int:
    """Return the index of the first unquoted, unescaped ``)``, or -1."""
    quote = ""
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if quote:
            if char == quote:
                quote = ""
            index += 1
            continue
        if char == "^":
            index += 2 if index + 1 < length else 1
            continue
        if char == '"':
            quote = char
            index += 1
            continue
        if char == ")":
            return index
        index += 1
    return -1


def _echo_paren_closes_block_early(stripped: str) -> bool:
    """Return True when a same-line ``(echo text (parens))`` closes too soon.

    ``(echo (hello)`` prints ``(hello`` and the one ``)`` ends the block.
    A ``)`` after an opening parenthesis in the text, with more left over,
    is the syntax error cmd.exe reports as ``) was unexpected``.
    """
    separators = re.escape(_ECHO_SEPARATORS)
    match = re.search(
        rf"\(\s*@?echo(?=[{separators}]|$)",
        stripped,
        re.IGNORECASE,
    )
    if match is None:
        return False
    payload = stripped[match.end() :]
    if payload[:1] in " \t.:(/":
        payload = payload[1:]
    close = _first_unescaped_close(payload)
    if close < 0 or "(" not in payload[:close]:
        return False
    remainder = payload[close + 1 :].lstrip()
    if remainder == "" or re.match(r"(?:else|do)\b", remainder, re.IGNORECASE):
        return False
    if remainder[:1] in "&|<>":
        return False
    logger.debug("Same-line ECHO parenthesis ends the block early: %s", stripped)
    return True


def _check_e047_echo_parens(
    stripped: str, line_num: int, lines: Optional[List[str]]
) -> List[LintIssue]:
    """E047: unescaped parentheses in ECHO inside a parenthesized block."""
    if lines is None:
        return []
    body = _echo_body(stripped)
    if body is None:
        if _echo_paren_closes_block_early(stripped):
            return [
                _issue(
                    line_num,
                    "E047",
                    "Unescaped ) in ECHO inside a block; escape the closing parenthesis as ^)",
                )
            ]
        return []
    depth = _paren_depth_before_line(lines, line_num)
    if depth <= 0:
        if re.search(r"\(\s*@?echo\b", stripped, re.IGNORECASE):
            depth = 1
        else:
            return []
    if not _echo_has_unescaped_paren(body):
        return []
    return [
        _issue(
            line_num,
            "E047",
            "Unescaped ) in ECHO inside a block; escape the closing parenthesis as ^)",
        )
    ]


def check_extended_warning_line(
    line: str,
    line_num: int,
    lines: Optional[List[str]] = None,
    file_path: str = "",
) -> List[LintIssue]:
    """Line-level extra warnings (W064-W067, W069-W070)."""
    issues: List[LintIssue] = []
    stripped = line.strip()
    if not stripped or _is_comment_line(stripped):
        return issues
    issues.extend(_check_w064_alluserprofile(stripped, line_num))
    issues.extend(_check_w065_if_wildcard(stripped, line_num))
    issues.extend(_check_w066_redir_not_at_end(stripped, line_num))
    issues.extend(_check_w067_set_system_var(stripped, line_num, lines))
    issues.extend(_check_w069_time_leading_space(stripped, line_num, lines))
    issues.extend(_check_w070_set_andand(stripped, line_num, file_path))
    return issues


def _check_w072_for_param_zero(lines: List[str]) -> List[LintIssue]:
    """W072: inside FOR %%n, %~n0 is argument 0, not the loop variable."""
    issues: List[LintIssue] = []
    depth = 0
    active: List[tuple[int, str]] = []
    deltas = _paren_depth_deltas(lines)
    for index, line in enumerate(lines):
        before = depth
        for segment in _command_segments(line):
            for match in _FOR_LOOP_VAR_RE.finditer(segment):
                active.append((before, str(match.group(1))))
        stripped = line.strip()
        if stripped and not _is_comment_line(stripped):
            inside_n = any(var == "n" for _open_depth, var in active)
            if inside_n and _CONFUSED_PARAM_RE.search(line):
                issues.append(
                    _issue(
                        index + 1,
                        "W072",
                        "Inside FOR %%n, %~n0 is the script name (argument 0), "
                        "not the loop variable",
                    )
                )
        depth = before + deltas[index]
        active = [(open_depth, var) for open_depth, var in active if depth > open_depth]
    return issues


def check_extended_warning_file(
    lines: List[str], file_path: str = ""
) -> List[LintIssue]:
    """File-level warnings that need block state (W068, W071)."""
    del file_path
    issues = _check_w068_block_percent(lines)
    issues.extend(_check_w071_block_pseudo(lines))
    issues.extend(_check_w072_for_param_zero(lines))
    return issues


def issues_for_overlong_lines(line_numbers: List[int]) -> List[LintIssue]:
    """E048 for lines blanked because they exceed MAX_LINE_LENGTH."""
    return [
        _issue(
            line_number,
            "E048",
            f"Line exceeds {MAX_LINE_LENGTH} characters; "
            "the rest of the file was still linted",
        )
        for line_number in line_numbers
    ]


_W071_ERRORLEVEL_RE = re.compile(r"%errorlevel(?:%|:)", re.IGNORECASE)
_W071_VOLATILE_RE = re.compile(r"%(random|time|date)(?:%|:)", re.IGNORECASE)


def _w071_command_segments(stripped: str) -> List[str]:
    """Return command pieces on a line, skipping comments and labels."""
    segments: List[str] = []
    for segment in _split_amp_commands(stripped):
        text = segment.strip().lstrip("@")
        if not text or _is_comment_line(text) or text.startswith(":"):
            continue
        segments.append(segment)
    return segments


def _w071_issues_for_segment(
    line_num: int, segment: str, prior_commands: int, command_count: int
) -> List[LintIssue]:
    """Flag stale pseudo-variables in one command segment."""
    issues: List[LintIssue] = []
    if prior_commands > 0 and _W071_ERRORLEVEL_RE.search(segment):
        issues.append(
            _issue(
                line_num,
                "W071",
                "%errorlevel% is expanded when the block is parsed and does not "
                "see earlier commands in the block; use !errorlevel! or IF ERRORLEVEL",
            )
        )
    if command_count > 1:
        seen: Set[str] = set()
        for match in _W071_VOLATILE_RE.finditer(segment):
            captured = match.group(1)
            if not isinstance(captured, str):
                continue
            name = captured.lower()
            if name in seen:
                continue
            seen.add(name)
            issues.append(
                _issue(
                    line_num,
                    "W071",
                    f"%{name}% is expanded once when the block is parsed; "
                    f"use !{name}! with EnableDelayedExpansion",
                )
            )
    return issues


def _w071_flush_block(
    block: List[tuple[int, List[str]]],
) -> List[LintIssue]:
    """Emit W071 for one parenthesized block."""
    command_count = sum(len(segments) for _line_num, segments in block)
    issues: List[LintIssue] = []
    prior = 0
    for line_num, segments in block:
        for segment in segments:
            issues.extend(
                _w071_issues_for_segment(line_num, segment, prior, command_count)
            )
            prior += 1
    return issues


def _check_w071_block_pseudo(lines: List[str]) -> List[LintIssue]:
    """W071: parse-time %errorlevel%, %random%, %time%, and %date% inside a block."""
    issues: List[LintIssue] = []
    block: List[tuple[int, List[str]]] = []
    for line_num, line in enumerate(lines, 1):
        depth_before = _paren_depth_before_line(lines, line_num)
        if depth_before <= 0:
            if block:
                issues.extend(_w071_flush_block(block))
                block = []
            continue
        stripped = line.strip()
        if not stripped or _is_comment_line(stripped) or stripped.startswith(")"):
            continue
        block.append((line_num, _w071_command_segments(stripped)))
    if block:
        issues.extend(_w071_flush_block(block))
    return issues


def _check_w064_alluserprofile(stripped: str, line_num: int) -> List[LintIssue]:
    """W064: ALLUSERPROFILE misspelling of ALLUSERSPROFILE."""
    if not _ALLUSERPROFILE_RE.search(stripped):
        return []
    return [
        _issue(
            line_num,
            "W064",
            "ALLUSERPROFILE is a typo; use %ALLUSERSPROFILE%",
        )
    ]


def _comparison_operand_text(stripped: str) -> str:
    """Return the IF comparison's left side and its right-hand token.

    ``if %errorlevel% equ 0 del *.tmp`` compares ``0``. The ``*`` belongs
    to ``DEL``, not to the comparison.
    """
    match = _IF_COMPARE_OP_RE.search(stripped)
    if match is None:
        return ""
    left = stripped[: match.start()]
    rest = stripped[match.end() :].lstrip()
    if rest.startswith('"'):
        end = rest.find('"', 1)
        right = rest if end < 0 else rest[: end + 1]
    else:
        right = rest.split(None, 1)[0] if rest else ""
    return left + right


def _check_w065_if_wildcard(stripped: str, line_num: int) -> List[LintIssue]:
    """W065: ``*`` / ``?`` in IF == comparisons are literal, not globs."""
    if not re.match(r"@?if\b", stripped, re.IGNORECASE):
        return []
    if _UNARY_IF_RE.search(stripped):
        return []
    if _IF_COMPARE_OP_RE.search(stripped) is None:
        return []
    operands = _comparison_operand_text(stripped)
    if "*" not in operands and "?" not in operands:
        return []
    return [
        _issue(
            line_num,
            "W065",
            "IF == does not glob; * and ? are literal characters",
        )
    ]


def _check_w066_redir_not_at_end(stripped: str, line_num: int) -> List[LintIssue]:
    """W066: ``2>&1`` / ``1>&2`` should be the last token of the command."""
    for segment in _split_amp_commands(stripped):
        visible = _strip_double_quoted_strings(segment)
        match = _STREAM_MERGE_RE.search(visible)
        if match is None:
            continue
        after = visible[match.end() :].strip().strip('"')
        if after:
            return [
                _issue(
                    line_num,
                    "W066",
                    "Place 2>&1 at the end of the command so stderr is captured",
                )
            ]
    return []


def _regex_group(match: re.Match[str], index: int = 1) -> str:
    """Return a regex capture as ``str`` so mypy does not see ``str | Any``."""
    captured = match.group(index)
    return "" if captured is None else str(captured)


def _set_value_text(rest: str, *, quote_open: bool) -> str:
    """Return the SET value, stopping at an unquoted redirect, ``&``, or ``|``.

    The opening quote of ``set "NAME=value"`` is already consumed, and its
    closer is not part of the value. A quote after ``=`` is part of the value:
    ``set PATH="%PATH%";C:\\new`` does not preserve the original search path.
    """
    parts: List[str] = []
    quoted = quote_open
    wrapper = quote_open
    index = 0
    length = len(rest)
    while index < length:
        char = rest[index]
        if char == '"':
            if wrapper and quoted:
                quoted = False
                wrapper = False
            else:
                parts.append(char)
                quoted = not quoted
            index += 1
            continue
        if char == "^" and not quoted and index + 1 < length:
            parts.append(rest[index + 1])
            index += 2
            continue
        if not quoted and char in "><&|":
            # ``set name=1>nul`` redirects SET. ``set name=12>nul`` stores 12.
            if char == ">" and len(parts) == 1 and parts[0].isdigit():
                parts.clear()
            break
        parts.append(char)
        index += 1
    return "".join(parts)


def _path_assignment_keeps_value(
    name: str, value: str, *, delayed_expansion: bool
) -> bool:
    """True when SET PATH includes the existing PATH instead of replacing it."""
    if name != "PATH":
        return False
    if _PATH_ENTRY_RE.search(value) is not None:
        return True
    return delayed_expansion and _PATH_DELAYED_ENTRY_RE.search(value) is not None


def _executed_commands(segment: str) -> List[str]:
    """Return commands ``segment`` runs, using a FOR loop's DO body.

    ``_for_do_body`` is imported here because this module is still loading
    when ``checkers.globals`` initializes and imports it back.
    """
    from blinter.checkers.globals.label_flow import (  # isort: skip  # pylint: disable=import-outside-toplevel
        _for_do_body,
    )

    if segment[:3].lower() == "for" and (len(segment) == 3 or segment[3].isspace()):
        segment = _for_do_body(segment)
    if not segment:
        return []
    return _command_segments(segment)


def _check_w067_set_system_var(
    stripped: str, line_num: int, lines: Optional[List[str]] = None
) -> List[LintIssue]:
    """W067: SET of a real system environment variable."""
    delayed = lines is not None and _delayed_expansion_active_at_line(lines, line_num)
    for segment in _command_segments(stripped):
        for command in _executed_commands(segment):
            command = command.lstrip()
            match = _SET_SYSTEM_RE.match(command)
            if match is None:
                continue
            name = _regex_group(match).upper()
            name_at = match.start(1)
            quote_open = name_at > 0 and command[name_at - 1] == '"'
            value = _set_value_text(command[match.end() :], quote_open=quote_open)
            between = command[match.start() : name_at].lower()
            plain_set = "/a" not in between and "/p" not in between
            if plain_set and _path_assignment_keeps_value(
                name, value, delayed_expansion=delayed
            ):
                continue
            return [
                _issue(
                    line_num,
                    "W067",
                    f"SET {name}= overwrites a system environment variable",
                )
            ]
    return []


def _check_w069_time_leading_space(
    stripped: str, line_num: int, lines: Optional[List[str]]
) -> List[LintIssue]:
    """W069: raw %TIME% keeps a leading space before 10:00."""
    if _is_echo_statement(stripped) or _TITLE_RE.match(stripped):
        return []
    if _TIME_SAFE_RE.search(stripped):
        return []
    if lines is not None:
        start = max(0, line_num - 6)
        nearby = "".join(lines[start:line_num])
        if _TIME_SAFE_RE.search(nearby):
            return []
    if _TIME_RAW_PERCENT_RE.search(stripped) or _TIME_RAW_DELAYED_RE.search(stripped):
        return [
            _issue(
                line_num,
                "W069",
                "Replace the leading space in %TIME% with %TIME: =0% before concatenating",
            )
        ]
    return []


_ERRORLEVEL_READ_RE = re.compile(
    r"(?:if\s+(?:not\s+)?errorlevel\b|%errorlevel%|!errorlevel!)",
    re.IGNORECASE,
)


def _is_errorlevel_sensitive_cmd(segment: str) -> bool:
    """True for SET (not /A /P), PATH, or PROMPT commands."""
    body = segment.strip().lstrip("@").lstrip("(").strip()
    if _PLAIN_SET_RE.match(body):
        return True
    if _PATH_CMD_RE.match(body) or _PROMPT_CMD_RE.match(body):
        return True
    return False


def _check_w070_set_andand(
    stripped: str, line_num: int, file_path: str
) -> List[LintIssue]:
    """W070: a .bat SET/PATH/PROMPT && chain that then tests ERRORLEVEL."""
    if not file_path.lower().endswith(".bat"):
        return []
    for left, right in _split_andand_pairs(stripped):
        if _is_errorlevel_sensitive_cmd(left) and _ERRORLEVEL_READ_RE.search(right):
            return [
                _issue(
                    line_num,
                    "W070",
                    "In a .bat file SET/PATH/PROMPT leave ERRORLEVEL unchanged, "
                    "so the test after && sees the previous code",
                )
            ]
    return []


# typeshed types the lru_cache wrapper as Any under disallow_any_expr.
@lru_cache(maxsize=4096)  # type: ignore[misc]
def _percent_expansion_pattern(name: str) -> re.Pattern[str]:
    """Compiled ``%name%`` / ``%name:...%`` matcher.

    Callers pass lowercased names. The cache is bounded so a long-running
    process does not keep a pattern for every name it has ever seen.
    """
    return re.compile(rf"%{re.escape(name)}(?:%|:)", re.IGNORECASE)


def _percent_expansion_of(name: str, text: str) -> bool:
    """True when ``%name%`` or ``%name:...%`` appears (not delayed ``!name!``)."""
    return _percent_expansion_pattern(name).search(text) is not None


def _effective_block_depth(stripped: str, depth_before: int) -> int:
    """Depth for commands that sit after an opening ``(`` on this line."""
    if depth_before > 0:
        return depth_before
    if re.search(r"\(\s*set\s+", stripped, re.IGNORECASE):
        return depth_before + 1
    return depth_before


def _set_name_at_segment_start(segment: str) -> Optional[str]:
    """Lowercased SET variable at the start of a command segment, if any."""
    set_match = _SET_NAME_RE.match(segment.strip().lstrip("@"))
    if set_match is None:
        return None
    return _regex_group(set_match).lower()


def _drop_deeper_assignments(assigned: Dict[int, Set[str]], depth_before: int) -> None:
    """Forget variables assigned inside blocks that have already closed."""
    for depth_key in [key for key in assigned if key > depth_before]:
        del assigned[depth_key]


def _w068_expansions_in_segment(
    line_num: int,
    segment: str,
    assigned: Dict[int, Set[str]],
    depth: int,
) -> List[LintIssue]:
    """W068 hits for ``%name%`` of a variable already SET in this block."""
    if "%" not in segment:
        return []
    set_on_segment = _set_name_at_segment_start(segment)
    issues: List[LintIssue] = []
    for depth_key, names in assigned.items():
        if depth_key > depth:
            continue
        for name in names:
            if set_on_segment == name:
                continue
            if not _percent_expansion_of(name, segment):
                continue
            issues.append(
                _issue(
                    line_num,
                    "W068",
                    f"%{name}% is expanded when the block is parsed; "
                    f"use !{name}! with EnableDelayedExpansion",
                )
            )
    return issues


def _record_segment_assignment(
    assigned: Dict[int, Set[str]], depth: int, segment: str
) -> None:
    """Remember a SET name found anywhere in this command segment."""
    set_match = _SET_NAME_RE.search(segment)
    if set_match is None:
        return
    assigned.setdefault(depth, set()).add(_regex_group(set_match).lower())


def _check_w068_block_percent(lines: List[str]) -> List[LintIssue]:
    """W068: %var% after SET of that var inside the same parenthesized block."""
    issues: List[LintIssue] = []
    assigned: Dict[int, Set[str]] = {}
    for line_num, line in enumerate(lines, 1):
        stripped = line.strip()
        depth_before = _paren_depth_before_line(lines, line_num)
        _drop_deeper_assignments(assigned, depth_before)
        if depth_before == 0:
            assigned.clear()
        # A FOR set is list text. SET and %var% there are not block commands.
        if _line_is_in_for_set(lines, line_num):
            continue
        if not stripped or _is_comment_line(stripped):
            continue
        depth = _effective_block_depth(stripped, depth_before)
        if depth <= 0:
            continue
        for segment in _split_amp_commands(stripped):
            issues.extend(
                _w068_expansions_in_segment(line_num, segment, assigned, depth)
            )
            _record_segment_assignment(assigned, depth, segment)
    return issues


def check_extended_style_line(line: str, line_num: int) -> List[LintIssue]:
    """S029 @command after line 1 and S030 redundant device colon."""
    issues: List[LintIssue] = []
    stripped = line.strip()
    if not stripped or _is_comment_line(stripped):
        issues.extend(_check_s030_device_colon(stripped, line_num) if stripped else [])
        return issues
    issues.extend(_check_s029_at_prefix(stripped, line_num))
    issues.extend(_check_s030_device_colon(stripped, line_num))
    return issues


def _check_s029_at_prefix(stripped: str, line_num: int) -> List[LintIssue]:
    """S029: ``@command`` after the first line except ``@ECHO OFF`` / ``ON``."""
    if line_num <= 1 or not stripped.startswith("@"):
        return []
    rest = stripped[1:].lstrip()
    if _ECHO_OFF_ON_RE.match(rest):
        return []
    return [
        _issue(
            line_num,
            "S029",
            "Use @ECHO OFF on the first line instead of prefixing later commands with @",
        )
    ]


def _check_s030_device_colon(stripped: str, line_num: int) -> List[LintIssue]:
    """S030: NUL:/CON:/PRN: redundant trailing colon."""
    if not stripped or _is_comment_line(stripped):
        return []
    match = _DEVICE_COLON_RE.search(stripped)
    if match is None:
        return []
    device = _regex_group(match).upper()
    return [
        _issue(
            line_num,
            "S030",
            f"{device}: is redundant; write {device} without a colon",
        )
    ]


def check_sec025_unquoted_cd(line: str, line_num: int) -> List[LintIssue]:
    """SEC025: unquoted %CD% / %__CD__% / !CD!."""
    stripped = line.strip()
    if not stripped or _is_comment_line(stripped):
        return []
    unquoted = _strip_double_quoted_strings(stripped)
    if _CD_EXPANSION_RE.search(unquoted) is None:
        return []
    return [
        _issue(
            line_num,
            "SEC025",
            'Quote current-directory expansion, for example "%CD%"',
        )
    ]


def _var_used_unquoted(text: str, name: str) -> bool:
    """True when %name% or !name! remains outside double quotes."""
    unquoted = _strip_double_quoted_strings(text)
    percent = rf"%{re.escape(name)}(?:%|:)"
    delayed = rf"!{re.escape(name)}(?:!|:)"
    if re.search(percent, unquoted, re.IGNORECASE):
        return True
    if re.search(delayed, unquoted, re.IGNORECASE):
        return True
    return False


def _is_defined_check_only(text: str, name: str) -> bool:
    """True when the only mention is IF DEFINED name (not an unquoted expansion)."""
    if re.search(
        rf"\bif\s+(?:/i\s+)?(?:not\s+)?defined\s+{re.escape(name)}\b",
        text,
        re.IGNORECASE,
    ):
        return not _var_used_unquoted(text, name)
    return False


_SET_COMMAND_RE = re.compile(
    r'^set(?:\s+/([a-zA-Z]))?\s+"?([A-Za-z_][\w]*)\s*=(.*)$',
    re.IGNORECASE,
)


class _ParsedSet(NamedTuple):
    """One SET command: ``kind`` is ``p``, ``a``, or ``plain``."""

    kind: str
    name: str
    value: str


class _Sec001States(NamedTuple):
    """SET /P names visible to one command on the current line.

    ``percent`` is the snapshot from the start of the parsed statement, because
    ``%name%`` expands before the statement runs. ``live`` follows later SET
    commands for ``!name!``. ``prompted_here`` holds names prompted on this
    same line, which SEC001's same-line check already covers.
    """

    percent: Dict[str, int]
    live: Dict[str, int]
    prompted_here: Set[str]


def _parse_set_command(segment: str) -> Optional[_ParsedSet]:
    """Return the SET command in ``segment``, if it is one."""
    body = segment.strip().lstrip("@").strip()
    match = _SET_COMMAND_RE.match(body)
    if match is None:
        return None
    switch = _regex_group(match, 1).lower()
    if switch not in ("", "a", "p"):
        return None
    kind = "plain" if switch == "" else switch
    return _ParsedSet(kind, _regex_group(match, 2), _regex_group(match, 3))


def _value_expands_name(name: str, value: str) -> bool:
    """True when the new SET value still contains the previous user text.

    ``%name:~0%`` and ``%name:old=new%`` keep that text. A literal replacement
    does not.
    """
    if re.search(rf"%{re.escape(name)}(?:%|:)", value, re.IGNORECASE):
        return True
    return re.search(rf"!{re.escape(name)}(?:!|:)", value, re.IGNORECASE) is not None


def _expansion_present(text: str, name: str, opener: str, closer: str) -> bool:
    """True when an unquoted percent or delayed expansion of ``name`` is present."""
    unquoted = _strip_double_quoted_strings(text)
    pattern = rf"{opener}{re.escape(name)}(?:{closer}|:)"
    return re.search(pattern, unquoted, re.IGNORECASE) is not None


def _set_guarded_by_if(part: str) -> bool:
    """True when this command runs only when an IF or ELSE condition is true."""
    head = part.strip().lstrip("(").lstrip("@").strip().lower()
    return head.startswith(("if ", "if\t", "else ", "else\t"))


def _set_commands_on_line(line: str) -> List[_ParsedSet]:
    """SET commands the line actually runs, in order, ignoring ECHO text."""
    body = _command_body(line)
    if not body:
        return []
    commands: List[_ParsedSet] = []
    for part in _split_command_separators(body):
        for segment in _command_segments(part):
            parsed = _parse_set_command(segment)
            if parsed is not None:
                commands.append(parsed)
    return commands


def check_sec001_same_line(stripped: str, line_num: int) -> Optional[LintIssue]:
    """SEC001 when SET /P and an unquoted use share the same line (e.g. ``&&``)."""
    prompted = {
        name.lower()
        for kind, name, _value in _set_commands_on_line(stripped)
        if kind == "p"
    }
    if not prompted:
        return None
    for match in _SET_P_NAME_RE.finditer(stripped):
        name = _regex_group(match)
        if name.lower() not in prompted:
            continue
        after = stripped[match.end() :]
        if not _var_used_unquoted(after, name):
            continue
        return _issue(
            line_num,
            "SEC001",
            f"SET /P {name} is used unquoted on the same line and can inject commands",
        )
    return None


def _sec001_apply_set_command(
    pending: Dict[str, int],
    line_num: int,
    parsed: _ParsedSet,
    *,
    guarded: bool,
) -> None:
    """Track a real ``SET /P`` name, or drop it after a later literal SET."""
    key = parsed.name.lower()
    if parsed.kind == "p":
        pending[key] = line_num
        logger.debug("SEC001 tracking SET /P %s from line %d", key, line_num)
        return
    if _value_expands_name(parsed.name, parsed.value):
        logger.debug("SEC001 keeping %s; later SET still expands it", key)
        return
    if guarded:
        logger.debug("SEC001 keeping %s; SET is conditional on line %d", key, line_num)
        return
    if pending.pop(key, None) is not None:
        logger.debug("SEC001 dropped %s after a later SET on line %d", key, line_num)


def _sec001_uses_on_part(
    issues: List[LintIssue],
    states: _Sec001States,
    line_num: int,
    part: str,
) -> None:
    """Report unquoted uses of SET /P names that were prompted on an earlier line."""
    for name in set(states.percent) | set(states.live):
        if name in states.prompted_here or _is_defined_check_only(part, name):
            continue
        percent_hit = name in states.percent and _expansion_present(
            part, name, "%", "%"
        )
        delayed_hit = name in states.live and _expansion_present(part, name, "!", "!")
        if not percent_hit and not delayed_hit:
            continue
        issues.append(
            _issue(
                line_num,
                "SEC001",
                f"SET /P {name} is later used unquoted and can inject commands",
            )
        )


def _sec001_scan_line(
    issues: List[LintIssue],
    pending: Dict[str, int],
    percent_state: Dict[str, int],
    line_num: int,
    line: str,
) -> None:
    """Check one executable line, then update ``pending`` from its SET commands."""
    stripped = line.strip()
    if not stripped or _is_comment_line(stripped):
        return
    body = _command_body(stripped)
    if not body:
        return
    prompted_here: Set[str] = set()
    guarded_line = _set_guarded_by_if(body)
    states = _Sec001States(percent_state, pending, prompted_here)
    for part in _split_command_separators(body):
        _sec001_uses_on_part(issues, states, line_num, part)
        for parsed in _set_commands_on_line(part):
            if parsed.kind == "p":
                prompted_here.add(parsed.name.lower())
            _sec001_apply_set_command(pending, line_num, parsed, guarded=guarded_line)


def check_sec001_setp_dataflow(
    lines: List[str], skip_lines: Optional[Set[int]] = None
) -> List[LintIssue]:
    """SEC001: SET /P names later used unquoted in a command."""
    issues: List[LintIssue] = []
    pending: Dict[str, int] = {}
    block_percent: Dict[str, int] = {}
    ignored = skip_lines or set()
    deltas = _paren_depth_deltas(lines)
    depth = 0
    for line_num, line in enumerate(lines, 1):
        before = depth
        depth = before + deltas[line_num - 1]
        if line_num in ignored:
            continue
        if before == 0:
            block_percent = dict(pending)
        _sec001_scan_line(issues, pending, block_percent, line_num, line)
    return issues


def has_unquoted_user_args(stripped: str) -> bool:
    """True when unquoted %1-%9, %*, %~1 or delayed equivalents appear."""
    unquoted = _strip_double_quoted_strings(stripped)
    if _USER_ARG_PERCENT_RE.search(unquoted):
        return True
    if _USER_ARG_DELAYED_RE.search(unquoted):
        return True
    return False
