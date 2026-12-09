"""Remote and local structure acquisition for the Helix Core 3D viewer.

Every acquisition returns the same provenance-bearing asset record.  Network
access is deliberately bounded: private/link-local addresses are rejected,
redirects are revalidated, downloads are capped, and files are written
atomically only after their molecular format has been identified.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import socket
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from backend.models.schemas import StructureAsset, StructureLoadRequest


MAX_STRUCTURE_BYTES = 50 * 1024 * 1024
SUPPORTED_FORMATS = {"pdb", "pdbqt", "mmcif", "mol2", "sdf", "mol"}
FORMAT_EXTENSIONS = {
    "pdb": ".pdb",
    "pdbqt": ".pdbqt",
    "mmcif": ".cif",
    "mol2": ".mol2",
    "sdf": ".sdf",
    "mol": ".mol",
}
SOURCE_ALIASES = {
    "pdb": "pdb",
    "rcsb": "pdb",
    "rcsb_pdb": "pdb",
    "pdb_ihm": "pdb_ihm",
    "pdb-ihm": "pdb_ihm",
    "alphafold": "alphafold",
    "alphafold_db": "alphafold",
    "swiss_model": "swiss_model",
    "swiss-model": "swiss_model",
    "model_archive": "model_archive",
    "modelarchive": "model_archive",
    "pubchem": "pubchem",
    "url": "url",
}
SOURCE_HOSTS = {
    "pdb": {"files.rcsb.org", "data.rcsb.org"},
    "pdb_ihm": {"files.rcsb.org", "data.rcsb.org", "files.wwpdb.org"},
    "alphafold": {"alphafold.ebi.ac.uk"},
    "swiss_model": {"swissmodel.expasy.org"},
    "model_archive": {
        "modelarchive.org",
        "www.modelarchive.org",
        "www.ebi.ac.uk",
        "swissmodel.expasy.org",
    },
    "pubchem": {"pubchem.ncbi.nlm.nih.gov"},
}


class StructureSourceError(RuntimeError):
    """A user-facing structure source or validation failure."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_token(value: str, fallback: str = "structure") -> str:
    token = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip(".-_")
    return token[:96] or fallback


def _normalise_source(source: str) -> str:
    key = source.strip().lower()
    try:
        return SOURCE_ALIASES[key]
    except KeyError as exc:
        raise StructureSourceError(f"Unsupported structure source: {source}") from exc


def _validate_remote_url(url: str, allowed_hosts: set[str] | None = None) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise StructureSourceError("Structure URLs must use HTTPS")

    hostname = parsed.hostname.lower().rstrip(".")
    if allowed_hosts and hostname not in allowed_hosts:
        raise StructureSourceError(f"Unexpected download host: {hostname}")

    try:
        addresses = socket.getaddrinfo(hostname, parsed.port or 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise StructureSourceError(f"Could not resolve structure host: {hostname}") from exc

    for address in {item[4][0] for item in addresses}:
        ip = ipaddress.ip_address(address)
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise StructureSourceError("Local and private network URLs are not allowed")


class _ValidatedRedirectHandler(HTTPRedirectHandler):
    def __init__(self, allowed_hosts: set[str] | None):
        super().__init__()
        self.allowed_hosts = allowed_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        _validate_remote_url(newurl, self.allowed_hosts)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _request_bytes(
    url: str,
    *,
    allowed_hosts: set[str] | None = None,
    accept: str = "*/*",
    timeout: float = 30,
    max_bytes: int = MAX_STRUCTURE_BYTES,
) -> tuple[bytes, str, str]:
    _validate_remote_url(url, allowed_hosts)
    opener = build_opener(_ValidatedRedirectHandler(allowed_hosts))
    request = Request(
        url,
        headers={
            "Accept": accept,
            "User-Agent": "HelixCore/3.0 structure-viewer",
        },
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            content_length = response.headers.get("Content-Length")
            if (content_length or "").isdigit() and int(content_length) > max_bytes:
                raise StructureSourceError("Download exceeds the size limit")
            data = response.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise StructureSourceError("Download exceeds the size limit")
            return data, response.geturl(), response.headers.get("Content-Type", "")
    except StructureSourceError:
        raise
    except HTTPError as exc:
        if exc.code == 404:
            raise StructureSourceError("No structure was found for that identifier") from exc
        raise StructureSourceError(f"Structure source returned HTTP {exc.code}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise StructureSourceError(f"Could not contact structure source: {exc}") from exc


def _request_json(url: str, *, allowed_hosts: set[str]) -> Any:
    data, _, _ = _request_bytes(url, allowed_hosts=allowed_hosts, accept="application/json")
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StructureSourceError("Structure source returned invalid metadata") from exc


def _format_from_name(name: str) -> str | None:
    path = urlparse(name).path.lower()
    if path.endswith(".pdbqt"):
        return "pdbqt"
    if path.endswith((".cif", ".mmcif", ".mcif")):
        return "mmcif"
    if path.endswith(".mol2"):
        return "mol2"
    if path.endswith(".sdf"):
        return "sdf"
    if path.endswith(".mol"):
        return "mol"
    if path.endswith(".pdb"):
        return "pdb"
    return None


def _detect_format(name: str, data: bytes, content_type: str = "") -> str:
    by_name = _format_from_name(name)
    if by_name:
        return by_name

    sample = data[:8192].decode("utf-8", errors="replace").lstrip()
    if sample.startswith("data_") or "_atom_site." in sample:
        return "mmcif"
    if "@<TRIPOS>MOLECULE" in sample:
        return "mol2"
    if "V2000" in sample or "V3000" in sample or "$$$$" in sample:
        return "sdf"
    if re.search(r"^(HEADER|TITLE |ATOM  |HETATM|MODEL |REMARK)", sample, re.MULTILINE):
        return "pdb"
    if "chemical/x-mdl" in content_type.lower():
        return "sdf"
    raise StructureSourceError("The downloaded content is not a supported molecular structure")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _asset_from_bytes(
    *,
    source: str,
    identifier: str,
    output_dir: str,
    url: str,
    display_name: str,
    classification: str,
    metadata: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
    model_page_url: str | None = None,
    allowed_hosts: set[str] | None = None,
) -> StructureAsset:
    data, final_url, content_type = _request_bytes(url, allowed_hosts=allowed_hosts)
    fmt = _detect_format(final_url, data, content_type)
    directory = Path(output_dir).expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    if not directory.is_dir():
        raise StructureSourceError("The selected output location is not a directory")

    filename = f"{_safe_token(source)}-{_safe_token(identifier)}{FORMAT_EXTENSIONS[fmt]}"
    destination = directory / filename
    temporary_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", delete=False, dir=directory, prefix=f".{filename}.", suffix=".part"
        ) as temporary:
            temporary.write(data)
            temporary.flush()
            os.fsync(temporary.fileno())
            temporary_path = temporary.name
        os.replace(temporary_path, destination)
        temporary_path = None
    finally:
        if temporary_path:
            Path(temporary_path).unlink(missing_ok=True)

    return StructureAsset(
        source=source,
        identifier=identifier,
        display_name=display_name,
        path=str(destination.resolve()),
        format=fmt,
        classification=classification,
        original_url=final_url,
        model_page_url=model_page_url,
        sha256=_sha256(data),
        bytes=len(data),
        retrieved_at=_utc_now(),
        warnings=warnings or [],
        metadata=metadata or {},
    )


def _pdb_metadata(identifier: str, source: str) -> tuple[dict[str, Any], list[str]]:
    entry_id = identifier.upper()
    url = f"https://data.rcsb.org/rest/v1/core/entry/{quote(entry_id, safe='_')}"
    payload = _request_json(url, allowed_hosts=SOURCE_HOSTS[source])
    title = payload.get("struct", {}).get("title")
    methods = [item.get("method") for item in payload.get("exptl", []) if item.get("method")]
    release = payload.get("rcsb_accession_info", {}).get("initial_release_date")
    metadata = {"title": title, "experimental_methods": methods, "release_date": release}
    warnings: list[str] = []
    if source == "pdb_ihm":
        joined = " ".join(methods).lower()
        if not any(term in joined for term in ("integrative", "hybrid")):
            warnings.append(
                "RCSB metadata did not label this entry as an integrative/hybrid method; verify the selected source."
            )
    return {key: value for key, value in metadata.items() if value}, warnings


def _resolve_pdb(request: StructureLoadRequest, source: str) -> StructureAsset:
    identifier = request.identifier.strip().upper()
    if not re.fullmatch(r"(?:[A-Z0-9]{4}|PDB_[A-Z0-9]{8})", identifier):
        raise StructureSourceError("Enter a 4-character or extended PDB identifier")
    metadata, warnings = _pdb_metadata(identifier, source)
    url = f"https://files.rcsb.org/download/{quote(identifier, safe='_')}.cif"
    return _asset_from_bytes(
        source=source,
        identifier=identifier,
        output_dir=request.output_dir,
        url=url,
        display_name=metadata.get("title", identifier),
        classification="integrative/hybrid" if source == "pdb_ihm" else "experimental",
        metadata=metadata,
        warnings=warnings,
        model_page_url=f"https://www.rcsb.org/structure/{quote(identifier, safe='_')}",
        allowed_hosts=SOURCE_HOSTS[source],
    )


def _resolve_alphafold(request: StructureLoadRequest) -> StructureAsset:
    accession = request.identifier.strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{4,19}", accession):
        raise StructureSourceError("Enter a valid UniProt accession")
    payload = _request_json(
        f"https://alphafold.ebi.ac.uk/api/prediction/{quote(accession)}",
        allowed_hosts=SOURCE_HOSTS["alphafold"],
    )
    if not isinstance(payload, list) or not payload:
        raise StructureSourceError("No AlphaFold prediction was found for that accession")
    model = payload[0]
    url = model.get("cifUrl") or model.get("pdbUrl")
    if not url:
        raise StructureSourceError("AlphaFold metadata did not include downloadable coordinates")
    entry_id = model.get("entryId") or accession
    confidence = model.get("globalMetricValue")
    metadata = {
        "uniprot_accession": model.get("uniprotAccession", accession),
        "model_version": model.get("latestVersion"),
        "mean_plddt": confidence,
        "model_created_date": model.get("modelCreatedDate"),
        "pae_url": model.get("paeDocUrl"),
    }
    return _asset_from_bytes(
        source="alphafold",
        identifier=accession,
        output_dir=request.output_dir,
        url=url,
        display_name=entry_id,
        classification="predicted",
        metadata={key: value for key, value in metadata.items() if value is not None},
        warnings=["Predicted structure: confidence metrics do not constitute experimental validation."],
        model_page_url=f"https://alphafold.ebi.ac.uk/entry/{quote(accession)}",
        allowed_hosts=SOURCE_HOSTS["alphafold"],
    )


def _resolve_swiss_model(request: StructureLoadRequest) -> StructureAsset:
    accession = request.identifier.strip().upper()
    payload = _request_json(
        f"https://swissmodel.expasy.org/repository/uniprot/{quote(accession)}.json",
        allowed_hosts=SOURCE_HOSTS["swiss_model"],
    )
    structures = payload.get("result", {}).get("structures", [])
    candidates = [item for item in structures if str(item.get("provider", "")).upper() == "SWISSMODEL"]
    if not candidates:
        raise StructureSourceError("No SWISS-MODEL homology model was found for that accession")

    def rank(item: dict[str, Any]) -> tuple[float, float]:
        qmean = item.get("qmean") or {}
        return float(qmean.get("avg_local_score") or -1), float(item.get("coverage") or -1)

    model = max(candidates, key=rank)
    qmean = model.get("qmean") or {}
    model_id = f"{accession}:{model.get('template', 'model')}:{model.get('from', '?')}-{model.get('to', '?')}"
    metadata = {
        "uniprot_accession": accession,
        "template": model.get("template"),
        "coverage": model.get("coverage"),
        "range": [model.get("from"), model.get("to")],
        "qmean_local_score": qmean.get("avg_local_score"),
        "created_date": model.get("created_date"),
    }
    return _asset_from_bytes(
        source="swiss_model",
        identifier=accession,
        output_dir=request.output_dir,
        url=model["coordinates"],
        display_name=model_id,
        classification="homology model",
        metadata={key: value for key, value in metadata.items() if value is not None},
        warnings=[
            "Predicted homology model: the highest-ranked current repository model was selected.",
            "SWISS-MODEL repository models can be superseded when better templates become available.",
        ],
        model_page_url=f"https://swissmodel.expasy.org/repository/uniprot/{quote(accession)}",
        allowed_hosts=SOURCE_HOSTS["swiss_model"],
    )


def _resolve_model_archive(request: StructureLoadRequest) -> StructureAsset:
    identifier = request.identifier.strip()
    if identifier.lower().startswith("https://"):
        return _asset_from_bytes(
            source="model_archive",
            identifier=identifier,
            output_dir=request.output_dir,
            url=identifier,
            display_name=Path(urlparse(identifier).path).name or "ModelArchive model",
            classification="computational model",
            warnings=["Computational model: inspect the deposited quality estimates before downstream use."],
            model_page_url=None,
            allowed_hosts=SOURCE_HOSTS["model_archive"],
        )

    accession = identifier.upper()
    payload = _request_json(
        f"https://www.ebi.ac.uk/pdbe/pdbe-kb/3dbeacons/api/uniprot/{quote(accession)}.json",
        allowed_hosts=SOURCE_HOSTS["model_archive"],
    )
    candidates = [
        item for item in payload.get("structures", [])
        if "MODELARCHIVE" in str(item.get("summary", {}).get("provider", "")).upper().replace(" ", "")
    ]
    if not candidates:
        raise StructureSourceError(
            "No ModelArchive model was reported by 3D-Beacons for that UniProt accession; use a direct coordinate URL if available."
        )

    def rank(item: dict[str, Any]) -> tuple[float, float]:
        summary = item.get("summary", {})
        return float(summary.get("confidence_avg_local_score") or -1), float(summary.get("coverage") or -1)

    summary = max(candidates, key=rank).get("summary", {})
    url = summary.get("model_url")
    if not url:
        raise StructureSourceError("ModelArchive metadata did not include downloadable coordinates")
    model_id = summary.get("model_identifier") or accession
    metadata = {
        "provider": summary.get("provider"),
        "model_category": summary.get("model_category"),
        "model_type": summary.get("model_type"),
        "coverage": summary.get("coverage"),
        "confidence_type": summary.get("confidence_type"),
        "confidence_score": summary.get("confidence_avg_local_score"),
        "created": summary.get("created"),
    }
    return _asset_from_bytes(
        source="model_archive",
        identifier=accession,
        output_dir=request.output_dir,
        url=url,
        display_name=model_id,
        classification="computational model",
        metadata={key: value for key, value in metadata.items() if value is not None},
        warnings=["Computational model: inspect the deposited quality estimates before downstream use."],
        model_page_url=summary.get("model_page_url"),
        allowed_hosts=SOURCE_HOSTS["model_archive"],
    )


def pubchem_sdf_url(identifier: str) -> str:
    namespace = "cid" if identifier.isdigit() else "name"
    return (
        "https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/"
        f"{namespace}/{quote(identifier, safe='')}/SDF?record_type=3d"
    )


def _resolve_pubchem(request: StructureLoadRequest) -> StructureAsset:
    identifier = request.identifier.strip()
    if not identifier:
        raise StructureSourceError("Enter a PubChem CID or compound name")
    namespace = "cid" if identifier.isdigit() else "name"
    return _asset_from_bytes(
        source="pubchem",
        identifier=identifier,
        output_dir=request.output_dir,
        url=pubchem_sdf_url(identifier),
        display_name=f"PubChem {identifier}",
        classification="small molecule",
        metadata={"namespace": namespace, "coordinate_record": "3d"},
        warnings=["PubChem provides a small-molecule conformer here, not a protein structure."],
        model_page_url=(
            f"https://pubchem.ncbi.nlm.nih.gov/compound/{quote(identifier, safe='')}"
            if namespace == "cid" else None
        ),
        allowed_hosts=SOURCE_HOSTS["pubchem"],
    )


def _resolve_url(request: StructureLoadRequest) -> StructureAsset:
    url = request.identifier.strip()
    name = Path(urlparse(url).path).name or "remote-structure"
    return _asset_from_bytes(
        source="url",
        identifier=url,
        output_dir=request.output_dir,
        url=url,
        display_name=name,
        classification="unclassified",
        warnings=["User-supplied URL: verify the structure's provenance and experimental status."],
        allowed_hosts=None,
    )


def load_structure(request: StructureLoadRequest) -> StructureAsset:
    """Resolve, download, validate, hash, and persist a remote structure."""
    source = _normalise_source(request.source)
    if not request.identifier.strip():
        raise StructureSourceError("A structure identifier is required")
    if not request.output_dir.strip():
        raise StructureSourceError("An output directory is required")

    if source in {"pdb", "pdb_ihm"}:
        return _resolve_pdb(request, source)
    if source == "alphafold":
        return _resolve_alphafold(request)
    if source == "swiss_model":
        return _resolve_swiss_model(request)
    if source == "model_archive":
        return _resolve_model_archive(request)
    if source == "pubchem":
        return _resolve_pubchem(request)
    if source == "url":
        return _resolve_url(request)
    raise StructureSourceError(f"Unsupported structure source: {source}")


def inspect_local_structure(path: str) -> StructureAsset:
    """Validate a local structure and return immutable provenance metadata."""
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        raise StructureSourceError("Local structure path must be absolute")
    if not candidate.is_file():
        raise StructureSourceError("Local structure file was not found")
    if candidate.stat().st_size > MAX_STRUCTURE_BYTES:
        raise StructureSourceError("Structure file exceeds the 50 MB viewer limit")
    data = candidate.read_bytes()
    fmt = _detect_format(candidate.name, data)
    return StructureAsset(
        source="local_file",
        identifier=candidate.name,
        display_name=candidate.stem,
        path=str(candidate.resolve()),
        format=fmt,
        classification="local/unclassified",
        sha256=_sha256(data),
        bytes=len(data),
        retrieved_at=_utc_now(),
        warnings=["Local file: verify its scientific provenance before interpretation."],
        metadata={"modified_at": datetime.fromtimestamp(candidate.stat().st_mtime, timezone.utc).isoformat()},
    )
