"""Offline tests for the Windows tools manifest and downloader fallback."""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import fetch_tools


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_ARCHIVE_SHA256 = "8b7011ca757c222e295095c8d1efe5cfac53166896ff1bd0bdfb3cb91098f2b5"
PRIMARY_URL = "https://github.com/amrmohamed99/HelixCore/releases/download/v1.0.0/helixcore-tools-win-x64.zip"
FALLBACK_URL = "https://github.com/amrmohamed99/HelixCore/releases/download/v3.0.0/helixcore-tools-win-x64.zip"


class FetchToolsTest(unittest.TestCase):
    def test_release_metadata_and_entry_count(self):
        manifest = json.loads((ROOT / "tools_manifest.json").read_text(encoding="utf-8"))
        bundle = manifest["bundle"]
        self.assertEqual(bundle["release_tag"], "v1.0.0")
        self.assertEqual(bundle["url"], PRIMARY_URL)
        self.assertEqual(bundle["fallback_urls"], [FALLBACK_URL])
        self.assertEqual(bundle["archive_sha256"], EXPECTED_ARCHIVE_SHA256)
        self.assertEqual(len(manifest["files"]), 185)

    def test_metadata_versions(self):
        citation = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
        self.assertIn('version: "1.0.0"', citation)
        linux_manifest = json.loads(
            (ROOT / "linux_tools_manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(linux_manifest["generated_for"], "Helix Core v1.0.0")

    def _archive_and_manifest(self, directory: Path, archive_sha256: str | None = None):
        payload = b"offline test payload\n"
        payload_sha256 = hashlib.sha256(payload).hexdigest()
        archive = directory / "tools.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as handle:
            handle.writestr("tools/foo.txt", payload)
        archive_digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        manifest = {
            "bundle": {
                "asset": "tools.zip",
                "archive_root": "tools/",
                "url": "https://example.invalid/v1.0.0/tools.zip",
                "fallback_urls": ["https://example.invalid/v3.0.0/tools.zip"],
                "archive_sha256": archive_sha256 or archive_digest,
            },
            "files": {"foo.txt": {"sha256": payload_sha256, "bytes": len(payload)}},
        }
        manifest_path = directory / "manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        return archive, manifest_path

    def test_falls_back_after_primary_failure_and_verifies_archive(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            archive, manifest_path = self._archive_and_manifest(directory)
            destination = directory / "installed"
            primary = "https://example.invalid/v1.0.0/tools.zip"
            fallback = "https://example.invalid/v3.0.0/tools.zip"
            calls = []

            def fake_download(url, output):
                calls.append(url)
                if url == primary:
                    raise fetch_tools.ToolsError("HTTP 404 fetching primary")
                shutil.copyfile(archive, output)
                return archive.stat().st_size

            with patch.object(fetch_tools, "download", side_effect=fake_download):
                result = fetch_tools.main(
                    ["--manifest", str(manifest_path), "--dest", str(destination)]
                )

            self.assertEqual(result, fetch_tools.EXIT_OK)
            self.assertEqual(calls, [primary, fallback])
            self.assertEqual((destination / "foo.txt").read_bytes(), b"offline test payload\n")

    def test_explicit_url_does_not_use_manifest_fallback(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            _archive, manifest_path = self._archive_and_manifest(directory)
            calls = []

            def fake_download(url, _output):
                calls.append(url)
                raise fetch_tools.ToolsError("HTTP 404 fetching override")

            with patch.object(fetch_tools, "download", side_effect=fake_download):
                result = fetch_tools.main(
                    [
                        "--manifest",
                        str(manifest_path),
                        "--dest",
                        str(directory / "installed"),
                        "--url",
                        "https://example.invalid/explicit.zip",
                    ]
                )

            self.assertEqual(result, fetch_tools.EXIT_DOWNLOAD_FAILED)
            self.assertEqual(calls, ["https://example.invalid/explicit.zip"])

    def test_rejects_mismatched_archive_sha256(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            archive, manifest_path = self._archive_and_manifest(directory, "0" * 64)
            destination = directory / "installed"

            def fake_download(_url, output):
                shutil.copyfile(archive, output)
                return archive.stat().st_size

            with patch.object(fetch_tools, "download", side_effect=fake_download):
                result = fetch_tools.main(
                    ["--manifest", str(manifest_path), "--dest", str(destination)]
                )

            self.assertEqual(result, fetch_tools.EXIT_VERIFY_FAILED)
            self.assertFalse(destination.exists())

    def test_rejects_mismatched_member_sha256(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            archive, manifest_path = self._archive_and_manifest(directory)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["files"]["foo.txt"]["sha256"] = "f" * 64
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            destination = directory / "installed"

            def fake_download(_url, output):
                shutil.copyfile(archive, output)
                return archive.stat().st_size

            with patch.object(fetch_tools, "download", side_effect=fake_download):
                result = fetch_tools.main(
                    ["--manifest", str(manifest_path), "--dest", str(destination)]
                )

            self.assertEqual(result, fetch_tools.EXIT_VERIFY_FAILED)
            self.assertFalse(destination.exists())


if __name__ == "__main__":
    unittest.main()
