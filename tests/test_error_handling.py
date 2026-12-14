"""Tests for error handling and edge cases in real-world usage scenarios."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import List
from unittest.mock import mock_open, patch
import warnings

import pytest

from blinter import (
    BlinterConfig,
    LintIssue,
    find_batch_files,
    lint_batch_file,
    main,
    read_file_with_encoding,
)
from blinter.baseline import entries_from_findings, load_baseline
from blinter.checkers.security import _check_security_issues
from blinter.checkers.syntax import _check_syntax_errors
from blinter.checkers.warnings import _check_warning_issues
from blinter.constants import ABSOLUTE_MAX_LINE_LENGTH, MAX_LINE_LENGTH
from blinter.engine.dependencies import (
    _build_call_dependency_graph,
    _collect_called_vars,
)
from blinter.io.discovery import (
    is_device_path,
    is_path_under_root,
    is_unc_path,
    refuses_open,
)
from blinter.io.encoding import _detect_line_endings, _validate_file_for_read
from blinter.rules.registry import RULES
from tests.conftest import patch_valid_encoding_path


class TestRealWorldErrorHandling:
    """Test error handling in real-world scenarios."""

    def test_file_encoding_all_fail_scenario(self) -> None:
        """Test scenario where all encoding attempts fail with different errors."""
        with (
            patch_valid_encoding_path(read_data=b"test data"),
            patch("builtins.open", mock_open(read_data=b"test data")),
            patch("blinter.io.encoding._try_decode_bytes", return_value=None),
        ):
            with pytest.raises(OSError, match="All encoding attempts failed"):
                read_file_with_encoding("test.bat")

    def test_empty_file_edge_case_in_context(self) -> None:
        """Test handling empty files in real linting context."""
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".bat", delete=False
        ) as temp_file:
            temp_file.write("")  # Empty file
            temp_path = temp_file.name

        try:
            issues = lint_batch_file(temp_path)
            assert len(issues) == 0  # Empty file should have no issues
        finally:
            os.unlink(temp_path)

    def test_large_file_handling(self) -> None:
        """Test handling of large batch files."""
        # Create a large batch file with many lines
        large_content = "@ECHO OFF\n" + "REM Large file test\n" * 1000 + "EXIT /B 0\n"

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".bat", delete=False
        ) as temp_file:
            temp_file.write(large_content)
            temp_path = temp_file.name

        try:
            issues = lint_batch_file(temp_path)
            # Should handle large files without issues
            assert isinstance(issues, list)
        finally:
            os.unlink(temp_path)

    def test_binary_file_handling(self) -> None:
        """Test handling of binary files masquerading as batch files."""
        binary_content = b"\x00\x01\x02\x03" * 100  # Binary content

        with tempfile.NamedTemporaryFile(
            mode="wb", suffix=".bat", delete=False
        ) as temp_file:
            temp_file.write(binary_content)
            temp_path = temp_file.name

        try:
            # Should handle binary files gracefully
            lines, encoding = read_file_with_encoding(temp_path)
            assert isinstance(lines, list)
            assert isinstance(encoding, str)
        finally:
            os.unlink(temp_path)

    def test_file_with_mixed_line_endings(self) -> None:
        """Test handling of files with mixed line endings."""
        mixed_content = "@ECHO OFF\r\necho Windows line ending\necho Unix line ending\r\necho Mixed\n"

        with tempfile.NamedTemporaryFile(
            mode="wb", suffix=".bat", delete=False
        ) as temp_file:
            temp_file.write(mixed_content.encode("utf-8"))
            temp_path = temp_file.name

        try:
            issues = lint_batch_file(temp_path)
            # Should handle mixed line endings
            assert isinstance(issues, list)
        finally:
            os.unlink(temp_path)

    def test_file_with_very_long_lines(self) -> None:
        """Test handling of files with extremely long lines."""
        long_line = "REM " + "A" * 500 + "\n"
        content = "@ECHO OFF\n" + long_line + "EXIT /B 0\n"

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".bat", delete=False
        ) as temp_file:
            temp_file.write(content)
            temp_path = temp_file.name

        try:
            issues = lint_batch_file(temp_path)
            # Should detect S020 (long line without continuation)
            long_line_issues = [i for i in issues if i.rule.code == "S020"]
            assert len(long_line_issues) >= 1
        finally:
            os.unlink(temp_path)

    def test_long_line_is_an_error_and_rest_of_file_is_linted(self) -> None:
        """A line over MAX_LINE_LENGTH is E048; later lines are still checked."""

        content = (
            "@ECHO OFF\n" + ("A" * (MAX_LINE_LENGTH + 1)) + "\necho hi\nEXIT /B 0\n"
        )
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".bat", delete=False, encoding="utf-8"
        ) as temp_file:
            temp_file.write(content)
            temp_path = temp_file.name

        try:
            issues = lint_batch_file(temp_path)
            e048 = [issue for issue in issues if issue.rule.code == "E048"]
            assert len(e048) == 1
            assert e048[0].line_number == 2
        finally:
            os.unlink(temp_path)

    def test_rejects_line_over_absolute_maximum(self) -> None:
        """A line over the absolute cap still rejects the whole file."""

        content = "@ECHO OFF\n" + ("A" * (ABSOLUTE_MAX_LINE_LENGTH + 1)) + "\n"
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".bat", delete=False, encoding="utf-8"
        ) as temp_file:
            temp_file.write(content)
            temp_path = temp_file.name

        try:
            with pytest.raises(ValueError, match="absolute maximum length"):
                lint_batch_file(temp_path)
        finally:
            os.unlink(temp_path)

    def test_sequential_repeated_file_access(self) -> None:
        """Test repeated linting of the same file returns consistent results."""
        content = "@ECHO OFF\necho test\nEXIT /B 0\n"

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".bat", delete=False
        ) as temp_file:
            temp_file.write(content)
            temp_path = temp_file.name

        try:
            issues1 = lint_batch_file(temp_path)
            issues2 = lint_batch_file(temp_path)
            assert len(issues1) == len(issues2)
        finally:
            os.unlink(temp_path)


class TestSpecificEdgeCases:
    """Test specific edge cases that may not have been covered."""

    def test_syntax_error_edge_cases(self) -> None:
        """Test specific syntax error edge cases."""
        labels = {":test": 1, ":end": 5}

        # Test GOTO with various formats
        test_cases = [
            ("goto test", 0),  # Should find :test
            ("GOTO TEST", 0),  # Case insensitive
            ("goto :test", 0),  # With colon
            ("goto missing", 1),  # Missing label
            # Note: bare "goto" without target doesn't match the regex pattern
        ]

        for command, expected_issues in test_cases:
            issues = _check_syntax_errors(command, 2, labels)
            goto_issues = [i for i in issues if i.rule.code == "E002"]
            assert len(goto_issues) == expected_issues, f"Failed for: {command}"

    def test_warning_issue_edge_cases(self) -> None:
        """Test warning level edge cases."""
        set_vars = {"DEFINED_VAR", "PATH", "TEMP"}

        # Test unquoted variables in different contexts
        # W005 now only checks IF string comparisons, not echo or set
        test_cases = [
            ("if %UNDEFINED_VAR%==value echo test", True),  # Should trigger W005
            ("echo %PATH%", False),  # Should NOT trigger W005 (echo is safe)
            ("set NEWVAR=%PATH%", False),  # Should NOT trigger W005 (set is safe)
            (
                'if "%UNDEFINED_VAR%"=="value" echo test',
                False,
            ),  # Quoted, should not trigger
        ]

        for command, should_trigger in test_cases:
            issues = _check_warning_issues(command, 1, set_vars)
            w005_issues = [i for i in issues if i.rule.code == "W005"]
            if should_trigger:
                assert len(w005_issues) >= 1, f"Should trigger W005 for: {command}"
            else:
                assert len(w005_issues) == 0, f"Should NOT trigger W005 for: {command}"

    def test_security_issue_comprehensive(self) -> None:
        """Test comprehensive security issue detection."""
        test_cases = [
            # Command injection patterns
            ("set /p CMD=Enter command: && %CMD%", "SEC001"),
            ("set /p INPUT=Enter: && echo %INPUT%", "SEC001"),
            # Unsafe SET commands
            ("set VAR=value with spaces", "SEC002"),
            ("set PATH=%PATH%;C:\\new", "SEC002"),
            # Registry operations
            ("reg delete HKLM\\Software\\Test /f", "SEC004"),
            (
                "regedit /s dangerous.reg",
                None,
            ),  # May or may not trigger depending on pattern
            # Privilege checks
            ("net user admin password /add", "SEC005"),
            ("sc create TestService binpath=test.exe", "SEC005"),
        ]

        for command, expected_rule in test_cases:
            issues = _check_security_issues(command, 1)
            if expected_rule:
                matching_issues = [i for i in issues if i.rule.code == expected_rule]
                assert (
                    len(matching_issues) >= 1
                ), f"Should trigger {expected_rule} for: {command}"

    def test_unicode_and_special_characters(self) -> None:
        """Test handling of Unicode and special characters."""
        test_cases = [
            "echo café",  # Unicode characters
            "echo naïve",  # Unicode with diacritics
            "echo 测试",  # Chinese characters
            "echo 🚀",  # Emoji
            'echo "quotes with spaces"',  # Quotes
            "echo 'single quotes'",  # Single quotes
            "REM Comment with émojis 💻",  # Comment with Unicode
        ]

        set_vars: set[str] = set()
        for command in test_cases:
            # Should handle Unicode gracefully
            issues = _check_warning_issues(command, 1, set_vars)
            # Should detect non-ASCII characters
            non_ascii_issues = [i for i in issues if i.rule.code == "W012"]
            if not all(ord(c) < 128 for c in command):
                assert (
                    len(non_ascii_issues) >= 1
                ), f"Should detect non-ASCII in: {command}"


class TestMainFunctionEdgeCases:
    """Test main function edge cases and error paths."""

    def test_main_with_invalid_file_extension(self) -> None:
        """Test main function with invalid file extensions."""
        # Create a test file with wrong extension
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False
        ) as temp_file:
            temp_file.write("@ECHO OFF\necho test")
            temp_path = temp_file.name

        try:
            with patch("sys.argv", ["blinter.py", temp_path]):
                with pytest.raises(SystemExit) as exit_info:
                    main()
                assert exit_info.value.code == 1
        finally:
            os.unlink(temp_path)

    def test_main_with_encoding_warnings(self) -> None:
        """Test main function with encoding warnings."""
        # Create a file that will trigger encoding warnings
        content = "@ECHO OFF\necho test\n"

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".bat", delete=False, encoding="latin1"
        ) as temp_file:
            temp_file.write(content)
            temp_path = temp_file.name

        try:
            with patch("sys.argv", ["blinter.py", temp_path]):
                with patch("sys.exit"):
                    with warnings.catch_warnings(record=True):
                        warnings.simplefilter("always")
                        main()
                        # May or may not have warnings depending on encoding detection
        finally:
            os.unlink(temp_path)

    def test_path_validation_comprehensive(self) -> None:
        """Test comprehensive path validation."""
        labels: dict[str, int] = {}

        # Test various invalid path patterns
        # Note: * and ? are valid wildcards in Windows batch files, so they're not flagged
        invalid_paths = [
            'copy "file<name.txt", dest',  # < character
            'copy "file>name.txt", dest',  # > character
            'copy "file|name.txt", dest',  # | character
            "copy 'path<with>invalid', dest",  # Single quotes
        ]

        for command in invalid_paths:
            issues = _check_syntax_errors(command, 1, labels)
            path_issues = [i for i in issues if i.rule.code == "E005"]
            assert len(path_issues) >= 1, f"Should detect invalid path in: {command}"

        # Test that wildcards are NOT flagged (they're valid in Windows batch files)
        valid_wildcard_paths = [
            'copy "file*name.txt", dest',  # * wildcard (valid)
            'copy "file?name.txt", dest',  # ? wildcard (valid)
            'copy "*.txt", dest',  # Common wildcard pattern
        ]

        for command in valid_wildcard_paths:
            issues = _check_syntax_errors(command, 1, labels)
            path_issues = [i for i in issues if i.rule.code == "E005"]
            assert len(path_issues) == 0, f"Should NOT flag wildcards in: {command}"


class TestPerformanceAndScalability:
    """Test performance and scalability aspects."""

    def test_large_number_of_labels(self) -> None:
        """Test handling a large number of labels."""
        lines = ["@ECHO OFF"]
        # Create many labels
        for i in range(100):
            lines.append(f":label{i}")
            lines.append(f"echo Processing {i}")
        lines.append("EXIT /B 0")

        # Should handle many labels efficiently
        issues = lint_batch_file_from_lines(lines)
        assert isinstance(issues, list)

    def test_large_number_of_variables(self) -> None:
        """Test handling a large number of variables."""
        lines = ["@ECHO OFF"]
        # Create many variables
        for i in range(100):
            lines.append(f'set "VAR{i}=value{i}"')
        lines.append("EXIT /B 0")

        # Should handle many variables efficiently
        issues = lint_batch_file_from_lines(lines)
        assert isinstance(issues, list)


def lint_batch_file_from_lines(lines: list[str]) -> List[LintIssue]:
    """Helper function to lint batch file from list of lines."""
    content = "\n".join(lines)
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".bat", delete=False
    ) as temp_file:
        temp_file.write(content)
        temp_path = temp_file.name

    try:
        return lint_batch_file(temp_path)
    finally:
        os.unlink(temp_path)


class TestAdditionalErrorHandling:
    """Additional error handling tests for comprehensive scenarios."""

    def test_file_encoding_error_scenarios(self) -> None:
        """Test file encoding error scenarios."""
        # Create a file with problematic encoding
        with tempfile.NamedTemporaryFile(
            mode="wb", suffix=".bat", delete=False
        ) as temp_file:
            # Write some bytes that might cause encoding issues
            temp_file.write(b"@echo off\r\n")
            temp_file.write(b"echo \xff\xfe test\r\n")  # Invalid UTF-8 sequence
            temp_file_path = temp_file.name

        try:
            lines, encoding = read_file_with_encoding(temp_file_path)
            assert isinstance(lines, list)
            assert isinstance(encoding, str)
            assert len(lines) >= 1
        finally:
            os.unlink(temp_file_path)

    def test_line_1111_encoding_fallback(self) -> None:
        """Test encoding fallback for files with invalid UTF-8 byte sequences."""
        # Create a file that might trigger specific encoding detection failure
        with tempfile.NamedTemporaryFile(
            mode="wb", suffix=".bat", delete=False
        ) as temp_file:
            # Write content with problematic byte sequences
            temp_file.write(b"@echo off\r\n")
            temp_file.write(b"\x80\x81 Invalid UTF-8\r\n")
            temp_file_path = temp_file.name

        try:
            lines, encoding_used = read_file_with_encoding(temp_file_path)
            assert isinstance(lines, list)
            assert isinstance(encoding_used, str)
            assert len(lines) >= 2
        finally:
            os.unlink(temp_file_path)

    def test_encoding_specific_scenarios(self) -> None:
        """Test encoding scenarios for edge cases and error paths."""

        # Test file with BOM
        with tempfile.NamedTemporaryFile(
            mode="wb", suffix=".bat", delete=False
        ) as temp_file:
            # Write UTF-8 BOM + content
            temp_file.write(b"\xef\xbb\xbf@echo off\r\necho UTF-8 BOM test\r\n")
            temp_file_path = temp_file.name

        try:
            lines, encoding_used = read_file_with_encoding(temp_file_path)
            assert isinstance(lines, list)
            assert isinstance(encoding_used, str)
        finally:
            os.unlink(temp_file_path)

        # Test file with mixed encodings (problematic scenario)
        with tempfile.NamedTemporaryFile(
            mode="wb", suffix=".bat", delete=False
        ) as temp_file:
            temp_file.write(b"@echo off\r\n")
            temp_file.write("echo Niño".encode("latin1"))  # Latin1 encoding
            temp_file.write(b"\r\n")
            temp_file_path = temp_file.name

        try:
            lines, encoding_used = read_file_with_encoding(temp_file_path)
            assert isinstance(lines, list)
            assert isinstance(encoding_used, str)
            assert any("Niño" in line or "Ni" in line for line in lines)
        finally:
            os.unlink(temp_file_path)

    def test_is_path_under_root_returns_false_when_symlink_resolve_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Symlink resolution errors fail closed to outside root."""

        root = Path("C:/scan_root")
        candidate = Path("C:/scan_root/link.bat")

        def _raise_oserror(_self: Path) -> Path:
            raise OSError("simulated resolve failure")

        monkeypatch.setattr(Path, "is_symlink", lambda _self: True)
        monkeypatch.setattr(
            Path, "readlink", lambda _self: Path("C:/outside/target.bat")
        )
        monkeypatch.setattr(Path, "resolve", _raise_oserror)

        assert is_path_under_root(candidate, root) is False

    def test_is_path_under_root_returns_false_when_candidate_resolve_fails(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Path resolution failures fail closed to outside root."""
        root = tmp_path / "scan"
        root.mkdir()
        candidate = root / "script.bat"
        candidate.write_text("@ECHO OFF\n", encoding="utf-8")

        def _raise_oserror(_self: Path) -> Path:
            raise OSError("simulated resolve failure")

        monkeypatch.setattr(Path, "is_symlink", lambda _self: False)
        monkeypatch.setattr(Path, "resolve", _raise_oserror)

        assert is_path_under_root(candidate, root) is False

    def test_edge_case_functions_behavior(self) -> None:
        """Test various edge case functions for proper behavior."""
        # Test file finding with edge cases
        with tempfile.TemporaryDirectory() as temp_dir:
            # Test find_batch_files with file that exists but isn't a batch file
            txt_file = os.path.join(temp_dir, "test.txt")
            with open(txt_file, "w", encoding="utf-8") as file_handle:
                file_handle.write("not a batch file")

            try:
                files = find_batch_files(txt_file, recursive=False)
                assert len(files) == 0  # Should not include non-batch files
            except ValueError:
                # Expected - non-batch files should raise ValueError
                pass

    def test_specific_encoding_detection_scenario(self) -> None:
        """Test specific encoding detection scenario for edge cases."""
        # This targets a specific scenario in _detect_line_endings
        with tempfile.NamedTemporaryFile(
            mode="wb", suffix=".bat", delete=False
        ) as temp_file:
            # Create content that might trigger specific encoding paths
            temp_file.write(b"@echo off\r\n")
            temp_file.write(b"echo test\n")  # Mixed line endings
            temp_file.write(b"echo final\r")  # Just CR
            temp_file_path = temp_file.name

        try:
            ending_type, has_mixed, _, _, _ = _detect_line_endings(temp_file_path)
            assert ending_type in ["CRLF", "LF", "CR", "MIXED", "mixed"]
            assert isinstance(has_mixed, bool)
        finally:
            os.unlink(temp_file_path)

    def test_error_handling_edge_cases(self) -> None:
        """Test specific error handling edge cases and branches."""

        # Test content that might trigger different rule branches
        test_contents = [
            # Test for specific rule conditions that might be missed
            '@echo off\npowershell -Command "Get-Process"',
            "@echo off\nnet user test password /add",
            "@echo off\nreg add HKLM\\Software\\Test /v TestValue /d TestData",
            "@echo off\necho %USERPROFILE%\\..\\sensitive_file.txt",
        ]

        for content in test_contents:
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".bat", delete=False, encoding="utf-8"
            ) as temp_file:
                temp_file.write(content)
                temp_file_path = temp_file.name

            try:
                issues = lint_batch_file(temp_file_path)
                # Ensure we get some kind of result
                assert isinstance(issues, list)
            finally:
                os.unlink(temp_file_path)


def _nested_escaping_layout(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Create ``parent\\link\\sub\\secret.bat`` where ``link`` leaves ``parent``.

    Returns the secret path, ``link\\..\\inside.bat``, and the project directory.
    """
    project = tmp_path / "project"
    parent = project / "parent"
    outside = project / "other" / "sub"
    parent.mkdir(parents=True)
    outside.mkdir(parents=True)
    (outside / "secret.bat").write_text("@echo off\n", encoding="utf-8")
    (parent / "inside.bat").write_text("@echo off\n", encoding="utf-8")
    if shutil.which("cmd") is None:
        pytest.skip("cmd.exe is required to create a directory junction")
    junction = parent / "link"
    completed = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(outside.parent)],
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        pytest.skip(f"junction creation failed: {completed.stderr}")
    return (
        junction / "sub" / "secret.bat",
        parent / "link" / ".." / "inside.bat",
        project,
    )


def _ban_secret_file_stats(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail if a path named ``secret.bat`` is stat'd, resolved, or existence-tested."""
    real_lstat = Path.lstat
    real_is_symlink = Path.is_symlink
    real_resolve = Path.resolve
    real_exists = Path.exists

    def reject_secret(self: Path) -> None:
        if self.name == "secret.bat":
            raise AssertionError(f"stated file outside the junction parent: {self}")

    def guarded_lstat(self: Path) -> os.stat_result:
        reject_secret(self)
        return real_lstat(self)

    def guarded_is_symlink(self: Path) -> bool:
        reject_secret(self)
        return real_is_symlink(self)

    def guarded_resolve(self: Path) -> Path:
        reject_secret(self)
        return real_resolve(self)

    def guarded_exists(self: Path) -> bool:
        reject_secret(self)
        return real_exists(self)

    monkeypatch.setattr(Path, "lstat", guarded_lstat)
    monkeypatch.setattr(Path, "is_symlink", guarded_is_symlink)
    monkeypatch.setattr(Path, "resolve", guarded_resolve)
    monkeypatch.setattr(Path, "exists", guarded_exists)


class TestDiscoverySandbox:
    """Test directory discovery containment."""

    def test_find_batch_files_filters_outside_root(self, tmp_path: Path) -> None:
        """Files outside the discovery root are excluded."""
        scan_dir = tmp_path / "project"
        scan_dir.mkdir()

        inside_file = scan_dir / "inside.bat"
        inside_file.write_text("@echo off\n", encoding="utf-8")

        outside_file = tmp_path / "outside.bat"
        outside_file.write_text("@echo off\n", encoding="utf-8")

        inside_results = find_batch_files(inside_file, root=scan_dir.resolve())
        assert inside_results == [inside_file]

        outside_results = find_batch_files(outside_file, root=scan_dir.resolve())
        assert outside_results == []

    def test_called_vars_skip_outside_file_before_stat(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A called-script scan does not stat a file that is outside the root."""
        scan_dir = tmp_path / "project"
        scan_dir.mkdir()
        outside = tmp_path / "secret.bat"
        outside.write_text("@echo off\n", encoding="utf-8")
        _ban_secret_file_stats(monkeypatch)
        assert not _collect_called_vars(outside, scan_root=str(scan_dir))

    def test_lint_batch_file_rejects_non_batch_extension(self, tmp_path: Path) -> None:
        """lint_batch_file rejects files that are not .bat or .cmd."""
        text_file = tmp_path / "script.txt"
        text_file.write_text("@echo off\n", encoding="utf-8")
        with pytest.raises(ValueError, match="not a batch file"):
            lint_batch_file(str(text_file))

    def test_is_path_under_root_rejects_relative_symlink_outside_root(
        self, tmp_path: Path
    ) -> None:
        """Relative symlink targets resolving outside scan_root are rejected."""
        scan_root = tmp_path / "project"
        outside_dir = tmp_path / "outside"
        scan_root.mkdir()
        outside_dir.mkdir()

        outside_file = outside_dir / "secret.bat"
        outside_file.write_text("@echo off\n", encoding="utf-8")

        escape_link = scan_root / "escape.bat"
        try:
            os.symlink("../../outside/secret.bat", escape_link)
        except OSError:
            pytest.skip("symlink creation not supported on this platform")

        assert is_path_under_root(escape_link, scan_root) is False

    def test_find_batch_files_raises_when_scan_limit_exceeded(
        self, tmp_path: Path
    ) -> None:
        """Directory scans above max_scan_files raise ValueError."""
        scan_dir = tmp_path / "many"
        scan_dir.mkdir()
        for index in range(3):
            (scan_dir / f"script{index}.bat").write_text(
                "@echo off\n", encoding="utf-8"
            )

        with pytest.raises(ValueError, match="exceeding the limit"):
            find_batch_files(scan_dir, max_scan_files=2)

    def test_unc_path_is_rejected_without_resolve(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """UNC strings never reach Path.resolve."""

        def fail_resolve(self: Path) -> Path:
            raise AssertionError(f"resolve called for {self}")

        monkeypatch.setattr(Path, "resolve", fail_resolve)
        unc = Path(r"\\192.0.2.1\share\script.bat")
        assert is_unc_path(unc) is True
        assert is_unc_path(r"\\?\UNC\192.0.2.1\share\script.bat") is True
        assert is_unc_path(r"\\?\unc\192.0.2.1\share\script.bat") is True
        assert is_unc_path(r"\\.\UNC\192.0.2.1\share\script.bat") is True
        assert is_unc_path(r"\\?\C:\script.bat") is False
        assert is_device_path(r"\\.\pipe\name.bat") is True
        assert refuses_open(r"\\.\pipe\name.bat") is True
        assert is_path_under_root(unc, tmp_path) is False
        assert (
            is_path_under_root(Path(r"\\?\unc\192.0.2.1\share\script.bat"), tmp_path)
            is False
        )
        assert is_path_under_root(Path(r"\\.\pipe\name.bat"), tmp_path) is False
        with pytest.raises(ValueError, match="was not opened"):
            find_batch_files(r"\\.\pipe\name.bat")

    def test_read_rejects_unc_before_exists(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """lint_batch_file's reader does not open a UNC or device path."""

        def fail_exists(self: Path) -> bool:
            raise AssertionError(f"exists called for {self}")

        def fail_lstat(self: Path) -> os.stat_result:
            raise AssertionError(f"lstat called for {self}")

        monkeypatch.setattr(Path, "exists", fail_exists)
        monkeypatch.setattr(Path, "lstat", fail_lstat)
        monkeypatch.setattr(Path, "is_symlink", fail_exists)
        with pytest.raises(ValueError, match="was not opened"):
            _validate_file_for_read(r"\\192.0.2.1\share\script.bat")
        with pytest.raises(ValueError, match="was not opened"):
            _validate_file_for_read(r"\\.\pipe\name.bat")
        with pytest.raises(ValueError, match="was not opened"):
            _validate_file_for_read(r"C:\scan\NUL.bat")
        with pytest.raises(ValueError, match="was not opened"):
            _validate_file_for_read(r"C:\scan\COM1.cmd")
        with pytest.raises(ValueError, match="was not opened"):
            lint_batch_file(r"C:\scan\NUL.bat")

    def test_directory_walk_does_not_follow_junction(self, tmp_path: Path) -> None:
        """A directory junction is not walked into another tree."""
        scan_dir = tmp_path / "project"
        nested = scan_dir / "nested"
        outside = tmp_path / "outside"
        scan_dir.mkdir()
        nested.mkdir()
        outside.mkdir()
        (nested / "local.bat").write_text("@echo off\n", encoding="utf-8")
        (outside / "secret.bat").write_text("@echo off\n", encoding="utf-8")
        if shutil.which("cmd") is None:
            pytest.skip("cmd.exe is required to create a directory junction")
        junction = scan_dir / "link"
        try:
            completed = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
                check=False,
                capture_output=True,
                text=True,
            )
        except FileNotFoundError:
            pytest.skip("cmd.exe is required to create a directory junction")
        if completed.returncode != 0:
            pytest.skip(f"junction creation failed: {completed.stderr}")
        names = {path.name for path in find_batch_files(scan_dir)}
        assert names == {"local.bat"}
        secret = junction / "secret.bat"
        with pytest.raises(ValueError, match="was not opened"):
            lint_batch_file(str(secret), config=BlinterConfig(scan_root=str(scan_dir)))
        with pytest.raises(ValueError, match="was not opened"):
            lint_batch_file(str(secret))
        with pytest.raises(ValueError, match="was not opened"):
            find_batch_files(junction)
        inside = scan_dir / "link" / ".." / "nested" / "local.bat"
        lint_batch_file(str(inside), config=BlinterConfig(scan_root=str(scan_dir)))

    def test_nested_escaping_junction_is_not_stated(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A file below an escaping junction is refused before that file is stat'd."""
        secret, collapsed, project = _nested_escaping_layout(tmp_path)
        _ban_secret_file_stats(monkeypatch)
        with pytest.raises(ValueError, match="was not opened"):
            lint_batch_file(str(secret))
        with pytest.raises(ValueError, match="was not opened"):
            lint_batch_file(str(secret), config=BlinterConfig(scan_root=str(project)))
        junction = secret.parent.parent
        with pytest.raises(ValueError, match="was not opened"):
            lint_batch_file(str(secret), config=BlinterConfig(scan_root=str(junction)))
        assert find_batch_files(secret, root=junction) == []
        below = secret.parent
        with pytest.raises(ValueError, match="was not opened"):
            lint_batch_file(str(secret), config=BlinterConfig(scan_root=str(below)))
        assert find_batch_files(secret, root=below) == []
        assert not _build_call_dependency_graph([secret], scan_root=str(below))
        assert not _collect_called_vars(secret, scan_root=str(below))
        assert not _build_call_dependency_graph([secret], scan_root=str(project))
        lint_batch_file(str(collapsed), config=BlinterConfig(scan_root=str(project)))

    def test_junction_inside_parent_is_linted(self, tmp_path: Path) -> None:
        """A junction whose target stays in the parent directory can be linted."""
        parent = tmp_path / "parent"
        keep = parent / "keep"
        keep.mkdir(parents=True)
        (keep / "local.bat").write_text("@echo off\n", encoding="utf-8")
        if shutil.which("cmd") is None:
            pytest.skip("cmd.exe is required to create a directory junction")
        link = parent / "link"
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(keep)],
            check=False,
            capture_output=True,
            text=True,
        )
        if completed.returncode != 0:
            pytest.skip(f"junction creation failed: {completed.stderr}")
        lint_batch_file(str(link / "local.bat"))

    def test_stat_failure_is_not_a_silent_skip(self, tmp_path: Path) -> None:
        """A directory scan must not exit as if a real batch file were absent."""
        script = tmp_path / "visible.bat"
        script.write_text("@echo off\n", encoding="utf-8")
        real_is_file = Path.is_file

        def fail_visible(self: Path) -> bool:
            if self.name == "visible.bat":
                raise OSError(13, "stat failed")
            return real_is_file(self)

        with patch.object(Path, "is_file", fail_visible):
            with pytest.raises(OSError, match="stat failed"):
                find_batch_files(str(tmp_path))

    def test_vanished_batch_file_is_skipped(self, tmp_path: Path) -> None:
        script = tmp_path / "visible.bat"
        script.write_text("@echo off\n", encoding="utf-8")
        real_is_file = Path.is_file

        def missing_visible(self: Path) -> bool:
            if self.name == "visible.bat":
                raise FileNotFoundError(self)
            return real_is_file(self)

        with patch.object(Path, "is_file", missing_visible):
            assert find_batch_files(str(tmp_path)) == []

    def test_baseline_accepts_blank_line_text(self, tmp_path: Path) -> None:
        """A finding on a blank line can be stored and loaded."""
        script = tmp_path / "blank.cmd"
        script.write_text("@echo off\n   \n", encoding="utf-8")
        issue = LintIssue(
            line_number=2,
            rule=RULES["S004"],
            context="whitespace",
            file_path=str(script),
        )
        entries = entries_from_findings([issue], tmp_path, {})
        assert entries[0].text == ""
        baseline_path = tmp_path / "baseline.json"
        baseline_path.write_text(
            '[{"code": "S004", "file": "blank.cmd", "text": ""}]\n',
            encoding="utf-8",
        )
        loaded = load_baseline(baseline_path)
        assert loaded[0].text == ""
