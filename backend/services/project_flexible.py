"""Prepare and decode the distinct molecule blocks used by flexible Vina runs."""

from backend.models.project_manifest import ReceptorBondLock
from backend.services.project_bundle import BundleError


def sidechain_candidates(pdb: bytes) -> list[dict[str, str]]:
    candidates = {}
    for line in pdb.splitlines():
        if line.startswith(b"ENDMDL"):
            break
        if not line.startswith(b"ATOM  ") or len(line) < 27:
            continue
        name = line[17:20].decode("ascii").strip()
        if name not in {"ARG", "ASN", "ASP", "CYS", "GLN", "GLU", "HIS", "ILE", "LEU", "LYS",
                        "MET", "PHE", "SER", "THR", "TRP", "TYR", "VAL"}:
            continue
        chain = line[21:22].decode("ascii").strip()
        residue = line[22:27].decode("ascii").strip()
        key = f"{chain}:{residue}"
        candidates[key] = {"id": key, "name": name, "chain": chain}
    return list(candidates.values())


def named_branches(block: str) -> set[tuple[str, str]]:
    records = block.splitlines()
    names = {int(line[6:11]): line[12:16].strip() for line in records
             if line.startswith(("ATOM  ", "HETATM"))}
    result = set()
    for line in records:
        if line.startswith("BRANCH "):
            _, first, second = line.split()
            a, b = sorted((names[int(first)], names[int(second)]))
            if a == b or (a, b) in result:
                raise BundleError("Meeko returned ambiguous flexible bond names")
            result.add((a, b))
    return result


def _flexible_outputs(clean_pdb: bytes, residues: tuple[str, ...],
                      locks: tuple[ReceptorBondLock, ...] = (), *, inspect: bool = False
                      ) -> tuple[str, dict[str, str], dict[str, set[tuple[str, str]]]]:
    from meeko import MoleculePreparation, PDBQTWriterLegacy
    from backend.utils.receptor_prep import _build_polymer

    try:
        prep = MoleculePreparation.from_config({})
        polymer = _build_polymer(clean_pdb.decode("ascii"))
        for residue in residues:
            monomer = polymer.monomers.get(residue)
            if monomer is None or monomer.molsetup is None:
                raise BundleError(f"Flexible residue {residue} is not present in the prepared receptor")
            polymer.flexibilize_sidechain(residue, prep)
        rigid, flexible = PDBQTWriterLegacy.write_from_polymer(polymer)
        if not rigid.strip() or set(flexible) != set(residues):
            raise BundleError("Meeko did not prepare every selected flexible side chain")
        for residue in residues:
            if not any(line.startswith("BRANCH ") for line in flexible[residue].splitlines()):
                raise BundleError(f"Flexible residue {residue} has no rotatable side-chain bonds")
        if not inspect and not locks:
            return rigid, flexible, {}
        baseline = {residue: named_branches(flexible[residue]) for residue in residues}
        if not locks:
            return rigid, flexible, baseline

        by_residue: dict[str, set[tuple[str, str]]] = {}
        for lock in locks:
            if lock.atoms not in baseline.get(lock.residue, ()):
                raise BundleError(f"{lock.residue} {'–'.join(lock.atoms)} is not a rotatable bond in the cleaned receptor")
            by_residue.setdefault(lock.residue, set()).add(lock.atoms)
        for residue, requested in by_residue.items():
            if requested == baseline[residue]:
                raise BundleError(f"Keep at least one bond flexible in {residue}, or remove the side chain")
            monomer = polymer.monomers[residue]
            # Rebuild this monomer so the first flex pass cannot leave stale atom masks
            # or backbone/root assignments in the new torsion tree.
            monomer.is_movable = False
            monomer.parameterize(prep, residue)
            setup = monomer.molsetup
            names = {atom.index: atom.pdbinfo.name.strip() for atom in setup.atoms
                     if not atom.is_ignore and atom.pdbinfo}
            pairs = {}
            for indices, bond in setup.bond_info.items():
                if bond.rotatable and all(index in names for index in indices):
                    key = tuple(sorted(names[index] for index in indices))
                    if key in requested:
                        if key in pairs:
                            raise BundleError(f"Ambiguous atom names for a rotatable bond in {residue}")
                        pairs[key] = bond
            if set(pairs) != requested:
                raise BundleError(f"Meeko did not resolve every requested bond in {residue}")
            for bond in pairs.values():
                bond.rotatable = False
            polymer.flexibilize_sidechain(residue, prep)
        rigid, flexible = PDBQTWriterLegacy.write_from_polymer(polymer)
        if not rigid.strip() or set(flexible) != set(residues) or any(
            named_branches(flexible[residue]) != bonds - by_residue.get(residue, set())
            for residue, bonds in baseline.items()
        ):
            raise BundleError("Meeko did not preserve exactly the remaining flexible bonds")
        return rigid, flexible, baseline
    except BundleError:
        raise
    except Exception as exc:
        raise BundleError("Meeko could not prepare the selected flexible side chains") from exc


def flexible_receptor_bonds(clean_pdb: bytes, residues: tuple[str, ...]) -> list[dict]:
    _, _, branches = _flexible_outputs(clean_pdb, residues, inspect=True)
    return [{"residue": residue, "bonds": sorted(branches[residue])} for residue in residues]


def prepare_flexible_receptor(clean_pdb: bytes, residues: tuple[str, ...],
                              locks: tuple[ReceptorBondLock, ...] = ()) -> tuple[bytes, bytes]:
    rigid, flexible, _ = _flexible_outputs(clean_pdb, residues, locks)
    return rigid.encode("ascii"), "".join(flexible[residue] for residue in residues).encode("ascii")


def residue_labels(raw: bytes) -> set[tuple[bytes, ...]]:
    return {tuple(line.split()[1:]) for line in raw.splitlines() if line.startswith(b"BEGIN_RES ")}


def split_flexible_pose(raw: bytes, expected: set[tuple[bytes, ...]] | None = None) -> tuple[bytes, bytes]:
    """Return ligand model and receptor-side-chain atom records from a native pose."""
    ligand, sidechains = [], []
    residue = None
    seen = set()
    residue_atoms = 0
    for line in raw.splitlines(keepends=True):
        if line.startswith(b"BEGIN_RES "):
            label = tuple(line.split()[1:])
            if residue is not None or len(label) not in (2, 3) or label in seen:
                raise BundleError("Invalid flexible residue block in Vina pose")
            residue, residue_atoms = label, 0
            seen.add(label)
        elif line.startswith(b"END_RES "):
            if residue != tuple(line.split()[1:]) or not residue_atoms:
                raise BundleError("Incomplete flexible residue block in Vina pose")
            residue = None
        elif residue is None:
            ligand.append(line)
        elif line.startswith((b"ATOM  ", b"HETATM")):
            sidechains.append(line if line.endswith(b"\n") else line + b"\n")
            residue_atoms += 1
    if residue is not None or not sidechains or not any(line.startswith((b"ATOM  ", b"HETATM")) for line in ligand):
        raise BundleError("Flexible Vina pose must contain both ligand and side-chain coordinates")
    if expected is not None and seen != expected:
        raise BundleError("Vina returned different side chains than the prepared receptor")
    return b"".join(ligand), b"".join(sidechains)
