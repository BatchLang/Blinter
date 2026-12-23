"""Byte parity between installer echo blocks and the PowerShell fixtures."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS = _REPO_ROOT / "scripts"
_FIXTURES = _SCRIPTS / "installer_ps"
_SYNTAX_CHECK = _SCRIPTS / "verify_ps" / "Test-PowerShellSyntax.ps1"
_ECHO_SPECIALS = set("^)|><&")
_NASTY_PATH = r"C:\Program Files\O'Brien (x86)\bin"

# Each write_* label maps to exactly one fixture. Both batch files carry the same line-ending\n# bootstrap, so that fixture is used twice.
_LABEL_FIXTURES: dict[tuple[str, str], str] = {
    ("install_blinter.cmd", "write_get_release_script"): "Get-LatestBlinterRelease.ps1",
    ("install_blinter.cmd", "write_file_size_script"): "Get-DownloadedFileSize.ps1",
    ("install_blinter.cmd", "write_hash_verify_script"): "Test-BlinterArchiveHash.ps1",
    ("install_blinter.cmd", "write_expand_script"): "Expand-BlinterArchive.ps1",
    ("install_blinter.cmd", "write_update_path_script"): "Update-BlinterUserPath.ps1",
    (
        "install_blinter.cmd",
        "write_session_path_script",
    ): "Write-BlinterSessionPath.ps1",
    ("install_blinter.cmd", "write_stop_blinter_script"): "Stop-InstalledBlinter.ps1",
    ("uninstall_blinter.cmd", "write_stop_blinter_script"): "Stop-InstalledBlinter.ps1",
    ("uninstall_blinter.cmd", "write_remove_path_script"): "Remove-BlinterUserPath.ps1",
    ("install_blinter.cmd", "write_crlf_script"): "Write-CrlfScriptCopy.ps1",
    ("uninstall_blinter.cmd", "write_crlf_script"): "Write-CrlfScriptCopy.ps1",
}

# The bootstrap runs before cmd.exe can find labels, so it has no exit /b 0 subroutine to call.
_NOT_CALLABLE_LABELS = frozenset({"write_crlf_script"})


def _encode_batch_echo(line: str) -> str:
    """Caret-escape cmd metacharacters that sit outside double quotes."""
    encoded: list[str] = []
    in_quotes = False
    for char in line:
        if char == '"':
            in_quotes = not in_quotes
            encoded.append(char)
            continue
        if not in_quotes and char in _ECHO_SPECIALS:
            encoded.append("^")
        encoded.append(char)
    return "".join(encoded)


def _decode_batch_echo(line: str) -> str:
    """Undo caret escapes, leaving carets inside double quotes untouched."""
    decoded: list[str] = []
    in_quotes = False
    index = 0
    while index < len(line):
        char = line[index]
        if char == '"':
            in_quotes = not in_quotes
            decoded.append(char)
            index += 1
            continue
        escaped = (not in_quotes) and char == "^" and (index + 1) < len(line)
        if escaped:
            decoded.append(line[index + 1])
            index += 2
            continue
        decoded.append(char)
        index += 1
    return "".join(decoded)


def _cmd_lines(cmd_name: str) -> list[str]:
    """Return the batch file split on universal newlines."""
    return (_SCRIPTS / cmd_name).read_text(encoding="utf-8").splitlines()


def _write_labels(cmd_name: str) -> list[str]:
    """Return write_* labels in source order."""
    labels: list[str] = []
    for line in _cmd_lines(cmd_name):
        stripped = line.strip()
        if stripped.startswith(":write_") and " " not in stripped:
            labels.append(stripped[1:])
    return labels


def _echo_payload(cmd_name: str, label: str) -> list[str]:
    """Return the raw text after ``echo `` for one parenthesized block."""
    lines = _cmd_lines(cmd_name)
    start = -1
    for index, line in enumerate(lines):
        if line.strip() == f":{label}":
            start = index
            break
    if start < 0:
        raise AssertionError(f"Missing :{label} in {cmd_name}")
    if start + 1 >= len(lines) or lines[start + 1].strip() != "(":
        raise AssertionError(f"Expected '(' after :{label}")

    payload: list[str] = []
    for line in lines[start + 2 :]:
        stripped = line.strip()
        if stripped == ")" or stripped.startswith(") >"):
            return payload
        if stripped == "echo":
            payload.append("")
            continue
        if stripped.lower().startswith("echo "):
            payload.append(stripped[5:])
            continue
        raise AssertionError(f"Unexpected line in :{label}: {stripped}")
    raise AssertionError(f":{label} block never closed")


def _decoded_script(cmd_name: str, label: str) -> bytes:
    """Decode one echo block to the CRLF bytes cmd would write."""
    decoded_lines = [
        _decode_batch_echo(line) for line in _echo_payload(cmd_name, label)
    ]
    return ("\r\n".join(decoded_lines) + "\r\n").encode("utf-8")


def _output_variable(cmd_name: str, label: str) -> str:
    """Return the variable the echo block redirects into."""
    lines = _cmd_lines(cmd_name)
    for index, line in enumerate(lines):
        if line.strip() != f":{label}":
            continue
        for follower in lines[index + 1 :]:
            stripped = follower.strip()
            if stripped.startswith(") >"):
                start = stripped.find("!")
                end = stripped.rfind("!")
                if start < 0 or end <= start:
                    raise AssertionError(f"No delayed variable in {stripped}")
                return stripped[start + 1 : end]
        break
    raise AssertionError(f"No redirect after :{label}")


def test_write_labels_match_fixtures_both_ways() -> None:
    """Every fixture belongs to a write block, and every write block has one fixture."""
    found: set[tuple[str, str]] = set()
    for cmd_name in ("install_blinter.cmd", "uninstall_blinter.cmd"):
        for label in _write_labels(cmd_name):
            found.add((cmd_name, label))
    assert found == set(_LABEL_FIXTURES)
    fixture_names = {path.name for path in _FIXTURES.glob("*.ps1")}
    assert fixture_names == set(_LABEL_FIXTURES.values())


def test_echo_blocks_match_fixture_crlf_bytes() -> None:
    """Quote-aware decoding of each echo block matches the fixture's CRLF bytes."""
    for (cmd_name, label), fixture_name in _LABEL_FIXTURES.items():
        expected = (_FIXTURES / fixture_name).read_bytes()
        actual = _decoded_script(cmd_name, label)
        assert actual == expected, f"{cmd_name}:{label} drifted from {fixture_name}"


def test_unquoted_metacharacters_are_caret_escaped() -> None:
    """Each fixture caret is ^^ in the batch file, and unquoted metacharacters are escaped."""
    for (cmd_name, label), fixture_name in _LABEL_FIXTURES.items():
        fixture_lines = (
            (_FIXTURES / fixture_name).read_text(encoding="utf-8").splitlines()
        )
        raw_lines = _echo_payload(cmd_name, label)
        assert len(raw_lines) == len(fixture_lines)
        for raw_line, fixture_line in zip(raw_lines, fixture_lines):
            assert raw_line == _encode_batch_echo(fixture_line)


def test_dropping_one_required_caret_breaks_parity() -> None:
    """Removing a caret that protects a metacharacter no longer matches the fixture."""
    raw_lines = _echo_payload("install_blinter.cmd", "write_hash_verify_script")
    fixture_lines = (
        (_FIXTURES / "Test-BlinterArchiveHash.ps1")
        .read_text(encoding="utf-8")
        .splitlines()
    )
    mutated = False
    for raw_line, fixture_line in zip(raw_lines, fixture_lines):
        caret_at = _first_unquoted_caret(raw_line)
        if caret_at is None:
            continue
        changed = raw_line[:caret_at] + raw_line[caret_at + 1 :]
        assert changed != _encode_batch_echo(fixture_line)
        mutated = True
        break
    assert mutated


def _first_unquoted_caret(line: str) -> int | None:
    """Return the index of the first caret that is an escape, if any."""
    in_quotes = False
    for index, char in enumerate(line):
        if char == '"':
            in_quotes = not in_quotes
            continue
        if not in_quotes and char == "^" and (index + 1) < len(line):
            return index
    return None


def _subroutine_lines(cmd_name: str, label: str) -> list[str]:
    """Copy one label through its exit /b 0, which is what cmd executes."""
    lines = _cmd_lines(cmd_name)
    start = -1
    for index, line in enumerate(lines):
        if line.strip() == f":{label}":
            start = index
            break
    if start < 0:
        raise AssertionError(f"Missing :{label}")
    collected: list[str] = []
    for line in lines[start:]:
        collected.append(line)
        if line.strip() == "exit /b 0":
            return collected
    raise AssertionError(f":{label} does not end with exit /b 0")


@pytest.mark.skipif(
    sys.platform != "win32", reason="cmd.exe writes the installer scripts"
)
def test_cmd_writes_fixture_bytes_for_nasty_paths() -> None:
    """cmd writes each fixture unchanged when env paths contain a space, apostrophe, and )."""
    for (cmd_name, label), fixture_name in _LABEL_FIXTURES.items():
        if label in _NOT_CALLABLE_LABELS:
            continue
        _assert_cmd_label_matches(cmd_name, label, fixture_name)


def _assert_cmd_label_matches(cmd_name: str, label: str, fixture_name: str) -> None:
    """Run one label and compare the file cmd wrote with the fixture."""
    output_var = _output_variable(cmd_name, label)
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        out_dir = root / "O'Brien (x86)"
        out_dir.mkdir()
        out_file = out_dir / fixture_name
        harness = root / "harness.cmd"
        header = [
            "@echo off",
            "setlocal enabledelayedexpansion",
            f'set "BLINTER_BIN={_NASTY_PATH}"',
            f'set "BLINTER_TEMP={_NASTY_PATH}"',
            'set "BLINTER_SHA256=sha256:abc"',
            f'set "{output_var}={out_file}"',
            f"call :{label}",
            "exit /b %errorlevel%",
        ]
        body = header + _subroutine_lines(cmd_name, label)
        harness.write_bytes(("\r\n".join(body) + "\r\n").encode("utf-8"))
        completed = subprocess.run(
            ["cmd.exe", "/d", "/c", str(harness)],
            capture_output=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
        written = out_file.read_bytes()
        expected = (_FIXTURES / fixture_name).read_bytes()
        assert written == expected
        assert b"O'Brien" not in written
        _assert_powershell_parses(out_file)


def _assert_powershell_parses(script_path: Path) -> None:
    """The generated file is valid PowerShell even when its path is awkward."""
    completed = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(_SYNTAX_CHECK),
            "-Path",
            str(script_path),
        ],
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout.decode("utf-8", "replace")


def test_missing_install_folder_with_path_failure_warns(tmp_path: Path) -> None:
    """A gone install folder plus a failed User PATH update warns, and exits 0.

    The PATH helper is replaced by a stub that fails. The real user profile
    and LOCALAPPDATA are not used.
    """
    if sys.platform != "win32":
        pytest.skip("uninstall_blinter.cmd runs on Windows")
    elevated = subprocess.run(
        ["cmd.exe", "/d", "/c", "net session >nul 2>&1"],
        check=False,
    )
    if elevated.returncode == 0:
        pytest.skip("the uninstaller refuses an administrator token")

    stub_dir = tmp_path / "stub"
    local_app = tmp_path / "localapp"
    stub_dir.mkdir()
    local_app.mkdir()
    # An .exe returns to the caller. A .cmd earlier on PATH would replace the
    # uninstaller instead of returning. This copy cannot start, so it exits
    # non-zero and never touches the user profile.
    shutil.copyfile(Path(sys.base_prefix) / "python.exe", stub_dir / "powershell.exe")
    env = os.environ.copy()
    env["LOCALAPPDATA"] = str(local_app)
    env["PATH"] = str(stub_dir) + os.pathsep + env.get("PATH", "")
    env["TEMP"] = str(tmp_path)
    env["TMP"] = str(tmp_path)
    # The script is already CRLF, which is the state a successful rewrite leaves.
    env["BLINTER_CRLF_REEXEC"] = "1"
    completed = subprocess.run(
        ["cmd.exe", "/d", "/c", str(_SCRIPTS / "uninstall_blinter.cmd")],
        capture_output=True,
        check=False,
        env=env,
        cwd=tmp_path,
    )
    output = completed.stdout.decode("oem", errors="replace") + completed.stderr.decode(
        "oem", errors="replace"
    )
    assert completed.returncode == 0, output
    assert "Blinter installation not found" in output
    assert "Failed to remove Blinter from User PATH" in output
    assert "Uninstallation completed with warnings" in output
    assert "Nothing to uninstall" not in output
    assert "Blinter removed from User PATH" not in output
    assert not (local_app / "Programs" / "Blinter").exists()


def _framework_csc() -> Path | None:
    """Return the .NET Framework C# compiler, when this Windows install has one."""
    windows = Path(os.environ.get("WINDIR", r"C:\Windows"))
    compiler = windows / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    if compiler.is_file():
        return compiler
    return None


def _compile_stub(compiler: Path, source: str, destination: Path) -> None:
    """Compile one tiny exe the installer will find ahead of the real tools."""
    completed = subprocess.run(
        [str(compiler), "/nologo", "/t:exe", f"/out:{destination}", str(source)],
        capture_output=True,
        check=False,
    )
    output = completed.stdout.decode("utf-8", "replace") + completed.stderr.decode(
        "utf-8", "replace"
    )
    assert completed.returncode == 0, output


def test_failed_download_removes_the_folder_it_created(tmp_path: Path) -> None:
    """A download that fails three times does not leave the new install folder."""
    if sys.platform != "win32":
        pytest.skip("install_blinter.cmd runs on Windows")
    compiler = _framework_csc()
    if compiler is None:
        pytest.skip("the .NET Framework C# compiler is not installed")
    elevated = subprocess.run(
        ["cmd.exe", "/d", "/c", "net session >nul 2>&1"],
        check=False,
    )
    if elevated.returncode == 0:
        pytest.skip("the installer refuses an administrator token")

    stub_dir = tmp_path / "stub"
    local_app = tmp_path / "localapp"
    stub_dir.mkdir()
    local_app.mkdir()
    release_source = tmp_path / "ReleaseStub.cs"
    curl_source = tmp_path / "CurlStub.cs"
    release_source.write_text(
        "class ReleaseStub {\n"
        "    static int Main() {\n"
        "        System.Console.WriteLine(\n"
        '            "https://example.invalid/Blinter.zip v1.1.78 sha256:abc");\n'
        "        return 0;\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    curl_source.write_text(
        "class CurlStub {\n"
        "    static int Main(string[] args) {\n"
        "        foreach (string arg in args) {\n"
        '            if (arg == "--version") return 0;\n'
        "        }\n"
        "        return 1;\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    _compile_stub(compiler, release_source, stub_dir / "powershell.exe")
    _compile_stub(compiler, curl_source, stub_dir / "curl.exe")

    env = os.environ.copy()
    env["LOCALAPPDATA"] = str(local_app)
    env["PATH"] = str(stub_dir) + os.pathsep + env.get("PATH", "")
    env["TEMP"] = str(tmp_path)
    env["TMP"] = str(tmp_path)
    env["BLINTER_CRLF_REEXEC"] = "1"
    completed = subprocess.run(
        ["cmd.exe", "/d", "/c", str(_SCRIPTS / "install_blinter.cmd")],
        capture_output=True,
        check=False,
        env=env,
        cwd=tmp_path,
    )
    output = completed.stdout.decode("oem", errors="replace") + completed.stderr.decode(
        "oem", errors="replace"
    )
    assert completed.returncode == 1, output
    assert "Download failed. Retrying..." in output
    assert "Failed to download Blinter" in output
    assert not (local_app / "Programs" / "Blinter").exists()


def _host_arch() -> str:
    """Return the architecture string the installer writes into the release marker."""
    host = os.environ.get("PROCESSOR_ARCHITEW6432") or os.environ.get(
        "PROCESSOR_ARCHITECTURE", ""
    )
    return "arm64" if host.upper() == "ARM64" else "x64"


def _installer_is_elevated() -> bool:
    """Return True when this process holds an administrator token."""
    completed = subprocess.run(
        ["cmd.exe", "/d", "/c", "net session >nul 2>&1"],
        check=False,
    )
    return completed.returncode == 0


def _prepare_current_install(
    tmp_path: Path, arch: str, compiler: Path
) -> tuple[Path, dict[str, str]]:
    """Lay out an already-current install and the PATH stub environment."""
    stub_dir = tmp_path / "stub"
    local_app = tmp_path / "localapp"
    install_bin = local_app / "Programs" / "Blinter" / "bin"
    stub_dir.mkdir()
    install_bin.mkdir(parents=True)
    (local_app / "Programs" / "Blinter" / "installed_release.txt").write_text(
        f"v9.9.9\n{arch}\n",
        encoding="ascii",
    )
    powershell_source = tmp_path / "PowerStub.cs"
    version_source = tmp_path / "VersionStub.cs"
    powershell_source.write_text(
        "class PowerStub {\n"
        "    static int Main(string[] args) {\n"
        "        string file = null;\n"
        "        for (int i = 0; i < args.Length; i++) {\n"
        '            if (args[i] == "-File" && i + 1 < args.Length) file = args[i + 1];\n'
        "        }\n"
        "        if (file == null) return 1;\n"
        "        string text = System.IO.File.ReadAllText(file);\n"
        '        if (text.Contains("Invoke-RestMethod")) {\n'
        "            System.Console.WriteLine(\n"
        '                "https://example.invalid/Blinter.zip v9.9.9 sha256:abc");\n'
        "            return 0;\n"
        "        }\n"
        '        if (text.Contains("BLINTER_PATH_CMD")) {\n'
        '            string cmd = System.Environment.GetEnvironmentVariable("BLINTER_PATH_CMD");\n'
        '            string bin = System.Environment.GetEnvironmentVariable("BLINTER_BIN");\n'
        '            string body = "@echo off\\r\\nset \\"PATH=%PATH%;" + bin + "\\"\\r\\n";\n'
        "            System.IO.File.WriteAllText(cmd, body);\n"
        "            return 0;\n"
        "        }\n"
        "        return 0;\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    version_source.write_text(
        "class VersionStub {\n"
        "    static int Main() {\n"
        '        System.Console.WriteLine("9.9.9");\n'
        "        return 0;\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    _compile_stub(compiler, powershell_source, stub_dir / "powershell.exe")
    _compile_stub(compiler, version_source, install_bin / "blinter.exe")
    env = os.environ.copy()
    env["LOCALAPPDATA"] = str(local_app)
    env["PATH"] = str(stub_dir) + os.pathsep + env.get("PATH", "")
    env["TEMP"] = str(tmp_path)
    env["TMP"] = str(tmp_path)
    env.pop("BLINTER_CRLF_REEXEC", None)
    return install_bin, env


def _run_current_install(
    tmp_path: Path, arch: str, env: dict[str, str]
) -> tuple[int, str]:
    """Call the real installer and return its exit code and combined output."""
    script = _SCRIPTS / "install_blinter.cmd"
    launcher = tmp_path / "launch.cmd"
    launcher.write_bytes(
        (
            f'@echo off\r\ncall "{script}" {arch}\r\n'
            "echo PATH_AFTER=!PATH!\r\n"
            "echo FLAG_AFTER=[%BLINTER_CRLF_REEXEC%]\r\n"
            "echo SELF_AFTER=[%BLINTER_SELF%]\r\n"
        ).encode("ascii")
    )
    completed = subprocess.run(
        ["cmd.exe", "/d", "/v:on", "/c", str(launcher)],
        capture_output=True,
        check=False,
        env=env,
        cwd=tmp_path,
    )
    output = completed.stdout.decode("oem", errors="replace") + completed.stderr.decode(
        "oem", errors="replace"
    )
    return completed.returncode, output


def test_current_install_updates_the_session_path(tmp_path: Path) -> None:
    """A re-run that is already current still appends the install folder to PATH."""
    if sys.platform != "win32":
        pytest.skip("install_blinter.cmd runs on Windows")
    compiler = _framework_csc()
    if compiler is None:
        pytest.skip("the .NET Framework C# compiler is not installed")
    if _installer_is_elevated():
        pytest.skip("the installer refuses an administrator token")
    arch = _host_arch()
    install_bin, env = _prepare_current_install(tmp_path, arch, compiler)
    returncode, output = _run_current_install(tmp_path, arch, env)
    assert returncode == 0, output
    assert "already installed and up to date" in output
    assert "Failed to download" not in output
    path_lines = [
        line for line in output.splitlines() if line.startswith("PATH_AFTER=")
    ]
    assert path_lines, output
    assert str(install_bin).casefold() in path_lines[-1].casefold()
    assert "FLAG_AFTER=[]" in output, output
    assert "SELF_AFTER=[]" in output, output


_README_INSTALLER_SCRIPTS = (
    "install_blinter.cmd",
    "uninstall_blinter.cmd",
    "install_blinter.sh",
    "uninstall_blinter.sh",
)


def _curl_one_liners(text: str, script_name: str) -> list[str]:
    """Return README-style curl lines that download one installer script."""
    needle = f"scripts/{script_name}"
    return [
        line
        for line in text.splitlines()
        if line.startswith("curl ") and needle in line
    ]


def test_readme_installer_one_liners_are_single_lines_and_match_docs7() -> None:
    """Each documented install and uninstall command is one line and matches Docs7."""
    readme = (_REPO_ROOT / "README.md").read_text(encoding="utf-8")
    docs7_path = _REPO_ROOT / "docs7" / "installation.mdx"
    if not docs7_path.is_file():
        pytest.skip("docs7 is part of the git checkout")
    docs7 = docs7_path.read_text(encoding="utf-8")
    for script_name in _README_INSTALLER_SCRIPTS:
        readme_lines = _curl_one_liners(readme, script_name)
        docs_lines = _curl_one_liners(docs7, script_name)
        assert readme_lines == docs_lines, script_name
        assert len(readme_lines) == 1, script_name
        command = readme_lines[0]
        assert "\n" not in command
        if script_name.endswith(".cmd"):
            stem = script_name.removesuffix(".cmd")
            assert f"call {script_name} && del {script_name}" in command
            assert f"call {stem}" in command
        else:
            assert f"bash {script_name}" in command
            assert "status=$?" in command
            assert f"rm -f {script_name}" in command
            assert "(exit $status)" in command
    assert 'set "SCRIPT=%CD%' not in readme
    assert 'set "SCRIPT=%CD%' not in docs7
