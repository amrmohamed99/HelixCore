"""Standalone AutoDock4 4.2.6 input and native-result decoding."""

import math
import os
from pathlib import Path
import re
import shutil
import subprocess
from hashlib import file_digest
from uuid import UUID

from backend.models.project_manifest import AutoDockProfile, PoseKey, PoseRecord
from backend.services.project_autogrid import MAP_PREFIX, NO_WINDOW, pdbqt_types
from backend.services.project_bundle import BundleError

_ENERGY = re.compile(rb"^USER\s+Estimated Free Energy of Binding\s*=\s*([^\s]+)\s+kcal/mol(?:\s|$)")
_RUN = re.compile(rb"^USER\s+Run\s*=\s*(\d+)\s*$")


def identify_autodock() -> tuple[Path, str, str]:
    override = os.environ.get("HELIX_AUTODOCK4")
    binary = override if override is not None else shutil.which("autodock4")
    if not binary or not Path(binary).is_absolute() or not Path(binary).is_file():
        raise BundleError("Standalone AutoDock4 requires AutoDock 4.2.6 on PATH or an absolute HELIX_AUTODOCK4 executable path")
    try:
        path = Path(binary).resolve()
        with path.open("rb") as stream:
            fingerprint = file_digest(stream, "sha256").hexdigest()
        probe = subprocess.run([str(path), "--version"], check=True, capture_output=True, text=True,
                               timeout=8, creationflags=NO_WINDOW, cwd=path.parent)
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise BundleError("Could not check the AutoDock4 executable") from exc
    if not re.search(r"(?mi)^AutoDock 4\.2\.6\s*$", probe.stdout + "\n" + probe.stderr):
        raise BundleError("Standalone docking currently requires AutoDock 4.2.6")
    return path, fingerprint, "AutoDock 4.2.6"


def docking_parameters(profile: AutoDockProfile, ligand: Path) -> bytes:
    types = pdbqt_types(ligand)
    coordinates = []
    with ligand.open(encoding="ascii") as stream:
        for line in stream:
            if line.startswith(("ATOM  ", "HETATM")):
                coordinates.append(tuple(float(line[i:i+8]) for i in (30, 38, 46)))
    if not coordinates or not all(math.isfinite(value) for atom in coordinates for value in atom):
        raise BundleError("Standalone AutoDock4 requires finite ligand coordinates")
    center = [math.fsum(values) / len(coordinates) for values in zip(*coordinates, strict=True)]
    lines = [
        "autodock_parameter_version 4.2", "outlev 1", "intelec",
        f"seed {profile.seed} {1 + profile.seed % 2147483646}",
        "ligand_types " + " ".join(types), f"fld {MAP_PREFIX}.maps.fld",
        *(f"map {MAP_PREFIX}.{atom_type}.map" for atom_type in types),
        f"elecmap {MAP_PREFIX}.e.map", f"desolvmap {MAP_PREFIX}.d.map",
        "move ligand.pdbqt", "about " + " ".join(f"{value:.6f}" for value in center),
        "tran0 random", "quaternion0 random", "dihe0 random",
    ]
    if (annealing := profile.annealing) is not None:
        if (moves := annealing.moves) is None:
            lines.extend(["tstep 0.2", "qstep 5", "dstep 5"])
        else:
            lines.extend([f"tstep {moves.translation_angstrom}", f"qstep {moves.rotation_degrees}",
                          f"dstep {moves.torsion_degrees}", f"trnrf {moves.translation_factor}",
                          f"quarf {moves.rotation_factor}", f"dihrf {moves.torsion_factor}"])
        if (initial := annealing.initialization) is not None:
            lines.append(f"e0max {initial.max_initial_energy_kcal_mol} {initial.max_attempts}")
        lines.append(f"rt0 {annealing.initial_rt_cal_per_mol}")
        if annealing.cooling_factor is None:
            lines.append("linear_schedule")
        else:
            lines.extend(["geometric_schedule", f"rtrf {annealing.cooling_factor}"])
        state = "m" if annealing.state_selection == "minimum" else "l"
        lines.extend([f"cycles {annealing.cycles}", f"accs {annealing.accepted_steps}",
                      f"rejs {annealing.rejected_steps}", f"select {state}"])
        mode = "simanneal"
    else:
        lines.extend([f"ga_pop_size {profile.population}", f"ga_num_evals {profile.evaluations}"])
        if profile.search != "local":
            lines.extend(["ga_num_generations 27000", "ga_elitism 1", "ga_window_size 10", "set_ga"])
        if profile.search != "ga":
            lines.extend(["sw_max_its 50", "sw_max_succ 4", "sw_max_fail 4", "set_psw1"])
        mode = {"lga": "ga_run", "ga": "do_global_only", "local": "do_local_only"}[profile.search]
    return ("\n".join([*lines, "unbound_model bound", f"{mode} {profile.modes}", "analysis"]) + "\n").encode("ascii")


def extract_dlg_poses(dlg: bytes) -> bytes:
    if not re.search(rb"(?m)^[^\r\n]*: Successful Completion(?: on |[.\r\n]|$)", dlg):
        raise BundleError("AutoDock4 did not report successful completion")
    # Keep native model/energy/atom lines; remove only the DLG envelope.
    return b"".join(line[len(b"DOCKED: "):] for line in dlg.splitlines(keepends=True) if line.startswith(b"DOCKED: "))


def index_autodock_poses(raw: bytes, attempt_id: UUID) -> tuple[PoseRecord, ...]:
    poses = []
    seen = set()
    offset = 0
    start = None
    serial = None
    energy = None
    run = None
    atoms = 0
    for line in raw.splitlines(keepends=True):
        if line.startswith(b"MODEL "):
            if start is not None:
                raise BundleError("AutoDock4 output contains an unclosed model")
            start, serial, energy, run, atoms = offset, int(line.split()[1]), None, None, 0
        elif start is not None:
            if match := _ENERGY.match(line):
                if energy is not None:
                    raise BundleError("An AutoDock4 model contains duplicate energies")
                energy = float(match[1])
            elif match := _RUN.match(line):
                if run is not None:
                    raise BundleError("An AutoDock4 model contains duplicate run labels")
                run = int(match[1])
            elif line.startswith((b"ATOM  ", b"HETATM")):
                if not all(math.isfinite(float(line[i:i+8])) for i in (30, 38, 46)):
                    raise BundleError("An AutoDock4 model has invalid coordinates")
                atoms += 1
            elif line.startswith(b"ENDMDL"):
                if not atoms or energy is None or not math.isfinite(energy) or not run or run in seen:
                    raise BundleError("An AutoDock4 model lacks unique run, atoms or finite native energy")
                seen.add(run)
                poses.append(PoseRecord(key=PoseKey(attempt_id=attempt_id, source_ordinal=len(poses)+1),
                                        model_serial=serial, score_kcal_mol=energy, native_run=run,
                                        rmsd_lower_angstrom=None, rmsd_upper_angstrom=None,
                                        byte_start=start, byte_end=offset+len(line)))
                start = None
        offset += len(line)
    if start is not None or not poses:
        raise BundleError("AutoDock4 output is missing complete pose models")
    return tuple(poses)
