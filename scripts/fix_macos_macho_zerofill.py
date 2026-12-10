#!/usr/bin/env python3
"""Repair non-zero file offsets on Mach-O 64-bit zero-fill sections for macOS 26/27 dyld."""

from __future__ import annotations

import argparse
from pathlib import Path
import struct
import subprocess
import sys

MH_MAGIC_64 = 0xFEEDFACF
FAT_MAGIC = 0xCAFEBABE
FAT_CIGAM = 0xBEBAFECA
FAT_MAGIC_64 = 0xCAFEBABF
FAT_CIGAM_64 = 0xBFBAFECA
LC_SEGMENT_64 = 0x19

# Apple <mach-o/loader.h>: zero-fill section types occupy no file bytes and must have offset == 0.
ZEROFILL_SECTION_TYPES = frozenset({
    0x01,  # S_ZEROFILL
    0x03,  # S_GB_ZEROFILL
    0x12,  # S_THREAD_LOCAL_ZEROFILL
})


def _macho64_slices(data: bytes | bytearray) -> list[tuple[int, int]]:
    """Return (slice_offset, slice_size) pairs for 64-bit little-endian Mach-O images."""
    if len(data) < 32:
        return []
    magic_le = struct.unpack_from("<I", data, 0)[0]
    if magic_le == MH_MAGIC_64:
        return [(0, len(data))]
    magic_be = struct.unpack_from(">I", data, 0)[0]
    if magic_be == FAT_MAGIC and len(data) >= 8:
        nfat = struct.unpack_from(">I", data, 4)[0]
        slices: list[tuple[int, int]] = []
        off = 8
        for _ in range(nfat):
            if off + 20 > len(data):
                break
            _, _, s_off, s_size, _ = struct.unpack_from(">IIIII", data, off)
            if s_off + 32 <= len(data) and struct.unpack_from("<I", data, s_off)[0] == MH_MAGIC_64:
                slices.append((s_off, s_size))
            off += 20
        return slices
    if magic_be == FAT_MAGIC_64 and len(data) >= 8:
        nfat = struct.unpack_from(">I", data, 4)[0]
        slices = []
        off = 8
        for _ in range(nfat):
            if off + 32 > len(data):
                break
            _, _, s_off, s_size, _, _ = struct.unpack_from(">IIQQII", data, off)
            if s_off + 32 <= len(data) and struct.unpack_from("<I", data, s_off)[0] == MH_MAGIC_64:
                slices.append((s_off, s_size))
            off += 32
        return slices
    return []


def find_bad_zerofill_sections(data: bytes | bytearray) -> list[tuple[int, str, str, int, int]]:
    """Return (offset_field_pos, segname, sectname, section_type, current_offset) tuples."""
    findings: list[tuple[int, str, str, int, int]] = []
    for base, size in _macho64_slices(data):
        end = min(len(data), base + size)
        if base + 32 > end:
            continue
        ncmds = struct.unpack_from("<I", data, base + 16)[0]
        cmd_off = base + 32
        for _ in range(ncmds):
            if cmd_off + 8 > end:
                break
            cmd, cmdsize = struct.unpack_from("<II", data, cmd_off)
            if cmdsize < 8 or cmd_off + cmdsize > end:
                break
            if cmd == LC_SEGMENT_64 and cmdsize >= 72:
                nsects = struct.unpack_from("<I", data, cmd_off + 64)[0]
                sect_off = cmd_off + 72
                for _ in range(nsects):
                    if sect_off + 80 > cmd_off + cmdsize:
                        break
                    sectname = bytes(data[sect_off:sect_off + 16]).split(b"\x00", 1)[0].decode("ascii", errors="replace")
                    segname = bytes(data[sect_off + 16:sect_off + 32]).split(b"\x00", 1)[0].decode("ascii", errors="replace")
                    s_offset, _, _, _, s_flags = struct.unpack_from("<IIIII", data, sect_off + 48)
                    stype = s_flags & 0xFF
                    if stype in ZEROFILL_SECTION_TYPES and s_offset != 0:
                        findings.append((sect_off + 48, segname, sectname, stype, s_offset))
                    sect_off += 80
            cmd_off += cmdsize
    return findings


def repair_file(path: Path, *, resign: bool = True) -> list[tuple[str, str, int, int]]:
    """Zero invalid Mach-O zero-fill section offsets in place and ad-hoc re-sign if changed."""
    if path.is_symlink() or not path.is_file():
        return []
    raw = bytearray(path.read_bytes())
    findings = find_bad_zerofill_sections(raw)
    if not findings:
        return []
    for field_pos, _seg, _sect, _stype, _old_off in findings:
        struct.pack_into("<I", raw, field_pos, 0)
    path.write_bytes(raw)
    if resign and sys.platform == "darwin":
        subprocess.run(["codesign", "--force", "--sign", "-", str(path)], check=True, capture_output=True)
    return [(seg, sect, stype, old_off) for _, seg, sect, stype, old_off in findings]


def scan_tree(root: Path, *, fix: bool = False, resign: bool = True) -> dict[str, list[dict]]:
    results: dict[str, list[dict]] = {}
    for candidate in sorted(root.rglob("*")):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        if candidate.suffix not in {".so", ".dylib"} and candidate.name != "backend":
            continue
        if fix:
            repaired = repair_file(candidate, resign=resign)
            if repaired:
                results[str(candidate.relative_to(root))] = [
                    {"segment": seg, "section": sect, "type": hex(stype), "previous_offset": old_off}
                    for seg, sect, stype, old_off in repaired
                ]
        else:
            findings = find_bad_zerofill_sections(candidate.read_bytes())
            if findings:
                results[str(candidate.relative_to(root))] = [
                    {"segment": seg, "section": sect, "type": hex(stype), "offset": cur_off}
                    for _, seg, sect, stype, cur_off in findings
                ]
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="+", type=Path)
    parser.add_argument("--check", action="store_true", help="Fail if any non-zero zero-fill section offset exists.")
    parser.add_argument("--no-resign", action="store_true", help="Skip ad-hoc codesign after patching.")
    args = parser.parse_args()

    total_files = 0
    for root in args.roots:
        resolved = root.resolve()
        if not resolved.is_dir():
            raise SystemExit(f"directory not found: {resolved}")
        found = scan_tree(resolved, fix=not args.check, resign=not args.no_resign)
        total_files += len(found)
        action = "Found" if args.check else "Patched"
        print(f"[macho-zerofill] {action} {len(found)} file(s) under {resolved}")
        for rel, entries in found.items():
            summary = ", ".join(f"{e['segment']}/{e['section']}({e['type']})" for e in entries)
            print(f"  - {rel}: {summary}")
    if args.check and total_files > 0:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
