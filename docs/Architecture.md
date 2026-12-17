# Blinter Architecture

Blinter is a read-only static analyzer for Windows batch files (`.bat`, `.cmd`). It does not execute batch code; it parses source text and applies rule checkers.

## Module map

```text
src/blinter/
  __init__.py          # Public API (library and CLI entry re-exports)
  models.py            # BlinterConfig, LintIssue, Rule, RuleSeverity
  constants.py         # Shared constants (BUILTIN_VARS, MAX_FILE_SIZE_BYTES, ...)
  patterns.py          # Dangerous-command patterns (generated from SSOT)
  rules/
    registry.py        # RULES dict (generated from spec/data/rules.yaml)
    expansion_data.py  # Variable expansion modifiers (generated from batch-spec)
    helpers.py         # _add_issue, percent stripping, enabled-rule helpers
  parsing/
    structure.py       # Labels, SET variables, script structure
    context.py         # Comment/safe-context helpers and caret escapes
    command_scan.py    # Where a command starts (S003 reads this)
    embedded.py        # PowerShell, VBScript, C#, and JScript block detection
  checkers/
    orchestration.py   # _process_file_checks, _filter_issues_by_config
    syntax.py          # Error-level syntax rules
    warnings.py        # Warning-level rules
    warnings_compat.py # Unicode and compatibility warning helpers
    style.py           # Style rules
    security.py        # Security rules
    performance.py     # Performance rules
    vars.py            # Variable rules
    line_endings.py    # Line-ending rules (E018, etc.)
    cmd_extended.py    # Extra cmd.exe syntax, warning, and style checks
    advanced/          # Split from former advanced.py (facade __init__.py)
    globals/           # Split from former globals.py (facade __init__.py)
  engine/
    linter.py          # lint_batch_file() orchestration
    dependencies.py    # CALL graph and cross-script variable collection
  io/
    encoding.py        # read_file_with_encoding, size limits
    discovery.py       # find_batch_files, is_path_under_root
  config/
    loader.py          # blinter.ini loading
  output/
    formatters.py      # CLI output formatting
    json_formatter.py    # JSON report serialization
    sarif_formatter.py   # SARIF 2.1.0 report serialization
  cli/
    args.py            # Argument parsing
    main.py            # CLI orchestration and multi-file processing
  baseline.py          # --baseline accept and stale-entry reporting
```

## Data flow

```mermaid
flowchart BT
  models --> constants
  constants --> patterns
  patterns --> rules
  rules --> parsing
  parsing --> checkers
  checkers --> engine
  engine --> cli
  config --> cli
  io --> engine
```

1. **Input** — `read_file_with_encoding` reads the batch file; encoding is detected via `charset_normalizer` with fallbacks.
2. **Structure** — Labels, SET variables, delayed expansion, command starts, and embedded script blocks are analyzed.
3. **Checkers** — `lint_batch_file` applies overlong-line, line-ending, global style, label, and additional global checks itself. The other line and global rules run via `orchestration._process_file_checks`.
4. **Filter** — `BlinterConfig`, inline `REM LINT:IGNORE` comments (ASCII case-insensitive), and severity filters apply.
5. **Baseline** — When the CLI is given `--baseline`, `baseline.py` hides findings the file accepts and reports entries that no longer match. `--update-baseline` rewrites the file from the current findings and keeps entries for files that were not scanned.
6. **Output** — `LintIssue` list returned to library callers, or formatted by the CLI as human-readable text (`output/formatters.py`), structured JSON (`output/json_formatter.py` via `--format json` / `--output`), or SARIF 2.1.0 (`output/sarif_formatter.py` via `--format sarif`). JSON adds `baselined_issues` and `stale_baseline_entries` when a baseline is used.

## Public vs internal imports

**Supported public API** (import from `blinter`):

- `lint_batch_file`, `read_file_with_encoding`, `find_batch_files`
- `load_config`, `create_default_config_file`, `main`
- `BlinterConfig`, `LintIssue`, `Rule`, `RuleSeverity`
- `__version__`, `__author__`, `__license__` — `get_version` checks three places in order. The executable uses `VERSION` from `src/blinter/_build_version.py`, generated at build time from `[project].version` and removed after the compile.
  A source checkout reads `[project].version` through `src/blinter/_version_checkout.py`, which is excluded from the wheel and omitted from the executable. An installed copy uses `importlib.metadata`. Otherwise `get_version` returns `unknown`.

**Internal / extension imports** (import from subpackages):

```python
from blinter.rules.registry import RULES
from blinter.checkers.syntax import _check_syntax_errors
from blinter.checkers.advanced import _check_advanced_escaping_rules
from blinter.checkers.globals import _check_unreachable_code
```

Only symbols listed in `blinter.__all__` are stable for external integrators. Checker facades (`blinter.checkers.advanced`, `blinter.checkers.globals`) re-export symbols for tests and advanced use; keep their `__all__` lists in sync when moving functions between submodules.

## Checker refactor (advanced / globals)

Former monolithic modules were split into subpackages with facade `__init__.py` files that re-export all symbols. `orchestration.py` imports from the facades, so call sites do not need deep paths like `blinter.checkers.globals.exit_flow`.

When adding or moving a checker function:

1. Place it in the appropriate submodule under `advanced/` or `globals/`.
2. Add the symbol to that subpackage's `__init__.py` and `__all__`.
3. If `orchestration.py` calls it, ensure the facade export exists.

## Thread safety

`lint_batch_file` and `read_file_with_encoding` are designed for concurrent use: they use local state and immutable global rule metadata. The CLI runs single-threaded. `RULES` is read-only at runtime.

Per-lint invocation-prefix data (subroutine reachability for rules such as SEC014) is stored in a `contextvars.ContextVar` cache that is reset at the start of each `lint_batch_file` call, so concurrent lints in different threads do not share or clear each other's prefix state. Shared `lines_cache` reads and writes are synchronized via a lock in `engine/lines_cache.py`.

## `--follow-calls` and `scan_root`

When `follow_calls` is enabled, Blinter resolves `CALL` targets to read variables and lint called scripts recursively.
Variable context is position-aware (available only after each `CALL` line) and includes variables from transitively called scripts within `MAX_FOLLOW_CALL_DEPTH` and `MAX_FOLLOW_CALL_FILES`.
The CLI sets `BlinterConfig.scan_root` to the target directory, or to the parent of a single file, so paths outside that root are not read. A symlinked file uses the parent of the resolved target.
`lint_batch_file()` with no `scan_root` uses the parent of the path you passed and does not follow a symlink to another file. A directory junction whose target leaves its parent is refused.
A called script that cannot be read is recorded as skipped and the run exits 1. A CALL target that does not exist is ignored. Findings inside a called script that was read still do not change the exit code. An unreadable primary file exits 1 as well.

## Configuration

`BlinterConfig` controls recursion, rule enablement, `max_line_length`, `follow_calls`, `scan_root`, and severity filtering. Values can be loaded from `blinter.ini` and overridden by CLI flags.

## CLI exit codes

| Code | Meaning |
|------|---------|
| 0 | No finding at or above `fail_on`, every primary file was processed, and no followed script failed to read |
| 1 | A finding at or above `fail_on`, a CLI or path error, no processable files, a skipped primary file, a followed script that could not be read, or a stale baseline entry |
| 2 | Unexpected internal error |

`--update-baseline` exits 0 after a successful rewrite even when findings are at or above `fail_on`. It exits 1 when a file could not be processed or the baseline could not be written.

The failure threshold is a severity ranking (`SEVERITY_RANK` in `models.py`: Style, Performance, Warning, Security, Error).
`fail_on = error` therefore ignores Security findings, whereas `min_severity = error` keeps both Error and Security findings in the report.
Only primary targets count toward the exit code; findings from scripts reached through `--follow-calls` appear in the output but do not change it.
In text mode, a run where every file fails to read exits 1 without a JSON or SARIF document; `--format json` and `--format sarif` still emit one, and SARIF marks the run `executionSuccessful: false` when files were skipped.

## SSOT split: batch-spec vs Blinter

| Artifact | Repo / path |
|----------|-------------|
| ANTLR grammar, expansion rules, command catalog, cmd-help | [`vendor/batch-spec`](../vendor/batch-spec) ([`BatchLang/batch-spec`](https://github.com/BatchLang/batch-spec), pinned in [`spec/batch-spec.lock`](../spec/batch-spec.lock)) |
| [`spec/data/rules.yaml`](../spec/data/rules.yaml) | Rule catalog (`checker: regex`; see `RULE_COUNT`) |
| [`spec/data/commands-linter.yaml`](../spec/data/commands-linter.yaml) | Security/style command policy (merged with batch-spec `commands.yaml` for `patterns.py`; pins W009 `older_windows_commands`) |
| [`spec/corpus/`](../spec/corpus/) | 784 committed fixtures + `expect.json` oracles |
| [`spec/audit/`](../spec/audit/) | Reference matrix and audit baselines |

Clone with `git clone --recurse-submodules` or run `git submodule update --init --recursive` after checkout.

Generators live under [`scripts/spec/`](../scripts/spec/).
`scripts/verify.py` is the quality gate for local runs and CI: schema validation, corpus
validation, the cmd.exe oracle on Windows, generator `--check`, strict SSOT audit,
lockfile check, formatting, yamllint, pymarkdown, mypy, pylint, bandit, pip-audit, the
benchmark baseline, and pytest. Windows then runs PowerShell module prerequisites,
PSScriptAnalyzer, Pester, and the install-script lint. The oracle runs once, before the
generator checks.
CI's quality job runs `python scripts/verify.py --skip-pytest` because pytest has its own matrix job.
The Windows job runs `python scripts/verify.py --windows-only`, which runs the cmd.exe
oracle, `scripts/verify_ps/Install-VerifyModules.ps1` (it can install Pester 5 and
PSScriptAnalyzer from PSGallery), PSScriptAnalyzer, Pester, and the install-script lint.
The same job then runs `scripts/test_install_scripts.ps1` as its own step. The
`quality-unix` job runs `scripts/test_install_scripts.sh`.

`patterns.py` `BUILTIN_COMMANDS` is batch-spec `builtin_commands`. `COMMON_EXTERNAL_TOOLS`
is batch-spec `common_external_tools`. E012 and E014 treat a name in either set as a
command, so stock utilities and common dev tools both suppress those rules.
Deprecated/removed command tables come from batch-spec `commands.yaml` unchanged.

**cmd.exe oracle:** [`scripts/spec/cmd_oracle.py`](../scripts/spec/cmd_oracle.py) runs safe corpus fixtures in isolated `cmd /c` subprocesses. Destructive, interactive, or long-running fixtures remain static-only; skips are listed in [`oracle-skip.yaml`](../spec/corpus/meta/oracle-skip.yaml).

Corpus policy: every rule in `rules.yaml` must have at least one corpus assertion (see `audit_ssot.py` coverage checks).

**Performance gate:** [`scripts/benchmark_lint.py`](../scripts/benchmark_lint.py) with `--runs 3 --check-baseline`, launched through `runpy` as `scripts/verify.py` does, compares the synthetic-file median against [`spec/benchmark/synthetic-baseline.json`](../spec/benchmark/synthetic-baseline.json). Executing the script directly exceeds that ceiling on Windows.
That absolute CPU-time ceiling is not applied on Intel macOS, which is several times slower than the hosts used to record it.
The scaling checks in the same test module still run there.

## Standalone executable

GitHub Actions compiles a Nuitka `--mode=onefile` binary via [`scripts/build_exe.py`](../scripts/build_exe.py). The compile jobs are `test-windows-exe` and `test-unix-exe`. Release jobs only package those smoke-tested binaries; they do not run Nuitka again.

Those jobs create the build environment with [`scripts/install_nuitka_venv.py`](../scripts/install_nuitka_venv.py). Its Python is `UV_PYTHON`, which `setup-uv` sets from the job's `python-version`.

Windows uses `--msvc=latest` (Visual Studio 2022 / MSVC 14.3+, required for Python 3.14).
`windows-latest` produces the **Windows x64** executable, and `windows-11-arm` produces the **Windows ARM64** executable.
The x64 build also runs on Windows 11 ARM64 through Prism emulation. There is no 32-bit build.
[`scripts/test_exe_smoke.py`](../scripts/test_exe_smoke.py) checks the PE Machine field (`0x8664` for x64, `0xAA64` for ARM64), the ELF `e_machine` field, and the Mach-O CPU type, so an x64 executable cannot pass an ARM64 job under emulation.

Linux builds on `ubuntu-24.04` and `ubuntu-24.04-arm`, the oldest GitHub-hosted Ubuntu images that are still supported.
The binary needs glibc 2.39 or newer, so it does not run on Ubuntu 22.04.
macOS builds on `macos-15` (arm64) and `macos-15-intel` (x64).
Those binaries are not Developer ID signed or notarized.
Nuitka's ad-hoc signature is enough to launch on Apple Silicon; a browser download can still be blocked by Gatekeeper until quarantine is cleared.
There is no universal macOS binary.

The exe venv installs the pins in [`requirements-exe.txt`](../requirements-exe.txt) with `--no-binary charset-normalizer` so Nuitka compiles the pure-Python package into the binary.
Charset detection's binary search is the pure-Python `bisect` module, which Nuitka compiles into the binary.
CPython still ships native extensions (`python314.dll`, `unicodedata.pyd`, and similar).
The bootstrap extracts them to `{CACHE_DIR}/{COMPANY}/{PRODUCT}/{VERSION}` (`%LOCALAPPDATA%\BatchLang\Blinter\<version>\` on Windows, `~/.cache/BatchLang/Blinter/<version>` on Linux, and `~/Library/Caches/BatchLang/Blinter/<version>` on macOS) and loads them from disk.
`--file-version` and `--product-version` are passed on every OS so `{VERSION}` is set.
The build nofollows unused `ssl`, `socket`, and `wmi` modules, plus optional `bz2`, `lzma`, `zstd`, `hashlib`, `decimal`, and `select`, so those extensions and `libcrypto` stay out of the payload.
The executable is unsigned, so some antivirus ML engines may still flag the extract-then-load pattern.

The build enables LTO, bundles the MSVC runtime DLLs on Windows with `--include-windows-runtime-dlls=yes`, uses `--onefile-cache-mode=cached` for faster relaunch and a stable path for Windows Firewall, and does **not** use UPX. The release publishes:

- `Blinter-vVERSION-Windows-x64.zip` and `Blinter-vVERSION-Windows-arm64.zip`
- `Blinter-vVERSION-Linux-x64.tar.gz` and `Blinter-vVERSION-Linux-arm64.tar.gz`
- `Blinter-vVERSION-macOS-arm64.tar.gz` and `Blinter-vVERSION-macOS-x64.tar.gz`
- `SHA256SUMS` for those archives

Each archive contains a folder of the same name. Windows executables are `blinter.exe`.
Linux and macOS executables are `blinter`, with the executable bit stored in the tar.
`install_blinter.cmd` is the Windows installer.
The architecture argument is optional: with none it picks the native build from `PROCESSOR_ARCHITECTURE` (or `PROCESSOR_ARCHITEW6432` for a 32-bit or emulated shell), and `x64` or `arm64` overrides that.
Any other argument downloads nothing. It downloads `Blinter-<tag>-Windows-<arch>.zip`.
`arm64` is refused on a non-ARM64 PC. On ARM64, `x64` is allowed and runs through Prism emulation.

`install_blinter.sh` and `uninstall_blinter.sh` are the Linux and macOS companions.
They follow the same rules as the Windows scripts: an optional `x64` or `arm64` argument that defaults to the native build (on Apple Silicon this is `arm64` even from a shell running under Rosetta), no root, an unverifiable download is refused, and a failed upgrade restores the previous install.
They differ where the platform does:

- The latest tag comes from the redirect of `releases/latest`, and the digest comes from the release `SHA256SUMS`, so the script needs no JSON parser and does not use the rate-limited GitHub API.
- `arm64` is refused on a non-ARM host. `x64` is refused on ARM Linux, which has no emulation layer, and allowed on Apple Silicon through Rosetta. Linux also needs glibc 2.39 or newer, matching the build floor.
- The install goes to `${XDG_DATA_HOME:-$HOME/.local/share}/blinter/bin`, with `installed_release.txt` beside it. The first line is the release tag and the second is `x64` or `arm64`. The new binary is staged and renamed into place, because overwriting a running binary fails on Linux.
- PATH is set by a block between `# >>> blinter >>>` and `# <<< blinter <<<`. The installer always writes `~/.profile`, creates `~/.zshrc` on macOS when it is missing, and updates `~/.bashrc`, `~/.bash_profile`, and a Linux `~/.zshrc` only when those files already exist.
- Both scripts carry the same awk filter that strips the block, so the uninstaller removes exactly what the installer wrote and a block with no end marker is reported rather than truncating the file.
- The uninstaller does not stop running processes, because deleting a running executable is safe on Linux and macOS.

Both scripts stay compatible with Bash 3.2, the version macOS ships.
`.shellcheckrc` configures ShellCheck, and `scripts/verify.py` runs it on every `.sh` file in `scripts/` and every stand-in command in `tests/unix_stubs/`.
`tests/test_unix_installer_scripts.py` runs the scripts under bash with those stand-ins for `curl`, `uname`, `id`, `getconf`, `sysctl` and `chmod`.
The `chmod` stand-in rejects options after the mode, as macOS does.
`scripts/test_install_scripts.sh` installs and uninstalls the real latest release, and the `quality-unix` CI job runs it on Linux and macOS, x64 and arm64.

### winget

`BatchLang.Blinter` in `microsoft/winget-pkgs` points at the two Windows zips.
Each installer node is `InstallerType: zip` with `NestedInstallerType: portable`, `RelativeFilePath: Blinter-vVERSION-Windows-<arch>\blinter.exe` and `PortableCommandAlias: blinter`.
winget places the exe under `%LOCALAPPDATA%\Microsoft\WinGet\Packages` and links `blinter` into its `Links` folder on `PATH`.

The first version is submitted by hand with `wingetcreate new <x64-zip-url> <arm64-zip-url>`, because `wingetcreate update` needs an existing package.
A volunteer moderator must approve that pull request, and new packages are reviewed oldest first, so it can wait weeks or months.
Releases made in the meantime are not submitted. The `publish-winget` job does not start until `WINGET_PUBLISH_ENABLED` is true, so it logs nothing during that wait. Running `python scripts/publish_winget.py` by hand while the first pull request is open logs a warning and returns without submitting.
After that pull request merges, set the repository variable `WINGET_PUBLISH_ENABLED` to `true` and document `winget install BatchLang.Blinter` in the README install and uninstall sections.
Run `VERSION=<version> python scripts/publish_winget.py` once by hand to add any release the first pull request did not cover.

`scripts/publish_winget.py` runs in the `publish-winget` job of `CI.yml`, after `create-release`. A release created with `GITHUB_TOKEN` cannot start a separate release-triggered workflow, so the job is part of the same pipeline. It:

- skips a version that already has a manifest in winget-pkgs or an open pull request, because a rebuilt release asset (`confirm_release`) has a different hash
- fails when the package is missing and no pull request for it is open, since the first submission must be made by hand
- after submitting, polls the pull request for up to 30 minutes until the `license/cla` status succeeds, and replies `@microsoft-github-policy-service agree` as soon as the Microsoft CLA bot asks the token owner to sign. A signature covers every later pull request from the same account, so the status normally passes at once and the poll ends
- downloads the pinned `wingetcreate` release with `gh` and checks its SHA-256 before running it
- runs `wingetcreate update BatchLang.Blinter` with both zips and an `|x64` or `|arm64` override on each URL. `wingetcreate` finds the versioned `blinter.exe` folder in the new zip by file name
- reads the token from `WINGET_CREATE_GITHUB_TOKEN`, never from an argument, since `--token` can reach logs

The token is a classic personal access token with the `public_repo` scope (fine-grained tokens are not supported).
It is stored as the `WINGET_CREATE_GITHUB_TOKEN` secret of the `winget` GitHub environment.
The job has `continue-on-error: true`, and nothing depends on it, so a winget failure cannot fail the release.
`uv run python scripts/publish_winget.py --dry-run --out <dir>` writes the updated manifests without submitting them.

winget-pkgs rejects a package that any of its validation scans flags, and the executable is unsigned (see above).
An antivirus false positive therefore blocks acceptance until it is cleared with the vendor.

People who already have Python can keep using the PyPI wheel.
