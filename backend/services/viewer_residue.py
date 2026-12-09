"""Template geometry for a single residue in a transient Viewer PDB copy."""

from dataclasses import dataclass
import re

import numpy as np
from rdkit import Chem
from rdkit.Chem import AllChem

AMINO = dict(zip("ARNDCQEGHILKMFPSTWYV",
                 "ALA ARG ASN ASP CYS GLN GLU GLY HIS ILE LEU LYS MET PHE PRO SER THR TRP TYR VAL".split(), strict=True))
PROTEIN_KEEP = frozenset(("N", "CA", "C", "O", "OXT"))
NUCLEIC_KEEP = frozenset(("P", "OP1", "OP2", "OP3", "O1P", "O2P", "O3P", "O5'", "C5'", "C4'",
                          "O4'", "C3'", "O3'", "C2'", "O2'", "C1'"))
NUCLEOTIDES = {"rna": "ACGU", "dna": "ACGT"}


class ViewerResidueError(ValueError):
    pass


@dataclass(frozen=True)
class Atom:
    index: int
    line: str
    serial: int
    name: str
    identity: str
    residue: str
    point: np.ndarray
    element: str


def _atoms(lines):
    if sum(line.startswith("MODEL ") for line in lines) > 1:
        raise ViewerResidueError("Use a single-model PDB copy.")
    atoms = []
    serials = set()
    for index, line in enumerate(lines):
        if not line.startswith(("ATOM  ", "HETATM")):
            continue
        try:
            serial = int(line[6:11])
            point = np.array([float(line[k:k+8]) for k in (30, 38, 46)])
        except ValueError as exc:
            raise ViewerResidueError("An atom has an invalid serial or coordinate.") from exc
        if not 1 <= serial <= 99999 or serial in serials or not np.isfinite(point).all():
            raise ViewerResidueError("Use unique positive atom serials and finite coordinates.")
        serials.add(serial)
        atoms.append(Atom(index, line, serial, line[12:16].strip(), line[21:27],
                          line[17:20].strip(), point, line[76:78].strip()))
    if not atoms or len(atoms) > 5000:
        raise ViewerResidueError("Residue replacement accepts 1 to 5,000 atom records.")
    return atoms


def _axes(origin, first, second):
    x = first - origin
    if np.linalg.norm(x) < 0.5:
        raise ViewerResidueError("Residue anchors are too close to align.")
    x /= np.linalg.norm(x)
    z = np.cross(x, second - origin)
    if np.linalg.norm(z) < 0.2:
        raise ViewerResidueError("Residue anchors do not define a clear orientation.")
    z /= np.linalg.norm(z)
    return np.column_stack((x, np.cross(z, x), z))


def _base_anchors(base):
    return ("C1'", "N9", "C4") if base in "AG" else ("C1'", "N1", "C2")


def _candidates(target, family, seed=42):
    if family == "protein":
        sequence = next(key for key, name in AMINO.items() if name == target)
        flavor = 0
    else:
        sequence, flavor = target[-1], 2 if family == "rna" else 6
    mol = Chem.MolFromSequence(sequence, flavor=flavor)
    if mol is None:
        raise ViewerResidueError("The residue template could not be built.")
    mol = Chem.AddHs(mol)
    params = AllChem.ETKDGv3()
    params.randomSeed = seed
    params.numThreads = 1
    params.maxIterations = 40
    ids = list(AllChem.EmbedMultipleConfs(mol, numConfs=6 if family == "protein" else 3, params=params))
    if not ids:
        raise ViewerResidueError("Could not generate a three-dimensional residue template.")
    names = {a.GetIdx(): a.GetPDBResidueInfo().GetName().strip() for a in mol.GetAtoms() if a.GetAtomicNum() != 1}
    elements = {i: mol.GetAtomWithIdx(i).GetSymbol() for i in names}
    Chem.Kekulize(mol, clearAromaticFlags=True)
    bonds = [(b.GetBeginAtomIdx(), b.GetEndAtomIdx(), int(b.GetBondTypeAsDouble())) for b in mol.GetBonds()
             if b.GetBeginAtomIdx() in names and b.GetEndAtomIdx() in names]
    positions = [mol.GetConformer(i).GetPositions() for i in ids]
    return names, elements, bonds, positions


def replace_residue(pdb, atom_serial, target):
    lines = pdb.splitlines()
    atoms = _atoms(lines)
    picked = next((atom for atom in atoms if atom.serial == atom_serial), None)
    if picked is None:
        raise ViewerResidueError("The selected atom is no longer in the copy.")
    source = picked.residue
    if source in AMINO.values() and target in AMINO.values():
        family, keep = "protein", PROTEIN_KEEP
        if "PRO" in (source, target):
            raise ViewerResidueError("Proline replacement requires a separate ring and backbone check.")
        source_anchors = anchor_names = ("CA", "N", "C")
    elif source and source[-1] in "ACGTU" and len(source) <= 2:
        family = "dna" if source.startswith("D") else "rna"
        allowed = {("D" if family == "dna" else "") + b for b in NUCLEOTIDES[family]}
        if source not in allowed or target not in allowed:
            raise ViewerResidueError("Choose a standard replacement in the same DNA or RNA family.")
        keep = NUCLEIC_KEEP
        source_anchors, anchor_names = _base_anchors(source[-1]), _base_anchors(target[-1])
    else:
        raise ViewerResidueError("Choose a supported standard protein, DNA, or RNA residue.")
    if source == target:
        raise ViewerResidueError("Choose a different residue from the selected one.")
    group = [atom for atom in atoms if atom.identity == picked.identity]
    names_by_atom = {atom.name: atom for atom in group}
    if (len(names_by_atom) != len(group) or any(a.residue != source or a.line[16] != " " or
        not a.line.startswith("ATOM  ") or not a.element for a in group)
        or any(line.startswith(("TER ", "ENDMDL")) for line in lines[group[0].index:group[-1].index])):
        raise ViewerResidueError("The residue identity or alternate coordinates are ambiguous.")
    if not all(name in names_by_atom for name in source_anchors):
        raise ViewerResidueError("This residue is missing the atoms needed to align its replacement.")
    if family == "protein" and source != "GLY":
        try:
            n, ca, c, cb = (names_by_atom[k].point for k in ("N", "CA", "C", "CB"))
        except KeyError as exc:
            raise ViewerResidueError("This residue is missing its Cβ stereochemistry anchor.") from exc
        if np.dot(np.cross(n-ca, c-ca), cb-ca) < 0.3:
            raise ViewerResidueError("Only standard L-amino acid geometry is supported.")
    if family == "protein" and "O" not in names_by_atom:
        raise ViewerResidueError("This residue is missing the backbone carbonyl oxygen.")
    if family != "protein" and (("O2'" in names_by_atom) != (family == "rna") or not
        {"C1'", "C2'", "C3'", "C4'", "C5'", "O3'", "O4'", "O5'"} <= names_by_atom.keys()):
        raise ViewerResidueError("The sugar is incomplete or does not match the recorded DNA/RNA type.")
    removed = {a.serial for a in group if a.name not in keep}
    group_serials = {a.serial for a in group}
    retained = {a.name: a for a in group if a.name in keep}
    survivors = [a for a in atoms if a.serial not in removed]
    links = []
    for line in lines:
        if line.startswith("CONECT"):
            chunks = re.findall(".{1,5}", line[6:])
            try:
                ids = [int(chunk) for chunk in chunks if chunk.strip()]
            except ValueError as exc:
                raise ViewerResidueError("The PDB contains unreadable explicit bonds.") from exc
            if ids and any((ids[0] in removed) != (tail in removed)
                           and not {ids[0], tail} <= group_serials for tail in ids[1:]):
                raise ViewerResidueError("Replacement would break a bond to another residue or molecule.")
            if ids and ids[0] not in removed:
                kept = [tail for tail in ids[1:] if tail not in removed]
                if kept:
                    links.append("CONECT" + "".join(f"{i:5d}" for i in [ids[0], *kept]))
        if line.startswith("SSBOND") and source == "CYS" and picked.identity in (line[15:21], line[29:35]):
            raise ViewerResidueError("Replacement of a disulfide-linked residue is not supported.")
        if line.startswith(("LINK  ", "CISPEP", "MODRES")) and (
            picked.identity in (line[21:27], line[51:57], line[15:21], line[29:35], line[16:22])):
            raise ViewerResidueError("This residue has special connectivity or modification records.")

    names, elements, bonds, conformers = _candidates(target, family)
    by_name = {name: index for index, name in names.items()}
    added_ids = [i for i, name in names.items() if name not in keep]
    source_points = [names_by_atom[name].point for name in source_anchors]
    basis = _axes(*source_points)
    reference = {by_name[name]: atom.point for name, atom in retained.items() if name in by_name}
    new_bonds = [(a, b, order) for a, b, order in bonds if a in added_ids or b in added_ids]
    survivor_xyz = np.array([a.point for a in survivors])
    survivor_idx = {atom.serial: i for i, atom in enumerate(survivors)}
    bonded = {(a, b) for a, b, _ in bonds} | {(b, a) for a, b, _ in bonds}
    best = None
    for positions in conformers:
        origin, first, second = [positions[by_name[name]] for name in anchor_names]
        aligned = (positions - origin) @ _axes(origin, first, second) @ basis.T + source_points[0]
        for index, point in reference.items():
            aligned[index] = point
        if any(not 1.15 <= np.linalg.norm(aligned[a] - aligned[b]) <= 1.95 for a, b, _ in new_bonds):
            continue
        if added_ids:
            distances = np.linalg.norm(aligned[added_ids, None, :] - survivor_xyz[None, :, :], axis=2)
            for j, i in enumerate(added_ids):
                for name, atom in retained.items():
                    if (i, by_name.get(name)) in bonded:
                        distances[j, survivor_idx[atom.serial]] = np.inf
            minimum = float(distances.min())
            if minimum < 1.55:
                continue
            score = float(np.maximum(0, 2.7 - distances).sum())
        else:
            minimum, score = None, 0.0
        if best is None or score < best[0]:
            best = (score, aligned, minimum)
    if best is None:
        raise ViewerResidueError("No aligned template passed the local bond and overlap checks.")
    _, coordinates, clearance = best
    connected = {by_name[name]: atom.serial for name, atom in retained.items() if name in by_name}
    next_id = max(a.serial for a in atoms) + 1
    if next_id + len(added_ids) > 100000:
        raise ViewerResidueError("The new atoms would exceed the PDB serial range.")
    emitted = []
    for index in added_ids:
        name, element = names[index], elements[index]
        xyz = [f"{value:8.3f}" for value in coordinates[index]]
        if any(len(value) != 8 for value in xyz):
            raise ViewerResidueError("A replacement coordinate exceeds the PDB range.")
        atom_name = f" {name:<3}" if len(name) < 4 else name
        emitted.append(f"ATOM  {next_id:5d} {atom_name} {target:>3} {picked.identity}{' '*3}{''.join(xyz)}"
                       + f"  1.00  0.00          {element:>2}  ")
        connected[index] = next_id
        next_id += 1
    for a, b, order in new_bonds:
        if a in connected and b in connected:
            links.append("CONECT" + f"{connected[a]:5d}" + f"{connected[b]:5d}" * order)
    group_indices = {atom.index: atom for atom in group}
    result = []
    for i, line in enumerate(lines):
        atom = group_indices.get(i)
        if atom is not None:
            if atom.serial not in removed:
                result.append(line[:17] + f"{target:>3}" + line[20:])
            if i == group[-1].index:
                result.extend(emitted)
        elif line.startswith(("CONECT", "MASTER", "END   ", "SEQRES")) or line.strip() == "END":
            continue
        elif line.startswith("TER ") and line[21:27] == picked.identity and line[17:20].strip() == source:
            result.append(line[:17] + f"{target:>3}" + line[20:])
        elif line.startswith(("ANISOU", "SIGATM", "SIGUIJ")) and line[6:11].strip().isdigit():
            serial = int(line[6:11])
            if serial not in removed:
                chosen = serial in group_serials
                result.append(line[:17] + f"{target:>3}" + line[20:] if chosen else line)
        else:
            result.append(line)
    newline = "\r\n" if "\r\n" in pdb else "\n"
    return {"pdb": newline.join([*result, *links, "END", ""]), "source": source, "target": target,
            "identity": picked.identity.strip(), "removed_atoms": len(removed), "added_atoms": len(emitted),
            "minimum_clearance": round(clearance, 3) if clearance is not None else None}
