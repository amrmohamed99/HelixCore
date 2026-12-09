"""Deterministic tests for the provenance-aware 3D structure sources."""

from pathlib import Path

import pytest

from backend.models.schemas import StructureLoadRequest
from backend.services import structure_sources as sources


PDB_BYTES = (
    b"HEADER    TEST STRUCTURE\n"
    b"ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00 20.00           C\n"
    b"END\n"
)
CIF_BYTES = (
    b"data_TEST\n"
    b"_atom_site.group_PDB ATOM\n"
    b"_atom_site.id 1\n"
)
SDF_BYTES = (
    b"PubChem\n  HelixCore\n\n"
    b"  1  0  0  0  0  0  0  0  0  0999 V2000\n"
    b"    0.0000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0\n"
    b"M  END\n$$$$\n"
)


def _fake_download(url: str, **_kwargs):
    if "pubchem" in url:
        return SDF_BYTES, url, "chemical/x-mdl-sdfile"
    if url.endswith(".pdb"):
        return PDB_BYTES, url, "text/plain"
    return CIF_BYTES, url, "text/plain"


def test_local_structure_is_validated_and_fingerprinted(tmp_path):
    path = tmp_path / "receptor.pdb"
    path.write_bytes(PDB_BYTES)

    asset = sources.inspect_local_structure(str(path))

    assert asset.source == "local_file"
    assert asset.format == "pdb"
    assert asset.path == str(path.resolve())
    assert asset.bytes == len(PDB_BYTES)
    assert len(asset.sha256) == 64
    assert asset.classification == "local/unclassified"


def test_local_structure_rejects_relative_and_non_structure_paths(tmp_path):
    with pytest.raises(sources.StructureSourceError, match="absolute"):
        sources.inspect_local_structure("relative.pdb")

    path = tmp_path / "notes.txt"
    path.write_text("not a structure", encoding="utf-8")
    with pytest.raises(sources.StructureSourceError, match="not a supported"):
        sources.inspect_local_structure(str(path))


def test_user_url_rejects_loopback_before_network_access(monkeypatch):
    monkeypatch.setattr(
        sources.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", ("127.0.0.1", 443))],
    )
    with pytest.raises(sources.StructureSourceError, match="Local and private"):
        sources._validate_remote_url("https://localhost/receptor.pdb")


def test_rcsb_download_is_mmcif_first_and_records_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "_request_bytes", _fake_download)
    monkeypatch.setattr(
        sources,
        "_request_json",
        lambda *_args, **_kwargs: {
            "struct": {"title": "Kinase test structure"},
            "exptl": [{"method": "X-RAY DIFFRACTION"}],
            "rcsb_accession_info": {"initial_release_date": "2024-01-01"},
        },
    )

    asset = sources.load_structure(StructureLoadRequest(
        source="pdb", identifier="1abc", output_dir=str(tmp_path)
    ))

    assert asset.classification == "experimental"
    assert asset.format == "mmcif"
    assert asset.original_url == "https://files.rcsb.org/download/1ABC.cif"
    assert asset.metadata["experimental_methods"] == ["X-RAY DIFFRACTION"]
    assert Path(asset.path).read_bytes() == CIF_BYTES


def test_pdb_ihm_surfaces_a_classification_warning_when_metadata_disagrees(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "_request_bytes", _fake_download)
    monkeypatch.setattr(
        sources,
        "_request_json",
        lambda *_args, **_kwargs: {"struct": {"title": "Not IHM"}, "exptl": [{"method": "NMR"}]},
    )

    asset = sources.load_structure(StructureLoadRequest(
        source="pdb_ihm", identifier="1abc", output_dir=str(tmp_path)
    ))

    assert asset.classification == "integrative/hybrid"
    assert any("did not label" in warning for warning in asset.warnings)


def test_alphafold_asset_keeps_confidence_and_prediction_boundary(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "_request_bytes", _fake_download)
    monkeypatch.setattr(
        sources,
        "_request_json",
        lambda *_args, **_kwargs: [{
            "entryId": "AF-P00533-F1",
            "uniprotAccession": "P00533",
            "cifUrl": "https://alphafold.ebi.ac.uk/files/AF-P00533-F1-model_v6.cif",
            "paeDocUrl": "https://alphafold.ebi.ac.uk/files/pae.json",
            "globalMetricValue": 75.94,
            "latestVersion": 6,
        }],
    )

    asset = sources.load_structure(StructureLoadRequest(
        source="alphafold", identifier="P00533", output_dir=str(tmp_path)
    ))

    assert asset.classification == "predicted"
    assert asset.metadata["mean_plddt"] == 75.94
    assert "experimental validation" in asset.warnings[0]


def test_swiss_model_selects_current_model_not_mapped_pdb(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "_request_bytes", _fake_download)
    monkeypatch.setattr(
        sources,
        "_request_json",
        lambda *_args, **_kwargs: {
            "result": {"structures": [
                {"provider": "PDB", "coordinates": "https://example.org/pdb.pdb"},
                {
                    "provider": "SWISSMODEL",
                    "coordinates": "https://swissmodel.expasy.org/model.pdb",
                    "template": "7abc.1.A",
                    "coverage": 0.8,
                    "from": 1,
                    "to": 80,
                    "qmean": {"avg_local_score": 0.72},
                },
            ]}
        },
    )

    asset = sources.load_structure(StructureLoadRequest(
        source="swiss_model", identifier="P00533", output_dir=str(tmp_path)
    ))

    assert asset.classification == "homology model"
    assert asset.metadata["template"] == "7abc.1.A"
    assert asset.original_url == "https://swissmodel.expasy.org/model.pdb"


def test_model_archive_uses_only_provider_matched_3d_beacon(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "_request_bytes", _fake_download)
    monkeypatch.setattr(
        sources,
        "_request_json",
        lambda *_args, **_kwargs: {
            "structures": [
                {"summary": {"provider": "SWISS-MODEL", "model_url": "https://swissmodel.expasy.org/a.cif"}},
                {"summary": {
                    "provider": "ModelArchive",
                    "model_identifier": "ma-example",
                    "model_url": "https://modelarchive.org/a.cif",
                    "model_page_url": "https://modelarchive.org/doi/10.5452/ma-example",
                    "confidence_avg_local_score": 0.81,
                }},
            ]
        },
    )

    asset = sources.load_structure(StructureLoadRequest(
        source="model_archive", identifier="P12345", output_dir=str(tmp_path)
    ))

    assert asset.display_name == "ma-example"
    assert asset.classification == "computational model"
    assert asset.metadata["provider"] == "ModelArchive"


def test_pubchem_is_explicitly_ligand_only(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "_request_bytes", _fake_download)

    asset = sources.load_structure(StructureLoadRequest(
        source="pubchem", identifier="2244", output_dir=str(tmp_path)
    ))

    assert asset.format == "sdf"
    assert asset.classification == "small molecule"
    assert "not a protein" in asset.warnings[0]
