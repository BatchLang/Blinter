#!/usr/bin/env python3
"""Submit a Blinter release to the Windows Package Manager community repository.

Reads ``VERSION`` from the environment and runs ``wingetcreate update`` for
``BatchLang.Blinter`` with the x64 and arm64 Windows release zips. The package
must already exist in ``microsoft/winget-pkgs``; the first version is submitted
by hand with ``wingetcreate new``.

``WINGET_CREATE_GITHUB_TOKEN`` (a classic personal access token with the
``public_repo`` scope) authenticates both ``wingetcreate`` and ``gh``. It is
passed through the environment only, never on a command line. A version that
already has a manifest or an open pull request is skipped, because replacing a
release asset changes its hash. While the package is not in winget-pkgs yet and
its first pull request is open, the run logs a warning and skips. After
submitting, the script answers the Microsoft CLA bot if it asks the token owner
to sign. ``--dry-run`` writes the updated manifests to
``--out`` instead of submitting them.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

logger = logging.getLogger(__name__)

PACKAGE_IDENTIFIER = "BatchLang.Blinter"
RELEASE_REPOSITORY = "BatchLang/Blinter"
WINGET_PKGS_REPOSITORY = "microsoft/winget-pkgs"
WINGETCREATE_REPOSITORY = "microsoft/winget-create"
WINGETCREATE_TAG = "v1.28.1.0"
WINGETCREATE_ASSET = "wingetcreate.exe"
# SHA-256 of the pinned wingetcreate.exe release asset (GitHub release digest).
WINGETCREATE_SHA256 = "63d980ba79e97042395bd6eb5992c2db9e01e9e7a8a22958a95c288f27310413"
WINDOWS_ARCHITECTURES: tuple[str, ...] = ("x64", "arm64")
_VERSION_ENV = "VERSION"
_TOKEN_ENV = "WINGET_CREATE_GITHUB_TOKEN"
_VERSION_RE = re.compile(r"^[0-9A-Za-z._+-]+\Z")
_NOT_FOUND_MARKER = "http 404"
_PR_URL_RE = re.compile(r"https://github\.com/microsoft/winget-pkgs/pull/\d+")
_NEEDS_CLA_LABEL = "Needs-CLA"
_NEEDS_CLA_MARKER = "msftbot/needsCLA"
_CLA_AGREE_COMMENT = "@microsoft-github-policy-service agree"
_CLA_STATUS_CONTEXT = "license/cla"
_CLA_POLL_SECONDS = 1800
_CLA_POLL_INTERVAL_SECONDS = 30
_LOOKUP_TIMEOUT_SECONDS = 120
_DOWNLOAD_TIMEOUT_SECONDS = 300
_SUBMIT_TIMEOUT_SECONDS = 900
_FIRST_SUBMISSION_HINT = (
    f"{PACKAGE_IDENTIFIER} must already exist in {WINGET_PKGS_REPOSITORY}. "
    "Submit the first version with `wingetcreate new`."
)


def _configure_logging() -> None:
    """Send progress to stderr without duplicating handlers."""
    if logging.getLogger().handlers:
        logger.setLevel(logging.INFO)
        return
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s: %(message)s",
        stream=sys.stderr,
    )


def release_tag(version: str) -> str:
    """Return ``v<version>`` when ``version`` is safe to embed in a URL."""
    logger.info("Validating version %r", version)
    if not version:
        raise SystemExit(f"{_VERSION_ENV} is empty")
    if _VERSION_RE.fullmatch(version) is None:
        raise SystemExit(f"{_VERSION_ENV} contains unexpected characters: {version}")
    return f"v{version}"


def installer_urls(version: str) -> tuple[tuple[str, str], ...]:
    """Return ``(architecture, url)`` for each Windows release zip."""
    tag = release_tag(version)
    base = f"https://github.com/{RELEASE_REPOSITORY}/releases/download/{tag}"
    return tuple(
        (arch, f"{base}/Blinter-{tag}-Windows-{arch}.zip")
        for arch in WINDOWS_ARCHITECTURES
    )


def release_notes_url(version: str) -> str:
    """Return the GitHub release page for ``version``."""
    return (
        f"https://github.com/{RELEASE_REPOSITORY}/releases/tag/{release_tag(version)}"
    )


def manifest_directory(version: str | None = None) -> str:
    """Return the winget-pkgs directory of the package, or of ``version`` when given."""
    publisher, package = PACKAGE_IDENTIFIER.split(".", maxsplit=1)
    package_path = f"manifests/{publisher[0].lower()}/{publisher}/{package}"
    if version is None:
        return package_path
    release_tag(version)
    return f"{package_path}/{version}"


def _output_text(completed: subprocess.CompletedProcess[str]) -> str:
    """Return stripped stderr, otherwise stripped stdout."""
    stderr = (completed.stderr or "").strip()
    if stderr:
        return stderr
    return (completed.stdout or "").strip()


def _run(
    command: Sequence[str],
    *,
    timeout: int,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``command`` and return the completed process."""
    logger.info("Running %s", " ".join(command))
    try:
        completed = subprocess.run(
            list(command),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        logger.error("%s timed out after %s seconds", command[0], timeout)
        raise SystemExit(f"{command[0]} timed out after {timeout} seconds") from exc
    except OSError as exc:
        logger.error("Could not run %s: %s", command[0], exc)
        raise SystemExit(f"Could not run {command[0]}: {exc}") from exc
    logger.info("%s exited %s", command[0], completed.returncode)
    detail = _output_text(completed)
    if detail:
        logger.info("%s output: %s", command[0], detail[:1000])
    return completed


def _gh_environment(token: str) -> dict[str, str]:
    """Return the process environment with ``gh`` authenticated as ``token``."""
    environment = dict(os.environ)
    if token:
        environment["GH_TOKEN"] = token
    return environment


def _manifest_path_exists(path: str, token: str) -> bool:
    """Return whether ``path`` exists in ``microsoft/winget-pkgs``."""
    completed = _run(
        ["gh", "api", f"repos/{WINGET_PKGS_REPOSITORY}/contents/{path}"],
        timeout=_LOOKUP_TIMEOUT_SECONDS,
        env=_gh_environment(token),
    )
    if completed.returncode == 0:
        logger.info("%s exists in winget-pkgs", path)
        return True
    combined = f"{completed.stderr or ''}\n{completed.stdout or ''}".casefold()
    if _NOT_FOUND_MARKER in combined:
        logger.info("%s does not exist in winget-pkgs", path)
        return False
    detail = _output_text(completed) or "no output"
    raise SystemExit(f"Could not look up {path} in winget-pkgs: {detail}")


def version_in_winget_pkgs(version: str, token: str) -> bool:
    """Return whether ``microsoft/winget-pkgs`` already has a manifest for ``version``."""
    return _manifest_path_exists(manifest_directory(version), token)


def package_in_winget_pkgs(token: str) -> bool:
    """Return whether ``microsoft/winget-pkgs`` has any version of the package."""
    return _manifest_path_exists(manifest_directory(), token)


def _open_pull_request_urls(
    search: str, wanted: re.Pattern[str], token: str
) -> list[str]:
    """Return URLs of open winget-pkgs pull requests whose title matches ``wanted``."""
    completed = _run(
        [
            "gh",
            "pr",
            "list",
            "--repo",
            WINGET_PKGS_REPOSITORY,
            "--state",
            "open",
            "--search",
            search,
            "--json",
            "title,url",
        ],
        timeout=_LOOKUP_TIMEOUT_SECONDS,
        env=_gh_environment(token),
    )
    if completed.returncode != 0:
        detail = _output_text(completed) or "no output"
        raise SystemExit(f"Could not list open winget-pkgs pull requests: {detail}")
    try:
        listed: object = json.loads(completed.stdout or "[]")
    except json.JSONDecodeError as exc:
        raise SystemExit(
            f"gh returned invalid JSON for the pull request list: {exc}"
        ) from exc
    if not isinstance(listed, list):
        raise SystemExit("gh returned an unexpected pull request list")
    urls: list[str] = []
    for entry in listed:
        if not isinstance(entry, dict):
            continue
        title = entry.get("title")
        url = entry.get("url")
        if isinstance(title, str) and isinstance(url, str) and wanted.search(title):
            urls.append(url)
    logger.info("Matching open pull requests for %r: %s", search, urls)
    return urls


def open_pull_requests(version: str, token: str) -> list[str]:
    """Return URLs of open winget-pkgs pull requests that add ``version``."""
    wanted = re.compile(
        rf"{re.escape(PACKAGE_IDENTIFIER)}\s+version\s+{re.escape(version)}(?![\w.])",
        re.IGNORECASE,
    )
    return _open_pull_request_urls(
        f"{PACKAGE_IDENTIFIER} {version} in:title", wanted, token
    )


def open_package_pull_requests(token: str) -> list[str]:
    """Return URLs of open winget-pkgs pull requests for any version of the package."""
    wanted = re.compile(rf"{re.escape(PACKAGE_IDENTIFIER)}\s+version\s", re.IGNORECASE)
    return _open_pull_request_urls(f"{PACKAGE_IDENTIFIER} in:title", wanted, token)


def cla_requested(pull_request: dict[str, object]) -> bool:
    """Return whether the CLA bot asked for a signature and nobody has agreed yet."""
    labels = pull_request.get("labels")
    comments = pull_request.get("comments")
    label_names = {
        label.get("name")
        for label in (labels if isinstance(labels, list) else [])
        if isinstance(label, dict)
    }
    bodies = [
        comment.get("body", "")
        for comment in (comments if isinstance(comments, list) else [])
        if isinstance(comment, dict)
    ]
    requested = _NEEDS_CLA_LABEL in label_names or any(
        isinstance(body, str) and _NEEDS_CLA_MARKER in body for body in bodies
    )
    agreed = any(
        isinstance(body, str) and body.strip().casefold() == _CLA_AGREE_COMMENT
        for body in bodies
    )
    return requested and not agreed


def read_pull_request(pr_url: str, token: str) -> dict[str, object]:
    """Return the labels, comments and checks of the pull request at ``pr_url``."""
    completed = _run(
        ["gh", "pr", "view", pr_url, "--json", "labels,comments,statusCheckRollup"],
        timeout=_LOOKUP_TIMEOUT_SECONDS,
        env=_gh_environment(token),
    )
    if completed.returncode != 0:
        raise SystemExit(f"Could not read {pr_url}: {_output_text(completed)}")
    try:
        data: object = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise SystemExit(f"gh returned invalid JSON for {pr_url}: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"gh returned unexpected data for {pr_url}")
    return {str(key): value for key, value in data.items()}


def cla_check_passed(pull_request: dict[str, object]) -> bool:
    """Return whether the ``license/cla`` status on the pull request succeeded."""
    rollup = pull_request.get("statusCheckRollup")
    return any(
        isinstance(check, dict)
        and check.get("context") == _CLA_STATUS_CONTEXT
        and check.get("state") == "SUCCESS"
        for check in (rollup if isinstance(rollup, list) else [])
    )


def ensure_cla_signed(pr_url: str, token: str) -> bool:
    """Reply ``agree`` when the CLA bot asks the token owner to sign.

    The time the bot needs to react is not documented, so the pull request is
    polled until the ``license/cla`` status succeeds or the poll window ends.
    An account that already signed gets a passing status without any request,
    which ends the poll at once. Returns whether a comment was posted. Problems
    are logged and never raised: the pull request exists, and a missing
    signature only delays it.
    """
    deadline = time.monotonic() + _CLA_POLL_SECONDS
    posted = False
    while True:
        try:
            pull_request = read_pull_request(pr_url, token)
        except SystemExit as exc:
            logger.warning("Skipping the CLA check: %s", exc)
            return posted
        if cla_check_passed(pull_request):
            logger.info("The CLA check passed on %s", pr_url)
            return posted
        if not posted and cla_requested(pull_request):
            commented = _run(
                ["gh", "pr", "comment", pr_url, "--body", _CLA_AGREE_COMMENT],
                timeout=_LOOKUP_TIMEOUT_SECONDS,
                env=_gh_environment(token),
            )
            if commented.returncode != 0:
                logger.warning("Could not post the CLA agreement on %s", pr_url)
                return False
            logger.info("Posted the CLA agreement on %s", pr_url)
            posted = True
        if time.monotonic() >= deadline:
            logger.warning(
                "The CLA check on %s did not pass within %s seconds",
                pr_url,
                _CLA_POLL_SECONDS,
            )
            return posted
        time.sleep(_CLA_POLL_INTERVAL_SECONDS)


def _sha256(path: Path) -> str:
    """Return the lowercase SHA-256 hex digest of ``path``."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def download_wingetcreate(directory: Path) -> Path:
    """Download the pinned ``wingetcreate.exe`` into ``directory`` and verify it."""
    completed = _run(
        [
            "gh",
            "release",
            "download",
            WINGETCREATE_TAG,
            "--repo",
            WINGETCREATE_REPOSITORY,
            "--pattern",
            WINGETCREATE_ASSET,
            "--dir",
            str(directory),
            "--clobber",
        ],
        timeout=_DOWNLOAD_TIMEOUT_SECONDS,
        env=_gh_environment(""),
    )
    if completed.returncode != 0:
        detail = _output_text(completed) or "no output"
        raise SystemExit(
            f"Could not download wingetcreate {WINGETCREATE_TAG}: {detail}"
        )
    executable = directory / WINGETCREATE_ASSET
    if not executable.is_file():
        raise SystemExit(f"wingetcreate download did not produce {executable}")
    actual = _sha256(executable)
    logger.info("wingetcreate SHA-256 %s", actual)
    if actual != WINGETCREATE_SHA256:
        executable.unlink()
        raise SystemExit(
            f"wingetcreate {WINGETCREATE_TAG} hash mismatch: expected "
            f"{WINGETCREATE_SHA256}, got {actual}"
        )
    return executable


def update_command(
    executable: Path,
    version: str,
    *,
    submit: bool,
    out_dir: Path | None,
) -> list[str]:
    """Return the ``wingetcreate update`` command line for ``version``."""
    command = [
        str(executable),
        "update",
        PACKAGE_IDENTIFIER,
        "--version",
        version,
        "--release-notes-url",
        release_notes_url(version),
        "--no-open",
    ]
    if out_dir is not None:
        command.extend(["--out", str(out_dir)])
    if submit:
        command.append("--submit")
    # --urls takes several values, so it goes last.
    command.append("--urls")
    command.extend(f"{url}|{arch}" for arch, url in installer_urls(version))
    return command


def publish_winget(
    version: str,
    *,
    dry_run: bool = False,
    out_dir: Path | None = None,
) -> None:
    """Submit ``version`` to winget-pkgs, or write its manifests when dry-running."""
    token = os.environ.get(_TOKEN_ENV, "")
    if not dry_run and not token:
        raise SystemExit(f"{_TOKEN_ENV} must be set")
    if dry_run and out_dir is None:
        raise SystemExit("--dry-run needs --out DIR")
    logger.info("Publishing %s %s dry_run=%s", PACKAGE_IDENTIFIER, version, dry_run)
    if not package_in_winget_pkgs(token):
        waiting = open_package_pull_requests(token)
        if waiting:
            logger.warning(
                "Nothing to do: %s is not in winget-pkgs yet and its first pull "
                "request is still open: %s. Submit this version by hand after "
                "that pull request merges.",
                PACKAGE_IDENTIFIER,
                waiting[0],
            )
            return
        raise SystemExit(_FIRST_SUBMISSION_HINT)
    if version_in_winget_pkgs(version, token):
        logger.info("Nothing to do: the version is already published")
        return
    pending = open_pull_requests(version, token)
    if pending:
        logger.info("Nothing to do: a pull request is already open: %s", pending[0])
        return
    with tempfile.TemporaryDirectory(prefix="blinter-winget-") as work:
        executable = download_wingetcreate(Path(work))
        command = update_command(
            executable, version, submit=not dry_run, out_dir=out_dir
        )
        completed = _run(command, timeout=_SUBMIT_TIMEOUT_SECONDS, env=dict(os.environ))
    if completed.returncode != 0:
        detail = _output_text(completed) or "no output"
        logger.error("wingetcreate failed (%s): %s", completed.returncode, detail)
        raise SystemExit(
            f"wingetcreate update failed: {detail}\n{_FIRST_SUBMISSION_HINT}"
        )
    logger.info("wingetcreate update finished for %s %s", PACKAGE_IDENTIFIER, version)
    if dry_run:
        return
    match = _PR_URL_RE.search(f"{completed.stdout or ''}\n{completed.stderr or ''}")
    if match is None:
        logger.warning(
            "wingetcreate printed no pull request URL; skipping the CLA check"
        )
        return
    logger.info("Submitted %s", match.group(0))
    ensure_cla_signed(match.group(0), token)


def _parse_arguments(argv: Sequence[str]) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(
        description=(
            f"Submit a Blinter release to winget-pkgs. Reads {_VERSION_ENV} "
            f"from the environment; {_TOKEN_ENV} is required unless --dry-run."
        )
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="write manifests to --out instead of submitting a pull request",
    )
    parser.add_argument("--out", type=Path, help="directory for dry-run manifests")
    return parser.parse_args(list(argv))


def main(argv: Sequence[str] | None = None) -> None:
    """Publish the release described by the process environment."""
    _configure_logging()
    args = _parse_arguments(sys.argv[1:] if argv is None else argv)
    version = os.environ.get(_VERSION_ENV, "")
    publish_winget(version, dry_run=args.dry_run, out_dir=args.out)


if __name__ == "__main__":
    main()
