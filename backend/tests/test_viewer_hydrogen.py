from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.routers.structures import router

Chem = pytest.importorskip("rdkit.Chem")

# Isolated alanine heavy-atom fragment; the CB (serial 5) has three missing H.
ALA = """ATOM      1  N   ALA A   1      -0.677  -1.230  -0.491  1.00  0.00           N
ATOM      2  CA  ALA A   1      -0.001   0.064  -0.491  1.00  0.00           C
ATOM      3  C   ALA A   1       1.499  -0.110  -0.491  1.00  0.00           C
ATOM      4  O   ALA A   1       2.065  -0.922   0.251  1.00  0.00           O
ATOM      5  CB  ALA A   1      -0.509   0.856   0.727  1.00  0.00           C
TER
END
"""


def fill(pdb=ALA, atom=5):
    app = FastAPI()
    app.include_router(router)
    return TestClient(app).post("/copy/hydrogens", json={"pdb": pdb, "atom_serial": atom})


def test_selected_atom_fill_reopens_and_preserves_heavy_records(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    answer = fill()
    assert answer.status_code == 200, answer.text
    result = answer.json()
    assert result["added"] == 3
    new = result["pdb"]
    assert [line for line in new.splitlines() if line.startswith("ATOM") and line[76:78].strip() != "H"] == ALA.splitlines()[:5]
    molecule = Chem.MolFromPDBBlock(new, removeHs=False)
    assert molecule.GetNumAtoms() == 8
    for atom in molecule.GetAtoms():
        if atom.GetAtomicNum() == 1:
            assert [n.GetPDBResidueInfo().GetSerialNumber() for n in atom.GetNeighbors()] == [5]
            assert atom.GetPDBResidueInfo().GetResidueNumber() == 1
    assert fill(new).json() == {"pdb": new, "added": 0, "atom_serial": 5}
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("pdb,atom", [
    (ALA, 77), (ALA.replace("CB  ALA", "CB AALA"), 5),
    ("MODEL        1\n" + ALA + "MODEL        2\n" + ALA, 5),
    (ALA.replace("    5  CB", "    2  CB"), 5), (ALA, "5"),
])
def test_unsupported_or_ambiguous_fill_rejected(pdb, atom):
    assert fill(pdb, atom).status_code == 422
