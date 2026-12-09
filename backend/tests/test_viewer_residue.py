"""Controls are synthetic three-residue chains, not biological targets."""

import math

from fastapi.testclient import TestClient
import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from backend.main import app
from backend.services.viewer_residue import ViewerResidueError, replace_residue


def chain_fixture(sequence, flavor):
    mol = Chem.AddHs(Chem.MolFromSequence(sequence, flavor=flavor))
    params = AllChem.ETKDGv3()
    params.randomSeed = 42
    assert AllChem.EmbedMolecule(mol, params) == 0
    AllChem.UFFOptimizeMolecule(mol, maxIters=150)
    return Chem.MolToPDBBlock(Chem.RemoveHs(mol))


def atoms(pdb):
    return {int(line[6:11]): line for line in pdb.splitlines() if line.startswith("ATOM  ")}


def residue_no(line):
    return int(line[22:26])


def point(line):
    return [float(line[i:i+8]) for i in (30, 38, 46)]


def bond_inventory(pdb):
    inventory = set()
    for line in pdb.splitlines():
        if line.startswith("CONECT"):
            numbers = [int(line[i:i+5]) for i in range(6, len(line), 5)]
            inventory.update(tuple(sorted((numbers[0], end))) for end in numbers[1:])
    return inventory


@pytest.mark.parametrize(("sequence", "flavor", "target", "expected"), [
    ("GAG", 0, "VAL", {"CB", "CG1", "CG2"}),
    ("CAC", 2, "G", {"N9", "N2", "O6"}),
    ("TAT", 6, "DG", {"N9", "N2", "O6"}),
    ("CAC", 2, "C", {"N1", "N4", "O2"}),
])
def test_intact_chain_keeps_neighbors_backbone_and_links(sequence, flavor, target, expected):
    original = chain_fixture(sequence, flavor)
    before = atoms(original)
    chosen = next(serial for serial, line in before.items() if residue_no(line) == 2)
    result = replace_residue(original, chosen, target)
    output = result["pdb"]
    assert replace_residue(original, chosen, target) == result
    after = atoms(output)
    assert all(after[serial] == line for serial, line in before.items() if residue_no(line) != 2)
    assert {line[17:20].strip() for line in after.values() if residue_no(line) == 2} == {target}
    keep = {"N", "CA", "C", "O"} if not flavor else {"P", "OP1", "OP2", "C1'", "C2'", "C3'", "C4'", "C5'",
                                                       "O2'", "O3'", "O4'", "O5'"}
    for serial, line in before.items():
        if residue_no(line) == 2 and line[12:16].strip() in keep:
            assert after[serial][:17] + after[serial][20:] == line[:17] + line[20:]
    new_ids = after.keys() - before.keys()
    assert expected <= {after[i][12:16].strip() for i in new_ids}
    assert len(new_ids) == result["added_atoms"]
    previous_links = {pair for pair in bond_inventory(original) if
                      residue_no(before[pair[0]]) != residue_no(before[pair[1]])}
    assert len(previous_links) == 2 and previous_links <= bond_inventory(output)
    for a, b in bond_inventory(output):
        assert a in after and b in after
        if a in new_ids or b in new_ids:
            assert 1.149 <= math.dist(point(after[a]), point(after[b])) <= 1.951
    assert Chem.MolFromPDBBlock(output, proximityBonding=False).GetNumAtoms() == len(after)
    assert result["minimum_clearance"] >= 1.55


def test_errors_do_not_return_an_edited_copy():
    original = chain_fixture("GAG", 0)
    source = atoms(original)
    selected = next(i for i, line in source.items() if residue_no(line) == 2 and line[12:16].strip() == "CA")
    atom_line = source[selected]
    for invalid, target, serial in [
        (original, "PRO", selected), (original, "ALA", selected), (original, "G", selected),
        (original, "VAL", 99999), (original.replace(atom_line, atom_line[:16] + "A" + atom_line[17:]), "VAL", selected),
    ]:
        with pytest.raises(ViewerResidueError):
            replace_residue(invalid, serial, target)
    side = next(i for i, line in source.items() if residue_no(line) == 2 and line[12:16].strip() == "CB")
    with pytest.raises(ViewerResidueError, match="break a bond"):
        replace_residue(original + f"CONECT{side:5d}{1:5d}\n", selected, "VAL")
    response = TestClient(app).post("/api/structures/copy/residue",
                                    json={"pdb": original, "atom_serial": selected, "target": "VAL"})
    assert response.status_code == 200 and response.json()["pdb"] != original
    response = TestClient(app).post("/api/structures/copy/residue",
                                    json={"pdb": original, "atom_serial": selected, "target": "DA"})
    assert response.status_code == 422 and "pdb" not in response.json()
