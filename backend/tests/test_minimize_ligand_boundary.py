"""Safety and engine-boundary tests for ligand minimization."""

import asyncio

from rdkit import Chem
from rdkit.Chem import AllChem

from backend.models.schemas import MinimizeRequest
from backend.routers.minimize import minimize


def _write_rdkit_ligand(path) -> None:
    molecule = Chem.AddHs(Chem.MolFromSmiles("CCO"))
    assert AllChem.EmbedMolecule(molecule, randomSeed=42) == 0
    Chem.MolToPDBFile(molecule, str(path))


def test_rdkit_minimizer_processes_ligand_pdb_without_openbabel(tmp_path):
    ligand_path = tmp_path / "ethanol.pdb"
    _write_rdkit_ligand(ligand_path)

    response = asyncio.run(minimize(MinimizeRequest(directory=str(tmp_path), force_field="MMFF94")))

    assert response.processed == 1
    assert response.failed == 0
    assert (tmp_path / "rdkit_min" / "ethanol.pdb").is_file()


def test_rdkit_minimizer_rejects_protein_pdb_and_preserves_source(tmp_path):
    protein_path = tmp_path / "protein.pdb"
    source = (
        "ATOM      1  N   ALA A   1       0.000   0.000   0.000  1.00 20.00           N\n"
        "ATOM      2  CA  ALA A   1       1.450   0.000   0.000  1.00 20.00           C\n"
        "ATOM      3  C   ALA A   1       2.000   1.400   0.000  1.00 20.00           C\n"
        "END\n"
    )
    protein_path.write_text(source, encoding="utf-8")

    response = asyncio.run(minimize(MinimizeRequest(directory=str(tmp_path), force_field="UFF")))

    assert response.processed == 0
    assert response.failed == 1
    assert response.failures[0].reason == "macromolecule_input_rejected"
    assert protein_path.read_text(encoding="utf-8") == source
    assert not (tmp_path / "rdkit_min" / "protein.pdb").exists()
