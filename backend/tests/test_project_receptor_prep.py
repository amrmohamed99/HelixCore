from io import BytesIO
from math import dist
import os
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.routers import projects
from backend.services.project_bundle import PortableProjectStore


MINIMAL_RECEPTOR = (
    b"ATOM      1  CA  ALA A   1       2.000   3.000   4.000  1.00 10.00           C\nEND\n"
)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(projects, "WORKSPACE_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(projects.router)
    with TestClient(app, raise_server_exceptions=True) as session:
        yield session


def add_receptor(client, content, role="receptor"):
    project = client.post("/portable", json={"name": "Receptor preparation control"}).json()
    base = f"/portable/{project['project_id']}"
    imported = client.post(base + "/library/files", params={"name": "trypsin.pdb", "role": role}, content=content,
                           headers={"Content-Type": "application/octet-stream"})
    assert imported.status_code == 201, imported.text
    data = imported.json()["project"]
    source = data["artifacts"][0]["path"]
    return base, source, base + f"/library/{Path(source).stem}", data


def test_prepare_benign_receptor_and_reopen(client, tmp_path):
    content = _trypsin()
    base, source, endpoint, before = add_receptor(client, content)
    analysis = client.get(endpoint + "/receptor-analysis")
    assert analysis.status_code == 200
    assert analysis.json()["atom_count"] > 100 and "pdb_path" not in analysis.json()
    assert client.post(endpoint + "/prepare-receptor", json={"pdb_path": "not-allowed"}).status_code == 422
    assert client.post(endpoint + "/prepare-receptor", json={"keep_chain": "!"}).status_code == 422
    assert client.get(base).json()["artifacts"] == before["artifacts"]
    prepared = client.post(endpoint + "/prepare-receptor", json={})
    assert prepared.status_code == 201, prepared.text
    record, result = (prepared.json()[key] for key in ("preparation", "result"))
    assert record["source_path"] == source and result["prep_engine"] == "meeko"
    assert all(field not in result for field in ("pdb_path", "output_path", "clean_pdb_path"))
    assert client.put(endpoint + "/visibility", json={"archived": True}).status_code == 200
    assert client.get(endpoint + "/receptor-analysis").status_code == 409
    assert client.post(endpoint + "/prepare-receptor", json={}).status_code == 409
    archive = client.get(base + "/archive")
    assert archive.status_code == 200
    with ZipFile(BytesIO(archive.content)) as bundle:
        assert bundle.read(source) == content
        assert bundle.read(record["clean_path"]).startswith(b"ATOM")
        pdbqt = bundle.read(record["prepared_path"])
        assert b"ATOM  " in pdbqt and b"TORSDOF" not in pdbqt
    project = PortableProjectStore(tmp_path / "reopen").import_archive(BytesIO(archive.content))
    assert project.receptor_preparations[0].model_dump(mode="json") == record
    assert [item.role for item in project.artifacts] == ["receptor", "structure_source", "receptor"]


def test_reject_non_receptor(client):
    _, _, endpoint, _ = add_receptor(client, MINIMAL_RECEPTOR, "ligand")
    assert client.get(endpoint + "/receptor-analysis").status_code == 404
    assert client.post(endpoint + "/prepare-receptor", json={}).status_code == 404


def _trypsin():
    fixture = os.environ.get("HELIX_TEST_3PTB_PDB")
    if not fixture:
        pytest.skip("Set HELIX_TEST_3PTB_PDB to the cleaned 3PTB integration fixture")
    return Path(fixture).read_bytes()


def _protein_only(raw):
    return b"\n".join(line for line in raw.splitlines() if line.startswith(b"ATOM  ")) + b"\nEND\n"


def test_optional_transform_rejects_missing_runtime_and_invalid_profile(client, monkeypatch):
    monkeypatch.setattr(projects, "transform_capabilities", lambda: {"pdbfixer": False, "pdb2pqr": False})
    base, _, endpoint, before = add_receptor(client, MINIMAL_RECEPTOR)
    endpoint += "/receptor-transforms"
    assert client.get(endpoint).json() == {"available": {"pdbfixer": False, "pdb2pqr": False}, "outputs": []}
    assert client.post(endpoint, json={"method": "pdbfixer", "path": "other.pdb"}).status_code == 422
    assert client.post(endpoint, json={"method": "pdb2pqr", "ph": 15}).status_code == 422
    assert client.post(endpoint, json={"method": "pdbfixer"}).status_code == 503
    assert client.get(base).json() == before


def test_pdbfixer_adds_missing_heavy_atom_and_hands_off_to_meeko(client, tmp_path):
    if not projects.transform_capabilities()["pdbfixer"]:
        pytest.skip("Pinned optional PDBFixer/OpenMM environment not installed")
    protein = _protein_only(_trypsin())
    missing = next(line for line in protein.splitlines() if line[12:16].strip() == b"CB" and line[17:20] == b"ALA")
    raw = protein.replace(missing + b"\n", b"", 1)
    base, source, endpoint, _ = add_receptor(client, raw)
    endpoint += "/receptor-transforms"
    profile = {"method": "pdbfixer", "add_heavy": True, "add_hydrogens": False}
    response = client.post(endpoint, json=profile)
    assert response.status_code == 201, response.text
    record = response.json()
    assert record["source_path"] == source
    assert "add_missing_heavy=true" in record["effective_arguments"]
    assert record["output_atoms"] == sum(line.startswith(b"ATOM  ") for line in protein.splitlines())
    asset_id = Path(record["output_path"]).stem
    output = client.get(endpoint + "/" + asset_id)
    assert output.status_code == 200
    assert any(line[12:27] == missing[12:27] for line in output.content.splitlines())
    assert client.post(endpoint, json=profile).status_code == 409
    assert client.get(endpoint).json()["outputs"] == [record]
    handoff = client.post(base + f"/library/{asset_id}/prepare-receptor", json={})
    assert handoff.status_code == 201, handoff.text
    assert handoff.json()["preparation"]["source_path"] == record["output_path"]
    archive = client.get(base + "/archive").content
    restored = PortableProjectStore(tmp_path / "reopen-fixed").import_archive(BytesIO(archive))
    assert restored.receptor_transforms[0].model_dump(mode="json") == record
    with ZipFile(BytesIO(archive)) as bundle:
        assert bundle.read(source) == raw
        assert bundle.read(record["output_path"]) == output.content


def test_pdb2pqr_preserves_source_and_is_not_docking_input(client, tmp_path):
    if not projects.transform_capabilities()["pdb2pqr"]:
        pytest.skip("Pinned optional PDB2PQR/PROPKA environment not installed")
    _, _, mixed, _ = add_receptor(client, _trypsin())
    unsuitable = client.post(mixed + "/receptor-transforms", json={"method": "pdb2pqr"})
    assert unsuitable.status_code == 422 and "heterogens" in unsuitable.text
    raw = _protein_only(_trypsin())
    base, source, endpoint, before = add_receptor(client, raw)
    endpoint += "/receptor-transforms"
    profile = {"method": "pdb2pqr", "propka": False, "optimize_hydrogens": False, "debump": False}
    invalid = client.post(endpoint, json={**profile, "force_field": "AMBER", "neutral_c": True})
    assert invalid.status_code == 422 and "PARSE" in invalid.text
    assert client.get(base).json() == before
    records, payloads = [], []
    for ff in ("PARSE", "AMBER", "CHARMM", "TYL06", "PEOEPB", "SWANSON"):
        result = client.post(endpoint, json={**profile, "force_field": ff})
        assert result.status_code == 201, result.text
        record = result.json()
        assert record["source_path"] == source and record["output_path"].endswith(".pqr")
        assert {f"--ff={ff}", "--noopt", "--nodebump"} <= set(record["effective_arguments"])
        asset_id = Path(record["output_path"]).stem
        output = client.get(endpoint + "/" + asset_id)
        assert output.status_code == 200
        assert client.post(base + f"/library/{asset_id}/prepare-receptor", json={}).status_code == 404
        records.append(record)
        payloads.append({line[12:26]: tuple(map(float, line.split()[-2:])) for line in output.content.splitlines()
                         if line.startswith((b"ATOM  ", b"HETATM"))})
    for alternate in payloads[1:]:
        common = payloads[0].keys() & alternate.keys()
        assert common and any(payloads[0][key] != alternate[key] for key in common)
    archive = client.get(base + "/archive").content
    restored = PortableProjectStore(tmp_path / "reopen-pqr").import_archive(BytesIO(archive))
    assert [result.model_dump(mode="json") for result in restored.receptor_transforms] == records
    assert [artifact.role for artifact in restored.artifacts] == ["receptor"] + ["structure_source"] * len(records)
    with ZipFile(BytesIO(archive)) as bundle:
        assert bundle.read(source) == raw


def test_w113_debump_switch_changes_measured_clash_distance(client, record_property):
    if not projects.transform_capabilities()["pdb2pqr"]:
        pytest.skip("Pinned optional PDB2PQR/PROPKA environment not installed")
    # Recreate the existing W113 clash perturbation on the benign 3PTB fixture.
    raw = _protein_only(_trypsin())
    atom = next(line for line in raw.splitlines() if line[12:16].strip() == b"NE2" and line[17:26] == b"GLN A  64")
    other = next(line for line in raw.splitlines() if line[12:16].strip() == b"NE" and line[17:26] == b"ARG A  66")
    def xyz(line):
        return tuple(float(line[start:start + 8]) for start in (30, 38, 46))
    original, reference = xyz(atom), xyz(other)
    separation = dist(original, reference)
    shifted = tuple(b + (a - b) * 1.15 / separation for a, b in zip(original, reference, strict=True))
    perturbed = atom[:30] + "".join(f"{value:8.3f}" for value in shifted).encode("ascii") + atom[54:]
    _, _, endpoint, _ = add_receptor(client, raw.replace(atom, perturbed, 1))
    endpoint += "/receptor-transforms"
    distances = []
    for enabled in (False, True):
        response = client.post(endpoint, json={"method": "pdb2pqr", "debump": enabled, "propka": False,
                                              "optimize_hydrogens": False})
        assert response.status_code == 201, response.text
        result = response.json()
        assert ("--nodebump" in result["effective_arguments"]) is not enabled
        pqr = client.get(endpoint + "/" + Path(result["output_path"]).stem).content
        coords = {}
        for row in pqr.splitlines():
            tokens = row.split()
            if row.startswith(b"ATOM  ") and tuple(tokens[2:6]) in {(b"NE2", b"GLN", b"A", b"64"), (b"NE", b"ARG", b"A", b"66")}:
                coords[tokens[2]] = tuple(map(float, tokens[-5:-2]))
        distances.append(dist(coords[b"NE2"], coords[b"NE"]))
    assert distances[0] == pytest.approx(1.15, abs=0.01)
    assert distances[1] > distances[0] + 0.40
    record_property("distance_off_on_angstrom", ", ".join(f"{value:.3f}" for value in distances))


def test_pqr_protonation_and_neutral_termini_change_output(client):
    if not projects.transform_capabilities()["pdb2pqr"]:
        pytest.skip("Pinned optional PDB2PQR/PROPKA environment not installed")
    _, _, endpoint, _ = add_receptor(client, _protein_only(_trypsin()))
    endpoint += "/receptor-transforms"

    def run(**overrides):
        profile = {"method": "pdb2pqr", "debump": False, "optimize_hydrogens": False, **overrides}
        response = client.post(endpoint, json=profile)
        assert response.status_code == 201, response.text
        row = response.json()
        data = client.get(endpoint + "/" + Path(row["output_path"]).stem).content
        charges = {}
        for line in data.splitlines():
            if line.startswith((b"ATOM  ", b"HETATM")):
                cols = line.split()
                key = tuple(cols[2:6])
                charges[key] = float(cols[-2])
        return row, charges

    baseline, ordinary = run(propka=False)
    adjusted, acidic = run(propka=True, ph=2)
    _, neutral_n = run(propka=False, neutral_n=True)
    _, neutral_c = run(propka=False, neutral_c=True)
    assert not baseline["engine_version"]
    assert adjusted["engine_version"] == "3.5.1" and "--with-ph=2" in adjusted["effective_arguments"]
    assert any(key not in ordinary and key[0] in {b"HD2", b"HE2"} for key in acidic)
    def charge(atoms, residue, number):
        return sum(value for (_, res, _, seq), value in atoms.items() if (res, seq) == (residue, number))
    assert charge(ordinary, b"ILE", b"16") == pytest.approx(1, abs=0.01)
    assert charge(neutral_n, b"ILE", b"16") == pytest.approx(0, abs=0.01)
    assert charge(ordinary, b"ASN", b"245") == pytest.approx(-1, abs=0.01)
    assert charge(neutral_c, b"ASN", b"245") == pytest.approx(0, abs=0.01)


def test_alternate_profiles_preserve_selected_water_and_change_hydrogens(client):
    tools = projects.transform_capabilities()
    if not all(tools.values()):
        pytest.skip("Pinned optional preprocessing environment not installed")
    protein = _protein_only(_trypsin())
    water = b"HETATM 1631  O   HOH A 500      -4.300  28.500  29.200  1.00 10.61           O  \n"
    _, _, endpoint, _ = add_receptor(client, protein.replace(b"END\n", water + b"END\n"))
    endpoint += "/receptor-transforms"

    def run(**profile):
        response = client.post(endpoint, json=profile)
        assert response.status_code == 201, response.text
        content = client.get(endpoint + "/" + Path(response.json()["output_path"]).stem).content
        return [line for line in content.splitlines() if line.startswith((b"ATOM  ", b"HETATM"))]

    keep = run(method="pdbfixer", heterogens="water", add_hydrogens=False)
    ordinary = run(method="pdbfixer", ph=7)
    acidic = run(method="pdbfixer", ph=2)
    assert any(line[17:20] == b"HOH" for line in keep)
    assert not any(line[17:20] == b"HOH" for line in ordinary + acidic)
    count_h = lambda rows: sum(line[76:78].strip() == b"H" for line in rows)
    assert count_h(keep) == 0 < count_h(ordinary) < count_h(acidic)
    pqr = {"method": "pdb2pqr", "propka": False, "debump": False}
    kept = run(**pqr, drop_water=False)
    removed = run(**pqr, drop_water=True)
    unoptimized = run(**pqr, drop_water=True, optimize_hydrogens=False)
    assert len(kept) > len(removed)
    assert all(b"HOH" not in line and b"WAT" not in line for line in removed)
    assert removed != unoptimized


def test_pdbfixer_replaces_only_requested_recognized_residue(client):
    if not projects.transform_capabilities()["pdbfixer"]:
        pytest.skip("Pinned optional PDBFixer/OpenMM environment not installed")
    raw = _protein_only(_trypsin())
    methionine = next(line[21:27] for line in raw.splitlines() if line[17:20] == b"MET")

    def as_selenomethionine(line):
        if line[17:20] != b"MET" or line[21:27] != methionine:
            return line
        name = b"SE  " if line[12:16].strip() == b"SD" else line[12:16]
        element = b"SE" if name == b"SE  " else line[76:78]
        return b"HETATM" + line[6:12] + name + line[16:17] + b"MSE" + line[20:76] + element + line[78:]

    changed = b"\n".join(as_selenomethionine(line) for line in raw.splitlines()) + b"\n"
    _, _, endpoint, _ = add_receptor(client, changed)
    endpoint += "/receptor-transforms"
    missing, repaired = [], []
    for enabled, target in ((False, missing), (True, repaired)):
        response = client.post(endpoint, json={"method": "pdbfixer", "replace_nonstandard": enabled,
                                              "add_hydrogens": False})
        assert response.status_code == 201, response.text
        data = client.get(endpoint + "/" + Path(response.json()["output_path"]).stem).content
        target.extend(line for line in data.splitlines() if line.startswith(b"ATOM  ") and line[21:27] == methionine)
    assert not missing
    assert any(line[17:20] == b"MET" and line[12:16].strip() == b"SD" and line[76:78].strip() == b"S" for line in repaired)


def test_pdbfixer_rejects_remote_residue_lookup_without_saving(client, monkeypatch):
    if not projects.transform_capabilities()["pdbfixer"]:
        pytest.skip("Pinned optional PDBFixer/OpenMM environment not installed")
    from pdbfixer import PDBFixer
    monkeypatch.setattr(PDBFixer, "_downloadCCDDefinition", lambda *_: pytest.fail("Should not request CCD definitions"))
    base, _, endpoint, before = add_receptor(client, _trypsin())
    endpoint += "/receptor-transforms"
    output = client.post(endpoint, json={"method": "pdbfixer", "heterogens": "keep", "add_heavy": False})
    assert output.status_code == 422 and "external residue definition" in output.text
    assert client.get(base).json() == before


def test_independent_edit_exact_selection_preview_and_archive(client, tmp_path, monkeypatch):
    def atom(serial, name, residue, chain, number, element, record="ATOM"):
        return f"{record:6}{serial:5} {name:>4} {residue:3} {chain}{number:4}    {2.0:8.3f}{3.0:8.3f}{4.0:8.3f}{1.0:6.2f}{10:6.2f}          {element:>2}\n".encode()

    ab = [atom(1, "CA", "ALA", "A", 1, "C"), atom(2, "H", "ALA", "A", 1, "H"),
          atom(3, "CA", "GLY", "B", 1, "C"), atom(4, "O", "HOH", "A", 3, "O", "HETATM"),
          atom(5, "C1", "EDO", "A", 4, "C", "HETATM"), atom(6, "C1", "BEN", "A", 5, "C", "HETATM"),
          atom(7, "CA", "CA", "A", 6, "CA", "HETATM")]
    raw = b"".join(ab) + b"CONECT    1    2    6\nCONECT    5    6\nEND\n"
    base, source, endpoint, before = add_receptor(client, raw)
    edit = endpoint + "/receptor-edit"
    monkeypatch.setattr(projects, "prepare_local_pdb", lambda *_: pytest.fail("Edit should not run prepare"))
    options = {"keep_chain": "A", "remove_water": True, "remove_hetero_codes": ["EDO"], "remove_explicit_hydrogens": True}
    preview = client.post(edit + "/preview", json=options)
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert data["integrity"]["atom_delta"] == 4
    assert data["integrity"]["residue_delta"] == 1
    assert data["removed_waters"] == data["removed_targeted_hetero"] == data["removed_hydrogens"] == 1
    assert client.get(base).json()["artifacts"] == before["artifacts"]
    body = {"options": options, "preview_sha256": data["preview_sha256"]}
    assert client.post(edit, json={**body, "options": {}}).status_code == 409
    saved = client.post(edit, json=body)
    assert saved.status_code == 201, saved.text
    record = saved.json()["edit"]
    assert record["source_path"] == source
    assert client.post(edit, json=body).status_code == 409
    no_match = client.post(edit + "/preview", json={"remove_hetero_codes": ["ZZZ"]}).json()
    assert no_match["integrity"]["atom_delta"] == 0
    archive = client.get(base + "/archive").content
    with ZipFile(BytesIO(archive)) as bundle:
        assert bundle.read(source) == raw
        assert bundle.read(record["edited_path"]) == ab[0] + ab[5] + ab[6] + b"CONECT    1    6\nEND\n"
    restored = PortableProjectStore(tmp_path / "reopened-edit").import_archive(BytesIO(archive))
    assert restored.receptor_edits[0].model_dump(mode="json") == record
    assert restored.receptor_preparations == ()
