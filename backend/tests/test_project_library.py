from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import UUID
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from rdkit import Chem
from rdkit.Chem import AllChem, Descriptors, Lipinski
import pytest

from backend.routers import projects
from backend.services.project_bundle import BundleConflict, BundleError, PortableProjectStore, LibraryLigandPreparation
from backend.services.project_docking import ProjectRunRequest, initialize_run, make_plan
from backend.services.project_library import add_missing_descriptors, import_sdf, validate_structure_file
from backend.services.project_ligand_prep import prepare_library_ligand

PDB = b"ATOM      1  CA  ALA A   1       2.000   3.000   4.000  1.00 10.00           C\nEND\n"
CIF = b"data_test\nloop_\n_atom_site.Cartn_x\n_atom_site.Cartn_y\n_atom_site.Cartn_z\n2.0 3.0 4.0\n"
MOL2 = (b"@<TRIPOS>MOLECULE\nC molecule\n1 0 0 0 0\nSMALL\nNO_CHARGES\n"
        b"@<TRIPOS>ATOM\n1 C1 2.0 3.0 4.0 C.3\n")


@pytest.mark.parametrize(("body", "extension"), [(PDB, ".pdb"), (CIF, ".cif"), (MOL2, ".mol2")])
def test_supported_text_formats_require_finite_atoms(body, extension):
    validate_structure_file(body, extension, "ligand")
    malformed = body.replace(b"2.000", b"  NaN").replace(b"2.0 ", b"nan ")
    with pytest.raises(BundleError, match="Invalid"):
        validate_structure_file(malformed, extension, "ligand")


def test_validated_files_distinguish_records_and_duplicates(tmp_path, monkeypatch):
    monkeypatch.setattr(projects, "WORKSPACE_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(projects.router)
    with TestClient(app) as client:
        project = client.post("/portable", json={"name": "Folder import"}).json()
        base = f"/portable/{project['project_id']}/library/files"
        def send(name, data, role="ligand"):
            return client.post(base, params={"name": name, "role": role}, content=data,
                               headers={"Content-Type": "application/octet-stream"})
        first = send("first.pdb", PDB)
        duplicate = send("renamed.pdb", PDB)
        second = send("first.pdb", PDB.replace(b"2.000", b"5.000"))
        assert [row.status_code for row in (first, duplicate, second)] == [201, 201, 201]
        rows = [item.json()["records"][0] for item in (first, duplicate, second)]
        assert [item["status"] for item in rows] == ["imported", "duplicate", "imported"]
        assert rows[0]["artifact_path"] == rows[1]["artifact_path"] != rows[2]["artifact_path"]
        assert send("bad.pdb", b"not atoms").status_code == 422
        assert send("bad.txt", PDB).status_code == 422
        assert send("ligand.pdbqt", PDB).status_code == 422
        assert send("receptor.pdbqt", b"MODEL 1\n" + PDB, "receptor").status_code == 422
        assert send("ligand.pdbqt", b"ROOT\n" + PDB + b"ENDROOT\nTORSDOF 0\n", "receptor").status_code == 422
        final = client.get(f"/portable/{project['project_id']}").json()
        assert len(final["artifacts"]) == 2


def test_sdf_descriptors_round_trip_backfill_and_no_pdb_inference(tmp_path):
    store = PortableProjectStore(tmp_path)
    project = store.create("Descriptor evidence")
    rid = project.project_id
    data = sdf("CCO", title="Ethanol")
    project = import_sdf(store, rid, "controls.sdf", data, "")["project"]
    summary = project.library_sdf_records[0].descriptors
    expected = Chem.MolFromSmiles("CCO")
    assert summary.molecular_weight_da == pytest.approx(Descriptors.MolWt(expected))
    assert summary.logp == pytest.approx(Descriptors.MolLogP(expected))
    assert summary.tpsa_angstrom2 == pytest.approx(Descriptors.TPSA(expected))
    assert (summary.donors, summary.acceptors) == (Lipinski.NumHDonors(expected), Lipinski.NumHAcceptors(expected))
    project = store.attach_structure(rid, "ligand", "raw.pdb", BytesIO(PDB))
    before = project.library_sdf_records[0]
    older = store.update_history(rid, lambda _p, _a: {
        "library_sdf_records": (before.model_copy(update={"descriptors": None}),),
    })
    after, count = add_missing_descriptors(store, rid)
    assert count == 1 and after.library_sdf_records == (before,)
    assert after.artifacts == older.artifacts and after.archived_structure_paths == older.archived_structure_paths
    assert add_missing_descriptors(store, rid)[1] == 0
    bundle = BytesIO()
    store.export(rid, bundle)
    assert PortableProjectStore(tmp_path / "reopened").import_archive(bundle).library_sdf_records == (before,)


def test_descriptor_backfill_rejects_changed_ligand(tmp_path):
    store = PortableProjectStore(tmp_path)
    rid = store.create("Descriptor integrity").project_id
    data = sdf("CCO", title="Ethanol")
    project = import_sdf(store, rid, "controls.sdf", data, "")["project"]
    record = project.library_sdf_records[0].model_copy(update={"descriptors": None})
    older = store.update_history(rid, lambda _p, _a: {"library_sdf_records": (record,)})
    _, file = store.read_artifact(older, record.artifact_path)
    file.write_bytes(b"X" + data[1:])
    with pytest.raises(BundleError, match="checksum"):
        add_missing_descriptors(store, rid)
    assert store.read(rid).library_sdf_records == (record,)


def sdf(smiles, *, title="", property_name=""):
    mol = Chem.MolFromSmiles(smiles)
    mol.SetProp("_Name", title)
    data = Chem.MolToMolBlock(mol)
    if property_name:
        data += f">  <AuditName>\n{property_name}\n\n"
    return (data + "$$$$\n").encode()


def test_indexed_ligand_prepare_opt_in_and_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(projects, "WORKSPACE_DIR", str(tmp_path / "workspace"))
    app = FastAPI()
    app.include_router(projects.router)
    raw = sdf("CCO", title="Ethanol")
    with TestClient(app) as client:
        original = client.post("/portable", json={"name": "Preparation"}).json()
        base = f"/portable/{original['project_id']}"
        response = client.post(base + "/library/sdf", params={"name": "control.sdf"}, content=raw,
                               headers={"Content-Type": "application/octet-stream"})
        assert response.status_code == 201, response.text
        imported = response.json()
        source = imported["records"][0]["artifact_path"]
        endpoint = base + f"/library/{Path(source).stem}/prepare"
        denied = client.post(endpoint, json={})
        assert denied.status_code == 422 and "no 3D conformer" in denied.text
        assert client.get(base).json()["artifacts"] == imported["project"]["artifacts"]
        result = client.post(endpoint, json={"generate_3d": True})
        assert result.status_code == 201, result.text
        preparation = result.json()["preparation"]
        assert preparation["source_path"] == source
        assert preparation["coordinate_mode"] == "etkdg-v3-seed42"
        assert preparation["source_heavy_atoms"] == 3
        assert client.post(endpoint, json={"generate_3d": True}).status_code == 409
        other = client.post("/portable", json={"name": "Other"}).json()["project_id"]
        assert client.post(endpoint.replace(original["project_id"], other), json={"generate_3d": True}).status_code == 404
        assert client.put(endpoint.removesuffix("/prepare") + "/visibility", json={"archived": True}).status_code == 200
        assert client.post(endpoint, json={"generate_3d": True}).status_code == 409
        saved = client.get(base + "/archive").content
    with ZipFile(BytesIO(saved)) as archive:
        assert archive.read(source) == raw
        assert b"REMARK INDEX MAP " in archive.read(preparation["prepared_path"])
        out = next(Chem.ForwardSDMolSupplier(BytesIO(archive.read(preparation["conformer_path"]))))
        assert out.GetConformer().Is3D()
    after = PortableProjectStore(tmp_path / "reopened").import_archive(BytesIO(saved))
    assert after.ligand_preparations[0].model_dump(mode="json") == preparation
    assert len(after.artifacts) == len(imported["project"]["artifacts"]) + 2
    assert after.library_sdf_records[0].artifact_path == source


def test_indexed_ligand_retains_3d_and_rejects_tampering(tmp_path):
    store = PortableProjectStore(tmp_path)
    rid = store.create("Preserve source 3D").project_id
    mol = Chem.AddHs(Chem.MolFromSmiles("CCO"))
    assert AllChem.EmbedMolecule(mol, randomSeed=123) == 0
    raw = (Chem.MolToMolBlock(mol) + "$$$$\n").encode()
    indexed = import_sdf(store, rid, "coordinates.sdf", raw, "")["project"]
    source = indexed.library_sdf_records[0].artifact_path
    asset = UUID(Path(source).stem)
    project, prepared = prepare_library_ligand(store, rid, asset, False)
    assert prepared.coordinate_mode == "source-3d"
    _, conformer_file = store.read_artifact(project, prepared.conformer_path)
    reference = next(Chem.ForwardSDMolSupplier(BytesIO(raw))).GetConformer().GetPositions()
    retained = next(Chem.SDMolSupplier(str(conformer_file))).GetConformer().GetPositions()
    assert retained.tolist() == reference.tolist()
    _, source_file = store.read_artifact(project, source)
    source_file.write_bytes(b"X" + raw[1:])
    with pytest.raises(BundleError, match="checksum"):
        prepare_library_ligand(store, rid, asset, False)
    assert store.read(rid).ligand_preparations == (prepared,)


def test_ligand_flexibility_profiles_change_outputs_and_survive_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(projects, "WORKSPACE_DIR", str(tmp_path / "workspace"))
    app = FastAPI()
    app.include_router(projects.router)
    with TestClient(app) as client:
        project = client.post("/portable", json={"name": "Flexibility tests"}).json()
        base = f"/portable/{project['project_id']}"

        def upload(smiles, name):
            mol = Chem.AddHs(Chem.MolFromSmiles(smiles))
            assert AllChem.EmbedMolecule(mol, randomSeed=2279) == 0
            raw = Chem.MolToMolBlock(mol).encode() + b"$$$$\n"
            response = client.post(base + "/library/sdf", params={"name": name}, content=raw,
                                   headers={"Content-Type": "application/octet-stream"})
            assert response.status_code == 201, response.text
            record = response.json()["records"][0]
            assert record["status"] == "imported", record
            source = record["artifact_path"]
            return base + f"/library/{Path(source).stem}/prepare", source, raw

        def prepare(endpoint, **flexibility):
            response = client.post(endpoint, json={"flexibility": flexibility})
            assert response.status_code == 201, response.text
            return response.json()["preparation"]

        amide, _, _ = upload("CCNC(C)=O", "amide.sdf")
        normal_amide = prepare(amide)
        flexible_amide = prepare(amide, flexible_amides=True)
        assert flexible_amide["emitted_branches"] == normal_amide["emitted_branches"] + 1
        chain, _, _ = upload("CCCC", "butane.sdf")
        assert prepare(chain)["emitted_branches"] == 1
        assert prepare(chain, locked_torsion={"smarts": "CCCC", "pair": [2, 3]})["emitted_branches"] == 0

        ring, ring_source, ring_raw = upload("C1(C)CCCC=CC(C)CCCC1", "macrocycle.sdf")
        automatic = prepare(ring)
        rigid = prepare(ring, rigid_macrocycles=True)
        first = prepare(ring, ring_cut=[3, 4])
        second = prepare(ring, ring_cut=[4, 5])
        assert automatic["ring_cuts"] and automatic["emitted_branches"] > 0
        assert rigid["ring_cuts"] == [] and rigid["emitted_branches"] == 0
        assert first["ring_cuts"] == [[3, 4]] and second["ring_cuts"] == [[4, 5]]
        before = client.get(base).json()
        for bad in ({"ring_cut": [6, 7]}, {"ring_cut": [3, 4], "rigid_macrocycles": True},
                    {"locked_torsion": {"smarts": "CCC", "pair": [1, 3]}}, {"double_bond_penalty": 0}):
            assert client.post(ring, json={"flexibility": bad}).status_code == 422
        assert client.get(base).json() == before
        archive = client.get(base + "/archive").content
    restored = PortableProjectStore(tmp_path / "reopen-flexibility").import_archive(BytesIO(archive))
    assert [row.model_dump(mode="json") for row in restored.ligand_preparations[-4:]] == [automatic, rigid, first, second]
    pdbqt_glue = []
    with ZipFile(BytesIO(archive)) as bundle:
        assert bundle.read(ring_source) == ring_raw
        for record in (first, second):
            output = bundle.read(record["prepared_path"]).splitlines()
            assert any(line.startswith(b"REMARK INDEX MAP") for line in output)
            glue = {line[30:54] for line in output if line.startswith(b"ATOM") and line.split()[-1] == b"G0"}
            assert len(glue) == 2
            pdbqt_glue.append(glue)
    assert pdbqt_glue[0] != pdbqt_glue[1]
    legacy = {key: value for key, value in normal_amide.items() if key not in {"flexibility", "emitted_branches", "ring_cuts"}}
    reopened_legacy = LibraryLigandPreparation.model_validate(legacy)
    assert reopened_legacy.flexibility is None and reopened_legacy.ring_cuts == ()


def test_partial_sdf_batch_names_ids_and_raw_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(projects, "WORKSPACE_DIR", str(tmp_path / "workspace"))
    app = FastAPI()
    app.include_router(projects.router)
    initial = sdf("CCO", title="Original", property_name="Example")
    different = sdf("CC(=O)O", title="Example")
    renamed_duplicate = sdf("CCO", title="Different title", property_name="Another name").replace(b"\n", b"\r\n")
    fallback = sdf("CNC")
    invalid = b"broken\n$$$$\n"
    payload = initial + invalid + different + renamed_duplicate + fallback + b"incomplete\n"
    with TestClient(app) as client:
        project = client.post("/portable", json={"name": "SDF controls"}).json()
        base = f"/portable/{project['project_id']}"
        params = {"name": "fixtures.sdf", "naming_property": "AuditName"}
        request = lambda data: client.post(base + "/library/sdf", params=params, content=data,
                                           headers={"Content-Type": "application/octet-stream"})
        first = request(payload)
        assert first.status_code == 201, first.text
        body = first.json()
        records = body["records"]
        assert [row["status"] for row in records] == ["imported", "rejected", "imported", "duplicate", "imported", "rejected"]
        assert [records[i]["label"] for i in (0, 2, 4)] == ["Example", "Example", "fixtures · 5"]
        assert records[0]["artifact_path"] == records[3]["artifact_path"]
        assert records[0]["artifact_path"] != records[2]["artifact_path"]
        assert "terminator" in records[-1]["reason"]
        repeated = request(payload).json()
        assert repeated["project"]["artifacts"] == body["project"]["artifacts"]
        assert [row["status"] for row in repeated["records"]] == ["duplicate", "rejected", "duplicate", "duplicate", "duplicate", "rejected"]
        rejected = request(invalid).json()
        assert rejected["source_path"] is None and rejected["project"]["artifacts"] == body["project"]["artifacts"]
        saved = client.get(base + "/archive")
        assert saved.status_code == 200
    with ZipFile(BytesIO(saved.content)) as archive:
        assert archive.read(body["source_path"]) == payload
        assert archive.read(records[0]["artifact_path"]) == initial
        assert archive.read(records[2]["artifact_path"]) == different
    reopened = PortableProjectStore(tmp_path / "fresh").import_archive(BytesIO(saved.content))
    assert [row.source_ordinal for row in reopened.library_sdf_records] == [1, 3, 5]
    assert [row.artifact_path for row in reopened.library_sdf_records] == [records[i]["artifact_path"] for i in (0, 2, 4)]
    source = next(item for item in reopened.artifacts if item.path == body["source_path"])
    assert source.sha256 == sha256(payload).hexdigest()


def test_archive_preserves_historical_pose_and_blocks_new_run(tmp_path, monkeypatch, six_pair_archive):
    store = PortableProjectStore(tmp_path / "source")
    project = store.import_archive(BytesIO(six_pair_archive.read_bytes()))
    monkeypatch.setattr(projects, "WORKSPACE_DIR", str(tmp_path / "source"))
    run = project.runs[0]
    pair = run.pairs[0]
    rec = next(row for row in run.structures if row.version_id == pair.receptor_version_id)
    lig = next(row for row in run.structures if row.version_id == pair.ligand_version_id)
    grid = next(row for row in run.grids if row.revision_id == pair.grid_revision_id)
    attempt = next(row for row in project.attempts if row.job_id == pair.job_id)
    body = ProjectRunRequest.model_validate({
        "receptors": [{"artifact_path": rec.artifact_path, "grid": grid.box}], "ligands": [lig.artifact_path],
        "concurrency": 1, "cpu_per_pair": 1, "cpu_budget": 1,
    })
    engine = (Path("unused"), "0" * 64, "AutoDock Vina test")
    planned = make_plan(store, project.project_id, body, engine)
    app = FastAPI()
    app.include_router(projects.router)
    base = f"/portable/{project.project_id}"
    visibility = f"{base}/library/{lig.version_id}/visibility"
    with TestClient(app) as client:
        pose_url = f"{base}/attempts/{attempt.attempt_id}/poses/1"
        original_pose = client.get(pose_url).content
        assert original_pose.startswith(b"MODEL")
        preview = f"{base}/library/{lig.version_id}/preview"
        assert client.get(preview).status_code == 200
        assert client.get(preview).headers["content-type"].startswith("text/plain")
        assert client.put(visibility, json={"archived": "true"}).status_code == 422
        result = client.put(visibility, json={"archived": True})
        assert result.status_code == 200, result.text
        after = store.read(project.project_id)
        assert after.archived_structure_paths == (lig.artifact_path,)
        assert after.artifacts == project.artifacts and after.runs == project.runs and after.attempts == project.attempts
        with pytest.raises(BundleConflict, match="Restore"):
            make_plan(store, project.project_id, body, engine)
        with pytest.raises(BundleConflict, match="during setup"):
            initialize_run(store, planned)
        assert client.get(pose_url).content == original_pose
        assert client.get(f"{base}/structures/{lig.version_id}").content == client.get(preview).content
        copied = PortableProjectStore(tmp_path / "fresh").import_archive(BytesIO(client.get(base + "/archive").content))
        assert copied == after
        for artifact in project.artifacts:
            if artifact.role in {"receptor", "ligand"}:
                continue
            non_asset = UUID(hex=Path(artifact.path).stem)
            assert client.put(f"{base}/library/{non_asset}/visibility", json={"archived": True}).status_code == 404
            break
        assert client.put(visibility, json={"archived": False}).json()["archived_structure_paths"] == []
    assert make_plan(store, project.project_id, body, engine).pairs
