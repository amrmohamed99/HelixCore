#!/usr/bin/env python3
"""Offline contract tests for the unsigned macOS Universal release path."""

from __future__ import annotations

import plistlib
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_macos_universal_dmg import native_host_arch, validate_app  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "macos-universal-unsigned.yml"
BUILDER = ROOT / "frontend" / "electron-builder.macos-universal-unsigned.yml"
MAIN_TS = ROOT / "frontend" / "electron" / "main.ts"


class WorkflowContractTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        cls.data = yaml.safe_load(cls.text)

    def test_dispatch_read_only_and_no_publishing(self):
        trigger = self.data.get("on", self.data.get(True))
        self.assertEqual(trigger, {"workflow_dispatch": None})
        self.assertEqual(self.data["permissions"], {"contents": "read"})
        self.assertNotIn("notarytool", self.text)
        self.assertNotIn("codesign", self.text)
        self.assertNotIn("CSC_LINK", self.text)
        self.assertNotIn("release upload", self.text.lower())

    def test_native_and_verify_matrices(self):
        native = self.data["jobs"]["native-backend"]["strategy"]["matrix"]["include"]
        verify = self.data["jobs"]["verify-dmg-native"]["strategy"]["matrix"]["include"]
        self.assertEqual({row["runner"] for row in native}, {"macos-15-intel", "macos-15"})
        self.assertEqual({row["runner"] for row in verify}, {"macos-15-intel", "macos-15"})
        self.assertIn("package-universal", self.data["jobs"]["verify-dmg-native"]["needs"])

    def test_artifact_transport_is_tar_and_checkouts_drop_credentials(self):
        self.assertGreaterEqual(self.text.count("persist-credentials: false"), 3)
        self.assertGreaterEqual(self.text.count("tar -czf"), 2)
        self.assertIn("tar -xzf", self.text)
        self.assertIn("shasum -a 256 -c SHA256SUMS.txt", self.text)
        self.assertIn("--arch \"${{ matrix.arch }}\"", self.text)


class BuilderContractTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = BUILDER.read_text(encoding="utf-8")
        cls.data = yaml.safe_load(cls.text)

    def test_unsigned_universal_flags_and_artifact_name(self):
        mac = self.data["mac"]
        self.assertFalse(mac["hardenedRuntime"])
        self.assertFalse(mac["forceCodeSigning"])
        self.assertIsNone(mac["identity"])
        target = mac["target"][0]
        self.assertEqual(target["target"], "dmg")
        self.assertEqual(target["arch"], ["universal"])
        self.assertEqual(self.data["dmg"]["sign"], False)
        self.assertFalse(self.data["dmg"]["writeUpdateInfo"])
        self.assertIn('HelixCore-${version}-macos-universal.${ext}', self.text)

    def test_resources_and_universal_merge_guard(self):
        self.assertIn("${env.HELIX_UNIVERSAL_STAGE}/backend/x64", self.text)
        self.assertIn("${env.HELIX_UNIVERSAL_STAGE}/backend/arm64", self.text)
        self.assertIn("${env.HELIX_UNIVERSAL_STAGE}/tools", self.text)
        for required in ("HelixCore-MIT.txt", "THIRD_PARTY_LICENSES.md", "LICENSE.AutoDock-Vina.txt", "resources/icon.png"):
            self.assertIn(required, self.text)
        self.assertIn("x64ArchFiles", self.text)
        self.assertIn("singleArchFiles", self.text)


class SmokeLogicTest(TestCase):
    def _app(self) -> tuple[Path, dict[str, set[str]]]:
        root = Path(self.enterContext(TemporaryDirectory()))
        app = root / "Helix Core.app"
        resources = app / "Contents" / "Resources"
        (app / "Contents" / "MacOS").mkdir(parents=True)
        (resources / "tools").mkdir(parents=True)
        (resources / "licenses").mkdir(parents=True)
        for path in (
            resources / "licenses" / "HelixCore-MIT.txt",
            resources / "licenses" / "THIRD_PARTY_LICENSES.md",
            resources / "tools" / "LICENSE.AutoDock-Vina.txt",
        ):
            path.write_text("license\n", encoding="utf-8")
        paths = {
            app / "Contents" / "MacOS" / "Helix Core": {"x86_64", "arm64"},
            resources / "tools" / "vina": {"x86_64", "arm64"},
        }
        for name, arch in (("x64", "x86_64"), ("arm64", "arm64")):
            tree = resources / "backend" / name / "_internal"
            tree.mkdir(parents=True)
            backend = tree.parent / "backend"
            extension = tree / f"_{name}.so"
            backend.write_bytes(b"binary")
            extension.write_bytes(b"binary")
            paths[backend] = {arch}
            paths[extension] = {arch}
        with (app / "Contents" / "Info.plist").open("wb") as stream:
            plistlib.dump({"CFBundleShortVersionString": "1.0.0"}, stream)
        for path in paths:
            path.touch(exist_ok=True)
        return app, paths

    def test_version_and_arch_selection(self):
        app, paths = self._app()
        runner = lambda path: paths[path]
        receipt = validate_app(app, "1.0.0", runner)
        self.assertEqual(receipt["version"], "1.0.0")
        self.assertEqual(receipt["backend"]["x64"]["binary_arches"], ["x86_64"])
        with self.assertRaisesRegex(ValueError, "version"):
            validate_app(app, "9.9.9", runner)

    def test_missing_license_detection(self):
        app, paths = self._app()
        (app / "Contents" / "Resources" / "licenses" / "THIRD_PARTY_LICENSES.md").unlink()
        with self.assertRaisesRegex(ValueError, "license"):
            validate_app(app, "1.0.0", lambda path: paths[path])

    def test_single_arch_contamination_detection(self):
        app, paths = self._app()
        contaminated = next(path for path in paths if path.name == "_arm64.so")
        paths[contaminated] = {"x86_64", "arm64"}
        with self.assertRaisesRegex(ValueError, "contamination"):
            validate_app(app, "1.0.0", lambda path: paths[path])

    def test_arch_selection_rejects_rosetta_and_accepts_native(self):
        with self.assertRaisesRegex(RuntimeError, "Rosetta"):
            with patch("smoke_macos_universal_dmg.sys.platform", "darwin"):
                native_host_arch("x64", machine="arm64", translated="1")
        with patch("smoke_macos_universal_dmg.sys.platform", "darwin"):
            self.assertEqual(native_host_arch("arm64", machine="arm64", translated=""), "arm64")


class MainAndBuildTest(TestCase):
    def test_darwin_backend_arch_fallback_is_present(self):
        text = MAIN_TS.read_text(encoding="utf-8")
        self.assertIn("process.platform === 'darwin'", text)
        self.assertIn("path.join(projectRoot, 'backend', process.arch, backendName)", text)
        self.assertIn("fs.existsSync(archBackendExe)", text)
        self.assertIn("standardBackendExe", text)

    def test_macho_zerofill_detector_and_repair(self):
        import struct
        import tempfile
        from fix_macos_macho_zerofill import find_bad_zerofill_sections, repair_file

        # Build minimal synthetic Mach-O 64-bit binary with one LC_SEGMENT_64 and one __DATA/__thread_bss (0x12) section.
        header = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 6, 1, 72 + 80, 0, 0)
        seg_cmd = struct.pack("<II16sQQQQIIII", 0x19, 72 + 80, b"__DATA".ljust(16, b"\x00"), 0, 0, 0, 0, 3, 3, 1, 0)
        sect = struct.pack(
            "<16s16sQQIIIIIIII",
            b"__thread_bss".ljust(16, b"\x00"),
            b"__DATA".ljust(16, b"\x00"),
            0, 16, 115000, 3, 0, 0, 0x12, 0, 0, 0,
        )
        blob = header + seg_cmd + sect
        self.assertEqual(len(find_bad_zerofill_sections(blob)), 1)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "_spropack.so"
            target.write_bytes(blob)
            repaired = repair_file(target, resign=False)
            self.assertEqual(len(repaired), 1)
            self.assertEqual(find_bad_zerofill_sections(target.read_bytes()), [])

    def test_frontend_build(self):
        npm = "npm.cmd" if os.name == "nt" else "npm"
        result = subprocess.run([npm, "run", "build"], cwd=ROOT / "frontend", check=False,
                                capture_output=True, text=True)
        if result.stdout:
            print(result.stdout, end="")
        if result.stderr:
            print(result.stderr, end="", file=sys.stderr)
        # The managed Windows sandbox can deny esbuild's child process with
        # EPERM. Native CI and an unrestricted local shell still fail normally.
        if result.returncode and "spawn EPERM" in (result.stdout + result.stderr):
            self.skipTest("Windows sandbox denied esbuild child process (spawn EPERM)")
        self.assertEqual(result.returncode, 0)


if __name__ == "__main__":
    main()
