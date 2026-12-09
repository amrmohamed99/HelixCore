#!/usr/bin/env python3
"""Stage or verify the upstream Vina CLI for one macOS architecture.

Digests are project pins measured from the official v1.2.6 release assets;
the upstream GitHub release API does not publish digests for these files.
This does not run, sign or notarize the binary. Use a fresh staging directory
when switching architectures. The release pipeline will sign the staged code
after checking upstream bytes; signing changes the final binary digest.
"""

import argparse
from pathlib import Path
import struct
import sys

from fetch_linux_tools import REPO_ROOT, download, verify


VINA_URL = "https://github.com/forlilab/AutoDock-Vina/releases/download/v1.2.6/"
LICENSE_URL = "https://raw.githubusercontent.com/forlilab/AutoDock-Vina/v1.2.6/LICENSE"
LICENSE_SHA256 = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
# Asset suffix, cputype, SHA-256.
ARCHITECTURES = {
    "x64": ("x86_64", 0x01000007, "c3c8fab040e1e323b551a3ed386e62fee151e67f531ccca8cc0b0f5ce0dae2f3"),
    "arm64": ("aarch64", 0x0100000C, "c9e3dd66193261f1d6f1a693181324b22a1c0368faded83a08c8f340abb1777d"),
}


def verify_macho(path: Path, arch: str) -> None:
    with path.open("rb") as stream:
        header = stream.read(32)
    # Require a thin, little-endian, 64-bit MH_EXECUTE for the requested CPU.
    if len(header) == 32 and header[:4] == b"\xcf\xfa\xed\xfe":
        cpu, _, kind = struct.unpack_from("<III", header, 4)
        if cpu == ARCHITECTURES[arch][1] and kind == 2:
            return
    raise ValueError(f"Expected a thin macOS {arch} executable: {path}")


def stage(arch: str, dest: Path, check: bool) -> None:
    suffix, _, sha256 = ARCHITECTURES[arch]
    for name, url, digest, executable in (
        ("vina", VINA_URL + f"vina_1.2.6_mac_{suffix}", sha256, True),
        ("LICENSE.AutoDock-Vina.txt", LICENSE_URL, LICENSE_SHA256, False),
    ):
        path = dest / name
        if not verify(path, digest):
            if check or path.exists() or path.is_symlink():
                raise ValueError(f"Missing or nonmatching {arch} input: {path}; use a fresh staging directory.")
            download(url, path, digest, executable)
            if not verify(path, digest):
                raise ValueError(f"Failed to verify downloaded input: {path}")
        if executable:
            verify_macho(path, arch)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arch", choices=ARCHITECTURES, required=True)
    parser.add_argument("--dest", type=Path, help="Directory to stage. Defaults to macos-tools/<arch>.")
    parser.add_argument("--check", action="store_true", help="Verify without downloading.")
    args = parser.parse_args()
    stage(args.arch, (args.dest or REPO_ROOT / "macos-tools" / args.arch).resolve(), args.check)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)
