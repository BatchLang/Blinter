"""Tests for scripts.verify step selection and pyproject name handling."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

import pytest

from scripts.verify import (
    Step,
    StepKind,
    StepRequest,
    _benchmark_command,
    _child_env,
    _command_exit,
    _execute_step,
    _parse_project_name,
    _require_cpython,
    _require_uv,
    _run_pyproject_fmt,
    _set_project_name,
    _shellcheck_command,
    select_steps,
)

pytestmark = pytest.mark.timeout(30)

_CHECK_DIRS = ("src", "scripts", "tests")
_UNSCANNED_DIRECTORIES = frozenset(
    {".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build"}
)


def _request(**overrides: bool) -> StepRequest:
    """Return a step request rooted at the repository, with test overrides."""
    return StepRequest(root=Path("."), uv_executable="uv", **overrides)


def _names(request: StepRequest | None = None) -> list[str]:
    """Return step names for the requested selection."""
    chosen = _request() if request is None else request
    return [step.name for step in select_steps(chosen)]


def _step(name: str) -> Step:
    """Return one selected step by name."""
    matches = [step for step in select_steps(_request()) if step.name == name]
    assert len(matches) == 1
    return matches[0]


def test_linux_default_skips_windows_steps() -> None:
    """A non-Windows run keeps pytest and drops cmd.exe and PowerShell."""
    names = _names()
    assert "pytest" in names
    assert "mypy" in names
    assert "cmd.exe corpus oracle" not in names
    assert "Pester (PowerShell tests)" not in names


def test_skip_pytest_omits_only_pytest() -> None:
    """--skip-pytest removes the test suite and keeps the quality checks."""
    names = _names(_request(skip_pytest=True))
    assert "pytest" not in names
    assert "mypy" in names
    assert "pylint" in names


def test_windows_default_includes_oracle_once() -> None:
    """A full Windows run includes the oracle once, before the type check."""
    names = _names(_request(is_windows=True))
    assert names.count("cmd.exe corpus oracle") == 1
    assert "PSScriptAnalyzer (PowerShell scripts)" in names
    assert names.index("cmd.exe corpus oracle") < names.index("mypy")


def test_windows_only_is_the_windows_subset() -> None:
    """--windows-only returns the oracle, PowerShell, and install-script lint."""
    assert _names(_request(windows_only=True, is_windows=True)) == [
        "cmd.exe corpus oracle",
        "PowerShell module prerequisites",
        "PSScriptAnalyzer (PowerShell scripts)",
        "Pester (PowerShell tests)",
        "blinter (install/uninstall scripts)",
    ]


def test_windows_only_requires_windows() -> None:
    """--windows-only exits on platforms that cannot run those checks."""
    with pytest.raises(SystemExit, match="Windows"):
        _names(_request(windows_only=True, is_windows=False))


def test_shellcheck_runs_on_every_platform_and_covers_each_shell_script() -> None:
    """ShellCheck runs outside --windows-only and lints each installer script."""
    for is_windows in (False, True):
        assert "shellcheck (shell scripts)" in _names(_request(is_windows=is_windows))
    assert "shellcheck (shell scripts)" not in _names(
        _request(windows_only=True, is_windows=True)
    )
    command = _step("shellcheck (shell scripts)").command
    assert Path(command[0]).stem == "shellcheck"
    assert set(command[1:]) >= {
        "scripts/install_blinter.sh",
        "scripts/uninstall_blinter.sh",
        "scripts/test_install_scripts.sh",
        "tests/unix_stubs/curl",
        "tests/unix_stubs/chmod",
    }


def test_shellcheck_covers_every_shell_script_in_the_repository() -> None:
    """No .sh file or Unix test stub can exist without being linted."""
    root = Path(__file__).resolve().parents[1]
    expected = {
        path.relative_to(root).as_posix()
        for pattern in ("scripts/*.sh", "tests/unix_stubs/*")
        for path in root.glob(pattern)
        if path.is_file() and not path.name.startswith(".")
    }
    on_disk: set[str] = set()
    for directory, subdirectories, names in os.walk(root):
        subdirectories[:] = [
            name for name in subdirectories if name not in _UNSCANNED_DIRECTORIES
        ]
        on_disk.update(
            (Path(directory) / name).relative_to(root).as_posix()
            for name in names
            if name.endswith(".sh")
        )
    assert on_disk <= expected, "a .sh file outside scripts/ is not linted"
    assert expected <= set(_step("shellcheck (shell scripts)").command[1:])


def test_shellcheck_fails_loudly_when_there_is_nothing_to_lint(tmp_path: Path) -> None:
    """An empty tree is an error, so the step cannot pass by checking nothing."""
    with pytest.raises(FileNotFoundError, match="No shell scripts"):
        _shellcheck_command(tmp_path)


def test_powershell_steps_run_script_files_that_exist() -> None:
    """PowerShell checks are files, so they are linted and tested like other scripts."""
    root = Path(__file__).resolve().parents[1]
    steps = select_steps(
        StepRequest(root=root, uv_executable="uv", windows_only=True, is_windows=True)
    )
    powershell_steps = [step for step in steps if step.kind is StepKind.POWERSHELL]
    assert len(powershell_steps) == 3
    for step in powershell_steps:
        script = Path(step.command[0])
        assert script.suffix == ".ps1"
        assert script.is_file()
        assert script.parent == root / "scripts" / "verify_ps"


def test_benchmark_baseline_uses_the_runpy_launch() -> None:
    """The gate must not execute the benchmark file as a script.

    On Windows that launch exceeds the committed CPU ceiling. The regression
    test and this step both load the file through runpy.
    """
    command = _step("benchmark baseline").command
    assert command == _benchmark_command()
    assert command[1:3] == (
        "-c",
        "import runpy, sys; "
        "sys.argv = ['benchmark_lint.py', '--runs', '3', '--check-baseline']; "
        "runpy.run_path('scripts/benchmark_lint.py', run_name='__main__')",
    )


def test_child_env_drops_force_color_when_no_color_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NO_COLOR wins, so a non-empty FORCE_COLOR does not reach pylint."""
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("FORCE_COLOR", "0")
    env = _child_env()
    assert env["NO_COLOR"] == "1"
    assert "FORCE_COLOR" not in env


def test_child_env_keeps_force_color_when_no_color_is_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FORCE_COLOR stays when NO_COLOR is not set."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("FORCE_COLOR", "1")
    env = _child_env()
    assert env["FORCE_COLOR"] == "1"


def test_child_python_tools_use_utf8(monkeypatch: pytest.MonkeyPatch) -> None:
    """Child Python tools use UTF-8 even when the parent console code page cannot."""
    monkeypatch.setenv("PYTHONUTF8", "0")
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    env = _child_env()
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"

    captured: list[dict[str, str]] = []

    def fake_run(
        args: list[str],
        *,
        cwd: Path,
        check: bool,
        env: dict[str, str],
    ) -> subprocess.CompletedProcess[str]:
        assert cwd == Path(".")
        assert check is False
        captured.append(env)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr("scripts.verify.subprocess.run", fake_run)
    assert _command_exit(("python", "-m", "isort"), Path(".")) == 0
    assert captured == [env]


def test_yamllint_checks_the_repository_root() -> None:
    """yamllint scans every YAML file from the repository root in strict mode."""
    command = _step("yamllint").command
    assert "yamllint" in command
    assert command[-2:] == ("--strict", ".")


def test_pymarkdown_checks_the_repository_root() -> None:
    """pymarkdown scans every Markdown file from the repository root."""
    command = _step("pymarkdown").command
    assert "pymarkdown" in command
    assert "--strict-config" in command
    assert "scan" in command
    assert "--recurse" in command
    assert "--respect-gitignore" in command
    assert command[-1] == "."


def test_directory_targets_are_not_file_lists() -> None:
    """mypy, pylint, and bandit target directories rather than individual files."""
    mypy = _step("mypy")
    assert mypy.command[-1:] == ("mypy",)
    assert not any(part.endswith(".py") for part in mypy.command)

    pylint = _step("pylint")
    assert pylint.kind is StepKind.PYLINT

    for name in ("black", "isort", "autopep8 (trailing whitespace)"):
        command = _step(name).command
        assert command[-3:] == _CHECK_DIRS
    autopep8 = _step("autopep8 (trailing whitespace)").command
    assert "--diff" in autopep8
    assert "--exit-code" in autopep8

    bandit = _step("bandit")
    assert "src" in bandit.command
    assert "scripts" in bandit.command
    assert "tests" not in bandit.command


def test_pyproject_fmt_fix_fails_when_the_formatter_rejects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rejection leaves the file unchanged and must fail the gate."""
    pyproject = tmp_path / "pyproject.toml"
    original = '[project]\nname = "Blinter"\nversion = "not a version"\n'
    pyproject.write_text(original, encoding="utf-8")

    def fake_run(
        args: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=args,
            returncode=1,
            stdout="",
            stderr="pyproject.toml: project.version is not a valid PEP 440 version\n",
        )

    monkeypatch.setattr("scripts.verify.subprocess.run", fake_run)
    with pytest.raises(SystemExit, match="pyproject-fmt"):
        _run_pyproject_fmt(fix=True, cwd=tmp_path)
    assert pyproject.read_text(encoding="utf-8") == original


def test_pyproject_fmt_fix_accepts_a_rewrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exit 1 with an empty stderr means the formatter rewrote the file."""
    pyproject = tmp_path / "pyproject.toml"
    original = '[project]\nname = "Blinter"\n'
    pyproject.write_text(original, encoding="utf-8")

    def fake_run(
        args: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=args,
            returncode=1,
            stdout="rewrote pyproject.toml\n",
            stderr="",
        )

    monkeypatch.setattr("scripts.verify.subprocess.run", fake_run)
    _run_pyproject_fmt(fix=True, cwd=tmp_path)
    assert 'name = "Blinter"' in pyproject.read_text(encoding="utf-8")


def test_require_uv_exits_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing uv executable fails the quality gate instead of skipping the lock check."""
    monkeypatch.setattr("scripts.verify.shutil.which", lambda _name: None)
    with pytest.raises(SystemExit, match="uv"):
        _require_uv()


def test_require_cpython_rejects_other_implementations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Running the gate under PyPy fails early with an actionable message."""
    monkeypatch.setattr("scripts.verify.platform.python_implementation", lambda: "PyPy")
    with pytest.raises(SystemExit, match="CPython"):
        _require_cpython()


def test_require_cpython_accepts_cpython(monkeypatch: pytest.MonkeyPatch) -> None:
    """CPython passes the interpreter guard."""
    monkeypatch.setattr(
        "scripts.verify.platform.python_implementation", lambda: "CPython"
    )
    _require_cpython()


def test_failed_command_exits(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A non-zero command exit code stops the pipeline."""
    monkeypatch.setattr("scripts.verify._command_exit", lambda _args, _cwd: 2)
    step = Step("broken", ("python", "-c", "raise SystemExit(2)"))
    with pytest.raises(SystemExit, match="broken"):
        _execute_step(step, tmp_path)


def test_project_name_round_trip_keeps_later_tables() -> None:
    """The branded project name is restored without rewriting later name keys."""
    text = (
        '[project]\nname = "Blinter"\nversion = "1"\n\n[tool.other]\nname = "other"\n'
    )
    assert _parse_project_name(text) == "Blinter"
    updated = _set_project_name(text, "Blinter")
    assert updated.splitlines()[1] == 'name = "Blinter"'
    assert 'name = "other"' in updated
