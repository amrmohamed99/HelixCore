"""Resolve exact immutable bytes from a portable run, not from user paths."""

from hashlib import sha256
import math
from uuid import UUID

from backend.services.project_bundle import BundleError, BundleMissing
from backend.services.project_engines import MAX_ENGINE_OUTPUT, project_engine
from backend.services.project_flexible import residue_labels, split_flexible_pose


def verified_bytes(store, project, path, *, role=None, max_bytes=MAX_ENGINE_OUTPUT):
    item, file = store.read_artifact(project, path)
    if role is not None and item.role != role:
        raise BundleError("Project file has the wrong recorded role")
    if item.size_bytes > max_bytes or file.stat().st_size != item.size_bytes:
        raise BundleError("Project file exceeds the review size limit or its size changed")
    raw = file.read_bytes()
    if sha256(raw).hexdigest() != item.sha256:
        raise BundleError("Project file checksum changed")
    return raw


def pose_attempt(project, attempt_id: UUID):
    attempt = next((row for row in project.attempts if row.attempt_id == attempt_id), None)
    if attempt is None or not attempt.poses_path or not attempt.poses:
        raise BundleMissing("No reviewable poses in this attempt")
    return attempt


def verified_poses(store, project, attempt):
    raw = verified_bytes(store, project, attempt.poses_path, role="poses")
    run = next((run for run in project.runs if any(pair.job_id == attempt.job_id for pair in run.pairs)), None)
    if run is None:
        raise BundleMissing("Docking run for this attempt not found")
    try:
        poses = project_engine(run.profile.engine).index(raw, attempt.attempt_id)
    except (ValueError, IndexError) as exc:
        raise BundleError("Pose file does not contain valid models for its recorded engine") from exc
    if poses != attempt.poses:
        raise BundleError("Pose index does not match the stored engine output")
    return raw


def select_pose(store, project, attempt, ordinal: int):
    if not 1 <= ordinal <= len(attempt.poses):
        raise BundleMissing("Pose not found")
    pose = attempt.poses[ordinal - 1]
    raw = verified_poses(store, project, attempt)
    return pose, raw[pose.byte_start:pose.byte_end]


def receptor_and_grid(project, attempt):
    for run in project.runs:
        pair = next((item for item in run.pairs if item.job_id == attempt.job_id), None)
        if pair is not None:
            return (next(item for item in run.structures if item.version_id == pair.receptor_version_id),
                    next(item for item in run.grids if item.revision_id == pair.grid_revision_id))
    raise BundleMissing("Receptor version for this attempt not found")


def receptor_version(project, attempt):
    return receptor_and_grid(project, attempt)[0]


def review_coordinates(store, project, attempt, raw_pose: bytes) -> tuple[bytes, bytes]:
    receptor, grid = receptor_and_grid(project, attempt)
    if not receptor.artifact_path:
        raise BundleMissing("This historical run has no bound receptor artifact")
    rigid = verified_bytes(store, project, receptor.artifact_path, role="receptor")
    if not grid.flexible_input:
        return rigid, raw_pose
    flexible_input = verified_bytes(store, project, grid.flexible_input.artifact_path, role="receptor_flex")
    ligand, sidechains = split_flexible_pose(raw_pose, residue_labels(flexible_input))
    return rigid.rstrip(b"\r\n") + b"\n" + sidechains, ligand


_ELEMENTS = {
    "A": "C", "C": "C", "N": "N", "NA": "N", "NS": "N", "O": "O", "OA": "O",
    "OS": "O", "S": "S", "SA": "S", "P": "P", "H": "H", "HD": "H", "HS": "H",
    "F": "F", "CL": "Cl", "BR": "Br", "I": "I", "ZN": "Zn", "FE": "Fe", "MN": "Mn",
    "MG": "Mg", "CA": "Ca", "CU": "Cu", "NI": "Ni", "CO": "Co",
}


def complex_pdb(receptor: bytes, pose: bytes) -> bytes:
    """PDB coordinate projection only: not a bond-order or charge-preserving export."""
    def records(data):
        return [line for line in data.decode("ascii").splitlines() if line.startswith(("ATOM  ", "HETATM"))]

    try:
        rec, lig = records(receptor), records(pose)
        if not rec or not lig or len(rec) + len(lig) > 99_998:
            raise ValueError("PDB atom count out of range")
        receptor_chains = {line[21] for line in rec}
        ligand_chain = next(chain for chain in "ZYXWVUTSRQPONMLKJIHGFEDCBA9876543210" if chain not in receptor_chains)
        lines = [
            "REMARK 900 HELIX CORE COORDINATE-ONLY RECEPTOR AND SELECTED LIGAND",
            "REMARK 900 ATOM SERIALS RENUMBERED; CHARGES AND BOND ORDERS NOT EXPORTED",
        ]
        serial = 1
        for section, atom_lines in (("receptor", rec), ("ligand", lig)):
            for line in atom_lines:
                if len(line) < 79 or not all(math.isfinite(float(line[i:i + 8])) for i in (30, 38, 46)):
                    raise ValueError("Missing PDBQT coordinates")
                element = _ELEMENTS[line[77:].split()[0].upper()]
                original = line[:66] if section == "receptor" else (
                    f"HETATM{line[6:17]}LIG {ligand_chain}   1    {line[30:66]}"
                )
                lines.append(f"{original[:6]}{serial:5}{original[11:66]:<55}{'':10}{element:>2}")
                serial += 1
            if section == "receptor":
                lines.append("TER")
        return ("\n".join((*lines, "END")) + "\n").encode("ascii")
    except (KeyError, ValueError, IndexError, StopIteration) as exc:
        raise BundleError("Cannot represent this exact receptor and pose as a coordinate-only PDB") from exc
