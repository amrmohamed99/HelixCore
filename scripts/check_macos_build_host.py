#!/usr/bin/env python3
"""Check a macOS build host without building, signing, or contacting Apple."""

import argparse
import platform
import re
import shutil
import subprocess
import sys


NATIVE_MACHINE = {"x64": "x86_64", "arm64": "arm64"}


def run(*args: str) -> str:
    completed = subprocess.run(args, text=True, capture_output=True, timeout=15, check=False)
    if completed.returncode:
        raise RuntimeError(f"Could not run {args[0]} {args[1]} (exit {completed.returncode}).")
    return completed.stdout.strip()


def check_host(arch: str, require_signing: bool) -> None:
    if sys.platform != "darwin":
        raise RuntimeError("A native macOS host is required. Windows, Linux and WSL are not supported build hosts.")
    machine = platform.machine()
    if machine != NATIVE_MACHINE[arch]:
        raise RuntimeError(f"Expected native {NATIVE_MACHINE[arch]}, got {machine}.")
    if machine == "x86_64":
        # On Intel macOS the key can be absent. Only tolerate that case if the
        # host capability query confirms there is no ARM64 hardware.
        try:
            translated = run("sysctl", "-n", "sysctl.proc_translated")
        except RuntimeError:
            translated = ""
        if translated == "1":
            raise RuntimeError("Rosetta does not satisfy the native Intel build-host check.")
        if translated != "0" and run("sysctl", "-n", "hw.cputype") not in ("7", "16777223"):
            raise RuntimeError("Could not confirm an untranslated native Intel host.")
    if sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 12):
        raise RuntimeError("Use the native CPython 3.12 environment for the pinned stack.")
    for name in ("xcrun", "codesign", "security", "spctl", "hdiutil", "sw_vers"):
        if not shutil.which(name):
            raise RuntimeError(f"Required macOS tool is missing: {name}.")
    for name in ("clang", "lipo", "notarytool", "stapler"):
        run("xcrun", "--find", name)
    print(f"macOS {run('sw_vers', '-productVersion')} · native {machine} · Python {platform.python_version()}")
    print("Required Apple packaging tools found.")
    if require_signing:
        identities = run("security", "find-identity", "-v", "-p", "codesigning")
        if not re.search(r'^\s*\d+\)\s+[0-9A-Fa-f]+\s+"Developer ID Application:', identities, re.MULTILINE):
            raise RuntimeError("No valid Developer ID Application signing identity is visible in the keychain.")
        print("A Developer ID Application identity is visible; key use and notarization authorization were not tested.")
    else:
        print("Signing identity not inspected; notarization authorization was not tested.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arch", choices=NATIVE_MACHINE, required=True)
    parser.add_argument("--require-signing", action="store_true", help="Check for an available identity without printing it.")
    args = parser.parse_args()
    check_host(args.arch, args.require_signing)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)
