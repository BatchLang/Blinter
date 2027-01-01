#!/usr/bin/env python3
"""Submit a Blinter release to the Windows Package Manager community repository.

Reads ``VERSION`` from the environment and updates ``BatchLang.Blinter`` in
``microsoft/winget-pkgs`` with the x64 and arm64 Windows release zips. The
package is already published; each new release is an update of that package.

``WINGET_CREATE_GITHUB_TOKEN`` (a classic personal access token with the
``public_repo`` scope) authenticates both ``wingetcreate`` and ``gh``. It is
passed through the environment only, never on a command line. A version that
already has a manifest or an open pull request is skipped, because replacing a
release asset changes its hash. Manifests are written locally and checked for
schema 1.28.0 and the expected package fields before a pull request is opened.
After submitting, the script answers the Microsoft CLA bot if it asks the token
owner to sign. ``--dry-run`` writes the updated manifests to ``--out`` instead
of submitting them.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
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
MANIFEST_VERSION = "1.28.0"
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
_VALIDATE_TIMEOUT_SECONDS = 300
_SHA256_RE = re.compile(r"^[0-9A-Fa-f]{64}\Z")
_SCHEMA_COMMENT_RE = re.compile(r"^#\s*yaml-language-server:\s*\$schema=(\S+)\s*$")
_SCALAR_RE = re.compile(r"^([A-Za-z][A-Za-z0-9]*):\s*(.*?)\s*$")
_VERSION_MANIFEST = f"{PACKAGE_IDENTIFIER}.yaml"
_INSTALLER_MANIFEST = f"{PACKAGE_IDENTIFIER}.installer.yaml"
_LOCALE_MANIFEST = f"{PACKAGE_IDENTIFIER}.locale.en-US.yaml"
_EXPECTED_MANIFESTS = (_VERSION_MANIFEST, _INSTALLER_MANIFEST, _LOCALE_MANIFEST)
_SCHEMA_URLS = {
    "version": (
        f"https://aka.ms/winget-manifest.version.{MANIFEST_VERSION}.schema.json"
    ),
    "installer": (
        f"https://aka.ms/winget-manifest.installer.{MANIFEST_VERSION}.schema.json"
    ),
    "defaultLocale": (
        "https://aka.ms/winget-manifest.defaultLocale."
        f"{MANIFEST_VERSION}.schema.json"
    ),
}
_PORTABLE_ALIAS = "blinter"
_DEFAULT_LOCALE = "en-US"
_PUBLISHER = "BatchLang"
_PACKAGE_NAME = "Blinter"
_LICENSE = "AGPL-3.0-or-later"
_INSTALLER_TYPE = "zip"
_NESTED_INSTALLER_TYPE = "portable"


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


def nested_installer_path(version: str, architecture: str) -> str:
    """Return the zip-relative path of ``blinter.exe`` for ``architecture``."""
    tag = release_tag(version)
    return f"Blinter-{tag}-Windows-{architecture}\\blinter.exe"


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
    out_dir: Path,
) -> list[str]:
    """Return the ``wingetcreate update`` command line that writes manifests."""
    command = [
        str(executable),
        "update",
        PACKAGE_IDENTIFIER,
        "--version",
        version,
        "--release-notes-url",
        release_notes_url(version),
        "--no-open",
        "--out",
        str(out_dir),
    ]
    # --urls takes several values, so it goes last.
    command.append("--urls")
    command.extend(f"{url}|{arch}" for arch, url in installer_urls(version))
    return command


def submit_command(executable: Path, manifest_dir: Path) -> list[str]:
    """Return the ``wingetcreate submit`` command line for a validated directory."""
    return [
        str(executable),
        "submit",
        str(manifest_dir),
        "--no-open",
    ]


def generated_manifest_directory(out_dir: Path, version: str) -> Path:
    """Return the directory that holds the three generated manifest files."""
    release_tag(version)
    matches: list[Path] = []
    for version_manifest in out_dir.rglob(_VERSION_MANIFEST):
        parent = version_manifest.parent
        if all((parent / name).is_file() for name in _EXPECTED_MANIFESTS):
            matches.append(parent)
    unique = sorted({path.resolve() for path in matches})
    if len(unique) != 1:
        raise SystemExit(
            f"wingetcreate wrote {len(unique)} complete manifest directories "
            f"under {out_dir} for {PACKAGE_IDENTIFIER} {version}"
        )
    found = unique[0]
    if found.name != version:
        raise SystemExit(
            f"Generated manifest directory {found} does not end with version {version}"
        )
    logger.info("Generated manifests are in %s", found)
    return found


def _read_manifest_text(path: Path) -> str:
    """Return the UTF-8 text of a generated manifest."""
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SystemExit(f"Could not read manifest {path}: {exc}") from exc


def _unquote(value: str) -> str:
    """Strip matching single or double quotes from a YAML scalar."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value


def parse_manifest(text: str) -> tuple[str | None, dict[str, str]]:
    """Return the ``$schema`` URL and top-level scalar fields of a manifest."""
    schema: str | None = None
    fields: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        schema_match = _SCHEMA_COMMENT_RE.fullmatch(line)
        if schema_match is not None:
            schema = schema_match.group(1)
            continue
        if line.startswith("#") or line.startswith("-"):
            continue
        scalar = _SCALAR_RE.fullmatch(line)
        if scalar is None:
            continue
        key, value = scalar.group(1), scalar.group(2)
        if value:
            fields[key] = _unquote(value)
    return schema, fields


def parse_installers(text: str) -> list[dict[str, str]]:
    """Return installer nodes from an installer manifest."""
    installers: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("- Architecture:"):
            current = {
                "Architecture": _unquote(stripped.split(":", maxsplit=1)[1].strip())
            }
            installers.append(current)
            continue
        if current is None:
            continue
        nested = _SCALAR_RE.fullmatch(stripped.lstrip("- ").strip())
        if nested is None:
            continue
        key, value = nested.group(1), nested.group(2)
        if (
            key
            in {
                "Architecture",
                "RelativeFilePath",
                "PortableCommandAlias",
                "InstallerUrl",
                "InstallerSha256",
            }
            and value
        ):
            current[key] = _unquote(value)
    return installers


def _expect(
    errors: list[str],
    path: Path,
    fields: Mapping[str, str],
    key: str,
    expected: str,
) -> None:
    """Record a mismatch when ``fields[key]`` is not ``expected``."""
    actual = fields.get(key)
    if actual != expected:
        errors.append(f"{path.name}: {key} is {actual!r}, expected {expected!r}")


def _validate_common(
    errors: list[str],
    path: Path,
    parsed: tuple[str | None, dict[str, str]],
    version: str,
    manifest_type: str,
) -> None:
    """Check identifier, version, schema and manifest type on one file."""
    schema, fields = parsed
    expected_schema = _SCHEMA_URLS[manifest_type]
    if schema != expected_schema:
        errors.append(
            f"{path.name}: $schema is {schema!r}, expected {expected_schema!r}"
        )
    _expect(errors, path, fields, "PackageIdentifier", PACKAGE_IDENTIFIER)
    _expect(errors, path, fields, "PackageVersion", version)
    _expect(errors, path, fields, "ManifestType", manifest_type)
    _expect(errors, path, fields, "ManifestVersion", MANIFEST_VERSION)


def _validate_installer_nodes(
    errors: list[str], path: Path, text: str, version: str
) -> None:
    """Check both Windows installer nodes against the release zips."""
    expected_urls = dict(installer_urls(version))
    found: dict[str, dict[str, str]] = {}
    for installer in parse_installers(text):
        architecture = installer.get("Architecture", "")
        if architecture in found:
            errors.append(f"{path.name}: duplicate installer for {architecture}")
            continue
        found[architecture] = installer
    if set(found) != set(WINDOWS_ARCHITECTURES):
        errors.append(
            f"{path.name}: architectures are {sorted(found)}, "
            f"expected {list(WINDOWS_ARCHITECTURES)}"
        )
    for architecture in WINDOWS_ARCHITECTURES:
        node = found.get(architecture)
        if node is None:
            continue
        expected_path = nested_installer_path(version, architecture)
        if node.get("RelativeFilePath") != expected_path:
            errors.append(
                f"{path.name}: {architecture} RelativeFilePath is "
                f"{node.get('RelativeFilePath')!r}, expected {expected_path!r}"
            )
        if node.get("PortableCommandAlias") != _PORTABLE_ALIAS:
            errors.append(
                f"{path.name}: {architecture} PortableCommandAlias is "
                f"{node.get('PortableCommandAlias')!r}, "
                f"expected {_PORTABLE_ALIAS!r}"
            )
        if node.get("InstallerUrl") != expected_urls[architecture]:
            errors.append(
                f"{path.name}: {architecture} InstallerUrl is "
                f"{node.get('InstallerUrl')!r}, "
                f"expected {expected_urls[architecture]!r}"
            )
        digest = node.get("InstallerSha256", "")
        if _SHA256_RE.fullmatch(digest) is None:
            errors.append(
                f"{path.name}: {architecture} InstallerSha256 is not a "
                f"64-character hex digest: {digest!r}"
            )


def validate_manifests(manifest_dir: Path, version: str) -> None:
    """Fail unless ``manifest_dir`` holds a complete 1.28.0 Blinter manifest."""
    release_tag(version)
    yaml_files = sorted(path.name for path in manifest_dir.glob("*.yaml"))
    if yaml_files != sorted(_EXPECTED_MANIFESTS):
        raise SystemExit(
            f"{manifest_dir} contains {yaml_files}, expected "
            f"{sorted(_EXPECTED_MANIFESTS)}"
        )
    errors: list[str] = []
    version_path = manifest_dir / _VERSION_MANIFEST
    installer_path = manifest_dir / _INSTALLER_MANIFEST
    locale_path = manifest_dir / _LOCALE_MANIFEST
    version_parsed = parse_manifest(_read_manifest_text(version_path))
    installer_text = _read_manifest_text(installer_path)
    installer_parsed = parse_manifest(installer_text)
    locale_parsed = parse_manifest(_read_manifest_text(locale_path))
    _validate_common(errors, version_path, version_parsed, version, "version")
    _expect(errors, version_path, version_parsed[1], "DefaultLocale", _DEFAULT_LOCALE)
    _validate_common(errors, installer_path, installer_parsed, version, "installer")
    _expect(
        errors, installer_path, installer_parsed[1], "InstallerType", _INSTALLER_TYPE
    )
    _expect(
        errors,
        installer_path,
        installer_parsed[1],
        "NestedInstallerType",
        _NESTED_INSTALLER_TYPE,
    )
    _validate_installer_nodes(errors, installer_path, installer_text, version)
    _validate_common(errors, locale_path, locale_parsed, version, "defaultLocale")
    locale_fields = locale_parsed[1]
    _expect(errors, locale_path, locale_fields, "PackageLocale", _DEFAULT_LOCALE)
    _expect(errors, locale_path, locale_fields, "Publisher", _PUBLISHER)
    _expect(errors, locale_path, locale_fields, "PackageName", _PACKAGE_NAME)
    _expect(errors, locale_path, locale_fields, "License", _LICENSE)
    _expect(
        errors,
        locale_path,
        locale_fields,
        "ReleaseNotesUrl",
        release_notes_url(version),
    )
    if errors:
        for error in errors:
            logger.error("%s", error)
        raise SystemExit(
            "Generated winget manifests failed validation:\n" + "\n".join(errors)
        )
    logger.info(
        "Validated %s manifests for %s %s",
        MANIFEST_VERSION,
        PACKAGE_IDENTIFIER,
        version,
    )


def validate_with_winget(manifest_dir: Path) -> None:
    """Run ``winget validate`` when the Windows Package Manager client is installed."""
    executable = shutil.which("winget")
    if executable is None:
        logger.info("winget is not on PATH; skipping winget validate")
        return
    completed = _run(
        [executable, "validate", "--manifest", str(manifest_dir)],
        timeout=_VALIDATE_TIMEOUT_SECONDS,
    )
    if completed.returncode != 0:
        detail = _output_text(completed) or "no output"
        raise SystemExit(f"winget validate failed: {detail}")
    logger.info("winget validate accepted %s", manifest_dir)


def _require_success(completed: subprocess.CompletedProcess[str], action: str) -> None:
    """Raise ``SystemExit`` when a wingetcreate command fails."""
    if completed.returncode == 0:
        return
    detail = _output_text(completed) or "no output"
    logger.error("%s failed (%s): %s", action, completed.returncode, detail)
    raise SystemExit(f"{action} failed: {detail}")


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
    if version_in_winget_pkgs(version, token):
        logger.info("Nothing to do: the version is already published")
        return
    pending = open_pull_requests(version, token)
    if pending:
        logger.info("Nothing to do: a pull request is already open: %s", pending[0])
        return
    submit_output = ""
    with tempfile.TemporaryDirectory(prefix="blinter-winget-") as work:
        work_path = Path(work)
        executable = download_wingetcreate(work_path)
        generate_root = out_dir if out_dir is not None else work_path / "manifests"
        generate_root.mkdir(parents=True, exist_ok=True)
        updated = _run(
            update_command(executable, version, out_dir=generate_root),
            timeout=_SUBMIT_TIMEOUT_SECONDS,
            env=dict(os.environ),
        )
        _require_success(updated, "wingetcreate update")
        manifest_dir = generated_manifest_directory(generate_root, version)
        validate_manifests(manifest_dir, version)
        validate_with_winget(manifest_dir)
        logger.info(
            "wingetcreate update finished for %s %s", PACKAGE_IDENTIFIER, version
        )
        if dry_run:
            return
        submitted = _run(
            submit_command(executable, manifest_dir),
            timeout=_SUBMIT_TIMEOUT_SECONDS,
            env=dict(os.environ),
        )
        _require_success(submitted, "wingetcreate submit")
        submit_output = f"{submitted.stdout or ''}\n{submitted.stderr or ''}"
    match = _PR_URL_RE.search(submit_output)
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
