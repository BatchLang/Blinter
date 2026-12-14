"""SET /A quoting and arithmetic checks."""

import re
from typing import List

from blinter.logging_config import logger
from blinter.models import LintIssue
from blinter.parsing.context import (
    _command_body,
    _split_command_separators,
    _split_tokens,
    _strip_leading_if_predicates,
)
from blinter.rules.registry import RULES


def _unquoted_set_a_has_special(expression: str) -> bool:
    """Return True when cmd.exe will not hand ``^&|<>`` to SET /A.

    ``^^`` is XOR. ``^&``, ``^|``, ``^<`` and ``^>`` are those operators.
    ``set /a bitAnd=3^&6`` stores 2. A caret before any other character is
    discarded (``5^2`` becomes 52), and a bare operator splits the command.
    Parentheses are grouping.
    """
    in_quotes = False
    index = 0
    length = len(expression)
    while index < length:
        char = expression[index]
        if char == '"':
            in_quotes = not in_quotes
            index += 1
            continue
        if in_quotes:
            index += 1
            continue
        if char == "^":
            nxt = expression[index + 1] if index + 1 < length else ""
            if nxt == "^" or nxt in "&|<>":
                index += 2
                continue
            logger.debug("SET /A caret does not escape %r", nxt)
            return True
        if char in "&|<>":
            logger.debug("SET /A has a bare operator %r", char)
            return True
        index += 1
    return False


def _ungrouped_command_tokens(segment: str) -> List[str]:
    """Return tokens, dropping a leading ``(`` or ``@`` from the command word."""
    tokens = _split_tokens(segment.strip())
    while tokens:
        word = tokens[0]
        # An empty slice is a substring of every string, so membership on
        # "(@" would not stop after the last parenthesis is removed.
        while word[:1] in {"(", "@"}:
            word = word[1:]
        if word:
            tokens[0] = word
            return tokens
        tokens = tokens[1:]
    return []


def _tokens_after_for(tokens: List[str]) -> List[str] | None:
    """Return the tokens after FOR's DO, or the same list when there is no FOR."""
    if not tokens or tokens[0].lower() != "for":
        return tokens
    for position, token in enumerate(tokens):
        if token.lower() == "do":
            return tokens[position + 1 :]
    logger.debug("FOR has no DO before SET /A: %s", " ".join(tokens))
    return None


def _segment_runs_set_a(segment: str) -> bool:
    """Return True when the segment executes SET /A, not an echo of that text."""
    tokens = _ungrouped_command_tokens(segment)
    after_for = _tokens_after_for(tokens)
    if after_for is None:
        return False
    tokens = _ungrouped_command_tokens(" ".join(after_for))
    while tokens and tokens[0].lower() in ("do", "else"):
        tokens = tokens[1:]
    tokens = _strip_leading_if_predicates(tokens)
    tokens = _ungrouped_command_tokens(" ".join(tokens))
    if len(tokens) < 2:
        return False
    return tokens[0].lower() == "set" and tokens[1].lower() == "/a"


def _set_a_tails(stripped: str) -> List[str]:
    """Return each SET /A expression, including one after IF or FOR.

    An unquoted ``&`` or ``|`` is a command separator, so it is not part of
    the expression. ``echo set /a`` is text and is not an expression.
    """
    body = _command_body(stripped)
    if not body:
        return []
    tails: List[str] = []
    for segment in _split_command_separators(body):
        if not _segment_runs_set_a(segment):
            logger.debug("SET /A is not the command: %s", segment.strip())
            continue
        match = _SET_A_TAIL_RE.search(segment)
        if match is None:
            continue
        tail = match.group(1)
        if not isinstance(tail, str):
            continue
        tails.append(tail.strip())
    return tails


def _cut_set_a_separator(expression: str) -> str:
    """Drop text after an unquoted, unescaped ``&`` or ``|``."""
    quote = False
    index = 0
    length = len(expression)
    while index < length:
        char = expression[index]
        if char == '"':
            quote = not quote
            index += 1
            continue
        if not quote and char == "^" and index + 1 < length:
            index += 2
            continue
        if not quote and char in "&|":
            return expression[:index]
        index += 1
    return expression


def _set_a_arithmetic_text(expression: str) -> str:
    """Return the arithmetic cmd.exe sees, with quotes and caret escapes folded.

    A caret outside quotes escapes the next character. Inside quotes the caret
    is text, so ``set /a "x=5^2"`` is XOR and ``set /a "x=5^&2"`` is not.
    """
    chars: List[str] = []
    index = 0
    length = len(expression)
    in_quotes = False
    while index < length:
        char = expression[index]
        if char == '"':
            in_quotes = not in_quotes
            index += 1
            continue
        if not in_quotes and char == "^" and index + 1 < length:
            nxt = expression[index + 1]
            if nxt == "^" or nxt in "&|<>":
                chars.append("^" if nxt == "^" else nxt)
                index += 2
                continue
            index += 1
            continue
        chars.append(char)
        index += 1
    return "".join(chars)


def _check_set_a_quoting(stripped: str, line_number: int) -> List[LintIssue]:
    """Check SET /A syntax (E023)."""
    for tail in _set_a_tails(stripped):
        if tail.lstrip().startswith('"'):
            continue
        if not _unquoted_set_a_has_special(tail):
            continue
        logger.debug(
            "E023 unquoted SET /A special on line %d: %s",
            line_number,
            stripped,
        )
        return [
            LintIssue(
                line_number=line_number,
                rule=RULES["E023"],
                context="SET /A with special characters should be quoted",
            )
        ]
    return []


_SET_A_BINARY_OPS: tuple[str, ...] = (
    "<<=",
    ">>=",
    "<<",
    ">>",
    "+=",
    "-=",
    "*=",
    "/=",
    "%=",
    "&=",
    "^=",
    "|=",
    "=",
    "+",
    "-",
    "*",
    "/",
    "%",
    "&",
    "^",
    "|",
)
_SET_A_TAIL_RE = re.compile(r"\bset\s+/a\b\s*(.*)$", re.IGNORECASE)
_SET_A_UNARY_OPS: tuple[str, ...] = ("!", "~", "+", "-")


def _normalize_set_a_rhs(rhs: str) -> str:
    """Normalize SET /A RHS before operator validation."""
    normalized = rhs
    normalized = re.sub(r"%%[~]?[a-zA-Z0-9]+", "0", normalized, flags=re.IGNORECASE)
    # ``%%`` is modulo. Replace it before ``%var%`` so an empty pair is not an expansion.
    normalized = normalized.replace("%%", "\x00")
    normalized = re.sub(r"![^!]+!", "0", normalized)
    normalized = re.sub(r"%[^%]*%", "0", normalized)
    normalized = re.sub(r"%~[0-9a-zA-Z]+", "0", normalized, flags=re.IGNORECASE)
    # ``%1`` through ``%9`` expand before SET /A. Modulo is still a placeholder.
    normalized = re.sub(r"%[1-9]", "0", normalized)
    return normalized.replace("\x00", "%")


def _match_set_a_op(expression: str, index: int, *, unary_ok: bool) -> int:
    """Return the length of a SET /A operator at ``index``, or 0."""
    choices = _SET_A_UNARY_OPS if unary_ok else _SET_A_BINARY_OPS
    for operator in choices:
        if expression.startswith(operator, index):
            return len(operator)
    return 0


_SET_A_NAME_STOP = set(" \t\r\n(),=+-*/%&^|!~<>")


def _set_a_name_length(expression: str, index: int) -> int:
    """Return how many characters belong to the number or name at ``index``."""
    end = index + 1
    while end < len(expression) and expression[end] not in _SET_A_NAME_STOP:
        end += 1
    return end - index


def _step_set_a(expression: str, index: int, *, unary_ok: bool) -> tuple[int, bool]:
    """Consume one SET /A token. A step of 0 means the token is illegal."""
    char = expression[index]
    step = 0
    next_unary = unary_ok
    if char.isspace():
        step = 1
    elif char == ",":
        step, next_unary = 1, True
    elif char == "(" and unary_ok:
        step, next_unary = 1, True
    elif char == ")" and not unary_ok:
        step, next_unary = 1, False
    elif char not in _SET_A_NAME_STOP:
        step, next_unary = _set_a_name_length(expression, index), False
    else:
        step = _match_set_a_op(expression, index, unary_ok=unary_ok)
        if step:
            next_unary = True
    return step, next_unary


def _set_a_has_bad_ops(expression: str) -> bool:
    """Return True when ``expression`` is not a SET /A value.

    ``1++2`` is ``1 + +2`` and ``1+!0`` is legal. ``==``, ``&&``, and a
    trailing sign are not operators cmd.exe accepts.
    """
    index = 0
    unary_ok = True
    length = len(expression)
    while index < length:
        step, unary_ok = _step_set_a(expression, index, unary_ok=unary_ok)
        if step == 0:
            logger.debug("SET /A rejected operator near %r", expression[index:])
            return True
        index += step
    return unary_ok


def _check_set_a_arithmetic(stripped: str, line_number: int) -> List[LintIssue]:
    """Check SET /A arithmetic syntax (E022)."""
    issues: List[LintIssue] = []
    for tail in _set_a_tails(stripped):
        expression = _set_a_arithmetic_text(_cut_set_a_separator(tail)).strip()
        if not _set_a_has_bad_ops(_normalize_set_a_rhs(expression)):
            continue
        issues.append(
            LintIssue(
                line_number=line_number,
                rule=RULES["E022"],
                context="Invalid operator sequence in SET /A expression",
            )
        )
        break
    return issues
