"""Offline controls for Linux packaging input validation (stdlib only)."""

import hashlib
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import check_linux_package_inputs as guard


def elf(machine: int = 62, kind: int = 3) -> bytes:
    header = bytearray(64)
    header[:7] = b"\x7fELF\x02\x01\x01"
    struct.pack_into("<HH", header, 16, kind, machine)
    return bytes(header)


class LinuxPackageInputsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.tools = self.root / "linux-tools"
        self.tools.mkdir()
        self.backend = self.root / "dist" / "backend" / "backend"
        self.backend.parent.mkdir(parents=True)
        self.backend.write_bytes(elf())
        self.backend.chmod(0o755)
        self.vina = self.tools / "vina"
        self.vina.write_bytes(elf())
        self.vina.chmod(0o755)
        self.notice = self.tools / "LICENSE.AutoDock-Vina.txt"
        self.notice.write_bytes(b"fake test license")
        for name in ("LICENSE", "THIRD_PARTY_LICENSES.md", "frontend/resources/icon.png"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"resource")
        self.manifest = [(path.name, {"filename": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                                    "executable": path == self.vina}) for path in (self.vina, self.notice)]
        # Use explicit patchers for Python versions where TestCase.enterContext
        # is unavailable (the GitHub Linux runner may use Python 3.10).
        for patcher in (
            patch.object(guard, "load_tools", return_value=self.manifest),
            patch.object(guard.platform, "machine", return_value="x86_64"),
            patch.object(guard.sys, "platform", "linux"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def check(self):
        guard.check_inputs(self.root, self.tools)

    def test_accepts_matching_resources(self):
        self.check()

    def test_refuses_another_host_architecture(self):
        with patch.object(guard.platform, "machine", return_value="aarch64"):
            with self.assertRaisesRegex(ValueError, "native Linux x64"):
                self.check()

    def test_refuses_missing_or_modified_helper_notice(self):
        self.notice.write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "fetch_linux_tools"):
            self.check()
        self.notice.unlink()
        with self.assertRaisesRegex(ValueError, "fetch_linux_tools"):
            self.check()

    def test_refuses_wrong_platform_architecture_and_type(self):
        for content in (b"MZ" + b"\0" * 80, elf(183), elf(kind=1)):
            with self.subTest(content=content):
                self.backend.write_bytes(content)
                with self.assertRaisesRegex(ValueError, "Not a Linux x64 ELF"):
                    self.check()

    def test_refuses_unexecutable_backend(self):
        with patch.object(guard.os, "access", side_effect=lambda path, _mode: path != self.backend):
            with self.assertRaisesRegex(ValueError, "no execute permission"):
                self.check()

    def test_refuses_missing_backend_and_package_notice(self):
        self.backend.rename(self.backend.with_suffix(".saved"))
        with self.assertRaisesRegex(ValueError, "Required Linux executable is missing"):
            self.check()
        self.backend.with_suffix(".saved").rename(self.backend)
        (self.root / "LICENSE").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "Required package resource is missing or empty"):
            self.check()


if __name__ == "__main__":
    unittest.main()
