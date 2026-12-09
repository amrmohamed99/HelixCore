import csv
from hashlib import sha256
from io import BytesIO, StringIO
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.routers import projects
from backend.services.project_bundle import PortableProjectStore
from backend.services.project_contacts import CSV_HEADER, atom_contacts


def atom(i, name, residue, chain, seq, x, typ, charge=0, insertion=" "):
    line = (f"ATOM  {i:5d} {name:>4} {residue:>3} {chain}{seq:4d}{insertion}   "
            f"{x:8.3f}{0:8.3f}{0:8.3f}{1:6.2f}{0:6.2f}")
    return f"{line:<70}{charge:6.3f} {typ:<2}\n"


def test_helix_method_retains_chain_insertion_and_multilabel_identity():
    receptor = "".join([
        atom(1, "NZ", "LYS", "A", 5, 2.8, "N", insertion="B"),
        atom(2, "NZ", "LYS", "B", 5, 2.8, "N"),
        atom(3, "CA", "ALA", "B", 8, 8.0, "C"),
        atom(4, "CA", "ALA", "C", 8, 20.0, "C"),
    ]).encode()
    ligand = (atom(1, "O1", "LIG", "L", 1, 0.0, "OA", -0.8) +
              atom(2, "C1", "LIG", "L", 1, 10.0, "C")).encode()
    version = uuid4()
    sites = atom_contacts(receptor, ligand, version)
    assert [site.chain for site in sites] == ["A", "B", "C"]
    assert len({site.site_id for site in sites}) == 3
    assert {row.kind for row in sites[0].contacts} == {"H-bond", "Salt bridge"}
    assert {row.residue for row in sites[0].contacts} == {"LYS5B"}
    assert {row.kind for row in sites[1].contacts} == {"H-bond", "Salt bridge", "Hydrophobic"}
    assert sites[2].contacts == ()
    assert sites == atom_contacts(receptor, ligand, version)


def test_saved_pose_contacts_four_csv_scopes_and_archive(tmp_path, monkeypatch, six_pair_archive):
    store = PortableProjectStore(tmp_path)
    project = store.import_archive(BytesIO(six_pair_archive.read_bytes()))
    monkeypatch.setattr(projects, "WORKSPACE_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(projects.router, prefix="/api/projects")
    run = project.runs[0]
    attempt = next(row for row in project.attempts if len(row.poses) >= 2)
    base = f"/api/projects/portable/{project.project_id}"
    pose_url = f"{base}/attempts/{attempt.attempt_id}/poses/2"
    with TestClient(app) as client:
        assert client.get(pose_url + "/contacts").json() is None
        raw = client.get(pose_url).content
        complex_file = client.get(pose_url + "/complex")
        assert complex_file.status_code == 200, complex_file.text
        pose_coordinates = [line[30:54] for line in raw.splitlines() if line.startswith((b"ATOM", b"HETATM"))]
        compound_atoms = [line for line in complex_file.content.splitlines() if line.startswith((b"ATOM", b"HETATM"))]
        assert [line[30:54] for line in compound_atoms[-len(pose_coordinates):]] == pose_coordinates
        assert all(line[17:20] == b"LIG" for line in compound_atoms[-len(pose_coordinates):])
        assert len({line[6:11] for line in compound_atoms}) == len(compound_atoms)
        response = client.post(pose_url + "/contacts")
        assert response.status_code == 200, response.text
        report = response.json()
        assert report["pose"]["source_ordinal"] == 2
        assert report["source_sha256"] == sha256(raw).hexdigest()
        assert report["sites"]
        assert report == client.post(pose_url + "/contacts").json()
        assert report == client.get(pose_url + "/contacts").json()
        annotated_site = next(site for site in report["sites"] if site["contacts"])
        annotation = client.put(pose_url + "/annotations", json={
            "site_id": annotated_site["site_id"], "receptor_record": annotated_site["contacts"][0]["receptor_record"],
            "note": "Review site; not a restraint",
        })
        assert annotation.status_code == 200, annotation.text
        assert client.get(pose_url + "/annotations").json() == annotation.json()
        assert client.get(pose_url[:-1] + "1/contacts").json() is None
        assert client.get(f"{base}/attempts/{attempt.attempt_id}/poses").content.count(b"MODEL ") == len(attempt.poses)
        site = report["sites"][0]
        selection = {"attempt_id": str(attempt.attempt_id), "ordinal": 2, "site_id": site["site_id"], "kind": "Hydrophobic"}
        csv_url = f"{base}/runs/{run.run_id}/contacts"
        all_scopes = {}
        for scope in ("table", "site", "best", "all"):
            result = client.get(csv_url, params={"scope": scope, **selection})
            assert result.status_code == 200, result.text
            rows = list(csv.reader(StringIO(result.text)))
            assert rows[0] == list(CSV_HEADER)
            assert all(len(row) == len(CSV_HEADER) for row in rows[1:])
            all_scopes[scope] = list(csv.DictReader(StringIO(result.text)))
        assert {row["contact_type"] for row in all_scopes["table"]} == {"Hydrophobic"}
        assert all(row["site_id"] == site["site_id"] and row["pose_ordinal"] == "2" for row in all_scopes["site"])
        assert len({row["job_id"] for row in all_scopes["best"]}) == len(run.pairs)
        assert "not_assessed" in {row["status"] for row in all_scopes["all"]}
        assert "contact" in {row["status"] for row in all_scopes["all"]}
        archive = client.get(base + "/archive")
        assert archive.status_code == 200, archive.text
    imported = PortableProjectStore(tmp_path / "fresh").import_archive(BytesIO(archive.content))
    assert len(imported.contact_reports) == 1
    assert len(imported.contact_annotations) == 1
    assert imported.contact_reports[0].pose == attempt.poses[1].key
    assert imported.runs == project.runs and imported.attempts == project.attempts

    # Editing the receptor after the report was saved must invalidate display and export.
    receptor_version = next(row for row in run.structures if str(row.version_id) == report["receptor_version_id"])
    _, receptor_file = store.read_artifact(project, receptor_version.artifact_path)
    content = receptor_file.read_bytes()
    receptor_file.write_bytes(bytes((content[0] ^ 1,)) + content[1:])
    with TestClient(app) as client:
        view = client.get(pose_url + "/contacts")
        assert view.status_code == 422 and "checksum" in view.json()["detail"]
        export = client.get(csv_url, params={"scope": "site", **selection})
        assert export.status_code == 422 and "checksum" in export.json()["detail"]
