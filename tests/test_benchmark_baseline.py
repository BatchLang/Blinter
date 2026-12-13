"""Performance regression gate for synthetic lint benchmark."""

from __future__ import annotations

from itertools import product
from pathlib import Path
import platform
import re
import string
import subprocess
import sys
import time
from typing import Callable, Optional

import pytest

from blinter.checkers.globals import _check_cmd_case_consistency
from blinter import lint_batch_file
from blinter.parsing.structure import (
    _block_paren_delta,
    _command_word_follows_text,
    _paren_depth_deltas,
    _ParenScan,
)
from blinter.patterns import BUILTIN_COMMANDS, COMMON_EXTERNAL_TOOLS

_REPO = Path(__file__).resolve().parent.parent


def _skips_absolute_cpu_baseline() -> bool:
    """Intel macOS is slower than the hosts that recorded the ceiling."""
    return sys.platform == "darwin" and platform.machine().lower() == "x86_64"


_BENCHMARK_RUNNER = (
    "import runpy, sys; "
    "sys.argv = ['benchmark_lint.py', '--runs', '3', '--check-baseline']; "
    "runpy.run_path('scripts/benchmark_lint.py', run_name='__main__')"
)


@pytest.mark.skipif(
    not (_REPO / "scripts" / "benchmark_lint.py").is_file(),
    reason="scripts/benchmark_lint.py is a dev script and is omitted from the sdist",
)
@pytest.mark.skipif(
    _skips_absolute_cpu_baseline(),
    reason="Intel macOS CPU time is several times the committed ceiling",
)
def test_synthetic_lint_within_baseline() -> None:
    # Use runpy.run_path instead of executing scripts/benchmark_lint.py directly:
    # on Windows, `python scripts/foo.py` puts scripts/ on sys.path[0] and can
    # make the benchmark subprocess much slower than an equivalent runpy launch.
    result = subprocess.run(
        [sys.executable, "-c", _BENCHMARK_RUNNER],
        cwd=_REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert (
        result.returncode == 0
    ), f"benchmark baseline check failed:\n{result.stdout}\n{result.stderr}"


_SCALING_ATTEMPTS = 3


def _cpu_seconds(script: Path) -> float:
    """Return process CPU time spent linting ``script``."""
    start = time.process_time()
    lint_batch_file(str(script))
    return time.process_time() - start


def _s003_cpu_seconds(script: Path) -> float:
    """Return CPU time S003 alone spends on ``script``, past the line-length cap."""
    lines = script.read_text(encoding="utf-8").splitlines()
    start = time.process_time()
    _check_cmd_case_consistency(lines)
    return time.process_time() - start


_CLOCK_NOISE_S = 0.05
# Windows time.process_time advances in 15.625ms ticks. One tick is not a
# measured duration, so the ratio uses at least two.
_TIMER_RESOLUTION_S = 2 / 64


def _scale_within_limit(small: float, large: float, factor: int) -> bool:
    """Return True when ``large`` is at most ``factor`` times ``small``.

    Both samples under 50ms are clock noise. A shorter sample below two
    Windows ticks is not a measured duration: 0.000s versus 0.094s still
    passes a 16x limit, and 0.016s versus 0.141s passes an 8x limit, while
    0.020s versus 0.320s fails that 8x limit.
    """
    if small < _CLOCK_NOISE_S and large < _CLOCK_NOISE_S:
        return True
    baseline = small if small >= _TIMER_RESOLUTION_S else _TIMER_RESOLUTION_S
    return large <= baseline * factor


def _assert_scales_within(
    small_script: Path,
    large_script: Path,
    factor: int,
    measure: Optional[Callable[[Path], float]] = None,
) -> None:
    """Assert the larger input costs at most ``factor`` times the smaller one.

    One scheduler stall on a shared CI runner can inflate either timing, so a
    failing comparison is measured again. A real super-linear regression fails
    every attempt, because each attempt keeps the least time seen so far for
    both inputs, while a one-off spike clears on the next attempt.
    """
    cpu_seconds = measure or _cpu_seconds
    small = large = float("inf")
    for _ in range(_SCALING_ATTEMPTS):
        small = min(small, cpu_seconds(small_script))
        large = min(large, cpu_seconds(large_script))
        if _scale_within_limit(small, large, factor):
            return
    assert _scale_within_limit(small, large, factor), (
        f"large input took {large:.3f}s against {small:.3f}s for the small one "
        f"(limit {factor}x) in all {_SCALING_ATTEMPTS} attempts"
    )


def test_scaling_check_tolerates_one_spike_but_not_a_regression(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A single slow sample is re-measured, while a consistent slowdown still fails."""
    small, large = tmp_path / "small.bat", tmp_path / "large.bat"

    def _fake(samples: dict[Path, list[float]]) -> None:
        monkeypatch.setattr(
            sys.modules[__name__],
            "_cpu_seconds",
            lambda script: samples[script].pop(0),
        )

    _fake({small: [1.0, 1.0, 1.0], large: [30.0, 5.0, 5.0]})
    _assert_scales_within(small, large, 8)

    _fake({small: [1.0, 1.0, 1.0], large: [30.0, 30.0, 30.0]})
    with pytest.raises(AssertionError, match="in all 3 attempts"):
        _assert_scales_within(small, large, 8)
    assert _scale_within_limit(0.0, 0.094, 16)
    assert _scale_within_limit(0.015625, 0.140625, 8)
    assert not _scale_within_limit(0.020, 0.320, 8)


@pytest.mark.parametrize(
    "template",
    ["for /f %a in ({}) do echo %a", "x &{}x"],
)
def test_long_whitespace_line_scales_linearly(tmp_path: Path, template: str) -> None:
    """A run of spaces lints in near-linear time between 2,000 and 8,000 spaces.

    The S003 and W021 patterns used to rescan a long space run. S003 skips
    a one-line file, so each script has two lines. The line-length cap blanks
    anything over 10,000 characters, so both cases stay under that cap. Four
    times the spaces costs sixteen times as much when the time is quadratic,
    and the limit is 8 times the shorter run, matching the IF-chain check.
    """
    warmup = tmp_path / "warmup_spaces.bat"
    warmup.write_text("@echo off\r\necho hi\r\n", encoding="utf-8")
    lint_batch_file(str(warmup))

    def _write(spaces: int) -> Path:
        script = tmp_path / f"spaces_{spaces}.bat"
        script.write_text(
            "@echo off\r\n" + template.format(" " * spaces) + "\r\n",
            encoding="utf-8",
        )
        return script

    _assert_scales_within(_write(2000), _write(8000), 8)


def test_search_text_percent_line_scales_linearly(tmp_path: Path) -> None:
    """S003 reads a line of ``%p:a%`` tokens in near-linear time.

    The search text of ``%name:search=replace%`` may hold ``%``, and trying
    that from every ``%`` once rescanned the rest of the line. The line-length
    cap hides most of that cost from a whole-file lint, so S003 is timed alone,
    between 8,000 and 64,000 characters. Quadratic time costs 64 times as much,
    against a limit of 16.
    """

    def _write(length: int) -> Path:
        script = tmp_path / f"search_text_{length}.bat"
        line = ("set x=" + "%p:a% " * length)[:length]
        script.write_text("@echo off\r\n" + line + "\r\n", encoding="utf-8")
        return script

    _assert_scales_within(_write(8000), _write(64000), 16, _s003_cpu_seconds)


@pytest.mark.parametrize("prefix", ["", "dir "])
def test_s003_nested_parentheses_scale_linearly(tmp_path: Path, prefix: str) -> None:
    """S003 reads a line of nested parentheses in near-linear time.

    At each ``)`` S003 finds the FOR /F set to close without searching every
    open parenthesis. It is timed alone, between 8,000 and 64,000 characters,
    since the line-length cap hides most of that cost from a whole-file lint.
    Quadratic time costs 64 times as much, against a limit of 16.
    """

    def _write(length: int) -> Path:
        script = tmp_path / f"nested_{length}.bat"
        line = prefix + "(" * (length // 2) + ")" * (length // 2)
        script.write_text("@echo off\r\n" + line + "\r\n", encoding="utf-8")
        return script

    _assert_scales_within(_write(8000), _write(64000), 16, _s003_cpu_seconds)


def test_absolute_baseline_skip_is_intel_macos_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Apple Silicon and other hosts still enforce the committed CPU-time ceiling."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    assert _skips_absolute_cpu_baseline()
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    assert not _skips_absolute_cpu_baseline()
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    assert not _skips_absolute_cpu_baseline()


def test_if_chain_scales_linearly(tmp_path: Path) -> None:
    """A long chain of IF commands stays near-linear between 2,500 and 8,000 characters.

    The line-length cap blanks anything over 10,000 characters, so the large
    case stays under that cap.
    """
    chunk = "if exist file.txt echo ok && "
    warmup = tmp_path / "warmup_if.bat"
    warmup.write_text("@echo off\r\necho hi\r\n", encoding="utf-8")
    lint_batch_file(str(warmup))

    def _write(length: int) -> Path:
        line = (chunk * ((length // len(chunk)) + 1))[:length]
        script = tmp_path / f"if_{length}.bat"
        script.write_text("@echo off\r\n" + line + "\r\n", encoding="utf-8")
        return script

    _assert_scales_within(_write(2500), _write(8000), 8)


def test_line_count_scales_linearly(tmp_path: Path) -> None:
    """Eight thousand simple lines must stay within 10x the two-thousand-line run."""
    warmup = tmp_path / "warmup.bat"
    warmup.write_text("@echo off\r\necho hi\r\n", encoding="utf-8")
    lint_batch_file(str(warmup))

    def _write_echo_file(count: int) -> Path:
        script = tmp_path / f"echo_{count}.bat"
        lines = ["@echo off", *[f"echo hi {index}" for index in range(count)]]
        script.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
        return script

    _assert_scales_within(_write_echo_file(2000), _write_echo_file(8000), 10)


@pytest.mark.parametrize("fragment", ['"a" ', '/c "x" ', '/c" ', 'x /c"', 'cmd /c" '])
def test_s003_quotes_scale_linearly(fragment: str) -> None:
    """S003 stays near-linear between 8,000 and 64,000 characters of quotes.

    It once searched the whole prefix for ``cmd /c`` at every quote. The check
    is timed on its own, since the line-length cap blanks such a line before
    the linter sees it. Quadratic time costs 64 times as much, against a
    limit of 16.
    """

    def _seconds(length: int) -> float:
        lines = ["@echo off", fragment * (length // len(fragment))]
        best = float("inf")
        for _ in range(_SCALING_ATTEMPTS):
            start = time.process_time()
            _check_cmd_case_consistency(lines)
            best = min(best, time.process_time() - start)
        return best

    small, large = _seconds(8000), _seconds(64000)
    assert large <= max(small, 0.05) * 16, f"{large:.3f}s against {small:.3f}s"


def _add_repeated_atom(atoms: list[str], seen: set[str], atom: str) -> None:
    """Append ``atom`` once. Order is the order checks run in."""
    if atom and atom not in seen:
        seen.add(atom)
        atoms.append(atom)


def _repeated_line_atoms() -> tuple[str, ...]:
    """Return the line shapes every checker must read in linear time.

    One repeated character, that character after a letter or a digit, one
    repeated catalog command, and a few compounds that are not a single
    character. The catalog names come from the generated command sets, so a
    new builtin or external tool is covered without a new test entry. Four
    times the characters costs sixteen times the CPU when a quantifier
    rescans the line.
    """
    atoms: list[str] = []
    seen: set[str] = set()
    for char in f"{string.punctuation} \t":
        _add_repeated_atom(atoms, seen, char)
    _add_repeated_atom(atoms, seen, "a")
    _add_repeated_atom(atoms, seen, "0")
    # A failed tail after a letter or a digit is the scan that re-reads the
    # line. Pairing each lead with every punctuation mark covers that shape
    # for whatever character a checker treats as special.
    for lead in ("a", "0"):
        for tail in string.punctuation:
            _add_repeated_atom(atoms, seen, lead + tail)
    for name in sorted(BUILTIN_COMMANDS | COMMON_EXTERNAL_TOOLS):
        _add_repeated_atom(atoms, seen, f"{name} ")
    for atom in (
        "%a%",
        "!a!",
        ">echo ",
        "<echo ",
        "2>&1 ",
        "&& ",
        "|| ",
        "for /f ",
        "for /f usebackq ",
        "set /a ",
        "set /p ",
        "goto :",
        "call :",
        "cd /d ",
        "exit /b ",
    ):
        _add_repeated_atom(atoms, seen, atom)
    return tuple(atoms)


_REPEATED_LINE_ATOMS = _repeated_line_atoms()


def _repeated_line_script(directory: Path, atom: str, length: int) -> Path:
    """Write one script whose second line is ``atom`` repeated to ``length``."""
    line = (atom * ((length // len(atom)) + 1))[:length]
    script = directory / f"repeated_{length}.bat"
    script.write_text(f"@echo off\r\n{line}\r\n", encoding="utf-8")
    return script


@pytest.mark.parametrize("atom", _REPEATED_LINE_ATOMS, ids=repr)
def test_repeated_atom_scales_linearly(tmp_path: Path, atom: str) -> None:
    """Repeating one atom from 2,000 to 8,000 characters stays near-linear.

    Quadratic time is sixteen times the shorter run. The limit is eight, on
    every host. A six-second cap on one 9,990-character line does not do this:
    a fast machine can finish a quadratic scan under that cap.
    """

    def _write(length: int) -> Path:
        return _repeated_line_script(tmp_path, atom, length)

    _assert_scales_within(_write(2000), _write(8000), 8)


_PAREN_OPEN_KEYWORDS = frozenset({"do", "in", "else", "if"})
_DO_ELSE_BOUNDARY = re.compile(r"\b(?:do|else)\b", re.IGNORECASE)
# A finished redirection, then idle: ``2>&1 ``, ``> file ``, ``>"file"``.
# An unfinished target (``2> ``, ``>file``) does not match.
_REDIR_ONLY_PREFIX = re.compile(
    r"^(?:"
    r"\d?>>?&\s*\d"
    r'|\d?[<>]{1,2}\s*"[^"]*"'
    r"|\d?[<>]{1,2}\s*\S+\s+"
    r")+\s*$"
)


def _paren_opens_block_definition(command: str) -> bool:
    """Return the block decision the character scanner has to match.

    This is the direct reading: first token, last ``do``/``else`` tail, then
    the whitespace-separated keywords. The scanner keeps the same answer one
    character at a time so a line of ``a(`` is not rebuilt at every parenthesis.
    """
    body = command.strip().lstrip("@").strip()
    first = "" if not body else body.split(None, 1)[0].lower()
    if first == "echo":
        return False
    if _REDIR_ONLY_PREFIX.fullmatch(command):
        return True
    if not command.strip():
        return True
    match: Optional[re.Match[str]] = None
    for found in _DO_ELSE_BOUNDARY.finditer(command):
        match = found
    if match is not None:
        tail = command[match.end() :].strip()
        if tail and tail.split(None, 1)[0].lower() in {"echo", "rem"}:
            return False
    if _command_word_follows_text(command):
        return False
    tokens = {token.lower() for token in command.split()}
    return bool(tokens & _PAREN_OPEN_KEYWORDS)


def _tracked_paren_opens_block(text: str, chunk: int) -> bool:
    """Feed ``text`` to a fresh scan in pieces of ``chunk`` characters."""
    scan = _ParenScan()
    step = chunk if chunk > 0 else len(text) or 1
    for start in range(0, len(text), step):
        scan.append_command(text[start : start + step])
    return scan.command.opens_block()


def test_paren_block_decision_matches_definition() -> None:
    """Every short command agrees with the keyword reading of '('."""
    alphabet = 'a() \t@&|"^deifé'
    samples = {
        "".join(chars)
        for length in range(4)
        for chars in product(alphabet, repeat=length)
    }
    samples.update(
        {
            "do echo",
            "do echo x",
            "do rem",
            "else if exist x",
            "for %%a in (1) do",
            "for %%a in (1) do echo",
            "@@echo",
            "do echo else",
            "do echo else rem",
            "do echo else if",
            "2>&1 ",
            "echo off & ",
            "édo",
            "é do",
            "IF exist",
        }
    )
    for text in samples:
        defined = _paren_opens_block_definition(text)
        for chunk in (0, 1, 3):
            assert _tracked_paren_opens_block(text, chunk) == defined, text


def test_block_paren_delta_known_lines() -> None:
    """Quote, caret, separator, and keyword lines keep their block deltas."""
    expected = {
        "(": 1,
        "a(": 0,
        "do (": 1,
        "do(": 1,
        "do echo (": 0,
        "else if (": 1,
        "if(": 1,
        "@echo (": 0,
        "echo(": 0,
        "rem (": 0,
        "  (": 1,
        "@": 0,
        "cmd && (": 1,
        "2>&1 (": 1,
        ") > out": 0,
        '"("': 0,
        "echo ^(": 0,
        "do echo else (": 1,
        "do echo else rem (": 0,
        "(do(": 2,
        "a(do(": 0,
        "for %%a in (1) do (": 1,
        "for %%a in (1) do echo (": 0,
        "for %%a in (1) do set x=(": 0,
        "if 1==1 echo (": 0,
        "if 1==1 (echo hi)": 0,
        "if (a)==(a) (": 1,
        "if (1==1) echo": 0,
        "if 1==1 if 2==2 (": 1,
        "((": 2,
        "()": 0,
        "echo off & (": 1,
        "set a=1&(": 1,
    }
    for line, delta in expected.items():
        assert _block_paren_delta(line) == delta, line
    assert _paren_depth_deltas(["if^", " 1==1 ("]) == [0, 1]
    assert _paren_depth_deltas(["if 1==1 (", "  echo hi", ")"]) == [1, 0, -1]


@pytest.mark.parametrize(
    "fragment",
    ["%a%", "for /f usebackq ", ">echo ", "for /f ", "if "],
)
def test_pathological_long_line_stays_bounded(tmp_path: Path, fragment: str) -> None:
    """A repeated fragment at the length cap cannot stall the linter.

    The scaling check is the one that fails a quadratic scan on a fast
    machine. This ceiling only catches a scan that still takes seconds after
    that, on the longest line the linter still reads.
    """
    script = _repeated_line_script(tmp_path, fragment, 9990)
    assert _cpu_seconds(script) < 6.0
