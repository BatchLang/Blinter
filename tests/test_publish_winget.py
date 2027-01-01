"""Tests for scripts/publish_winget.py and its CI job."""

import hashlib
from pathlib import Path
import subprocess
from typing import Any

import pytest
from pytest_mock import MockerFixture

from scripts.publish_github_release import release_archive_names
from scripts import publish_winget as winget_module
from scripts.publish_winget import (
    MANIFEST_VERSION,
    PACKAGE_IDENTIFIER,
    download_wingetcreate,
    ensure_cla_signed,
    generated_manifest_directory,
    installer_urls,
    manifest_directory,
    nested_installer_path,
    open_pull_requests,
    parse_manifest,
    publish_winget,
    release_notes_url,
    release_tag as winget_release_tag,
    submit_command,
    update_command,
    validate_manifests,
    validate_with_winget,
    version_in_winget_pkgs,
)

_VERSION = "1.2.3"
_REPO_ROOT = Path(__file__).resolve().parent.parent
_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "CI.yml"
_SHA256 = "A" * 64


def _completed(
    code: int,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    """Return a finished subprocess."""
    return subprocess.CompletedProcess(
        args=["gh"],
        returncode=code,
        stdout=stdout,
        stderr=stderr,
    )


def _argv(mock_call: Any) -> list[str]:
    """Return the command list from a ``subprocess.run`` call."""
    command = mock_call.args[0]
    assert isinstance(command, list)
    parts: list[str] = []
    for part in command:
        assert isinstance(part, str)
        parts.append(part)
    return parts


_WINGET_TOKEN = "winget-secret-token"
_WINGETCREATE_BYTES = b"wingetcreate"
_WINGETCREATE_SHA256 = hashlib.sha256(_WINGETCREATE_BYTES).hexdigest()
_CLA_PASSED_PULL_REQUEST = (
    '{"labels": [], "comments": [], '
    '"statusCheckRollup": [{"context": "license/cla", "state": "SUCCESS"}]}'
)
_WINGET_PR = (
    '[{"title": "New version: BatchLang.Blinter version 1.2.3", '
    '"url": "https://github.com/microsoft/winget-pkgs/pull/1"}]'
)


def _schema_comment(manifest_type: str, version: str = MANIFEST_VERSION) -> str:
    """Return the yaml-language-server schema comment for ``manifest_type``."""
    return (
        "# yaml-language-server: $schema="
        f"https://aka.ms/winget-manifest.{manifest_type}.{version}.schema.json"
    )


def _version_manifest(version: str, **overrides: str) -> str:
    """Return a version manifest, with optional field overrides."""
    fields = {
        "schema": _schema_comment("version"),
        "PackageIdentifier": PACKAGE_IDENTIFIER,
        "PackageVersion": version,
        "DefaultLocale": "en-US",
        "ManifestType": "version",
        "ManifestVersion": MANIFEST_VERSION,
        **overrides,
    }
    return (
        f"{fields['schema']}\n\n"
        f"PackageIdentifier: {fields['PackageIdentifier']}\n"
        f"PackageVersion: {fields['PackageVersion']}\n"
        f"DefaultLocale: {fields['DefaultLocale']}\n"
        f"ManifestType: {fields['ManifestType']}\n"
        f"ManifestVersion: {fields['ManifestVersion']}\n"
    )


def _installer_node(version: str, architecture: str, **overrides: str) -> str:
    """Return one installer list item."""
    url = dict(installer_urls(version))[architecture]
    fields = {
        "RelativeFilePath": nested_installer_path(version, architecture),
        "PortableCommandAlias": "blinter",
        "InstallerUrl": url,
        "InstallerSha256": _SHA256,
        **overrides,
    }
    return (
        f"- Architecture: {architecture}\n"
        "  NestedInstallerFiles:\n"
        f"  - RelativeFilePath: {fields['RelativeFilePath']}\n"
        f"    PortableCommandAlias: {fields['PortableCommandAlias']}\n"
        f"  InstallerUrl: {fields['InstallerUrl']}\n"
        f"  InstallerSha256: {fields['InstallerSha256']}\n"
    )


def _installer_manifest(
    version: str,
    *,
    architectures: tuple[str, ...] = ("x64", "arm64"),
    node_overrides: dict[str, dict[str, str]] | None = None,
    **overrides: str,
) -> str:
    """Return an installer manifest, with optional field overrides."""
    fields = {
        "schema": _schema_comment("installer"),
        "PackageIdentifier": PACKAGE_IDENTIFIER,
        "PackageVersion": version,
        "InstallerType": "zip",
        "NestedInstallerType": "portable",
        "ManifestType": "installer",
        "ManifestVersion": MANIFEST_VERSION,
        **overrides,
    }
    nodes = []
    extras = node_overrides or {}
    for architecture in architectures:
        nodes.append(
            _installer_node(version, architecture, **extras.get(architecture, {}))
        )
    return (
        f"{fields['schema']}\n\n"
        f"PackageIdentifier: {fields['PackageIdentifier']}\n"
        f"PackageVersion: {fields['PackageVersion']}\n"
        f"InstallerType: {fields['InstallerType']}\n"
        f"NestedInstallerType: {fields['NestedInstallerType']}\n"
        "Installers:\n"
        f"{''.join(nodes)}"
        f"ManifestType: {fields['ManifestType']}\n"
        f"ManifestVersion: {fields['ManifestVersion']}\n"
    )


def _locale_manifest(version: str, **overrides: str) -> str:
    """Return a default-locale manifest, with optional field overrides."""
    fields = {
        "schema": _schema_comment("defaultLocale"),
        "PackageIdentifier": PACKAGE_IDENTIFIER,
        "PackageVersion": version,
        "PackageLocale": "en-US",
        "Publisher": "BatchLang",
        "PackageName": "Blinter",
        "License": "AGPL-3.0-or-later",
        "ReleaseNotesUrl": release_notes_url(version),
        "ManifestType": "defaultLocale",
        "ManifestVersion": MANIFEST_VERSION,
        **overrides,
    }
    return (
        f"{fields['schema']}\n\n"
        f"PackageIdentifier: {fields['PackageIdentifier']}\n"
        f"PackageVersion: {fields['PackageVersion']}\n"
        f"PackageLocale: {fields['PackageLocale']}\n"
        f"Publisher: {fields['Publisher']}\n"
        f"PackageName: {fields['PackageName']}\n"
        f"License: {fields['License']}\n"
        f"ReleaseNotesUrl: {fields['ReleaseNotesUrl']}\n"
        f"ManifestType: {fields['ManifestType']}\n"
        f"ManifestVersion: {fields['ManifestVersion']}\n"
    )


def write_manifests(
    directory: Path,
    version: str = _VERSION,
    *,
    version_text: str | None = None,
    installer_text: str | None = None,
    locale_text: str | None = None,
) -> Path:
    """Write a nested wingetcreate-style manifest tree and return the version dir."""
    manifest_dir = directory / "manifests" / "b" / "BatchLang" / "Blinter" / version
    manifest_dir.mkdir(parents=True, exist_ok=True)
    (manifest_dir / f"{PACKAGE_IDENTIFIER}.yaml").write_text(
        version_text if version_text is not None else _version_manifest(version),
        encoding="utf-8",
    )
    (manifest_dir / f"{PACKAGE_IDENTIFIER}.installer.yaml").write_text(
        installer_text if installer_text is not None else _installer_manifest(version),
        encoding="utf-8",
    )
    (manifest_dir / f"{PACKAGE_IDENTIFIER}.locale.en-US.yaml").write_text(
        locale_text if locale_text is not None else _locale_manifest(version),
        encoding="utf-8",
    )
    return manifest_dir


class TestPublishWinget:
    """The winget-pkgs submission script and its workflow wiring."""

    @pytest.fixture(autouse=True)
    def _winget_environment(
        self, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
    ) -> None:
        """Provide a fake token and keep tests off a real winget client."""
        monkeypatch.setenv("WINGET_CREATE_GITHUB_TOKEN", _WINGET_TOKEN)
        mocker.patch("scripts.publish_winget.shutil.which", return_value=None)

    def test_installer_urls_match_release_asset_names(self) -> None:
        """Both Windows zips use the names the release publisher uploads."""
        urls = dict(installer_urls(_VERSION))
        assert set(urls) == {"x64", "arm64"}
        published = set(release_archive_names(_VERSION))
        for arch, url in urls.items():
            name = url.rsplit("/", maxsplit=1)[1]
            assert name == f"Blinter-v{_VERSION}-Windows-{arch}.zip"
            assert name in published
            assert url.startswith(
                "https://github.com/BatchLang/Blinter/releases/download/v1.2.3/"
            )

    def test_release_notes_url_points_at_tag(self) -> None:
        """The release notes link names the tag page."""
        assert release_notes_url(_VERSION).endswith("/releases/tag/v1.2.3")

    def test_manifest_directory_follows_winget_layout(self) -> None:
        """The version directory is manifests/<letter>/<publisher>/<package>/<v>."""
        assert manifest_directory(_VERSION) == "manifests/b/BatchLang/Blinter/1.2.3"
        assert manifest_directory() == "manifests/b/BatchLang/Blinter"

    @pytest.mark.parametrize("version", ["", "1.2.3/../x", "1 2", "1.2.3\\x"])
    def test_release_tag_rejects_unsafe_versions(self, version: str) -> None:
        """A version cannot change the download URL or manifest path."""
        with pytest.raises(SystemExit):
            winget_release_tag(version)

    def test_version_lookup_reports_published_version(
        self, mocker: MockerFixture
    ) -> None:
        """A successful contents lookup means the version already exists."""
        run = mocker.patch(
            "scripts.publish_winget.subprocess.run",
            return_value=_completed(0, "[]"),
        )
        assert version_in_winget_pkgs(_VERSION, _WINGET_TOKEN) is True
        command = _argv(run.call_args)
        assert command[:2] == ["gh", "api"]
        assert command[2].endswith("manifests/b/BatchLang/Blinter/1.2.3")
        assert run.call_args.kwargs["env"]["GH_TOKEN"] == _WINGET_TOKEN

    def test_version_lookup_reports_missing_version(
        self, mocker: MockerFixture
    ) -> None:
        """A 404 means the version is new."""
        mocker.patch(
            "scripts.publish_winget.subprocess.run",
            return_value=_completed(1, stderr="gh: Not Found (HTTP 404)"),
        )
        assert version_in_winget_pkgs(_VERSION, _WINGET_TOKEN) is False

    def test_version_lookup_fails_loudly_on_other_errors(
        self, mocker: MockerFixture
    ) -> None:
        """An API failure is not treated as a missing version."""
        mocker.patch(
            "scripts.publish_winget.subprocess.run",
            return_value=_completed(1, stderr="HTTP 500 server error"),
        )
        with pytest.raises(SystemExit, match="Could not look up"):
            version_in_winget_pkgs(_VERSION, _WINGET_TOKEN)

    def test_open_pull_requests_match_exact_version(
        self, mocker: MockerFixture
    ) -> None:
        """A PR for 1.2.30 or another package is not a PR for 1.2.3."""
        listing = (
            '[{"title": "New version: BatchLang.Blinter version 1.2.30", "url": "u30"},'
            '{"title": "New version: Other.Blinter version 1.2.3", "url": "uother"},'
            '{"title": "New version: BatchLang.Blinter version 1.2.3", "url": "u3"},'
            '"junk", {"title": 5, "url": "x"}]'
        )
        mocker.patch(
            "scripts.publish_winget.subprocess.run",
            return_value=_completed(0, listing),
        )
        assert open_pull_requests(_VERSION, _WINGET_TOKEN) == ["u3"]

    @pytest.mark.parametrize(
        ("completed", "message"),
        [
            (_completed(1, stderr="boom"), "Could not list open"),
            (_completed(0, "not json"), "invalid JSON"),
            (_completed(0, "{}"), "unexpected pull request list"),
        ],
    )
    def test_open_pull_request_lookup_errors(
        self,
        mocker: MockerFixture,
        completed: subprocess.CompletedProcess[str],
        message: str,
    ) -> None:
        """A failed or malformed PR listing stops the run."""
        mocker.patch("scripts.publish_winget.subprocess.run", return_value=completed)
        with pytest.raises(SystemExit, match=message):
            open_pull_requests(_VERSION, _WINGET_TOKEN)

    def test_run_failures_exit_with_context(self, mocker: MockerFixture) -> None:
        """A missing gh or a timeout becomes a clear exit message."""
        mocker.patch(
            "scripts.publish_winget.subprocess.run",
            side_effect=FileNotFoundError("gh"),
        )
        with pytest.raises(SystemExit, match="Could not run gh"):
            version_in_winget_pkgs(_VERSION, "")
        mocker.patch(
            "scripts.publish_winget.subprocess.run",
            side_effect=subprocess.TimeoutExpired("gh", 1),
        )
        with pytest.raises(SystemExit, match="timed out"):
            version_in_winget_pkgs(_VERSION, "")

    def _fake_download(self, mocker: MockerFixture, payload: bytes) -> Any:
        """Patch ``gh release download`` to write ``payload`` into ``--dir``."""

        def run(
            command: list[str], **_kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            target = Path(command[command.index("--dir") + 1])
            (target / "wingetcreate.exe").write_bytes(payload)
            return _completed(0)

        return mocker.patch("scripts.publish_winget.subprocess.run", side_effect=run)

    def test_download_accepts_pinned_hash(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        """A download that matches the pinned digest is returned."""
        mocker.patch("scripts.publish_winget.WINGETCREATE_SHA256", _WINGETCREATE_SHA256)
        self._fake_download(mocker, _WINGETCREATE_BYTES)
        executable = download_wingetcreate(tmp_path)
        assert executable == tmp_path / "wingetcreate.exe"
        assert executable.read_bytes() == _WINGETCREATE_BYTES

    def test_download_rejects_hash_mismatch(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        """A tampered download is deleted and the run stops."""
        mocker.patch("scripts.publish_winget.WINGETCREATE_SHA256", _WINGETCREATE_SHA256)
        self._fake_download(mocker, b"tampered")
        with pytest.raises(SystemExit, match="hash mismatch"):
            download_wingetcreate(tmp_path)
        assert not (tmp_path / "wingetcreate.exe").exists()

    def test_download_failure_exits(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        """A failed gh download stops the run."""
        mocker.patch(
            "scripts.publish_winget.subprocess.run",
            return_value=_completed(1, stderr="no such release"),
        )
        with pytest.raises(SystemExit, match="Could not download wingetcreate"):
            download_wingetcreate(tmp_path)

    def test_download_without_file_exits(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        """gh reporting success without the asset is still a failure."""
        mocker.patch(
            "scripts.publish_winget.subprocess.run", return_value=_completed(0)
        )
        with pytest.raises(SystemExit, match="did not produce"):
            download_wingetcreate(tmp_path)

    def test_pinned_hash_is_a_sha256_digest(self) -> None:
        """The pinned wingetcreate digest is a lowercase SHA-256 value."""
        assert len(winget_module.WINGETCREATE_SHA256) == 64
        assert (
            winget_module.WINGETCREATE_SHA256
            == winget_module.WINGETCREATE_SHA256.lower()
        )
        int(winget_module.WINGETCREATE_SHA256, 16)

    def test_update_command_writes_both_architectures(self, tmp_path: Path) -> None:
        """The update writes manifests for both zips and never submits."""
        command = update_command(Path("wingetcreate.exe"), _VERSION, out_dir=tmp_path)
        assert command[1:4] == ["update", PACKAGE_IDENTIFIER, "--version"]
        assert "--submit" not in command
        assert command[command.index("--out") + 1] == str(tmp_path)
        urls = command[command.index("--urls") + 1 :]
        assert [url.rsplit("|", maxsplit=1)[1] for url in urls] == ["x64", "arm64"]
        assert not any(_WINGET_TOKEN in part or "--token" in part for part in command)

    def test_submit_command_keeps_the_token_off_the_command_line(
        self, tmp_path: Path
    ) -> None:
        """Submission names the manifest directory and never a token."""
        command = submit_command(Path("wingetcreate.exe"), tmp_path)
        assert command[1] == "submit"
        assert command[2] == str(tmp_path)
        assert "--no-open" in command
        assert "--token" not in command

    def test_parse_manifest_reads_schema_and_scalars(self) -> None:
        """Comments, lists and blank values do not hide the required fields."""
        schema, fields = parse_manifest(_version_manifest(_VERSION))
        assert schema is not None and schema.endswith("version.1.28.0.schema.json")
        assert fields["PackageVersion"] == _VERSION
        quoted = 'PackageName: "Blinter"\nEmpty:\n'
        _schema, quoted_fields = parse_manifest(quoted)
        assert quoted_fields["PackageName"] == "Blinter"
        assert "Empty" not in quoted_fields

    def test_validate_manifests_accepts_the_published_shape(
        self, tmp_path: Path
    ) -> None:
        """A complete 1.28.0 tree for this version passes."""
        validate_manifests(write_manifests(tmp_path), _VERSION)

    def test_generated_manifest_directory_finds_the_nested_tree(
        self, tmp_path: Path
    ) -> None:
        """wingetcreate's nested output directory is the one that is submitted."""
        expected = write_manifests(tmp_path)
        assert generated_manifest_directory(tmp_path, _VERSION) == expected.resolve()

    def test_generated_manifest_directory_requires_one_complete_tree(
        self, tmp_path: Path
    ) -> None:
        """Zero or two complete trees are both submission errors."""
        with pytest.raises(SystemExit, match="0 complete manifest directories"):
            generated_manifest_directory(tmp_path, _VERSION)
        write_manifests(tmp_path)
        write_manifests(tmp_path / "other")
        with pytest.raises(SystemExit, match="2 complete manifest directories"):
            generated_manifest_directory(tmp_path, _VERSION)

    def test_generated_manifest_directory_requires_the_version_folder(
        self, tmp_path: Path
    ) -> None:
        """The directory name must be the version being published."""
        write_manifests(tmp_path, "9.9.9")
        with pytest.raises(SystemExit, match="does not end with version"):
            generated_manifest_directory(tmp_path, _VERSION)

    def test_validate_manifests_rejects_an_old_schema(self, tmp_path: Path) -> None:
        """Schema 1.10.0 is the failure that blocked the first winget-pkgs PR."""
        write_manifests(
            tmp_path,
            version_text=_version_manifest(
                _VERSION,
                schema=_schema_comment("version", "1.10.0"),
                ManifestVersion="1.10.0",
            ),
        )
        with pytest.raises(SystemExit, match="ManifestVersion"):
            validate_manifests(
                generated_manifest_directory(tmp_path, _VERSION), _VERSION
            )

    def test_validate_manifests_rejects_a_wrong_schema_url(
        self, tmp_path: Path
    ) -> None:
        """The $schema comment must name 1.28.0 even when ManifestVersion does."""
        write_manifests(
            tmp_path,
            installer_text=_installer_manifest(
                _VERSION, schema=_schema_comment("installer", "1.10.0")
            ),
        )
        with pytest.raises(SystemExit, match=r"\$schema"):
            validate_manifests(
                generated_manifest_directory(tmp_path, _VERSION), _VERSION
            )

    def test_validate_manifests_rejects_the_wrong_package_version(
        self, tmp_path: Path
    ) -> None:
        """PackageVersion must match the release being submitted."""
        write_manifests(
            tmp_path,
            locale_text=_locale_manifest(_VERSION, PackageVersion="1.2.4"),
        )
        with pytest.raises(SystemExit, match="PackageVersion"):
            validate_manifests(
                generated_manifest_directory(tmp_path, _VERSION), _VERSION
            )

    def test_validate_manifests_rejects_a_missing_architecture(
        self, tmp_path: Path
    ) -> None:
        """Both Windows architectures have to be present."""
        write_manifests(
            tmp_path,
            installer_text=_installer_manifest(_VERSION, architectures=("x64",)),
        )
        with pytest.raises(SystemExit, match="architectures"):
            validate_manifests(
                generated_manifest_directory(tmp_path, _VERSION), _VERSION
            )

    def test_validate_manifests_rejects_a_wrong_installer_url(
        self, tmp_path: Path
    ) -> None:
        """Each InstallerUrl must be the GitHub release zip for that architecture."""
        write_manifests(
            tmp_path,
            installer_text=_installer_manifest(
                _VERSION,
                node_overrides={
                    "x64": {"InstallerUrl": "https://example.invalid/x64.zip"}
                },
            ),
        )
        with pytest.raises(SystemExit, match="InstallerUrl"):
            validate_manifests(
                generated_manifest_directory(tmp_path, _VERSION), _VERSION
            )

    def test_validate_manifests_rejects_a_bad_hash(self, tmp_path: Path) -> None:
        """InstallerSha256 must be a 64-character hex digest."""
        write_manifests(
            tmp_path,
            installer_text=_installer_manifest(
                _VERSION, node_overrides={"arm64": {"InstallerSha256": "not-a-hash"}}
            ),
        )
        with pytest.raises(SystemExit, match="InstallerSha256"):
            validate_manifests(
                generated_manifest_directory(tmp_path, _VERSION), _VERSION
            )

    def test_validate_manifests_rejects_unexpected_yaml(self, tmp_path: Path) -> None:
        """A singleton or extra locale file is not the published package shape."""
        manifest_dir = write_manifests(tmp_path)
        (manifest_dir / "extra.yaml").write_text(
            "PackageName: extra\n", encoding="utf-8"
        )
        with pytest.raises(SystemExit, match="contains"):
            validate_manifests(manifest_dir, _VERSION)

    def test_validate_manifests_rejects_an_unreadable_file(
        self, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        """A manifest that cannot be read stops validation."""
        manifest_dir = write_manifests(tmp_path)
        mocker.patch(
            "pathlib.Path.read_text",
            side_effect=OSError("denied"),
        )
        with pytest.raises(SystemExit, match="Could not read manifest"):
            validate_manifests(manifest_dir, _VERSION)

    def test_winget_validate_is_skipped_when_winget_is_missing(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        """A machine without the client still relies on the field checks."""
        run = mocker.patch("scripts.publish_winget.subprocess.run")
        validate_with_winget(tmp_path)
        run.assert_not_called()

    def test_winget_validate_runs_when_winget_is_installed(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        """The official validator is invoked against the generated directory."""
        mocker.patch("scripts.publish_winget.shutil.which", return_value="winget")
        run = mocker.patch(
            "scripts.publish_winget.subprocess.run",
            return_value=_completed(0),
        )
        validate_with_winget(tmp_path)
        command = _argv(run.call_args)
        assert command[:3] == ["winget", "validate", "--manifest"]
        assert command[3] == str(tmp_path)

    def test_winget_validate_failure_stops_the_run(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        """A rejected manifest is not submitted."""
        mocker.patch("scripts.publish_winget.shutil.which", return_value="winget")
        mocker.patch(
            "scripts.publish_winget.subprocess.run",
            return_value=_completed(1, stderr="Manifest validation failed"),
        )
        with pytest.raises(SystemExit, match="winget validate failed"):
            validate_with_winget(tmp_path)

    def test_publish_requires_token(
        self, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
    ) -> None:
        """Submitting without a token fails before any process runs."""
        monkeypatch.delenv("WINGET_CREATE_GITHUB_TOKEN")
        run = mocker.patch("scripts.publish_winget.subprocess.run")
        with pytest.raises(SystemExit, match="WINGET_CREATE_GITHUB_TOKEN"):
            publish_winget(_VERSION)
        run.assert_not_called()

    def test_dry_run_requires_output_directory(self, mocker: MockerFixture) -> None:
        """A dry run needs somewhere to write manifests."""
        run = mocker.patch("scripts.publish_winget.subprocess.run")
        with pytest.raises(SystemExit, match="--out"):
            publish_winget(_VERSION, dry_run=True)
        run.assert_not_called()

    def _router(self, mocker: MockerFixture, **overrides: Any) -> Any:
        """Patch ``subprocess.run`` to answer every ``gh`` and wingetcreate call.

        Keyword overrides: ``version_exists``, ``open_prs``, ``update_stdout``,
        ``update_code``, ``submit_stdout``, ``submit_code``, ``pull_request``,
        ``version_text``, ``installer_text`` and ``locale_text``.
        """
        options: dict[str, Any] = {
            "version_exists": False,
            "open_prs": "[]",
            "update_stdout": "",
            "update_code": 0,
            "submit_stdout": "https://github.com/microsoft/winget-pkgs/pull/7\n",
            "submit_code": 0,
            "pull_request": '{"labels": [], "comments": []}',
            "version_text": None,
            "installer_text": None,
            "locale_text": None,
            **overrides,
        }
        version_exists: bool = options["version_exists"]
        mocker.patch("scripts.publish_winget.WINGETCREATE_SHA256", _WINGETCREATE_SHA256)
        mocker.patch("scripts.publish_winget._CLA_POLL_SECONDS", 0)

        def run(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            completed = _completed(0)
            if command[:3] == ["gh", "release", "download"]:
                target = Path(command[command.index("--dir") + 1])
                (target / "wingetcreate.exe").write_bytes(_WINGETCREATE_BYTES)
            elif command[:2] == ["gh", "api"]:
                exists = version_exists and command[2].endswith("/1.2.3")
                completed = (
                    _completed(0, "[]") if exists else _completed(1, stderr="HTTP 404")
                )
            elif command[:3] == ["gh", "pr", "list"]:
                completed = _completed(0, options["open_prs"])
            elif command[:3] == ["gh", "pr", "view"]:
                completed = _completed(0, options["pull_request"])
            elif command[1] == "update":
                if options["update_code"] == 0:
                    write_manifests(
                        Path(command[command.index("--out") + 1]),
                        version_text=options["version_text"],
                        installer_text=options["installer_text"],
                        locale_text=options["locale_text"],
                    )
                completed = _completed(options["update_code"], options["update_stdout"])
            elif command[1] == "submit":
                completed = _completed(options["submit_code"], options["submit_stdout"])
            elif command[:3] != ["gh", "pr", "comment"] and command[1] != "validate":
                raise AssertionError(f"unexpected command: {command}")
            return completed

        return mocker.patch("scripts.publish_winget.subprocess.run", side_effect=run)

    @staticmethod
    def _commands(spy: Any) -> list[list[str]]:
        """Return every command that ``subprocess.run`` received."""
        return [_argv(call) for call in spy.call_args_list]

    def test_publish_skips_version_already_in_winget_pkgs(
        self, mocker: MockerFixture
    ) -> None:
        """A merged version is never resubmitted."""
        spy = self._router(mocker, version_exists=True)
        publish_winget(_VERSION)
        assert len(self._commands(spy)) == 1

    def test_publish_skips_version_with_open_pull_request(
        self, mocker: MockerFixture
    ) -> None:
        """An open PR for the version blocks a duplicate submission."""
        spy = self._router(mocker, open_prs=_WINGET_PR)
        publish_winget(_VERSION)
        assert not any(command[1] == "update" for command in self._commands(spy))
        assert not any(
            command[:3] == ["gh", "release", "download"]
            for command in self._commands(spy)
        )

    def test_publish_submits_new_version(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        """A new version is validated locally, then submitted with the token in env."""
        spy = self._router(mocker)
        publish_winget(_VERSION, out_dir=tmp_path)
        commands = self._commands(spy)
        update = next(command for command in commands if command[1] == "update")
        submit = next(command for command in commands if command[1] == "submit")
        assert "--submit" not in update
        assert "--out" in update
        assert Path(submit[2]).name == _VERSION
        assert not any(
            _WINGET_TOKEN in part for command in commands for part in command
        )
        env = next(
            call.kwargs["env"]
            for call in spy.call_args_list
            if _argv(call)[1] == "submit"
        )
        assert env["WINGET_CREATE_GITHUB_TOKEN"] == _WINGET_TOKEN
        assert commands[-1][:3] == ["gh", "pr", "view"]

    def test_publish_does_not_submit_invalid_manifests(
        self, mocker: MockerFixture
    ) -> None:
        """A generated manifest with the old schema never becomes a pull request."""
        spy = self._router(
            mocker,
            version_text=_version_manifest(
                _VERSION,
                schema=_schema_comment("version", "1.10.0"),
                ManifestVersion="1.10.0",
            ),
        )
        with pytest.raises(SystemExit, match="failed validation"):
            publish_winget(_VERSION)
        assert not any(command[1] == "submit" for command in self._commands(spy))

    def test_publish_agrees_to_the_cla_when_the_bot_asks(
        self, mocker: MockerFixture
    ) -> None:
        """A needs-CLA pull request receives the agreement comment."""
        spy = self._router(
            mocker, pull_request='{"labels": [{"name": "Needs-CLA"}], "comments": []}'
        )
        publish_winget(_VERSION)
        comment = self._commands(spy)[-1]
        assert comment[:3] == ["gh", "pr", "comment"]
        assert comment[comment.index("--body") + 1] == (
            "@microsoft-github-policy-service agree"
        )

    def test_publish_dry_run_never_touches_a_pull_request(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        """A dry run writes and validates manifests and skips submission."""
        spy = self._router(mocker)
        publish_winget(_VERSION, dry_run=True, out_dir=tmp_path)
        commands = self._commands(spy)
        update = next(command for command in commands if command[1] == "update")
        assert "--submit" not in update
        assert not any(command[1] == "submit" for command in commands)
        assert not any(command[:3] == ["gh", "pr", "view"] for command in commands)
        generated_manifest_directory(tmp_path, _VERSION)

    def test_publish_without_pull_request_url_skips_the_cla_check(
        self, mocker: MockerFixture
    ) -> None:
        """A submission whose output has no PR link ends cleanly."""
        spy = self._router(mocker, submit_stdout="done\n")
        publish_winget(_VERSION)
        assert self._commands(spy)[-1][1] == "submit"

    def test_publish_update_failure_reports_wingetcreate(
        self, mocker: MockerFixture
    ) -> None:
        """A failing wingetcreate update stops before validation or submit."""
        spy = self._router(mocker, update_stdout="package not found", update_code=1)
        with pytest.raises(SystemExit, match="wingetcreate update failed"):
            publish_winget(_VERSION)
        assert not any(command[1] == "submit" for command in self._commands(spy))

    def test_publish_submit_failure_reports_wingetcreate(
        self, mocker: MockerFixture
    ) -> None:
        """A failing wingetcreate submit is reported after validation passed."""
        self._router(mocker, submit_stdout="denied", submit_code=1)
        with pytest.raises(SystemExit, match="wingetcreate submit failed"):
            publish_winget(_VERSION)

    @pytest.mark.parametrize(
        ("pull_request", "expected"),
        [
            ({"labels": [{"name": "Needs-CLA"}], "comments": []}, True),
            (
                {
                    "labels": [],
                    "comments": [{"body": "x msftbot/needsCLA y"}],
                },
                True,
            ),
            ({"labels": [{"name": "New-Package"}], "comments": []}, False),
            (
                {
                    "labels": [{"name": "Needs-CLA"}],
                    "comments": [
                        {"body": "@microsoft-github-policy-service agree"},
                    ],
                },
                False,
            ),
            ({"labels": "bad", "comments": "bad"}, False),
        ],
    )
    def test_cla_requested(
        self, pull_request: dict[str, object], expected: bool
    ) -> None:
        """Only an unanswered CLA request counts."""
        assert winget_module.cla_requested(pull_request) is expected

    def test_cla_check_ends_when_the_bot_never_asks(
        self, mocker: MockerFixture
    ) -> None:
        """No request within the window means the account already signed."""
        mocker.patch("scripts.publish_winget._CLA_POLL_SECONDS", 0)
        mocker.patch(
            "scripts.publish_winget.subprocess.run",
            return_value=_completed(0, '{"labels": [], "comments": []}'),
        )
        assert (
            ensure_cla_signed("https://example.invalid/pull/1", _WINGET_TOKEN) is False
        )

    def test_cla_check_polls_until_the_bot_asks(self, mocker: MockerFixture) -> None:
        """The pull request is re-read until the CLA request shows up."""
        mocker.patch("scripts.publish_winget._CLA_POLL_SECONDS", 1000)
        sleep = mocker.patch("scripts.publish_winget.time.sleep")
        run = mocker.patch(
            "scripts.publish_winget.subprocess.run",
            side_effect=[
                _completed(0, '{"labels": [], "comments": []}'),
                _completed(0, '{"labels": [{"name": "Needs-CLA"}], "comments": []}'),
                _completed(0),
                _completed(0, _CLA_PASSED_PULL_REQUEST),
            ],
        )
        assert (
            ensure_cla_signed("https://example.invalid/pull/1", _WINGET_TOKEN) is True
        )
        assert sleep.call_count == 2
        assert [_argv(call)[:3] for call in run.call_args_list][2] == [
            "gh",
            "pr",
            "comment",
        ]

    def test_cla_check_ends_at_once_when_the_status_already_passed(
        self, mocker: MockerFixture
    ) -> None:
        """A signed account needs no comment and no waiting."""
        sleep = mocker.patch("scripts.publish_winget.time.sleep")
        mocker.patch(
            "scripts.publish_winget.subprocess.run",
            return_value=_completed(0, _CLA_PASSED_PULL_REQUEST),
        )
        assert (
            ensure_cla_signed("https://example.invalid/pull/1", _WINGET_TOKEN) is False
        )
        sleep.assert_not_called()

    def test_cla_check_reports_a_comment_posted_before_the_window_ended(
        self, mocker: MockerFixture
    ) -> None:
        """The agreement counts as posted even if the status never turns green."""
        mocker.patch("scripts.publish_winget._CLA_POLL_SECONDS", 0)
        mocker.patch(
            "scripts.publish_winget.subprocess.run",
            side_effect=[
                _completed(0, '{"labels": [{"name": "Needs-CLA"}], "comments": []}'),
                _completed(0),
            ],
        )
        assert (
            ensure_cla_signed("https://example.invalid/pull/1", _WINGET_TOKEN) is True
        )

    @pytest.mark.parametrize(
        ("pull_request", "expected"),
        [
            (
                {"statusCheckRollup": [{"context": "license/cla", "state": "SUCCESS"}]},
                True,
            ),
            (
                {"statusCheckRollup": [{"context": "license/cla", "state": "PENDING"}]},
                False,
            ),
            (
                {"statusCheckRollup": [{"name": "agent", "conclusion": "SUCCESS"}]},
                False,
            ),
            ({"statusCheckRollup": "bad"}, False),
            ({}, False),
        ],
    )
    def test_cla_check_passed(
        self, pull_request: dict[str, object], expected: bool
    ) -> None:
        """Only a successful license/cla status counts."""
        assert winget_module.cla_check_passed(pull_request) is expected

    def test_cla_check_survives_lookup_and_comment_failures(
        self, mocker: MockerFixture
    ) -> None:
        """A failed read or comment is logged, never raised."""
        mocker.patch("scripts.publish_winget._CLA_POLL_SECONDS", 0)
        mocker.patch(
            "scripts.publish_winget.subprocess.run",
            return_value=_completed(1, stderr="boom"),
        )
        assert (
            ensure_cla_signed("https://example.invalid/pull/1", _WINGET_TOKEN) is False
        )
        mocker.patch(
            "scripts.publish_winget.subprocess.run",
            side_effect=[
                _completed(0, '{"labels": [{"name": "Needs-CLA"}], "comments": []}'),
                _completed(1, stderr="cannot comment"),
            ],
        )
        assert (
            ensure_cla_signed("https://example.invalid/pull/1", _WINGET_TOKEN) is False
        )

    @pytest.mark.parametrize(
        ("completed", "message"),
        [
            (_completed(0, "not json"), "invalid JSON"),
            (_completed(0, "[]"), "unexpected data"),
        ],
    )
    def test_read_pull_request_rejects_bad_data(
        self,
        mocker: MockerFixture,
        completed: subprocess.CompletedProcess[str],
        message: str,
    ) -> None:
        """Malformed pull request data stops the read."""
        mocker.patch("scripts.publish_winget.subprocess.run", return_value=completed)
        with pytest.raises(SystemExit, match=message):
            winget_module.read_pull_request("https://example.invalid/pull/1", "t")

    def test_main_reads_version_from_environment(
        self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """``main`` forwards VERSION and the dry-run flags."""
        monkeypatch.setenv("VERSION", _VERSION)
        publish = mocker.patch.object(winget_module, "publish_winget")
        winget_module.main(["--dry-run", "--out", str(tmp_path)])
        publish.assert_called_once_with(_VERSION, dry_run=True, out_dir=tmp_path)

    def test_workflow_job_always_runs_on_release_and_keeps_token_out_of_the_command(
        self,
    ) -> None:
        """The CI job follows create-release on every release and never fails it."""
        workflow = _WORKFLOW.read_text(encoding="utf-8")
        job = workflow.split("  publish-winget:", maxsplit=1)[1].split(
            "  publish-pypi:", maxsplit=1
        )[0]
        assert "needs: [check-version, create-release]" in job
        assert "should_release == 'true'" in job
        assert "WINGET_PUBLISH_ENABLED" not in job
        assert "continue-on-error: true" in job
        assert "name: winget" in job
        assert "runs-on: windows-latest" in job
        assert "run: python scripts/publish_winget.py" in job
        assert (
            "WINGET_CREATE_GITHUB_TOKEN: ${{ secrets.WINGET_CREATE_GITHUB_TOKEN }}"
            in job
        )
        assert "actions/setup-dotnet@" in job
        assert "--token" not in job
        for line in job.splitlines():
            if "uses:" in line:
                assert "@" in line and "# v" in line, line
        assert "publish-winget" not in workflow.split("  publish-pypi:", maxsplit=1)[1]
