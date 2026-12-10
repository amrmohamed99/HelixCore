#!/usr/bin/env python3
"""Inspect and natively smoke-test an unsigned Helix Core macOS Universal DMG."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile
from typing import Callable, Iterator


ArchRunner = Callable[[Path], set[str]]


def lipo_archs(binary: Path) -> set[str]:
    """Return Mach-O architectures using Apple's lipo on a native host."""
    result = subprocess.run(
        ["xcrun", "lipo", "-archs", str(binary)],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    return set((result.stdout or result.stderr).split())


def require_arches(binary: Path, expected: set[str], arch_runner: ArchRunner = lipo_archs) -> set[str]:
    if not binary.is_file():
        raise ValueError(f"missing binary: {binary}")
    actual = arch_runner(binary)
    if not expected.issubset(actual):
        raise ValueError(f"{binary} has architectures {sorted(actual)}, expected {sorted(expected)}")
    return actual


def require_thin_arch(binary: Path, expected: str, arch_runner: ArchRunner = lipo_archs) -> set[str]:
    actual = require_arches(binary, {expected}, arch_runner)
    if actual != {expected}:
        raise ValueError(f"{binary} is not a thin {expected} binary: {sorted(actual)}")
    return actual


def native_host_arch(expected: str, *, machine: str | None = None, translated: str | None = None) -> str:
    """Require a real native macOS runner, including Rosetta rejection."""
    if sys.platform != "darwin":
        raise RuntimeError("native macOS is required for packaged smoke tests")
    actual_machine = machine or platform.machine()
    if translated is None:
        try:
            translated = subprocess.run(
                ["sysctl", "-n", "sysctl.proc_translated"],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout.strip()
        except OSError:
            translated = ""
    if translated == "1":
        raise RuntimeError("Rosetta-translated execution is not accepted for native smoke tests")
    expected_machine = "x86_64" if expected == "x64" else "arm64"
    if actual_machine != expected_machine:
        raise RuntimeError(f"host architecture {actual_machine} does not match --arch {expected}")
    return actual_machine


def _extension_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file() and p.suffix in {".so", ".dylib"})


def read_version(app: Path) -> str:
    plist_path = app / "Contents" / "Info.plist"
    if not plist_path.is_file():
        raise ValueError(f"missing Info.plist: {plist_path}")
    with plist_path.open("rb") as stream:
        value = plistlib.load(stream).get("CFBundleShortVersionString")
    if not isinstance(value, str):
        raise ValueError("Info.plist has no CFBundleShortVersionString")
    return value


def validate_app(app: Path, expected_version: str, arch_runner: ArchRunner = lipo_archs) -> dict:
    """Validate the app layout without invoking any binaries."""
    if not app.is_dir() or app.suffix != ".app":
        raise ValueError(f"expected a .app directory: {app}")
    version = read_version(app)
    if version != expected_version:
        raise ValueError(f"version {version} does not match expected {expected_version}")
    resources = app / "Contents" / "Resources"
    licenses = resources / "licenses"
    required = [
        licenses / "HelixCore-MIT.txt",
        licenses / "THIRD_PARTY_LICENSES.md",
        resources / "tools" / "LICENSE.AutoDock-Vina.txt",
    ]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise ValueError(f"missing required license files: {missing}")

    electron = app / "Contents" / "MacOS" / "Helix Core"
    electron_arches = require_arches(electron, {"x86_64", "arm64"}, arch_runner)
    vina = resources / "tools" / "vina"
    vina_arches = require_arches(vina, {"x86_64", "arm64"}, arch_runner)
    backend_receipts: dict[str, dict] = {}
    for name, macho in (("x64", "x86_64"), ("arm64", "arm64")):
        tree = resources / "backend" / name
        backend = tree / "backend"
        require_thin_arch(backend, macho, arch_runner)
        extensions = _extension_files(tree / "_internal")
        if not extensions:
            raise ValueError(f"no compiled .so/.dylib extensions found under {tree / '_internal'}")
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from fix_macos_macho_zerofill import find_bad_zerofill_sections

        extension_arches = {}
        bad_zerofill: list[str] = []
        for extension in extensions:
            arches = require_arches(extension, {macho}, arch_runner)
            if ("arm64" if macho == "x86_64" else "x86_64") in arches:
                raise ValueError(f"cross-architecture extension contamination: {extension}")
            if not extension.is_symlink() and find_bad_zerofill_sections(extension.read_bytes()):
                bad_zerofill.append(str(extension.relative_to(tree)))
            extension_arches[str(extension.relative_to(tree))] = sorted(arches)
        if bad_zerofill:
            raise ValueError(f"non-zero Mach-O zero-fill section offsets in {name}: {bad_zerofill[:5]}")
        backend_receipts[name] = {"binary_arches": [macho], "extensions": extension_arches}
    return {
        "app": str(app),
        "version": version,
        "electron_arches": sorted(electron_arches),
        "vina_arches": sorted(vina_arches),
        "backend": backend_receipts,
        "licenses": [str(path.relative_to(resources)) for path in required],
    }


@contextmanager
def mounted_app(dmg: Path | None, app: Path | None) -> Iterator[Path]:
    if app is not None:
        yield app.resolve()
        return
    if dmg is None:
        raise ValueError("one of --dmg or --app is required")
    mountpoint = Path(tempfile.mkdtemp(prefix="helixcore-dmg-"))
    attached = False
    try:
        subprocess.run(
            ["hdiutil", "attach", str(dmg), "-nobrowse", "-readonly", "-mountpoint", str(mountpoint)],
            check=True,
            capture_output=True,
            text=True,
            timeout=300,
        )
        attached = True
        apps = sorted(mountpoint.glob("*.app"))
        if len(apps) != 1:
            raise ValueError(f"expected one app in mounted DMG, found {len(apps)}")
        yield apps[0]
    finally:
        if attached:
            subprocess.run(["hdiutil", "detach", str(mountpoint), "-force"], check=False, capture_output=True)
        shutil.rmtree(mountpoint, ignore_errors=True)


def run_vina(vina: Path) -> str:
    result = subprocess.run([str(vina), "--version"], check=True, capture_output=True, text=True, timeout=15)
    output = (result.stdout or result.stderr).strip()
    if "AutoDock Vina" not in output:
        raise RuntimeError(f"unexpected Vina output: {output}")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dmg", type=Path)
    parser.add_argument("--app", type=Path)
    parser.add_argument("--arch", choices=("x64", "arm64"), required=True)
    parser.add_argument("--expected-version", required=True)
    parser.add_argument("--log", type=Path)
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--inspect-only", action="store_true")
    args = parser.parse_args()
    if (args.dmg is None) == (args.app is None):
        parser.error("provide exactly one of --dmg or --app")

    native_host_arch(args.arch)
    log_path = args.log.resolve() if args.log else None
    if log_path:
        log_path.parent.mkdir(parents=True, exist_ok=True)
    with mounted_app(args.dmg.resolve() if args.dmg else None, args.app.resolve() if args.app else None) as app:
        receipt = validate_app(app, args.expected_version)
        vina_output = None
        backend_smoke = None
        if not args.inspect_only:
            vina_output = run_vina(app / "Contents" / "Resources" / "tools" / "vina")
            smoke_log = log_path or (Path(tempfile.gettempdir()) / f"helixcore-backend-smoke-{os.getpid()}.log")
            smoke_log.unlink(missing_ok=True)
            try:
                sys.path.insert(0, str(Path(__file__).resolve().parent))
                from smoke_frozen_backend import smoke

                backend_smoke = smoke(
                    app / "Contents" / "Resources" / "backend" / args.arch / "backend",
                    app / "Contents" / "Resources" / "tools",
                    smoke_log,
                )
            finally:
                if log_path is None:
                    smoke_log.unlink(missing_ok=True)
        receipt.update({"arch": args.arch, "inspect_only": args.inspect_only,
                        "vina_version": vina_output, "backend_smoke": backend_smoke})
    if log_path and args.inspect_only:
        log_path.write_text(
            f"arch={args.arch}\nexpected_version={args.expected_version}\n"
            f"version={receipt['version']}\ninspect_only=true\n",
            encoding="utf-8",
        )
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
