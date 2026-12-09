#!/usr/bin/env python3
"""Reject missing or non-Linux-x64 payloads before electron-builder runs."""

import os
from pathlib import Path
import platform
import struct
import sys

from fetch_linux_tools import DEFAULT_DEST, REPO_ROOT, load_tools, verify


def require_linux_x64_executable(path: Path) -> None:
    if not path.is_file():
        raise ValueError(f"Required Linux executable is missing: {path}")
    if not os.access(path, os.X_OK):
        raise ValueError(f"Required Linux executable has no execute permission: {path}")
    with path.open("rb") as stream:
        header = stream.read(64)
    # ELF64, little endian, version 1, executable or PIE, AMD64.
    if len(header) != 64 or header[:7] != b"\x7fELF\x02\x01\x01":
        raise ValueError(f"Not a Linux x64 ELF executable: {path}")
    elf_type, machine = struct.unpack_from("<HH", header, 16)
    if elf_type not in (2, 3) or machine != 62:
        raise ValueError(f"Not a Linux x64 ELF executable: {path}")


def check_inputs(root: Path, tools_root: Path) -> None:
    if sys.platform != "linux" or platform.machine().lower() not in ("x86_64", "amd64"):
        raise ValueError("Build these packages with a native Linux x64 toolchain.")
    for _name, tool in load_tools():
        path = tools_root / tool["filename"]
        if not verify(path, tool["sha256"].lower()):
            raise ValueError("Run python3 scripts/fetch_linux_tools.py before packaging.")
        if tool.get("executable"):
            require_linux_x64_executable(path)
    require_linux_x64_executable(root / "dist" / "backend" / "backend")
    for name in ("LICENSE", "THIRD_PARTY_LICENSES.md", "frontend/resources/icon.png"):
        path = root / name
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Required package resource is missing or empty: {path}")


if __name__ == "__main__":
    try:
        check_inputs(REPO_ROOT, DEFAULT_DEST)
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)
