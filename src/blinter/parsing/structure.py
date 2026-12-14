"""Label collection, script structure, and subroutine detection."""

# pylint: disable=too-many-lines

from contextvars import ContextVar
from dataclasses import dataclass, field
import re
from typing import (
    Callable,
    Dict,
    List,
    Optional,
    Set,
    Tuple,
    TypeVar,
)

from blinter.constants import BUILTIN_VARS, MAX_LINE_LENGTH
from blinter.logging_config import logger
from blinter.models import LintIssue
from blinter.parsing.context import (
    _IF_COMPARISON_OPERATORS,
    _IF_UNARY_PREDICATES,
    _after_if_condition,
    _command_body,
    _command_segments,
    _if_operand_end,
    _if_word_at,
    _is_blank_or_comment,
    _is_endlocal_command,
    _is_setlocal_command,
    _rem_verb_owns_line,
    _scan_word_at,
    _split_command_separators,
    _split_pipe_stages,
    _split_tokens,
    _step_double_quote,
    _strip_leading_if_predicates,
    caret_joins_next_physical_line,
    jump_lookup_key,
    label_line_key,
)
from blinter.rules.helpers import _add_issue
from blinter.rules.registry import RULES

_LABEL_TARGET_PATTERN = re.compile(
    r"\b(?:call\s*:|goto(?:\s+:?|:))(\S+)",
    re.IGNORECASE,
)
# ASCII-only case folding: str.upper() maps ı to I and ſ to S, so a look-alike
# directive would suppress rules that neither a reader nor a search would see.
# An even run of carets before & is a separator (^^&). A single caret escapes it.
_SUPPRESSION_PATTERN = (
    r"(?:^|(?:(?<!\^)(?:\^\^)*)&\s*)@?(?:rem\s|::)\s*" + r"lint:ignore(-line)?(?=\s|$)"
)
_SUPPRESSION_DIRECTIVE = re.compile(_SUPPRESSION_PATTERN, re.IGNORECASE | re.ASCII)
_SUPPRESSION_CODE = re.compile(r"^[A-Za-z]+[0-9]+$", re.ASCII)


def label_key_from_line(stripped_line: str) -> Optional[str]:
    """Return ``:name`` for a label line.

    The key ends at space, tab, ``+``, ``:``, ``&``, ``|``, ``<``, or ``>``.
    Comma, semicolon, and equals stay in the key. ``::`` remarks are not
    labels. A key must contain a letter, digit, or underscore, so ``:_`` is a
    label and ``:----`` is not.
    """
    if not stripped_line.startswith(":") or stripped_line.startswith("::"):
        return None
    name = label_line_key(stripped_line[1:])
    if not name or not re.search(r"[a-zA-Z0-9_]", name):
        return None
    return ":" + name.lower()


def _collect_labels(lines: List[str]) -> Tuple[Dict[str, int], List[LintIssue]]:
    """Collect all labels and detect duplicates."""
    labels: Dict[str, int] = {}
    issues: List[LintIssue] = []

    for i, line in enumerate(lines, start=1):
        label = label_key_from_line(line.strip())
        if label is not None:
            if label in labels:
                _add_issue(
                    issues,
                    line_number=i,
                    rule_code="W013",
                    context=f"Label '{label}' already defined on line {labels[label]}",
                )
            else:
                labels[label] = i

    return labels, issues


def _normalize_label_target(raw_target: str) -> str:
    """Normalize CALL/GOTO label targets to match ``labels`` dict keys."""
    key = jump_lookup_key(raw_target)
    if not key:
        return ""
    return f":{key}"


_target_line_cache_var: ContextVar[
    Optional[Dict[int, tuple[object, Dict[str, int]]]]
] = ContextVar("target_line_cache", default=None)
_sorted_labels_cache_var: ContextVar[
    Optional[Dict[int, tuple[object, List[Tuple[str, int]]]]]
] = ContextVar("sorted_labels_cache", default=None)
_label_block_cache_var: ContextVar[
    Optional[Dict[int, tuple[object, object, List[Optional[Tuple[str, int]]]]]]
] = ContextVar("label_block_cache", default=None)


def _begin_invocation_prefix_pass() -> None:
    """Start per-lint label-target caches for the current execution context."""
    _target_line_cache_var.set({})
    _sorted_labels_cache_var.set({})
    _label_block_cache_var.set({})


def _build_first_target_line(lines: List[str]) -> Dict[str, int]:
    """Map each CALL/GOTO target to the first 0-based line that names it."""
    first_line: Dict[str, int] = {}
    for index, line in enumerate(lines):
        for match in _LABEL_TARGET_PATTERN.finditer(line):
            name = _normalize_label_target(match.group(1))
            if name and name not in first_line:
                first_line[name] = index
    return first_line


def _first_target_lines_for(lines: List[str]) -> Dict[str, int]:
    """Return cached first-target lines for ``lines`` within a single lint pass."""
    return _identity_cached(
        _target_line_cache_var.get(),
        lines,
        lambda: _build_first_target_line(lines),
    )


def _sorted_labels_for(labels: Dict[str, int]) -> List[Tuple[str, int]]:
    """Return label definitions sorted by line, cached for this lint pass."""
    return _identity_cached(
        _sorted_labels_cache_var.get(),
        labels,
        lambda: sorted(labels.items(), key=_label_sort_key),
    )


def _label_was_targeted_before(
    lines: List[str], before_line: int, label_name: str
) -> bool:
    """Return True when CALL/GOTO names ``label_name`` before ``before_line``."""
    if before_line <= 1:
        return False
    first_line = _first_target_lines_for(lines).get(label_name)
    if first_line is None:
        return False
    return first_line < before_line - 1


def _build_label_block_index(
    sorted_labels: List[Tuple[str, int]], total_lines: int
) -> List[Optional[Tuple[str, int]]]:
    """Map each 1-based line to the label body that contains it.

    Label bodies span from the line after the label until the next label
    (exclusive). The label line itself is not part of the body.
    """
    blocks: List[Optional[Tuple[str, int]]] = [None] * (total_lines + 1)
    for index, (label_name, label_line) in enumerate(sorted_labels):
        next_label_line = (
            sorted_labels[index + 1][1]
            if index + 1 < len(sorted_labels)
            else total_lines + 1
        )
        block = (label_name, label_line)
        for line_number in range(label_line + 1, next_label_line):
            if 1 <= line_number <= total_lines:
                blocks[line_number] = block
    return blocks


def _label_blocks_for(
    lines: List[str], labels: Dict[str, int]
) -> List[Optional[Tuple[str, int]]]:
    """Return the per-line label-body index, cached for this lint pass."""
    sorted_labels = _sorted_labels_for(labels)
    cache = _label_block_cache_var.get()
    if cache is None:
        return _build_label_block_index(sorted_labels, len(lines))
    source_id = id(lines)
    cached = cache.get(source_id)
    if cached is None or cached[0] is not lines or cached[1] is not labels:
        blocks = _build_label_block_index(sorted_labels, len(lines))
        cache[source_id] = (lines, labels, blocks)
        return blocks
    return cached[2]


def _label_sort_key(item: tuple[str, int]) -> int:
    """Sort label entries by line number."""
    return item[1]


def _is_in_subroutine_context(
    lines: List[str], line_number: int, labels: Dict[str, int]
) -> bool:
    """
    Determine if a line is within an invoked subroutine context.

    A line is in subroutine context when it falls inside a label block that was
    reached via an earlier ``CALL :label`` or ``GOTO :label``. Main-line fall-through
    into a label without a prior transfer is not treated as subroutine context.
    """
    if not labels or line_number < 1:
        return False

    blocks = _label_blocks_for(lines, labels)
    block = blocks[line_number] if line_number < len(blocks) else None
    if block is None:
        return False

    label_name, _ = block
    return _label_was_targeted_before(lines, line_number, label_name)


_SET_VAR_NAME = r"[A-Za-z0-9_@]+"
_SET_A_ASSIGN_OP = r"(?:<<|>>|[+\-*/%&|^])?"
# CALL :label varname — first argument names a variable set via SET "%1=" in :label
_CALL_LABEL_VAR_PATTERN = re.compile(
    rf"\bcall\s*:\w+\s+({_SET_VAR_NAME})\b",
    re.IGNORECASE,
)
_DYNAMIC_SET_RE = re.compile(r'\bset\s+"%%~([a-zA-Z])=', re.IGNORECASE)
_FOR_LITERAL_RE = re.compile(
    r"\bfor\s+%%([a-zA-Z])\s+in\s*\(([^)]*)\)",
    re.IGNORECASE,
)


def _set_assignment_patterns() -> List[str]:
    """Return SET patterns that capture the assigned name."""
    vn = _SET_VAR_NAME
    return [
        rf"\bset\s+({vn})=",
        rf'\bset\s+"({vn})=',
        rf"\bset\s+/p\s+({vn})=",
        rf'\bset\s+/p\s+"({vn})=',
        rf"\bset\s+/a\s+({vn})=",
        rf'\bset\s+/a\s+"({vn})=',
        rf"\bset\s+/a\s+({vn}){_SET_A_ASSIGN_OP}=",
        rf'\bset\s+/a\s+"({vn}){_SET_A_ASSIGN_OP}=',
    ]


_SET_A_COMMA_NAME_RE = re.compile(
    rf",\s*({_SET_VAR_NAME}){_SET_A_ASSIGN_OP}=",
    re.IGNORECASE,
)


def _add_set_a_comma_names(text: str, set_vars: Set[str]) -> None:
    """Record every name in ``set /a total=1,count=2``."""
    if re.search(r"\bset\s+/a\b", text, re.IGNORECASE) is None:
        return
    for match in _SET_A_COMMA_NAME_RE.finditer(text):
        name = str(match.group(1)).upper()
        set_vars.add(name)
        logger.debug("SET /A comma assignment defines %s", name)


def _add_sets_from_text(text: str, set_vars: Set[str]) -> None:
    """Record variable names assigned by SET or CALL :label in one segment."""
    for pattern in _set_assignment_patterns():
        for set_match in re.finditer(pattern, text, re.IGNORECASE):
            set_vars.add(str(set_match.group(1)).upper())
    _add_set_a_comma_names(text, set_vars)
    for call_match in _CALL_LABEL_VAR_PATTERN.finditer(text):
        set_vars.add(str(call_match.group(1)).upper())


def _add_literal_for_names(
    lines: List[str],
    letters: Set[str],
    set_vars: Set[str],
    skip_lines: Optional[Set[int]] = None,
) -> None:
    """Define names from ``for %%a in (FOO BAR) do set "%%~a=value"``.

    A list that itself expands (``%`` or ``!``) does not name variables, and
    it does not turn off undefined-variable checks for the rest of the file.
    Remarks and embedded lines are not definitions.
    """
    if not letters:
        return
    ignored = skip_lines or set()
    for index, line in enumerate(lines, start=1):
        if index in ignored:
            continue
        for segment in _command_segments(line):
            if ")" not in segment:
                continue
            _add_literal_names_in_segment(segment, letters, set_vars)


def _add_literal_names_in_segment(
    segment: str, letters: Set[str], set_vars: Set[str]
) -> None:
    """Add literal FOR-list names from one executable segment."""
    for match in _FOR_LITERAL_RE.finditer(segment):
        letter = str(match.group(1)).lower()
        if letter not in letters:
            continue
        inner = str(match.group(2))
        if "%" in inner or "!" in inner:
            logger.debug(
                "FOR %%%%~%s list is expanded; not treating it as literal names",
                letter,
            )
            continue
        for token in inner.split():
            if re.fullmatch(r"[A-Za-z0-9_@]+", token):
                set_vars.add(token.upper())


def _collect_set_variables(
    lines: List[str], skip_lines: Optional[Set[int]] = None
) -> Set[str]:
    """Collect variables set by executable commands, not remarks or ECHO."""
    set_vars: Set[str] = set()
    dynamic_letters: Set[str] = set()
    ignored = skip_lines or set()
    for index, line in enumerate(lines, start=1):
        if index in ignored:
            continue
        for segment in _command_segments(line):
            _add_sets_from_text(segment, set_vars)
            dynamic = _DYNAMIC_SET_RE.search(segment)
            if dynamic is not None:
                dynamic_letters.add(str(dynamic.group(1)).lower())
    _add_literal_for_names(lines, dynamic_letters, set_vars, ignored)
    set_vars.update(BUILTIN_VARS)
    return set_vars


def _collect_empty_assigned_variables(lines: List[str]) -> Set[str]:
    """Collect variables explicitly assigned an empty value via SET."""
    empty_vars: Set[str] = set()
    vn = _SET_VAR_NAME
    empty_patterns = [
        rf'\bset\s+"?({vn})"?\s*=\s*(?:$|[&|])',
        rf'\bset\s+"({vn})="\s*(?:$|[&|])',
    ]
    for line in lines:
        stripped = line.strip()
        for pattern in empty_patterns:
            for match in re.finditer(pattern, stripped, re.IGNORECASE):
                empty_vars.add(str(match.group(1)).upper())
    return empty_vars


def _suppression_codes(rest: str, line_number: int) -> Set[str]:
    """Return rule codes, stopping at the first token that is a reason.

    A token that looks like a code but is not a known rule is skipped and
    logged. ``E009 because quotes`` suppresses E009. ``because quotes``
    suppresses nothing.
    """
    codes: Set[str] = set()
    for raw_code in rest.replace(",", " ").split():
        if _SUPPRESSION_CODE.fullmatch(raw_code) is None:
            logger.debug(
                "Suppression reason on line %d starts at %r",
                line_number,
                raw_code,
            )
            return codes
        folded = raw_code.upper()
        if folded not in RULES:
            logger.warning(
                "Unknown suppression code %s on line %d",
                folded,
                line_number,
            )
            continue
        codes.add(folded)
    return codes


def _record_suppression(
    suppressions: Dict[int, Set[str]],
    line_number: int,
    same_line: bool,
    rest: str,
) -> None:
    """Record one directive. A code list with no ASCII codes suppresses nothing."""
    target = line_number if same_line else line_number + 1
    if not rest:
        logger.debug(
            "Suppressing all rules on line %d from the directive on line %d",
            target,
            line_number,
        )
        suppressions[target] = set()
        return
    codes = _suppression_codes(rest, line_number)
    if not codes:
        logger.debug(
            "Directive on line %d listed no ASCII rule codes; suppressing nothing",
            line_number,
        )
        return
    logger.debug(
        "Suppressing %s on line %d from the directive on line %d",
        ",".join(sorted(codes)),
        target,
        line_number,
    )
    existing = suppressions.get(target)
    if existing is not None and not existing:
        logger.debug(
            "Line %d already suppresses every rule; keeping that suppression",
            target,
        )
        return
    suppressions.setdefault(target, set()).update(codes)


def _mask_quoted_spans(text: str) -> str:
    """Replace double-quoted characters with spaces.

    An ``&`` inside quotes is data, so it must not start a suppression
    directive. An unclosed quote masks the rest of the line. ``""`` inside
    a quote stays inside, and a caret outside a quote escapes the next
    character.
    """
    chars = list(text)
    index = 0
    in_quote = False
    length = len(text)
    while index < length:
        start = index
        next_index, in_quote = _step_double_quote(text, index, in_quote)
        if in_quote or text[start] == '"':
            for pos in range(start, next_index):
                chars[pos] = " "
        index = next_index
    return "".join(chars)


def _caret_escapes_line_start(lines: List[str], line_number: int) -> bool:
    """Return True when the previous line's caret escapes this line's first character.

    ``echo hi^`` then ``REM LINT:IGNORE`` is ``echo hiEM ...``. That REM is
    not a comment. A leading space is the escaped character, so ``REM``
    after that space is still a comment.
    """
    if line_number < 2:
        return False
    if not caret_joins_next_physical_line(lines[line_number - 2]):
        return False
    raw = lines[line_number - 1]
    return bool(raw) and raw[0] not in " \t"


def _directives_on_line(stripped: str) -> List[Tuple[bool, str, bool]]:
    """Return each directive as ``(same_line, code_text, at_column_zero)``."""
    masked = _mask_quoted_spans(stripped)
    matches = list(_SUPPRESSION_DIRECTIVE.finditer(masked))
    directives: List[Tuple[bool, str, bool]] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(stripped)
        rest = stripped[match.end() : end].strip()
        directives.append((match.group(1) is not None, rest, match.start() == 0))
    return directives


def _parse_suppression_comments(
    lines: List[str], skip_lines: Optional[Set[int]] = None
) -> Dict[int, Set[str]]:
    """
    Parse inline suppression comments from batch file lines.

    The directive and its rule codes match case-insensitively in ASCII only.
    ``lınt:ıgnore`` and ``ſEC008`` are not directives or codes.

    Supports formats:
    - REM LINT:IGNORE <code> - Suppress code on the next line
    - REM LINT:IGNORE - Suppress all issues on the next line
    - REM LINT:IGNORE-LINE <code> - Suppress code on the same line
    - REM LINT:IGNORE-LINE - Suppress all issues on the same line

    Args:
        lines: List of lines from the batch file

    Returns:
        Dictionary mapping line numbers to set of rule codes to suppress.
        An empty set means suppress all rules for that line.

    Example:
        REM LINT:IGNORE E009
        ECHO '' .... Represents a " character
    """
    suppressions: Dict[int, Set[str]] = {}
    ignored = skip_lines or set()

    for line_number, line in enumerate(lines, start=1):
        stripped = line.strip()
        directives = _directives_on_line(stripped)
        if not directives:
            continue
        if line_number in ignored:
            logger.debug(
                "Ignoring a suppression directive on embedded line %d",
                line_number,
            )
            continue
        escaped_start = _caret_escapes_line_start(lines, line_number)
        for same_line, rest, at_start in directives:
            if escaped_start and at_start:
                logger.debug(
                    "Ignoring a caret-escaped directive on line %d",
                    line_number,
                )
                continue
            _record_suppression(suppressions, line_number, same_line, rest)

    return suppressions


_CacheValueT = TypeVar("_CacheValueT")

_PAREN_BLOCK_KEYWORDS = frozenset({"do", "in", "else", "if"})
# One past the longest keyword so ``elsewhere`` is not stored as ``else``.
_WS_TOKEN_LIMIT = 5
_DO_ELSE_WORDS = frozenset({"do", "else"})
_ECHO_OR_REM = frozenset({"echo", "rem"})
# Same character class as \b in the pattern this scan replaced. ASCII is the
# common path; a non-ASCII letter still counts as a word character.
_UNICODE_WORD_CHAR = re.compile(r"\w")
# Escaped by a joining caret. A leading space is kept, so ``if^`` / `` 1==1 (`` holds.
_ESCAPED_JOIN_SYNTAX = frozenset('()"^')

_paren_depth_cache_var: ContextVar[Optional[Dict[int, tuple[object, List[int]]]]] = (
    ContextVar("paren_depth_cache", default=None)
)
_paren_delta_cache_var: ContextVar[
    Optional[Dict[int, tuple[object, Tuple[List[int], List[bool]]]]]
] = ContextVar("paren_delta_cache", default=None)
_defined_vars_cache_var: ContextVar[
    Optional[Dict[int, tuple[object, frozenset[str]]]]
] = ContextVar("defined_vars_cache", default=None)
_empty_assigned_vars_cache_var: ContextVar[
    Optional[Dict[int, tuple[object, frozenset[str]]]]
] = ContextVar("empty_assigned_vars_cache", default=None)
_for_block_cache_var: ContextVar[Optional[Dict[int, tuple[object, List[bool]]]]] = (
    ContextVar("for_block_membership", default=None)
)


def _identity_cached(
    cache: Optional[Dict[int, tuple[object, _CacheValueT]]],
    source: object,
    builder: Callable[[], _CacheValueT],
) -> _CacheValueT:
    """Return builder() cached by object identity within a lint pass."""
    if cache is None:
        return builder()
    source_id = id(source)
    cached = cache.get(source_id)
    if cached is None or cached[0] is not source:
        value = builder()
        cache[source_id] = (source, value)
        return value
    return cached[1]


def _is_regex_word_char(char: str) -> bool:
    """Return True when ``char`` is a ``\\w`` character, matching ``\\b``."""
    if char.isascii():
        return char.isalnum() or char == "_"
    return _UNICODE_WORD_CHAR.fullmatch(char) is not None


def _read_block_token(text: str) -> tuple[str, int]:
    """Return the first command word and the index after it."""
    index = 0
    while index < len(text) and text[index] in " \t":
        index += 1
    start = index
    while index < len(text) and text[index] not in " \t&|<>()":
        index += 1
    return text[start:index], index


def _word_after_block_keyword(rest: str) -> bool:
    """Return True when a command word follows DO, ELSE, or a finished IF."""
    token, _after = _read_block_token(rest)
    if not token:
        return False
    if token.lower() in {"if", "for"}:
        return _command_word_follows_text(rest.lstrip(" \t"))
    return True


def _for_do_has_command(text: str) -> bool:
    """Return True when a word follows the last DO or ELSE outside quotes."""
    quote = False
    index = 0
    length = len(text)
    last_rest = ""
    found = False
    while index < length:
        char = text[index]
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
        for keyword in ("do", "else"):
            if _scan_word_at(text, index, keyword):
                last_rest = text[index + len(keyword) :]
                found = True
                index += len(keyword)
                break
        else:
            index += 1
    if not found:
        return False
    return _word_after_block_keyword(last_rest)


def _command_word_follows_text(text: str) -> bool:
    """Return True when '(' would be an argument, not a new block.

    ``if 1==1 echo (hello`` and ``do set x=(`` are arguments. ``if 1==1 (``
    and ``do (`` are blocks. ``else if (`` and ``if a==b if c==d (`` still open.
    """
    body = text.lstrip(" \t")
    if body[:1] == "@":
        body = body[1:].lstrip(" \t")
    token, after = _read_block_token(body)
    lowered = token.lower()
    if lowered == "if":
        end = _after_if_condition(body, after)
        return _word_after_block_keyword(body[end:])
    if lowered in {"for", "do", "else"}:
        return _for_do_has_command(body)
    return False


class _ParenCommand:  # pylint: disable=too-many-instance-attributes
    """Block-paren facts for one command, updated one character at a time.

    Joining the command and searching it at every '(' re-reads a line of
    ``a(``. The first token, the keyword set, and the last ``do``/``else``
    tail answer the same question without building that string.
    """

    __slots__ = (
        "_phase",
        "_ws_token",
        "_keyword",
        "_raw",
        "_source",
        "_has_text",
        "_echo_phase",
        "_echo_word",
        "_in_word",
        "_word",
        "_tail_live",
        "_tail_word",
        "_tail_closed",
        "_redir_only",
        "_redir_phase",
        "_redir_complete",
        "_last_keyword",
    )

    def __init__(self) -> None:
        self._phase = "lead"
        self._ws_token = ""
        self._keyword = False
        self._raw = ""
        self._source = ""
        self._has_text = False
        # strip, drop one leading run of @, strip, then the first word.
        # ``@if`` stays a single split token, while ``@echo`` is echo.
        self._echo_phase = "ws"
        self._echo_word = ""
        self._in_word = False
        self._word = ""
        self._tail_live = False
        self._tail_word = ""
        self._tail_closed = False
        # A prefix of only redirections, with at least one finished target,
        # means the following "(" groups that command. ``> file (`` is a
        # block. ``echo hi > file (`` is not, and neither is ``2> (``.
        self._redir_only = True
        self._redir_phase = "idle"
        self._redir_complete = False
        self._last_keyword = ""

    def feed(self, text: str) -> None:
        """Account for ``text`` in the order the scanner reads it."""
        self._raw += text
        self._source += text
        for char in text:
            self._feed_char(char)

    def add_quoted(self, text: str) -> None:
        """Remember quoted text without treating it as a keyword."""
        self._source += text

    def prefix(self) -> str:
        """Return the command text read before the parenthesis under test."""
        return self._source

    def opens_block(self) -> bool:
        """Return True when the next '(' opens an IF, FOR, ELSE, or group."""
        if self._echo_word == "echo":
            return False
        if self._redir_complete and self._redir_phase == "idle":
            logger.debug("Redirection prefix opens a parenthesis block")
            return True
        if not self._has_text:
            return True
        if self._tail_suppresses() or _command_word_follows_text(self._source):
            return False
        if self._keyword:
            return True
        return (
            len(self._ws_token) < _WS_TOKEN_LIMIT
            and self._ws_token.lower() in _PAREN_BLOCK_KEYWORDS
        )

    def opens_for_set(self) -> bool:
        """Return True when the next '(' opens a FOR set, not a command group."""
        if self._ws_token.lower() == "in":
            return True
        return self._last_keyword == "in"

    def _tail_suppresses(self) -> bool:
        """Return True when the last DO or ELSE already started ECHO or REM."""
        if self._in_word and self._word.lower() in _DO_ELSE_WORDS:
            return False
        if not self._tail_live:
            return False
        return self._tail_word.lower() in _ECHO_OR_REM

    def _feed_char(self, char: str) -> None:
        self._note_redir(char)
        if char.strip():
            self._has_text = True
        self._feed_echo(char)
        self._feed_token(char)
        if _is_regex_word_char(char):
            self._word = char if not self._in_word else self._word + char
            self._in_word = True
            self._feed_tail(char)
            return
        self._close_word()
        self._feed_tail(char)

    def _feed_token(self, char: str) -> None:
        if self._phase == "rest":
            self._feed_later(char)
            return
        if self._phase == "first":
            self._feed_first(char)
            return
        if char.isspace():
            return
        self._phase = "first"
        self._ws_token = char

    def _feed_echo(self, char: str) -> None:
        phase = self._echo_phase
        if phase == "done":
            return
        if phase == "word":
            self._feed_echo_word(char)
            return
        if phase == "ws2":
            self._start_echo_after_at(char)
            return
        if phase == "at":
            self._feed_echo_at(char)
            return
        if char.isspace():
            return
        if char == "@":
            self._echo_phase = "at"
            return
        self._echo_phase = "word"
        self._echo_word = char.lower()

    def _feed_echo_at(self, char: str) -> None:
        if char == "@":
            return
        if char.isspace():
            self._echo_phase = "ws2"
            return
        self._echo_phase = "word"
        self._echo_word = char.lower()

    def _start_echo_after_at(self, char: str) -> None:
        if char.isspace():
            return
        self._echo_phase = "word"
        self._echo_word = char.lower()

    def _feed_echo_word(self, char: str) -> None:
        if char.isspace():
            self._echo_phase = "done"
            return
        self._echo_word += char.lower()

    def _append_ws_token(self, char: str) -> None:
        """Keep only a keyword-sized token so a line of ``a(`` stays linear."""
        if len(self._ws_token) >= _WS_TOKEN_LIMIT:
            return
        self._ws_token += char

    def _feed_first(self, char: str) -> None:
        if char.isspace():
            self._note_keyword(self._ws_token)
            self._ws_token = ""
            self._phase = "rest"
            return
        self._append_ws_token(char)

    def _feed_later(self, char: str) -> None:
        if char.isspace():
            self._note_keyword(self._ws_token)
            self._ws_token = ""
            return
        self._append_ws_token(char)

    def _note_keyword(self, token: str) -> None:
        if token.lower() in _PAREN_BLOCK_KEYWORDS:
            self._keyword = True
            self._last_keyword = token.lower()

    def _close_word(self) -> None:
        if not self._in_word:
            return
        if self._word.lower() in _DO_ELSE_WORDS:
            self._tail_live = True
            self._tail_word = ""
            self._tail_closed = False
        self._in_word = False
        self._word = ""

    def _feed_tail(self, char: str) -> None:
        if not self._tail_live or self._tail_closed:
            return
        if char.isspace():
            if self._tail_word:
                self._tail_closed = True
            return
        self._tail_word += char

    def note_quoted_target(self) -> None:
        """A double-quoted span is a redirect target only after ``>`` or ``<``."""
        if not self._redir_only:
            return
        if self._redir_phase in ("op", "gap"):
            self._redir_phase = "idle"
            self._redir_complete = True
            return
        self._redir_only = False

    def _note_redir(self, char: str) -> None:
        """Keep ``_redir_only`` while the prefix is nothing but redirections."""
        if not self._redir_only:
            return
        phases = {
            "idle": self._redir_idle,
            "digit": self._redir_digit,
            "op": self._redir_op,
            "gap": self._redir_gap,
            "target": self._redir_target,
            "amp": self._redir_amp,
            "amp_gap": self._redir_amp_gap,
        }
        step = phases.get(self._redir_phase)
        if step is None:
            self._redir_only = False
            return
        step(char)

    def _redir_idle(self, char: str) -> None:
        if char.isspace():
            return
        if char.isdigit():
            self._redir_phase = "digit"
            return
        if char in "<>":
            self._redir_phase = "op"
            return
        self._redir_only = False

    def _redir_digit(self, char: str) -> None:
        if char in "<>":
            self._redir_phase = "op"
            return
        self._redir_only = False

    def _redir_op(self, char: str) -> None:
        if char in "<>":
            return
        if char == "&":
            self._redir_phase = "amp"
            return
        if char.isspace():
            self._redir_phase = "gap"
            return
        if char in "|&":
            self._redir_only = False
            return
        self._redir_phase = "target"

    def _redir_gap(self, char: str) -> None:
        if char.isspace():
            return
        if char in "<>|&":
            self._redir_only = False
            return
        self._redir_phase = "target"

    def _redir_target(self, char: str) -> None:
        if char.isspace():
            self._redir_phase = "idle"
            self._redir_complete = True
            return
        if char in "<>":
            self._redir_phase = "op"
            return
        if char in "|&":
            self._redir_only = False

    def _redir_amp(self, char: str) -> None:
        if char.isspace():
            self._redir_phase = "amp_gap"
            return
        if char.isdigit():
            self._redir_phase = "idle"
            self._redir_complete = True
            return
        self._redir_only = False

    def _redir_amp_gap(self, char: str) -> None:
        if char.isspace():
            return
        if char.isdigit():
            self._redir_phase = "idle"
            self._redir_complete = True
            return
        self._redir_only = False


class _ParenScan:  # pylint: disable=too-few-public-methods
    """Mutable cursor for one quote- and caret-aware parenthesis scan."""

    __slots__ = (
        "delta",
        "same_line_open",
        "command",
        "quote",
        "command_has_text",
        "paren_is_literal",
    )

    def __init__(self) -> None:
        self.delta = 0
        self.same_line_open = 0
        self.command = _ParenCommand()
        self.quote = ""
        self.command_has_text = False
        # True once '(' does not open a block. A later non-paren character
        # can still introduce a keyword, so the next '(' is judged again.
        self.paren_is_literal = False

    def reset_command(self) -> None:
        """Drop the command buffer so the next '(' is judged from scratch."""
        self.command = _ParenCommand()
        self.command_has_text = False
        self.paren_is_literal = False

    def append_command(self, text: str) -> None:
        """Add ``text`` to the command buffer.

        Parentheses keep a known non-block command as a non-block. Any other
        character can introduce a keyword, so the next '(' is judged again.
        """
        self.command.feed(text)
        if text.strip():
            self.command_has_text = True
        if text not in ("(", ")"):
            self.paren_is_literal = False


def _is_paren_comment_line(line: str) -> bool:
    """Return True for blank lines and REM/:: comments."""
    return _is_blank_or_comment(line)


def _paren_line_has_no_block(line: str) -> bool:
    """Return True when this physical line cannot open or close a block.

    Blank lines, REM remarks, ``::`` remarks, and labels consume the line.
    A caret at the end of a label or ``::`` remark still joins the following
    physical lines into that remark.
    """
    stripped = line.strip()
    return _is_paren_comment_line(stripped) or stripped.startswith(":")


def _skip_paren_line(
    line: str, *, scan: Optional[_ParenScan], remark_joins: bool
) -> bool:
    """Return True when ``line`` contributes no block parentheses.

    A line already joined by a caret is part of the command that owns it, so
    text such as ``rem b)`` is list data, not a remark. A label or ``::`` line
    that ends in an odd caret owns the following physical lines the same way.
    """
    if scan is not None:
        return False
    if remark_joins:
        logger.debug("Caret-joined remark contributes no block depth: %s", line.strip())
        return True
    return _paren_line_has_no_block(line)


def _redir_amp_end(text: str, index: int) -> Optional[int]:
    """Return the index after an ``n>&n`` or ``>&`` redirection."""
    if text[index] in "12" and text.startswith(">&", index + 1):
        end = index + 3
        if end < len(text) and text[end] in "12":
            end += 1
        return end
    if text[index] == ">" and index + 1 < len(text) and text[index + 1] == "&":
        end = index + 2
        if end < len(text) and text[end] in "12":
            end += 1
        return end
    return None


def _separator_span(text: str, index: int) -> int:
    """Return the length of an unquoted command separator at index, or 0."""
    pair = text[index : index + 2]
    if pair in ("&&", "||"):
        return 2
    if text[index] in "&|":
        return 1
    return 0


def _pop_paren_kind(kinds: Optional[List[str]]) -> None:
    """Drop the innermost open parenthesis, if the caller is tracking kinds."""
    if kinds:
        kinds.pop()


def _starts_with_if(text: str) -> bool:
    """Return True when the command is IF, or ELSE followed by IF."""
    body = text.lstrip(" \t")
    if body[:1] == "@":
        body = body[1:].lstrip(" \t")
    token, after = _read_block_token(body)
    if token.lower() == "else":
        return _starts_with_if(body[after:])
    return token.lower() == "if"


def _if_operand_present(body: str, index: int) -> bool:
    """Return True when an IF operand at ``index`` contains text."""
    end = _if_operand_end(body, index)
    return bool(body[index:end].strip())


def _if_body_is_complete(body: str, after_if: int) -> bool:
    """Return True when the text after IF already has its operands."""
    word, index = _if_word_at(body, after_if)
    while word.lower() in {"/i", "not"}:
        word, index = _if_word_at(body, index)
    if word.lower() in _IF_UNARY_PREDICATES:
        return _if_operand_present(body, index)
    if body.startswith("==", index):
        return _if_operand_present(body, index + 2)
    operator, after_operator = _if_word_at(body, index)
    if operator.lower() in _IF_COMPARISON_OPERATORS:
        return _if_operand_present(body, after_operator)
    return False


def _if_condition_is_complete(text: str) -> bool:
    """Return True when both sides of an IF comparison are already present.

    ``if (a)==(a)`` is complete, so the following ``(`` is a block. ``if (a)==``
    is still the condition. Parentheses inside the operands are characters,
    not blocks.
    """
    body = text.lstrip(" \t")
    if body[:1] == "@":
        body = body[1:].lstrip(" \t")
    token, after = _read_block_token(body)
    if token.lower() == "else":
        return _if_condition_is_complete(body[after:])
    if token.lower() != "if":
        return False
    return _if_body_is_complete(body, after)


def _matching_paren_index(text: str, open_at: int) -> Optional[int]:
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


def _open_paren_is_if_operand(prefix: str, line: str, open_at: int) -> bool:
    """Return True when this ``(`` is text inside an unfinished IF condition.

    ``if (a)==(a) (`` keeps the operand parentheses in the command so the
    final ``(`` is still judged as the IF block. ``if(`` has no closing
    parenthesis and still opens.
    """
    if not _starts_with_if(prefix) or _if_condition_is_complete(prefix):
        return False
    return _matching_paren_index(line, open_at) is not None


def _consume_open_paren(
    scan: _ParenScan,
    line: str,
    index: int,
    kinds: Optional[List[str]],
) -> None:
    """Record one ``(``, keeping an unfinished IF operand in the command."""
    if _open_paren_is_if_operand(scan.command.prefix(), line, index):
        scan.append_command("(")
        scan.paren_is_literal = True
        return
    _apply_open_paren(scan, kinds)


def _apply_open_paren(scan: _ParenScan, kinds: Optional[List[str]] = None) -> None:
    """Count a structural '(' or keep a literal one in the command buffer."""
    if scan.paren_is_literal or not scan.command.opens_block():
        scan.append_command("(")
        scan.paren_is_literal = True
        return
    if kinds is not None:
        kinds.append("for-set" if scan.command.opens_for_set() else "block")
    scan.delta += 1
    scan.same_line_open += 1
    scan.reset_command()


def _apply_close_paren(
    scan: _ParenScan, *, depth: int, kinds: Optional[List[str]] = None
) -> None:
    """Count a structural ')', or keep a top-level ')' that is command text.

    Inside a block, cmd.exe closes at an unquoted ``)`` even after a command
    (``set /a n+=1)``). At depth 0 that same ``)`` is data, as in
    ``set ref=Func(4, 1)``. A line that starts with a separate ``)`` is
    ignored. A same-line ``(`` is paired first.
    """
    if scan.same_line_open > 0:
        scan.same_line_open -= 1
        scan.delta -= 1
        _pop_paren_kind(kinds)
        scan.reset_command()
        return
    if not scan.command_has_text or depth + scan.delta > 0:
        scan.delta -= 1
        _pop_paren_kind(kinds)
        scan.reset_command()
        return
    scan.append_command(")")


def _bare_close_is_ignored(line: str, scan: _ParenScan, depth: int) -> bool:
    """Return True when this line is a top-level ``)`` that cmd.exe skips.

    A line whose first token is ``)`` leaves errorlevel unchanged and does
    not run the rest of the line (``) > file``, ``) & echo``, ``)(``).
    ``))`` and ``)echo`` are command names, so they are not this case.
    """
    if depth != 0 or scan.command_has_text or scan.quote or scan.same_line_open != 0:
        return False
    stripped = line.lstrip()
    if not stripped.startswith(")"):
        return False
    if len(stripped) == 1:
        return True
    follower = stripped[1]
    return follower.isspace() or follower in "&|<>("


def _block_paren_delta(
    line: str,
    scan: Optional[_ParenScan] = None,
    *,
    depth: int = 0,
    kinds: Optional[List[str]] = None,
) -> int:
    """Return the net IF/FOR/group parenthesis change for one line.

    ``scan`` is the state left by the line a caret joined to this one.
    ``depth`` is the block depth before this line.
    """
    if scan is None:
        scan = _ParenScan()
    if _bare_close_is_ignored(line, scan, depth):
        logger.debug("Top-level line is only ) and cmd.exe ignores it")
        return 0
    scan.delta = 0
    index = 0
    length = len(line)
    while index < length:
        if scan.quote:
            scan.command.add_quoted(line[index])
            if line[index] == scan.quote:
                scan.quote = ""
            index += 1
            continue
        if line[index] == "^":
            index += 2 if index + 1 < length else 1
            continue
        if line[index] == '"':
            scan.command.note_quoted_target()
            scan.command.add_quoted(line[index])
            scan.quote = '"'
            index += 1
            continue
        redir_end = _redir_amp_end(line, index)
        if redir_end is not None:
            scan.append_command(line[index:redir_end])
            index = redir_end
            continue
        separator = _separator_span(line, index)
        if separator:
            scan.reset_command()
            index += separator
            continue
        if line[index] == "(":
            _consume_open_paren(scan, line, index, kinds)
            index += 1
            continue
        if line[index] == ")":
            _apply_close_paren(scan, depth=depth, kinds=kinds)
            index += 1
            continue
        scan.append_command(line[index])
        index += 1
    return scan.delta


def _update_paren_depth(line: str, current_depth: int) -> int:
    """Update parentheses depth based on the line content."""
    if _is_paren_comment_line(line):
        return current_depth
    return current_depth + _block_paren_delta(line, depth=current_depth)


def _for_body_is_rem(text: str) -> bool:
    """Return True when the DO body of a joined FOR is REM."""
    open_paren = text.find("(")
    if open_paren < 0:
        return False
    quote = ""
    index = open_paren + 1
    length = len(text)
    while index < length:
        char = text[index]
        if quote:
            if char == '"':
                quote = ""
            index += 1
            continue
        if char == "^" and index + 1 < length:
            index += 2
            continue
        if char == '"':
            quote = '"'
            index += 1
            continue
        if char == ")":
            return _rem_verb_owns_line(
                f"for %%A in (x) {text[index + 1 :]}", depth_before=0
            )
        index += 1
    return False


def _joined_remark_stops(text: str, *, depth_before: int) -> bool:
    """Return True when joined text is REM, so its caret does not continue."""
    body = text.lstrip().lstrip("@").lstrip()
    is_for = len(body) >= 3 and body[:3].lower() == "for"
    if is_for and (len(body) == 3 or body[3].isspace() or body[3] == "("):
        return _for_body_is_rem(text)
    return _rem_verb_owns_line(text, depth_before=depth_before)


def _paren_scan(lines: List[str]) -> Tuple[List[int], List[bool]]:
    """Return parenthesis deltas and whether each line starts inside a FOR set."""
    return _identity_cached(
        _paren_delta_cache_var.get(),
        lines,
        lambda: _scan_paren_depth_deltas(lines),
    )


def _paren_depth_deltas(lines: List[str]) -> List[int]:
    """Return the IF/FOR/group parenthesis change of each physical line.

    A caret-joined run is one command. A space after ``if^`` stays, and
    ``( ) " ^`` at the start of the next line are escaped. Within one lint
    pass the scan is cached by the identity of ``lines``.
    """
    return _paren_scan(lines)[0]


def _line_is_in_for_set(lines: List[str], line_num: int) -> bool:
    """Return True when line_num is inside ``FOR ... IN (`` and before ``DO``."""
    if line_num < 1:
        return False
    flags = _paren_scan(lines)[1]
    if line_num > len(flags):
        return False
    return flags[line_num - 1]


def _note_paren_line(
    deltas: List[int],
    in_for_set: List[bool],
    kinds: List[str],
    delta: int,
) -> None:
    """Record one line's parenthesis change and whether it starts in a FOR set."""
    in_for_set.append(bool(kinds) and kinds[-1] == "for-set")
    deltas.append(delta)


def _scan_paren_depth_deltas(lines: List[str]) -> Tuple[List[int], List[bool]]:
    """Scan ``lines`` once for the parenthesis change of each physical line."""
    deltas: List[int] = []
    in_for_set: List[bool] = []
    kinds: List[str] = []
    depth = 0
    run_length = 0
    scan: Optional[_ParenScan] = None
    remark_joins = False
    joined = False
    prefix = ""
    for line in lines:
        body = line.rstrip("\r\n")
        if joined and body[:1] in _ESCAPED_JOIN_SYNTAX:
            body = "X" + body[1:]
        if _skip_paren_line(body, scan=scan, remark_joins=remark_joins):
            _note_paren_line(deltas, in_for_set, kinds, 0)
            remark_joins = caret_joins_next_physical_line(
                line, depth_before=depth, in_continuation=remark_joins
            )
            joined = False
            prefix = ""
            continue
        if (
            joined
            and scan is not None
            and not scan.command_has_text
            and _is_paren_comment_line(body.strip())
        ):
            _note_paren_line(deltas, in_for_set, kinds, 0)
            continues = caret_joins_next_physical_line(
                line, depth_before=depth, in_continuation=joined
            )
            if not continues:
                scan = None
                prefix = ""
            joined = continues
            continue
        remark_joins = False
        _note_paren_line(deltas, in_for_set, kinds, 0)
        if scan is None or run_length + len(body) > MAX_LINE_LENGTH:
            scan = _ParenScan()
            run_length = 0
        run_length += len(body)
        delta = _block_paren_delta(body, scan, depth=depth, kinds=kinds)
        deltas[-1] = delta
        continues = caret_joins_next_physical_line(
            line, depth_before=depth, in_continuation=joined
        )
        if not continues:
            prefix = ""
            scan = None
        elif len(prefix) <= MAX_LINE_LENGTH:
            owned = prefix + (body[:-1] if body.endswith("^") else body)
            if _joined_remark_stops(owned, depth_before=depth):
                continues = False
                prefix = ""
                scan = None
            else:
                prefix = owned
        joined = continues
        depth = max(depth + delta, 0)
    return deltas, in_for_set


def _begin_paren_depth_pass() -> None:
    """Start a per-lint parenthesis-depth cache for the current context."""
    _paren_depth_cache_var.set({})
    _paren_delta_cache_var.set({})


def _begin_empty_assigned_vars_pass() -> None:
    """Start a per-lint empty-assigned-vars cache for the current context."""
    _empty_assigned_vars_cache_var.set({})
    _defined_vars_cache_var.set({})


def _begin_for_block_pass() -> None:
    """Start a per-lint FOR-block membership cache for the current context."""
    _for_block_cache_var.set({})


def _begin_structure_cache_pass() -> None:
    """Initialize per-lint caches used by checker modules."""
    _begin_for_block_pass()
    _begin_invocation_prefix_pass()
    _begin_delayed_expansion_pass()
    _begin_paren_depth_pass()
    _begin_empty_assigned_vars_pass()


def _build_paren_depth_before(lines: List[str]) -> List[int]:
    """Return parenthesis block depth before each 1-based line."""
    depth = 0
    result: List[int] = []
    for delta in _paren_depth_deltas(lines):
        result.append(depth)
        depth = max(depth + delta, 0)
    return result


def _paren_depth_before_for_lines(lines: List[str]) -> List[int]:
    """Return cached parenthesis depth-before values within a single lint pass."""
    return _identity_cached(
        _paren_depth_cache_var.get(),
        lines,
        lambda: _build_paren_depth_before(lines),
    )


def _paren_depth_before_line(lines: List[str], line_num: int) -> int:
    """Return parenthesis block depth before processing line_num (1-based)."""
    if line_num < 1:
        return 0
    depths = _paren_depth_before_for_lines(lines)
    if line_num > len(depths):
        return depths[-1] if depths else 0
    return depths[line_num - 1]


_delayed_expansion_cache_var: ContextVar[
    Optional[Dict[int, tuple[object, List[bool]]]]
] = ContextVar("delayed_expansion_cache", default=None)


_delayed_stack_cache_var: ContextVar[
    Optional[Dict[int, tuple[object, List[List[bool]]]]]
] = ContextVar("delayed_stack_cache", default=None)


def _begin_delayed_expansion_pass() -> None:
    """Start a per-lint delayed-expansion state cache for the current context."""
    _delayed_expansion_cache_var.set({})
    _delayed_stack_cache_var.set({})


_LEAVES_RE = re.compile(r"exit(?:[\s/)]|$)|goto[\s:]+(?P<label>\S+)", re.I)
_MAY_RUN_NOTHING_RE = re.compile(r"(?:if|for)\s", re.IGNORECASE)
_JUMPS = r"\bgoto[\s:]+(?![\s:]|eof\b)|\bcall\s*:"
_JUMPS_RE = re.compile(_JUMPS, re.I)
_READS_OR_JUMPS_RE = re.compile(r"![^!]+!|" + _JUMPS, re.I)


def _leaving_command(body: str) -> Optional[re.Match[str]]:
    """Match the EXIT or GOTO that a command line always ends in, if any.

    The last command must follow a plain ``&``: ``x || exit /b`` goes on when
    ``x`` succeeds. A line starting with IF or FOR may run nothing at all.
    The commands before it must not jump, and it must not be piped: a piped
    EXIT runs in another cmd.exe.
    """
    parts = _split_command_separators(body)
    head = body[: len(body) - len(parts[-1])]
    if (
        head.endswith(("&&", "||"))
        or _MAY_RUN_NOTHING_RE.match(body)
        or _JUMPS_RE.search(head.replace("^", ""))
        or len(_split_pipe_stages(parts[-1])) > 1
    ):
        return None
    return _LEAVES_RE.match(parts[-1].strip().lstrip("(@").lstrip())


def _continues(line: str, *, depth_before: int = 0) -> bool:
    """Return True where this physical line joins the next one.

    A caret inside an open quote or a REM remark does not. ``rem)`` continues
    unless that ``)`` closes a group already open. A label or ``::`` line that
    ends in an odd caret does.
    """
    return caret_joins_next_physical_line(line, depth_before=depth_before)


@dataclass
class _Block:
    """A parenthesized block: its first and last lines, ENDLOCAL lines, any SETLOCAL."""

    first: int
    last: int
    endlocals: List[int] = field(default_factory=list)
    setlocal: bool = False


class _ExitScan:
    """Find the ENDLOCAL lines that close no scope for the lines below them.

    A block whose last command is an EXIT or GOTO, not piped, never falls
    through: the lines after it run only when it did not. So an ENDLOCAL in
    such a block does not close the scope they see, unless the block holds a
    SETLOCAL at any depth, or, at any depth before its last command, a
    ``call :label``, a GOTO but ``goto :eof``, or a line that ends in an odd
    run of carets. Carets are dropped before looking for a jump. Neither does
    an ENDLOCAL in ``if ... endlocal & exit /b`` on one line, unless that line
    or the one above it ends in an odd run of carets.

    A GOTO counts only where its label appears once, below the GOTO, and the
    lines from the label read no ``!VAR!`` and hold no ``call :label`` and no
    GOTO but ``goto :eof`` before an EXIT or ``goto :eof`` outside any block
    and IF or FOR. Otherwise the closed scope is still reported there. A block
    runs from a line ending in ``(`` to a line starting with ``)``; where
    these do not balance, no line is skipped.
    """

    def __init__(self, lines: List[str]) -> None:
        self.bodies = [_command_body(line) for line in lines]
        flat = [body.replace("^", "") for body in self.bodies]
        depths_before = _build_paren_depth_before(lines)
        self.goes_on = [
            _continues(line, depth_before=depths_before[index])
            for index, line in enumerate(lines)
        ]
        self.sets = [_is_setlocal_command(line) for line in lines]
        self.ends = [_is_endlocal_command(line) for line in lines]
        self.labels: Dict[str, List[int]] = {}
        self.jumps = [0]  # jump lines before each line
        depths: List[int] = []
        depth = 0
        for index, body in enumerate(self.bodies):
            depth -= body.startswith(")")
            depths.append(depth)
            depth += body.endswith("(")
            jumps = self.goes_on[index] or bool(_JUMPS_RE.search(flat[index]))
            self.jumps.append(self.jumps[-1] + jumps)
            label = label_key_from_line(body)
            if label is not None:
                self.labels.setdefault(label, []).append(index)
        self.reads = [False] * (len(lines) + 1)
        for index in range(len(lines) - 1, -1, -1):
            body = self.bodies[index]
            stops = depths[index] == 0 and _leaving_command(body) is not None
            self.reads[index] = (
                self.goes_on[index]
                or bool(_READS_OR_JUMPS_RE.search(flat[index]))
                or (not stops and self.reads[index + 1])
            )

    def leaves_for_good(self, index: int, body: str) -> bool:
        """Return True when line ``index`` ends in EXIT, or in a GOTO as above."""
        leaving = _leaving_command(body)
        if leaving is None:
            return False
        raw_label = str(leaving.group("label") or "eof")
        name = jump_lookup_key(raw_label) or "eof"
        if name == "eof":
            return True
        targets = self.labels.get(":" + name, [])
        if len(targets) != 1 or targets[0] < index:
            return False
        return not self.reads[targets[0] + 1]

    def skipped(self) -> Set[int]:
        """Return the 0-based ENDLOCAL lines described above."""
        found: Set[int] = set()
        blocks: List[_Block] = []
        for index, body in enumerate(self.bodies):
            if not body:
                continue
            if body.startswith(")"):
                if not blocks:
                    return set()
                block = blocks.pop()
                if blocks:
                    blocks[-1].setlocal |= block.setlocal
                if self.block_leaves(block):
                    found.update(block.endlocals)
            ends = self.ends[index]
            if ends and self.is_if_exit(index, body):
                found.add(index)
                ends = False
            if blocks:
                block = blocks[-1]
                block.last = index
                block.setlocal |= self.sets[index]
                if ends:
                    block.endlocals.append(index)
            if body.endswith("("):
                blocks.append(_Block(index, index))
        return set() if blocks else found

    def block_leaves(self, block: _Block) -> bool:
        """Return True when a block always leaves at its last line, as above."""
        if block.setlocal or self.jumps[block.last] > self.jumps[block.first + 1]:
            return False
        return self.leaves_for_good(block.last, self.bodies[block.last])

    def is_if_exit(self, index: int, body: str) -> bool:
        """Return True for an IF line whose command leaves for good, as above."""
        if (
            not body.lower().startswith("if ")
            or self.goes_on[index]
            or (index and self.goes_on[index - 1])
        ):
            return False
        command = " ".join(_strip_leading_if_predicates(_split_tokens(body)))
        return self.leaves_for_good(index, command)


def _setlocal_enables_delayed(segment: str, stack: List[bool]) -> bool:
    """Return the delayed-expansion flag one SETLOCAL command pushes."""
    lowered = segment.lower()
    if "enabledelayedexpansion" in lowered:
        return True
    if "disabledelayedexpansion" in lowered:
        return False
    return stack[-1] if stack else False


def _apply_one_scope_segment(
    stack: List[bool], segment: str, *, pop_endlocal: bool
) -> None:
    """Push SETLOCAL or pop ENDLOCAL for one command on a line."""
    words = segment.split()
    if not words:
        return
    command = words[0].lower()
    if command == "setlocal":
        enabled = _setlocal_enables_delayed(segment, stack)
        stack.append(enabled)
        logger.debug("SETLOCAL delayed=%s from %s", enabled, segment.strip())
        return
    if command == "endlocal" and pop_endlocal and stack:
        stack.pop()
        logger.debug("ENDLOCAL delayed now %s", stack[-1] if stack else False)


def _apply_scope_segments(stack: List[bool], line: str, *, pop_endlocal: bool) -> None:
    """Apply SETLOCAL and ENDLOCAL in the order the line runs them."""
    for segment in _command_segments(line):
        _apply_one_scope_segment(stack, segment, pop_endlocal=pop_endlocal)


def _read_scopes(
    lines: List[str], scan: _ExitScan, skipped: Set[int]
) -> Tuple[List[bool], List[List[bool]]]:
    """Return the state after each line and the scope stack before each line.

    A line runs SETLOCAL and ENDLOCAL in command order. ``setlocal
    EnableDelayedExpansion & endlocal`` therefore leaves delayed expansion
    off. An ENDLOCAL line in ``skipped`` does not pop, matching the lines
    below a block that never falls through.
    """
    stack: List[bool] = []
    state: List[bool] = []
    before: List[List[bool]] = []
    for index, line in enumerate(lines):
        before.append(list(stack))
        if scan.sets[index] or scan.ends[index]:
            _apply_scope_segments(stack, line, pop_endlocal=index not in skipped)
        state.append(stack[-1] if stack else False)
    return state, before


def _store_delayed_stacks(lines: List[str], before: List[List[bool]]) -> None:
    """Remember the scope stack before each line for this lint pass."""
    cache = _delayed_stack_cache_var.get()
    if cache is None:
        return
    cache[id(lines)] = (lines, before)


def _delayed_walk(lines: List[str]) -> Tuple[List[bool], List[List[bool]]]:
    """Walk SETLOCAL and ENDLOCAL, including ENDLOCAL lines a block may skip."""
    scan = _ExitScan(lines)
    state, before = _read_scopes(lines, scan, set())
    skipped = scan.skipped()
    if not skipped:
        return state, before
    kept, kept_before = _read_scopes(lines, scan, skipped)
    labels = [index for found in scan.labels.values() for index in found]
    if all(kept[index] == state[index] for index in labels):
        return kept, kept_before
    return state, before


def _build_delayed_expansion_state(lines: List[str]) -> List[bool]:
    """Return delayed-expansion active state at each 1-based line (after that line).

    SETLOCAL and ENDLOCAL are read in file order, except the ENDLOCAL lines
    ``_ExitScan`` skips. Where a label then sees another state than with none
    skipped, a GOTO or CALL may reach it with the scope closed, so none is.
    """
    state, before = _delayed_walk(lines)
    _store_delayed_stacks(lines, before)
    return state


def _delayed_expansion_state_for_lines(lines: List[str]) -> List[bool]:
    """Return cached delayed-expansion state per line within a single lint pass."""
    return _identity_cached(
        _delayed_expansion_cache_var.get(),
        lines,
        lambda: _build_delayed_expansion_state(lines),
    )


def _delayed_expansion_active_at_line(lines: List[str], line_num: int) -> bool:
    """Return whether delayed expansion is active at the given 1-based line number."""
    if line_num < 1 or line_num > len(lines):
        return False
    return _delayed_expansion_state_for_lines(lines)[line_num - 1]


def _delayed_stack_before_line(lines: List[str], line_num: int) -> List[bool]:
    """Return a copy of the SETLOCAL stack before this 1-based line.

    The top flag is the delayed-expansion state the first command on the
    line sees. Later commands on that line are applied by the caller.
    """
    if line_num < 1 or line_num > len(lines):
        return []
    _delayed_expansion_state_for_lines(lines)
    cache = _delayed_stack_cache_var.get()
    if cache is not None:
        cached = cache.get(id(lines))
        if cached is not None and cached[0] is lines:
            return list(cached[1][line_num - 1])
    _state, before = _delayed_walk(lines)
    return list(before[line_num - 1])


def _analyze_script_structure(
    lines: List[str],
) -> Tuple[bool, bool, bool, bool]:
    """Analyze script structure for context-aware checking.

    Returns:
        Tuple of (has_setlocal, has_set_commands, uses_delayed_vars,
        has_literal_exclamations). Delayed-expansion enablement is decided
        per line by ``_delayed_expansion_active_at_line``.
    """
    has_setlocal = any(_is_setlocal_command(line) for line in lines)
    has_set_commands = any(
        re.match(r"\s*set\s+[^=]+=.*", line, re.IGNORECASE) for line in lines
    )
    # Match any content between exclamation marks, including special chars like @, -, #, $, etc.
    # that are commonly used in batch variable names (e.g., !@DEBUG_MODE!, !@CRLF-%~1!)
    uses_delayed_vars = any(re.search(r"![^!]+!", line) for line in lines)

    # Check for literal ! characters in strings (not delayed expansion variables)
    # Look for ! characters that are NOT part of delayed expansion !var! patterns
    # Use negative lookbehind (?<![^\s]) and negative lookahead (?![^\s!]) to match standalone !
    has_literal_exclamations = False
    for line in lines:
        # Remove all delayed expansion patterns first
        cleaned = re.sub(r"![^!\s]+!", "", line)
        # Now check if there are any remaining ! characters in echo/set statements
        if re.search(r"(echo|set\s+\w+=).*!", cleaned, re.IGNORECASE):
            has_literal_exclamations = True
            break

    return (
        has_setlocal,
        has_set_commands,
        uses_delayed_vars,
        has_literal_exclamations,
    )
