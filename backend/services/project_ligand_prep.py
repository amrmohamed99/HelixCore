"""Prepare a selected, immutable project SDF record for Vina."""

from collections import Counter
from io import BytesIO
from math import isfinite

from rdkit import Chem, rdBase
from rdkit.Chem import AllChem

from backend.services.project_bundle import BundleConflict, BundleError, BundleMissing, LibraryLigandPreparation, LigandFlexibilityProfile
from backend.services.project_library import MAX_DESCRIPTOR_ATOMS, sdf_entries
from backend.services.project_pose_files import verified_bytes
from backend.utils.pdbqt_utils import check_pdbqt_records


def _conformer(molecule, generate):
    if (not 0 < molecule.GetNumAtoms() <= MAX_DESCRIPTOR_ATOMS or len(Chem.GetMolFrags(molecule)) != 1
        or any(not atom.GetAtomicNum() or atom.HasQuery() for atom in molecule.GetAtoms())):
        raise BundleError("Preparation requires one concrete molecule of at most 512 atoms")
    if molecule.GetNumConformers() != 1:
        raise BundleError("Expected one source coordinate set")
    original = molecule.GetConformer()
    if not all(isfinite(float(part)) for xyz in original.GetPositions() for part in xyz):
        raise BundleError("Source coordinate set contains non-finite values")
    if generate or not original.Is3D():
        if not generate:
            raise BundleError("This SDF has no 3D conformer. Choose Generate 3D conformer to continue.")
        molecule.RemoveAllConformers()
        molecule = Chem.AddHs(molecule)
        options = AllChem.ETKDGv3()
        options.randomSeed = 42
        options.numThreads = 1
        options.maxIterations = 20
        options.timeout = 10
        if AllChem.EmbedMolecule(molecule, options) < 0:
            raise BundleError("RDKit could not generate a 3D conformer")
        return molecule, "etkdg-v3-seed42"
    return Chem.AddHs(molecule, addCoords=True), "source-3d"


def _verify_atom_mapping(lines, molecule, cuts):
    fields = [part for line in lines if line.startswith("REMARK INDEX MAP ") for part in line.split()[3:]]
    indices = list(map(int, fields))
    mapping = dict(zip(indices[::2], indices[1::2]))
    atoms = [line for line in lines if line.startswith(("ATOM  ", "HETATM"))]
    coords = lambda line: tuple(float(line[i:i + 8]) for i in (30, 38, 46))
    glue = [line for line in atoms if line.split()[-1] in {f"G{i}" for i in range(len(cuts))}]
    coordinates = {int(line[6:11]): coords(line) for line in atoms if line not in glue}
    if (len(mapping) * 2 != len(indices) or len(coordinates) + len(glue) != len(atoms)
        or len(mapping) != len(coordinates) or set(mapping.values()) != coordinates.keys()
        or any(not 1 <= index <= molecule.GetNumAtoms() for index in mapping)
        or not any(line.startswith("REMARK SMILES IDX ") for line in lines)):
        raise BundleError("Meeko did not provide a complete atom mapping")
    positions = molecule.GetConformer().GetPositions()
    expected = Counter((f"G{i}", tuple(round(float(x), 3) for x in positions[atom]))
                       for i, pair in enumerate(cuts) for atom in pair)
    observed = Counter((line.split()[-1], coords(line)) for line in glue)
    if expected != observed:
        raise BundleError("Meeko emitted inconsistent macrocycle closure coordinates")
    for atom in molecule.GetAtoms():
        if atom.GetAtomicNum() == 1:
            continue
        idx = atom.GetIdx()
        actual = coordinates.get(mapping.get(idx + 1))
        if actual is None or any(not isfinite(a) or abs(a - b) > 0.00051 for a, b in zip(actual, positions[idx])):
            raise BundleError("Meeko output does not preserve the prepared heavy-atom coordinates")


def _flexibility_options(molecule, profile):
    kwargs = {"flexible_amides": profile.flexible_amides, "rigid_macrocycles": profile.rigid_macrocycles}
    prepare = {}
    if profile.ring_cut:
        if profile.rigid_macrocycles:
            raise BundleError("Choose a rigid macrocycle or an explicit cut, not both")
        a, b = sorted(index - 1 for index in profile.ring_cut)
        bond = molecule.GetBondBetweenAtoms(a, b) if 0 <= a < b < molecule.GetNumAtoms() else None
        if not bond or bond.GetBondType() != Chem.BondType.SINGLE or any(
            molecule.GetAtomWithIdx(i).GetAtomicNum() != 6 or molecule.GetAtomWithIdx(i).GetIsAromatic() for i in (a, b)
        ) or not any(7 <= len(ring) <= 33 and bond.GetIdx() in ring for ring in molecule.GetRingInfo().BondRings()):
            raise BundleError("Choose two bonded source atoms on a non-aromatic carbon–carbon single bond in a 7–33 atom ring")
        positions = molecule.GetConformer().GetPositions()
        prepare = {"delete_ring_bonds": [(a, b)], "glue_pseudo_atoms": {a: positions[b].tolist(), b: positions[a].tolist()}}
    locked = set()
    if rule := profile.locked_torsion:
        query = Chem.MolFromSmarts(rule.smarts)
        a, b = (index - 1 for index in rule.pair)
        if (query is None or not 2 <= query.GetNumAtoms() <= 12 or min(a, b) < 0 or max(a, b) >= query.GetNumAtoms()
            or a == b or query.GetBondBetweenAtoms(a, b) is None or "$" in rule.smarts):
            raise BundleError("Provide a non-recursive SMARTS with 2–12 atoms and two bonded pattern positions")
        matches = molecule.GetSubstructMatches(query, uniquify=False, maxMatches=257)
        if not matches or len(matches) > 256:
            raise BundleError("The torsion pattern must match 1–256 times in the selected ligand")
        for match in matches:
            pair = tuple(sorted((match[a], match[b])))
            bond = molecule.GetBondBetweenAtoms(*pair)
            if not bond or bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE or any(
                molecule.GetAtomWithIdx(i).GetAtomicNum() <= 1 for i in pair
            ):
                raise BundleError("Lock torsions only on non-ring heavy-atom single bonds")
            locked.add(pair)
        kwargs.update(rigidify_bonds_smarts=[rule.smarts], rigidify_bonds_indices=[(a, b)])
    return kwargs, prepare, locked


def prepare_library_ligand(store, project_id, asset_id, generate, flexibility=None):
    project = store.read(project_id)
    path = f"files/{asset_id.hex}.sdf"
    source = next((entry for entry in project.library_sdf_records if entry.artifact_path == path), None)
    if source is None:
        raise BundleMissing("Choose an indexed SDF ligand from this project")
    if path in project.archived_structure_paths:
        raise BundleConflict("Restore this ligand before preparing it")
    item, _ = store.read_artifact(project, path)
    raw = verified_bytes(store, project, path, role="ligand")
    indexed = sdf_entries(raw, item.label, "")
    if len(indexed) != 1 or indexed[0].digest != source.mol_block_sha256:
        raise BundleError("The selected record no longer matches its indexed chemistry")
    molecule = next(Chem.ForwardSDMolSupplier(BytesIO(raw), sanitize=True, removeHs=False, strictParsing=True), None)
    if molecule is None:
        raise BundleError("Could not read the indexed SDF molecule")
    heavy_atoms = molecule.GetNumHeavyAtoms()
    try:
        from meeko import MoleculePreparation, PDBQTWriterLegacy, __version__ as meeko_version

        molecule, coordinate_mode = _conformer(molecule, generate)
        profile = flexibility or LigandFlexibilityProfile()
        kwargs, prepare, locked = _flexibility_options(molecule, profile)
        setups = MoleculePreparation(**kwargs).prepare(molecule, **prepare)
        if len(setups) != 1:
            raise BundleError("Expected one Meeko setup for the selected ligand")
        setup = setups[0]
        cuts = tuple(tuple(pair) for pair in setup.ring_closure_info.bonds_removed)
        if prepare and set(cuts) != set(prepare["delete_ring_bonds"]):
            raise BundleError("Meeko could not apply the requested ring cut; no ligand was saved")
        if any(setup.bond_info[pair].rotatable for pair in locked):
            raise BundleError("Meeko could not lock every matching torsion; no ligand was saved")
        output, success, _ = PDBQTWriterLegacy.write_string(setup, add_index_map=True)
        if not success or not output:
            raise BundleError("Meeko did not produce a prepared ligand")
        lines = output.splitlines()
        check_pdbqt_records(lines, "ligand")
        _verify_atom_mapping(lines, molecule, cuts)
    except BundleError:
        raise
    except (ImportError, ValueError, RuntimeError, KeyError, AssertionError) as exc:
        raise BundleError("Meeko ligand preparation failed; no fallback output was written") from exc

    derived = None
    conformer = (Chem.MolToMolBlock(molecule) + "$$$$\n").encode("utf-8")
    output_bytes = output.encode("ascii")

    def save(current, artifacts):
        nonlocal derived
        if path in current.archived_structure_paths:
            raise BundleConflict("The source ligand was archived during preparation")
        verified_bytes(store, current, path, role="ligand")
        saved_coordinates, prepared = artifacts
        derived = LibraryLigandPreparation(
            source_path=path, prepared_path=prepared.path, conformer_path=saved_coordinates.path,
            coordinate_mode=coordinate_mode, meeko_version=meeko_version, rdkit_version=rdBase.rdkitVersion,
            source_heavy_atoms=heavy_atoms,
            flexibility=profile, emitted_branches=sum(line.startswith("BRANCH ") for line in lines),
            ring_cuts=tuple(tuple(index + 1 for index in pair) for pair in cuts),
        )
        artifact_hashes = {item.path: item.sha256 for item in current.artifacts}
        if any(row.source_path == path and row.coordinate_mode == coordinate_mode and row.meeko_version == meeko_version
               and row.rdkit_version == rdBase.rdkitVersion and (row.flexibility or LigandFlexibilityProfile()) == profile
               and artifact_hashes[row.prepared_path] == prepared.sha256
               for row in current.ligand_preparations):
            raise BundleConflict("This exact preparation is already in the project library")
        return {"ligand_preparations": (*current.ligand_preparations, derived)}

    label = item.label[:123]
    tags = []
    if profile.flexible_amides:
        tags.append("flex amides")
    if profile.rigid_macrocycles:
        tags.append("rigid rings")
    if profile.ring_cut:
        tags.append("cut " + "–".join(map(str, profile.ring_cut)))
    if profile.locked_torsion:
        tags.append("locked torsions")
    suffix = f" · {', '.join(tags)}" if tags else ""
    marker = f" · Meeko{suffix}.pdbqt"
    updated = store.update_history(project_id, save, (("structure_source", "sdf", conformer), ("ligand", "pdbqt", output_bytes)),
                                   labels=(f"{label} · preparation conformer", f"{label[:160 - len(marker)]}{marker}"))
    return updated, derived
