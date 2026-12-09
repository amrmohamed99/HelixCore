"""Build a provenance-bound PLIP input from Meeko-prepared project ligand data.

This module does not claim that a PDB consumer preserves the supplied bond
orders. The external report must independently pass ligand identity checks.
"""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import math

from rdkit import Chem
from rdkit.Chem import inchi

from backend.services.project_bundle import BundleError
from backend.services.project_pose_files import _ELEMENTS, complex_pdb, review_coordinates, select_pose, verified_bytes


@dataclass(frozen=True)
class PlipPoseInput:
    data: bytes
    site: str
    inchikey: str
    pose_sha256: str
    conformer_sha256: str
    ligand_serials: tuple[int, ...]


def _atoms(raw: bytes) -> list[str]:
    return [line for line in raw.decode("ascii").splitlines() if line.startswith(("ATOM  ", "HETATM"))]


def _record_key(line: str) -> tuple[int, str, str]:
    return int(line[6:11]), line[12:27], line[77:].split()[0].upper()


def _mapping(prepared: bytes, pose: bytes, molecule) -> dict[int, int]:
    lines = prepared.decode("ascii").splitlines()
    pairs = [int(token) for line in lines if line.startswith("REMARK INDEX MAP ") for token in line.split()[3:]]
    mapping = dict(zip(pairs[::2], pairs[1::2]))
    source_atoms, pose_atoms = _atoms(prepared), _atoms(pose)
    if (not mapping or len(pairs) != 2 * len(mapping) or len(source_atoms) != len(pose_atoms)
        or len(source_atoms) != len(mapping) or len(mapping) != len(set(mapping.values()))):
        raise BundleError("The ligand lacks a complete, one-to-one Meeko atom map")
    source_keys = [_record_key(line) for line in source_atoms]
    pose_keys = [_record_key(line) for line in pose_atoms]
    if source_keys != pose_keys or len({row[0] for row in source_keys}) != len(source_keys):
        raise BundleError("The saved pose atom order does not match its prepared ligand")
    by_serial = {int(line[6:11]): line for line in source_atoms}
    if set(by_serial) != set(mapping.values()) or not all(1 <= i <= molecule.GetNumAtoms() for i in mapping):
        raise BundleError("The prepared ligand atom map is inconsistent")
    conformer = molecule.GetConformer()
    for idx, atom in enumerate(molecule.GetAtoms(), 1):
        if idx not in mapping:
            if atom.GetAtomicNum() != 1:
                raise BundleError("The prepared ligand does not contain every source heavy atom")
            continue
        line = by_serial[mapping[idx]]
        if _ELEMENTS[_record_key(line)[2]].upper() != atom.GetSymbol().upper():
            raise BundleError("The prepared atom element differs from its source atom")
        xyz = (float(line[axis:axis+8]) for axis in (30, 38, 46))
        if not all(math.isfinite(a) and math.isfinite(b) and abs(a-b) < .00056
                   for a, b in zip(xyz, conformer.GetAtomPosition(idx-1), strict=True)):
            raise BundleError("The prepared coordinates do not match the saved ligand conformer")
    return mapping


def project_plip_input(store, project, attempt, ordinal: int) -> PlipPoseInput:
    run = next((run for run in project.runs if any(pair.job_id == attempt.job_id for pair in run.pairs)), None)
    if run is None or run.profile.engine != "vina":
        raise BundleError("PLIP input currently requires a saved Vina pose with a Meeko atom map")
    pair = next(pair for pair in run.pairs if pair.job_id == attempt.job_id)
    ligand_version = next(item for item in run.structures if item.version_id == pair.ligand_version_id)
    record = next((item for item in project.ligand_preparations if item.prepared_path == ligand_version.artifact_path), None)
    if record is None or record.ring_cuts:
        raise BundleError("Prepare the ligand from a project SDF without macrocycle cuts before making PLIP input")
    source = verified_bytes(store, project, record.source_path, role="ligand")
    saved = verified_bytes(store, project, record.conformer_path, role="structure_source")
    prepared = verified_bytes(store, project, record.prepared_path, role="ligand")
    if sha256(prepared).hexdigest() != ligand_version.sha256:
        raise BundleError("The prepared ligand no longer matches the saved run")
    pose, raw = select_pose(store, project, attempt, ordinal)
    receptor, placed = review_coordinates(store, project, attempt, raw)
    try:
        source_mol = next(Chem.ForwardSDMolSupplier(BytesIO(source), removeHs=False))
        conformer = next(Chem.ForwardSDMolSupplier(BytesIO(saved), removeHs=False))
        if source_mol is None or conformer is None or conformer.GetNumConformers() != 1:
            raise BundleError("Cannot read the source ligand topology and conformer")
        key = inchi.MolToInchiKey(source_mol)
        if not key or key != inchi.MolToInchiKey(conformer):
            raise BundleError("The saved conformer has different chemistry from its source ligand")
        mapping = _mapping(prepared, placed, conformer)
        # The coordinate projection is read-only. Add explicit ligand-only bond
        # orders, retaining exactly the selected pose's atom coordinates.
        lines = complex_pdb(receptor, placed).decode("ascii").splitlines()
        # complex_pdb appends the selected pose after the receptor, on a chain
        # unused by the receptor. A retained ligand may also be named LIG.
        separator = lines.index("TER")
        projected = lines[separator + 1:-1]
        if len(projected) != len(mapping):
            raise BundleError("The PDB projection does not contain one unambiguous ligand")
        by_serial = {int(atom[6:11]): int(out[6:11])
                     for atom, out in zip(_atoms(placed), projected, strict=True)}
        # PDBQT's partial charges are not formal charges. Recover the latter
        # from the verified conformer, on its exact mapped atom only.
        formal_charges = {}
        for atom_id, serial in mapping.items():
            charge = conformer.GetAtomWithIdx(atom_id - 1).GetFormalCharge()
            if abs(charge) > 9:
                raise BundleError("The ligand formal charge cannot be represented in PDB")
            if charge:
                formal_charges[by_serial[serial]] = f"{abs(charge)}{'+' if charge > 0 else '-'}"
        if formal_charges:
            lines = [line + formal_charges[int(line[6:11])]
                     if line.startswith("HETATM") and int(line[6:11]) in formal_charges else line for line in lines]
            projected = lines[separator + 1:-1]
        Chem.Kekulize(conformer, clearAromaticFlags=True)
        bonds: dict[int, list[int]] = {}
        for bond in conformer.GetBonds():
            a = mapping.get(bond.GetBeginAtomIdx()+1)
            b = mapping.get(bond.GetEndAtomIdx()+1)
            if a is None or b is None:
                continue
            order = bond.GetBondTypeAsDouble()
            if order not in (1, 2, 3):
                raise BundleError("The ligand bond order cannot be represented in the PLIP PDB input")
            a, b = sorted((by_serial[a], by_serial[b]))
            bonds.setdefault(a, []).extend([b] * int(order))
        connectivity = ["CONECT" + f"{a:5}" + "".join(f"{b:5}" for b in neighbours[i:i+4])
                        for a, neighbours in sorted(bonds.items()) for i in range(0, len(neighbours), 4)]
        ligand_check = Chem.MolFromPDBBlock("\n".join([*projected, *connectivity, "END", ""]),
                                            proximityBonding=False)
        if ligand_check is None or inchi.MolToInchiKey(ligand_check) != key:
            raise BundleError("The PDB representation cannot retain the source ligand chemistry")
        # PLIP 3.0.1's original-ID mapper counts TER records when a downstream
        # chain is present. This projection has separate explicit chain IDs;
        # omit TER so reported atom IDs can be checked against actual serials.
        data = "\n".join([*(line for line in lines[:-1] if line != "TER"), *connectivity, "END", ""]).encode("ascii")
        return PlipPoseInput(data, f"LIG:{projected[0][21]}:1", key, sha256(raw).hexdigest(),
                             sha256(saved).hexdigest(), tuple(by_serial.values()))
    except BundleError:
        raise
    except (ValueError, RuntimeError, KeyError, StopIteration, IndexError) as exc:
        raise BundleError("Cannot build an identity-checked PLIP input for this pose") from exc
