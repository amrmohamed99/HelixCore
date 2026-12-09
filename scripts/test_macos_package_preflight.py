"""Offline tests for macOS host and helper preflight; no Mac or keys needed."""

from contextlib import redirect_stdout
import io
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

import check_macos_build_host as host
import stage_macos_tools as stage


class MacHostTest(TestCase):
    def setUp(self):
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(host.sys, "platform", "darwin"))
        self.enterContext(patch.object(host.sys, "version_info", (3, 12)))
        self.machine = self.enterContext(patch.object(host.platform, "machine", return_value="arm64"))
        self.enterContext(patch.object(host.platform, "python_version", return_value="3.12.1"))
        self.which = self.enterContext(patch.object(host.shutil, "which", side_effect=lambda name: f"/bin/{name}"))
        self.results = {("sw_vers", "-productVersion"): "15.1"}
        self.runner = self.enterContext(patch.object(host, "run", side_effect=lambda *args: self.results.get(args, "")))

    def test_unprivileged_check_does_not_inspect_keys(self):
        host.check_host("arm64", False)
        self.assertIn("native arm64", self.output.getvalue())
        self.assertFalse(any(call.args[0] == "security" for call in self.runner.call_args_list))

    def test_rejects_nonmac_and_wrong_architecture(self):
        with patch.object(host.sys, "platform", "linux"), self.assertRaisesRegex(RuntimeError, "native macOS"):
            host.check_host("arm64", False)
        with self.assertRaisesRegex(RuntimeError, "Expected native x86_64"):
            host.check_host("x64", False)

    def test_refuses_rosetta_but_accepts_confirmed_intel(self):
        self.machine.return_value = "x86_64"
        key = ("sysctl", "-n", "sysctl.proc_translated")
        self.results[key] = "1"
        with self.assertRaisesRegex(RuntimeError, "Rosetta"):
            host.check_host("x64", False)
        self.results[key] = ""
        self.results[("sysctl", "-n", "hw.cputype")] = "7"
        host.check_host("x64", False)

    def test_missing_apple_tool_fails(self):
        self.which.side_effect = lambda name: None if name == "codesign" else f"/bin/{name}"
        with self.assertRaisesRegex(RuntimeError, "codesign"):
            host.check_host("arm64", False)

    def test_check_identity_without_leaking_label_or_fingerprint(self):
        key = ("security", "find-identity", "-v", "-p", "codesigning")
        self.results[key] = '1) 123ABC "Apple Development: DO NOT PRINT"'
        with self.assertRaisesRegex(RuntimeError, "No valid Developer ID Application"):
            host.check_host("arm64", True)
        self.results[key] = '1) 123ABC "Developer ID Application: DO NOT PRINT"'
        host.check_host("arm64", True)
        self.assertNotIn("DO NOT PRINT", self.output.getvalue())
        self.assertNotIn("123ABC", self.output.getvalue())


class MachoHelperTest(TestCase):
    def test_header_accepts_matching_executable_only(self):
        with TemporaryDirectory() as directory:
            binary = Path(directory) / "vina"
            binary.write_bytes(struct.pack("<IIIIIIII", 0xFEEDFACF, 0x01000007, 3, 2, 0, 0, 0, 0))
            stage.verify_macho(binary, "x64")
            with self.assertRaisesRegex(ValueError, "thin macOS arm64 executable"):
                stage.verify_macho(binary, "arm64")
            binary.write_bytes(struct.pack("<IIIIIIII", 0xFEEDFACF, 0x01000007, 3, 6, 0, 0, 0, 0))
            with self.assertRaisesRegex(ValueError, "thin macOS x64 executable"):
                stage.verify_macho(binary, "x64")


if __name__ == "__main__":
    main()
