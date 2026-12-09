"""Checked AutoGrid 4.2.6 input and output contract for project runs."""

from decimal import Decimal
from hashlib import file_digest, sha256
from itertools import islice
import math
import os
from pathlib import Path
import re
import shutil
import subprocess

from backend.models.project_manifest import PhysicalGrid
from backend.services.project_bundle import BundleError

MAP_PREFIX = "affinity"
_TYPE = re.compile(r"[A-Za-z][A-Za-z0-9]{0,1}\Z")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def identify_autogrid() -> tuple[Path, str, str]:
    override = os.environ.get("HELIX_AUTOGRID4")
    binary = override if override is not None else shutil.which("autogrid4")
    if not binary or not Path(binary).is_absolute() or not Path(binary).is_file():
        raise BundleError("AD4 maps require AutoGrid 4.2.6 on PATH or an absolute HELIX_AUTOGRID4 executable path")
    path = Path(binary).resolve()
    try:
        with path.open("rb") as stream:
            fingerprint = file_digest(stream, "sha256").hexdigest()
        probe = subprocess.run([str(path), "--version"], check=True, capture_output=True, text=True,
                               timeout=8, creationflags=NO_WINDOW, cwd=path.parent)
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise BundleError("Could not check the AutoGrid executable") from exc
    if not re.search(r"(?mi)^AutoGrid 4\.2\.6\s*$", probe.stdout + "\n" + probe.stderr):
        raise BundleError("AD4 maps currently require AutoGrid 4.2.6")
    return path, fingerprint, "AutoGrid 4.2.6"


def grid_intervals(box: PhysicalGrid) -> tuple[int, int, int]:
    if box.spacing_angstrom is None or not 0.1 <= box.spacing_angstrom <= 1:
        raise BundleError("AD4 maps require a grid spacing from 0.100 to 1.000 Å")
    spacing = Decimal(str(box.spacing_angstrom))
    center = [Decimal(str(value)) for value in box.center_angstrom]
    if any(abs(value) > 9999 or value != value.quantize(Decimal(".001")) for value in [spacing, *center]):
        raise BundleError("AD4 map spacing and center must fit AutoGrid's three-decimal geometry")
    values = tuple(Decimal(str(item)) / spacing for item in box.size_angstrom)
    if any(n != n.to_integral_value() or n % 2 or not 2 <= n <= 126 for n in values):
        raise BundleError("Each AD4 map edge must equal an even number (2–126) of spacing intervals")
    return int(values[0]), int(values[1]), int(values[2])


def pdbqt_types(path: Path) -> tuple[str, ...]:
    seen: set[str] = set()
    with path.open(encoding="ascii") as stream:
        for line in stream:
            if line.startswith(("ATOM  ", "HETATM")):
                atom_type = line[77:].strip()
                if not _TYPE.fullmatch(atom_type):
                    raise BundleError("AD4 maps require explicit AutoDock atom types in the prepared PDBQT")
                seen.add(atom_type)
    if not seen:
        raise BundleError("AD4 input has no typed atoms")
    return tuple(sorted(seen))


def grid_parameters(box: PhysicalGrid, receptor: tuple[str, ...], ligand: tuple[str, ...]) -> bytes:
    npts = grid_intervals(box)
    if len(receptor) > 20 or len(ligand) > 14:
        raise BundleError("The input exceeds the supported AutoGrid atom-type count")
    if not receptor or not ligand or any(not _TYPE.fullmatch(t) for t in (*receptor, *ligand)) or {"e", "d"}.intersection(ligand):
        raise BundleError("Invalid AutoGrid atom type")
    return ("\n".join([
        "npts " + " ".join(map(str, npts)),
        f"gridfld {MAP_PREFIX}.maps.fld",
        f"spacing {box.spacing_angstrom:.3f}",
        "receptor_types " + " ".join(receptor),
        "ligand_types " + " ".join(ligand),
        "receptor receptor.pdbqt",
        "gridcenter " + " ".join(f"{value:.3f}" for value in box.center_angstrom),
        "smooth 0.5",
        *(f"map {MAP_PREFIX}.{atom_type}.map" for atom_type in ligand),
        f"elecmap {MAP_PREFIX}.e.map", f"dsolvmap {MAP_PREFIX}.d.map", "dielectric -0.1465",
    ]) + "\n").encode("ascii")


def verify_maps(work: Path, box: PhysicalGrid, ligand: tuple[str, ...]) -> dict[str, str]:
    npts = grid_intervals(box)
    rows = math.prod(n + 1 for n in npts)
    hashes = {}
    for atom_type in (*ligand, "e", "d"):
        name = f"{MAP_PREFIX}.{atom_type}.map"
        try:
            with (work / name).open("rb") as stream:
                digest = sha256()
                headers = [stream.readline(4096) for _ in range(6)]
                expected = [
                    b"GRID_PARAMETER_FILE affinity.gpf", b"GRID_DATA_FILE affinity.maps.fld", b"MACROMOLECULE receptor.pdbqt",
                    f"SPACING {box.spacing_angstrom:.3f}".encode(),
                    ("NELEMENTS " + " ".join(map(str, npts))).encode(),
                    ("CENTER " + " ".join(f"{value:.3f}" for value in box.center_angstrom)).encode(),
                ]
                # Compare number tokens numerically (AutoGrid formats signed zero differently).
                for current, target in zip(headers, expected, strict=True):
                    parts, wanted = current.split(), target.split()
                    if not parts or parts[0] != wanted[0]:
                        raise ValueError("Unrecognized map header")
                    if wanted[0] in (b"SPACING", b"NELEMENTS", b"CENTER"):
                        if list(map(float, parts[1:])) != list(map(float, wanted[1:])):
                            raise ValueError("Map geometry differs from the requested geometry")
                    elif parts != wanted:
                        raise ValueError("Map source differs from the staged receptor or configuration")
                    digest.update(current)
                count = 0
                for line in islice(stream, rows + 1):
                    if len(line) > 40 or not math.isfinite(float(line)):
                        raise ValueError("Invalid map value")
                    digest.update(line)
                    count += 1
                if count != rows:
                    raise ValueError("Map point count differs from the requested geometry")
                hashes[name] = digest.hexdigest()
        except (OSError, ValueError) as exc:
            raise BundleError(f"AutoGrid map {name} failed verification: {exc}") from exc
    return hashes
