from io import BytesIO
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from rdkit import Chem
from rdkit.Chem import AllChem

from backend.routers import projects
from backend.services import project_providers
from backend.services.project_bundle import PortableProjectStore
from backend.services.structure_sources import StructureSourceError


def test_provider_batch_records_source_bytes_partial_failure_and_no_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(projects, "WORKSPACE_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(projects.router)
    pdb = b"HEADER".ljust(62) + b"1UBQ\nATOM      1  CA  ALA A   1       2.000   3.000   4.000  1.00 10.00           C\nEND\n"
    two_d = (Chem.MolToMolBlock(Chem.MolFromSmiles("CCO")) + "\n> <chembl_id>\nCHEMBL545\n\n").encode()
    mol = Chem.AddHs(Chem.MolFromSmiles("CCO"))
    assert AllChem.EmbedMolecule(mol, randomSeed=42) == 0
    three_d = (Chem.MolToMolBlock(mol) + "\n> <PUBCHEM_COMPOUND_CID>\n702\n\n$$$$\n").encode()
    calls = []

    def fake(url, *, allowed_hosts, **limits):
        calls.append(url)
        assert allowed_hosts and limits["timeout"] <= 8 and limits["max_bytes"] <= 24 * 1024 * 1024
        if "1UBQ" in url:
            data = pdb
        elif "CHEMBL545" in url:
            data = two_d
        elif "/702/" in url or "/703/" in url:
            assert "record_type=3d" in url
            data = three_d
        else:
            raise StructureSourceError("No structure was found")
        return data, url, "text/plain"

    monkeypatch.setattr(project_providers, "_request_bytes", fake)
    with TestClient(app) as client:
        created = client.post("/portable", json={"name": "Provider records"}).json()
        base = f"/portable/{created['project_id']}"

        def add(provider, *ids):
            result = client.post(base + "/library/providers", json={"provider": provider, "identifiers": ids})
            assert result.status_code == 201, result.text
            return result.json()

        mixed = add("rcsb", "1ubq", "9ZZZ", "https://bad", "1UBQ")
        assert [row["status"] for row in mixed["records"]] == ["imported", "rejected", "rejected", "duplicate"]
        assert len(calls) == 2
        assert [row["status"] for row in add("pubchem", "702", "703")["records"]] == ["imported", "rejected"]
        assert add("chembl", "chembl545")["records"][0]["status"] == "imported"
        again = add("chembl", "CHEMBL545")
        assert again["records"][0]["status"] == "duplicate"
        records = again["project"]["provider_records"]
        assert [row["coordinates"] for row in records] == ["archive", "provider-3d", "provider-2d"]
        assert client.post(base + "/library/providers", json={"provider": "zinc", "identifiers": ["1"]}).status_code == 422
        assert client.post(base + "/library/providers", json={"provider": "rcsb", "identifiers": ["1UBQ"] * 11}).status_code == 422
        chembl_path = records[-1]["artifact_path"]
        prepare = base + f"/library/{chembl_path.split('/')[-1].split('.')[0]}/prepare"
        assert client.post(prepare, json={"generate_3d": False}).status_code == 422
        produced = client.post(prepare, json={"generate_3d": True})
        assert produced.status_code == 201, produced.text
        assert produced.json()["preparation"]["source_path"] == chembl_path
        assert produced.json()["preparation"]["coordinate_mode"] == "etkdg-v3-seed42"
        assert produced.json()["project"]["provider_records"] == records
        archive = client.get(base + "/archive").content
    with ZipFile(BytesIO(archive)) as bundle:
        assert [bundle.read(row["source_path"]) for row in records] == [pdb, three_d, two_d]
        assert bundle.read(records[-1]["artifact_path"]).endswith(b"$$$$\n")
    restored = PortableProjectStore(tmp_path / "restored").import_archive(BytesIO(archive))
    assert [row.identifier for row in restored.provider_records] == ["1UBQ", "702", "CHEMBL545"]
