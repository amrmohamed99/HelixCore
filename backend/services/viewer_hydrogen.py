"""Add valence hydrogens at one selected atom of a Viewer PDB copy."""

import math
import re


class ViewerHydrogenError(ValueError):
    pass


def _serial(field):
    if not re.fullmatch(r"[0-9]{1,5}", field.strip()) or int(field) < 1:
        raise ViewerHydrogenError("PDB atom serials must be positive decimal integers.")
    return int(field)


def add_viewer_hydrogens(pdb: str, selected: int) -> tuple[str, int]:
    try:
        from rdkit import Chem
    except ImportError as exc:
        raise ViewerHydrogenError("The local RDKit engine is unavailable.") from exc

    lines = pdb.splitlines()
    if sum(line.startswith("MODEL ") for line in lines) > 1:
        raise ViewerHydrogenError("Load a single-model PDB to add hydrogens.")
    atoms = {}
    for i, line in enumerate(lines):
        if not line.startswith(("ATOM  ", "HETATM")):
            continue
        serial = _serial(line[6:11])
        if serial in atoms:
            raise ViewerHydrogenError("Repeated PDB atom serials are not supported.")
        if line[16:17] != " " or not re.fullmatch(r"[A-Za-z]{1,2}", line[76:78].strip()):
            raise ViewerHydrogenError("Hydrogen filling requires atom elements and no alternate locations.")
        try:
            xyz = tuple(float(line[offset:offset+8]) for offset in (30, 38, 46))
        except ValueError as exc:
            raise ViewerHydrogenError("The PDB copy contains invalid coordinates.") from exc
        if not all(math.isfinite(v) for v in xyz):
            raise ViewerHydrogenError("The PDB copy contains invalid coordinates.")
        atoms[serial] = (i, line)
    if not atoms or len(atoms) > 5000:
        raise ViewerHydrogenError("Hydrogen filling accepts up to 5,000 atoms in one model.")
    if selected not in atoms:
        raise ViewerHydrogenError("The selected atom is not in this PDB copy.")
    parent_index, parent_line = atoms[selected]
    try:
        mol = Chem.MolFromPDBBlock(pdb, sanitize=True, removeHs=False)
        if mol is None or mol.GetNumConformers() != 1 or mol.GetNumAtoms() != len(atoms):
            raise ViewerHydrogenError("RDKit could not match all atoms in this copy.")
        index_by_serial = {atom.GetPDBResidueInfo().GetSerialNumber(): atom.GetIdx() for atom in mol.GetAtoms()}
        if set(index_by_serial) != set(atoms):
            raise ViewerHydrogenError("The parsed atom identities do not match the PDB copy.")
        atom_index = index_by_serial[selected]
        parent = mol.GetAtomWithIdx(atom_index)
        if parent.GetAtomicNum() not in (6, 7, 8, 15, 16):
            raise ViewerHydrogenError("Choose a supported carbon, nitrogen, oxygen, phosphorus, or sulfur atom.")
        grown = Chem.AddHs(mol, addCoords=True, onlyOnAtoms=[atom_index])
    except ViewerHydrogenError:
        raise
    except (ValueError, RuntimeError, AttributeError) as exc:
        raise ViewerHydrogenError("The selected molecule could not be interpreted as a valid valence graph.") from exc

    count = grown.GetNumAtoms() - mol.GetNumAtoms()
    if not count:
        return pdb, 0
    last_serial = max(atoms)
    if last_serial + count > 99999:
        raise ViewerHydrogenError("Not enough unused PDB serials for the added hydrogens.")
    residue = parent_line[17:27]
    used = {line[12:16].strip() for _, line in atoms.values() if line[17:27] == residue}
    conformer = grown.GetConformer()
    center = conformer.GetAtomPosition(atom_index)
    new_records = []
    new_serials = []
    names = iter(f"H{i:03}" for i in range(1, 1000) if f"H{i:03}" not in used)
    for offset, index in enumerate(range(mol.GetNumAtoms(), grown.GetNumAtoms()), start=1):
        node = grown.GetAtomWithIdx(index)
        if node.GetAtomicNum() != 1 or [neighbor.GetIdx() for neighbor in node.GetNeighbors()] != [atom_index]:
            raise ViewerHydrogenError("The engine returned a hydrogen outside the requested atom.")
        position = conformer.GetAtomPosition(index)
        fields = [f"{v:8.3f}" for v in (position.x, position.y, position.z)]
        if not 0.65 < (position - center).Length() < 1.8 or any(len(field) != 8 for field in fields):
            raise ViewerHydrogenError("No usable hydrogen geometry was returned for this atom.")
        serial = last_serial + offset
        name = next(names, None)
        if name is None:
            raise ViewerHydrogenError("No unused hydrogen atom names remain in this residue.")
        new_records.append(f"{parent_line[:6]}{serial:5d} {name:4s} {residue}   {''.join(fields)}  1.00  0.00           H  ")
        new_serials.append(serial)

    # Keep all original atom records, IDs, coordinates and connectivity intact.
    # Insert before the next residue/TER; attach bonds using the original serials.
    insert = parent_index + 1
    while insert < len(lines):
        line = lines[insert]
        if not line.startswith(("ATOM  ", "HETATM", "ANISOU", "SIGATM", "SIGUIJ")) or line[17:27] != residue:
            break
        insert += 1
    lines[insert:insert] = new_records
    lines = [line for line in lines if not line.startswith("MASTER")]
    connect_at = next((i for i, line in enumerate(lines) if line.strip() == "END"), len(lines))
    lines.insert(connect_at, f"CONECT{selected:5d}" + "".join(f"{serial:5d}" for serial in new_serials))
    newline = "\r\n" if "\r\n" in pdb else "\n"
    return newline.join(lines) + (newline if pdb.endswith("\n") else ""), count
