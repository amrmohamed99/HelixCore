"""Bounded provider imports for a portable project library."""

from datetime import datetime, timezone
from io import BytesIO
from math import isfinite
import re

from rdkit import Chem

from backend.services.project_bundle import BundleError
from backend.services.project_library import MAX_SDF_BYTES, import_sdf, import_structure
from backend.services.structure_sources import SOURCE_HOSTS, StructureSourceError, _request_bytes, pubchem_sdf_url

PROVIDER_IDS = {
    "rcsb": re.compile(r"(?:[0-9][A-Z0-9]{3}|PDB_[A-Z0-9]{8})", re.ASCII),
    "pubchem": re.compile(r"[1-9][0-9]{0,11}", re.ASCII),
    "chembl": re.compile(r"CHEMBL[1-9][0-9]{0,11}", re.ASCII),
}


def _fetch_record(provider, identifier):
    if not PROVIDER_IDS[provider].fullmatch(identifier):
        raise BundleError("Invalid accession for the selected provider")
    if provider == "rcsb":
        extension = "pdb" if len(identifier) == 4 else "cif"
        url = f"https://files.rcsb.org/download/{identifier}.{extension}"
        hosts = SOURCE_HOSTS["pdb"]
    elif provider == "pubchem":
        extension = "sdf"
        url = pubchem_sdf_url(identifier)
        hosts = SOURCE_HOSTS["pubchem"]
    else:
        extension = "sdf"
        url = f"https://www.ebi.ac.uk/chembl/api/data/molecule/{identifier}.sdf"
        hosts = {"www.ebi.ac.uk"}
    payload, final_url, _ = _request_bytes(url, allowed_hosts=hosts, timeout=8, max_bytes=MAX_SDF_BYTES)
    return payload, extension, final_url


def _import_one(store, project_id, provider, identifier):
    payload, extension, url = _fetch_record(provider, identifier)
    provenance = dict(provider=provider, identifier=identifier, url=url, retrieved_at=datetime.now(timezone.utc))
    if provider == "rcsb":
        if extension == "pdb":
            header = next((line for line in payload.splitlines() if line.startswith(b"HEADER")), b"")
            confirmed = header[62:66].decode("ascii", errors="replace").strip().upper()
        else:
            block = next((line for line in payload.splitlines() if line.lower().startswith(b"data_")), b"")
            confirmed = block[5:].decode("ascii", errors="replace").strip().upper()
        aliases = {identifier, identifier.removeprefix("PDB_")}
        if identifier.startswith("PDB_0000"):
            aliases.add(identifier[8:])
        if confirmed not in aliases:
            raise BundleError("Downloaded PDB file does not confirm the requested accession")
        return import_structure(store, project_id, "receptor", f"{identifier}.{extension}", payload,
                                provenance={**provenance, "coordinates": "archive"})
    sdf = payload
    if provider == "chembl" and not payload.rstrip().endswith(b"$$$$"):
        # The single-record ChEMBL endpoint omits the separator. Preserve the
        # exact response as source; add only an SDF separator to the indexable copy.
        sdf += b"\n\n$$$$\n"
    molecules = Chem.ForwardSDMolSupplier(BytesIO(sdf), sanitize=True, removeHs=False, strictParsing=True)
    molecule = next(molecules, None)
    field = "PUBCHEM_COMPOUND_CID" if provider == "pubchem" else "chembl_id"
    if (molecule is None or molecule.GetNumConformers() != 1 or not molecule.HasProp(field)
            or molecule.GetProp(field).strip().upper() != identifier):
        raise BundleError("Downloaded ligand does not confirm the requested accession and coordinates")
    if molecule.GetConformer().Is3D() != (provider == "pubchem"):
        raise BundleError("Downloaded ligand does not have the requested coordinate type")
    if not all(isfinite(float(value)) for position in molecule.GetConformer().GetPositions() for value in position):
        raise BundleError("Downloaded ligand contains non-finite coordinates")
    coordinates = "provider-3d" if provider == "pubchem" else "provider-2d"
    return import_sdf(store, project_id, f"{identifier}.sdf", sdf, "chembl_pref_name" if provider == "chembl" else "",
                      provenance={**provenance, "coordinates": coordinates}, source_raw=payload)


def import_provider_batch(store, project_id, provider, identifiers):
    store.read(project_id)
    receipt = []
    seen = set()
    for ordinal, value in enumerate(identifiers, 1):
        identifier = value.strip().upper()
        if identifier in seen:
            receipt.append(dict(ordinal=ordinal, label=identifier, status="duplicate", reason="Repeated in this batch", artifact_path=None))
            continue
        seen.add(identifier)
        try:
            result = _import_one(store, project_id, provider, identifier)
            row = result["records"][0]
            receipt.append({**row, "ordinal": ordinal})
        except (StructureSourceError, BundleError, RuntimeError, ValueError) as exc:
            receipt.append(dict(ordinal=ordinal, label=identifier, status="rejected", reason=str(exc), artifact_path=None))
    return {"project": store.read(project_id), "records": receipt}
