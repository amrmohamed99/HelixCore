import hashlib
from io import BytesIO
import json
from pathlib import Path
import stat
from zipfile import ZipFile, ZipInfo

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend.routers import projects
from backend.services.project_bundle import MANIFEST, BundleError, PortableProjectStore


def exported(store: PortableProjectStore, project_id) -> bytes:
    stream = BytesIO()
    store.export(project_id, stream)
    return stream.getvalue()


def make_project(store: PortableProjectStore):
    project = store.create("Local study")
    project = store.attach_structure(project.project_id, "receptor", "fixture.pdbqt", BytesIO(b"END\n"))
    return store.attach_structure(project.project_id, "ligand", "fixture.pdbqt", BytesIO(b"ENDMDL\n"))


def rewrite_zip(raw, transform):
    output = BytesIO()
    with ZipFile(BytesIO(raw)) as source, ZipFile(output, "w") as target:
        for name, data in transform([(member.filename, source.read(member)) for member in source.infolist()]):
            target.writestr(name, data)
    return output.getvalue()


def test_export_import_and_independent_save_as(tmp_path):
    origin = PortableProjectStore(tmp_path / "origin")
    target = PortableProjectStore(tmp_path / "fresh")
    project = make_project(origin)
    archive = exported(origin, project.project_id)
    with ZipFile(BytesIO(archive)) as zipped:
        assert set(zipped.namelist()) == {MANIFEST, *(entry.path for entry in project.artifacts)}
        assert b"origin" not in zipped.read(MANIFEST)
        for artifact in project.artifacts:
            assert hashlib.sha256(zipped.read(artifact.path)).hexdigest() == artifact.sha256
    restored = target.import_archive(BytesIO(archive))
    assert restored == project
    assert target.list() == [project]
    saved_as = target.save_as(project.project_id, "Local study copy")
    assert saved_as.project_id != restored.project_id
    assert saved_as.copied_from == restored.project_id
    assert saved_as.artifacts == restored.artifacts
    target.attach_structure(saved_as.project_id, "ligand", "another.sdf", BytesIO(b"fixture"))
    assert target.read(restored.project_id) == restored
    assert exported(origin, project.project_id)


@pytest.mark.parametrize("corruption", ["content", "extra", "missing", "version", "link", "garbage", "duplicate", "manifest_keys"])
def test_rejected_import_does_not_leave_partial_project(tmp_path, corruption):
    origin = PortableProjectStore(tmp_path / "origin")
    target = PortableProjectStore(tmp_path / "fresh")
    project = make_project(origin)
    raw = exported(origin, project.project_id)
    artifact_path = project.artifacts[0].path

    def corrupt(entries):
        if corruption == "content":
            return [(name, b"HMM!" if name == artifact_path else data) for name, data in entries]
        if corruption == "extra":
            return entries + [("files/" + "b" * 32 + ".sdf", b"not declared")]
        if corruption == "missing":
            return [(name, data) for name, data in entries if name != artifact_path]
        if corruption == "version":
            return [(name, json.dumps({**json.loads(data), "version": 2}) if name == MANIFEST else data)
                    for name, data in entries]
        if corruption == "duplicate":
            return [*entries, entries[-1]]
        if corruption == "manifest_keys":
            return [(name, b'{"version":1,' + data[1:] if name == MANIFEST else data) for name, data in entries]
        entry = ZipInfo(artifact_path)
        entry.create_system = 3
        entry.external_attr = stat.S_IFLNK << 16
        return [(entry if name == artifact_path else name, data) for name, data in entries]

    if corruption == "duplicate":
        with pytest.warns(UserWarning, match="Duplicate name"):
            bad = rewrite_zip(raw, corrupt)
    else:
        bad = b"not an archive" if corruption == "garbage" else rewrite_zip(raw, corrupt)
    with pytest.raises(BundleError):
        target.import_archive(BytesIO(bad))
    assert target.list() == []
    assert not target.root.exists() or not list(target.root.iterdir())
    assert origin.read(project.project_id) == project


@pytest.fixture
def client(tmp_path, monkeypatch):
    legacy = tmp_path / "projects"
    legacy.mkdir()
    monkeypatch.setattr(projects, "WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setattr(projects, "PROJECTS_DIR", str(legacy))
    app = FastAPI()
    app.include_router(projects.router, prefix="/api/projects")
    with TestClient(app) as test_client:
        yield test_client


def test_portable_route_lifecycle_preserves_legacy_snapshot(client):
    legacy = client.post("/api/projects/save", json={
        "name": "Previous project", "target_name": "Control", "receptor_path": "C:/private/input.pdb",
        "session_data": {"sensitive": "not included"}, "notes": "retain this note",
    })
    assert legacy.status_code == 200
    legacy_id = legacy.json()["id"]
    source = client.get(f"/api/projects/load/{legacy_id}").json()
    base = "/api/projects/portable"
    response = client.post(base, json={"name": "Portable copy", "legacy_id": legacy_id})
    assert response.status_code == 201
    project_id = response.json()["project_id"]
    assert response.json()["target_name"] == "Control"
    assert response.json()["artifacts"] == []
    assert "session_data" not in response.json()
    assert client.get(f"/api/projects/load/{legacy_id}").json() == source
    response = client.post(f"{base}/{project_id}/structures", params={"name": "fixture.pdb", "role": "receptor"},
                           content=b"END\n", headers={"Content-Type": "application/octet-stream"})
    assert response.status_code == 201
    assert len(response.json()["artifacts"]) == 1
    response = client.get(f"{base}/{project_id}/archive")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert b"C:/private/" not in ZipFile(BytesIO(response.content)).read(MANIFEST)
    duplicate = client.post(f"{base}/import", content=response.content, headers={"Content-Type": "application/zip"})
    assert duplicate.status_code == 409
    assert client.get(f"{base}/{project_id}").status_code == 200


def test_corrupt_local_file_is_not_exported(tmp_path):
    store = PortableProjectStore(tmp_path)
    project = make_project(store)
    blob = store.root / project.project_id.hex / Path(project.artifacts[0].path)
    blob.write_bytes(b"bad!")
    with pytest.raises(BundleError, match="checksum"):
        exported(store, project.project_id)
