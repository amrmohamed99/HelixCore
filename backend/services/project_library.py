"""Record-aware import of local SDF files into a portable library."""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from math import isfinite
from pathlib import Path
import re

import gemmi
from rdkit import Chem, rdBase
from rdkit.Chem import Descriptors, Lipinski

from backend.services.project_bundle import BundleConflict, BundleError, LibraryDescriptors, LibraryProviderRecord, LibrarySdfRecord, STRUCTURE_EXTENSIONS
from backend.utils.pdbqt_utils import check_pdbqt_records


MAX_SDF_BYTES = 24 * 1024 * 1024
MAX_RECORD_BYTES = 768 * 1024
MAX_RECORDS = 1_000
MAX_DESCRIPTOR_ATOMS = 512
SEPARATOR = re.compile(rb"(?m)^\$\$\$\$[ \t]*\r?(?:\n|\Z)")
END_MOL = re.compile(rb"(?m)^M  END[ \t]*\r?$")


@dataclass(frozen=True)
class SdfEntry:
    ordinal: int
    label: str
    data: bytes | None = None
    digest: str | None = None
    error: str | None = None
    descriptors: LibraryDescriptors | None = None


def _descriptors(molecule) -> LibraryDescriptors | None:
    if not 0 < molecule.GetNumAtoms() <= MAX_DESCRIPTOR_ATOMS or any(
        not atom.GetAtomicNum() or atom.HasQuery() for atom in molecule.GetAtoms()
    ):
        return None
    try:
        molecule = Chem.RemoveHs(molecule)
        return LibraryDescriptors(rdkit_version=rdBase.rdkitVersion,
                                  molecular_weight_da=Descriptors.MolWt(molecule), logp=Descriptors.MolLogP(molecule),
                                  tpsa_angstrom2=Descriptors.TPSA(molecule), donors=Lipinski.NumHDonors(molecule),
                                  acceptors=Lipinski.NumHAcceptors(molecule),
                                  rotatable_bonds=Descriptors.NumRotatableBonds(molecule))
    except (ValueError, RuntimeError):
        return None


def add_missing_descriptors(store, project_id):
    """Backfill only previously indexed SDF records, without modifying any file."""
    snapshot = store.read(project_id)
    archived = set(snapshot.archived_structure_paths)
    missing = [row for row in snapshot.library_sdf_records if row.descriptors is None and row.artifact_path not in archived]
    if len(missing) > 1000:
        raise BundleError("This project has more than 1,000 unindexed records; backfill is unavailable")
    if not missing:
        return snapshot, 0
    results = {}
    for row in missing:
        item, file = store.read_artifact(snapshot, row.artifact_path)
        if item.size_bytes > MAX_RECORD_BYTES or file.stat().st_size != item.size_bytes:
            raise BundleError("An SDF record is oversized or changed")
        raw = file.read_bytes()
        if sha256(raw).hexdigest() != item.sha256:
            raise BundleError("An SDF record checksum changed")
        parsed = sdf_entries(raw, "Ligand", "")
        if len(parsed) != 1 or parsed[0].digest != row.mol_block_sha256:
            raise BundleError("An SDF record no longer matches its library identity")
        if parsed[0].descriptors:
            results[row.artifact_path] = parsed[0].descriptors

    def attach(current, _):
        return {"library_sdf_records": tuple(
            row.model_copy(update={"descriptors": results[row.artifact_path]})
            if row.descriptors is None and row.artifact_path in results else row
            for row in current.library_sdf_records
        )}

    if not results:
        return snapshot, 0
    return store.update_history(project_id, attach), len(results)


def _safe_label(value):
    return "".join(char for char in value if char.isprintable()).strip()[:160]


def _filename(filename):
    label = re.split(r"[/\\]", filename)[-1].strip()
    if not label or len(label) > 160 or _safe_label(label) != label:
        raise BundleError("Choose a valid structure filename")
    return label


def _finite_xyz(values):
    return len(values) == 3 and all(isfinite(float(value)) for value in values)


def validate_structure_file(raw, extension, role):
    if not raw or len(raw) > MAX_SDF_BYTES:
        raise BundleError("Structure file is empty or exceeds 24 MiB")
    try:
        body = raw.decode("utf-8-sig")
        if "\x00" in body:
            raise ValueError()
        lines = body.splitlines()
        if extension in {".pdb", ".pdbqt"}:
            if extension == ".pdbqt":
                check_pdbqt_records(lines, role)
                if any(line.startswith(("MODEL", "ENDMDL")) for line in lines):
                    raise BundleError("Import a prepared PDBQT, not a docked pose series")
            atoms = [line for line in lines if line.startswith(("ATOM  ", "HETATM"))]
            if not atoms or any(len(line) < 54 or not _finite_xyz([line[i:i + 8] for i in (30, 38, 46)]) for line in atoms):
                raise ValueError()
        elif extension == ".cif":
            doc = gemmi.cif.read_string(body)
            if len(doc) != 1:
                raise ValueError()
            atoms = doc.sole_block().find("_atom_site.", ["Cartn_x", "Cartn_y", "Cartn_z"])
            if not len(atoms) or any(not _finite_xyz([gemmi.cif.as_number(value) for value in row]) for row in atoms):
                raise ValueError()
        elif extension == ".mol2":
            # RDKit's MOL2 typing is unsuitable for general receptor files.
            # Check declared atoms/bonds, contiguous sections and finite coordinates.
            markers = [(index, line.strip()) for index, line in enumerate(lines) if line.startswith("@<TRIPOS>")]
            tags = [tag for _, tag in markers]
            if any(tags.count(tag) != 1 for tag in ("@<TRIPOS>MOLECULE", "@<TRIPOS>ATOM")) or tags.count("@<TRIPOS>BOND") > 1:
                raise ValueError()
            chunks = {tag: [line for line in lines[index + 1:stop] if line.strip() and not line.startswith("#")]
                      for (index, tag), (stop, _) in zip(markers, markers[1:] + [(len(lines), "")])}
            atom_count, bond_count = map(int, chunks["@<TRIPOS>MOLECULE"][1].split()[:2])
            atoms = [line.split() for line in chunks["@<TRIPOS>ATOM"]]
            bonds = [line.split() for line in chunks.get("@<TRIPOS>BOND", [])]
            ids = {int(row[0]) for row in atoms}
            if (atom_count < 1 or atom_count != len(atoms) or len(ids) != len(atoms) or min(ids) < 1
                or any(len(row) < 6 or not _finite_xyz(row[2:5]) for row in atoms)
                or bond_count != len(bonds)
                or any(len(row) < 4 or int(row[1]) not in ids or int(row[2]) not in ids for row in bonds)):
                raise ValueError()
        else:
            raise BundleError("Unsupported structure format for this role")
    except BundleError:
        raise
    except (ValueError, RuntimeError, UnicodeError, KeyError, IndexError) as exc:
        raise BundleError(f"Invalid {extension[1:].upper()} structure: missing or invalid atom coordinates or format records") from exc


class _AlreadyImported(Exception):
    def __init__(self, project, artifact):
        self.project = project
        self.artifact = artifact


def import_structure(store, project_id, role, filename, raw, *, provenance=None):
    label = _filename(filename)
    extension = Path(label).suffix.lower()
    if extension not in STRUCTURE_EXTENSIONS.get(role, ()) or extension == ".sdf":
        raise BundleError("Unsupported structure format for this role")
    validate_structure_file(raw, extension, role)
    digest = sha256(raw).hexdigest()
    chosen = None

    def attach(current, outputs):
        nonlocal chosen
        duplicate = next((item for item in current.artifacts if item.role == role and item.sha256 == digest
                          and item.path.endswith(extension)), None)
        if duplicate is not None:
            raise _AlreadyImported(current, duplicate)
        chosen = outputs[0]
        return _provider_changes(current, provenance, chosen.path, chosen.path)

    try:
        project = store.update_history(project_id, attach, ((role, extension[1:], raw),), labels=(label,))
        status = "imported"
    except _AlreadyImported as duplicate:
        project, chosen, status = duplicate.project, duplicate.artifact, "duplicate"
        if provenance and _provider_changes(project, provenance, chosen.path, chosen.path):
            project = store.update_history(project_id, lambda current, _: _provider_changes(current, provenance, chosen.path, chosen.path))
    reason = "Already archived in this project; restore it from the library" if (
        status == "duplicate" and chosen.path in project.archived_structure_paths
    ) else None
    return {"project": project, "records": [{"ordinal": 0, "label": chosen.label, "status": status,
                                            "reason": reason, "artifact_path": chosen.path}]}


def sdf_entries(raw: bytes, stem: str, naming_property: str) -> list[SdfEntry]:
    entries = []
    offset = 0
    for match in SEPARATOR.finditer(raw):
        if len(entries) >= MAX_RECORDS:
            raise BundleError("SDF file exceeds the 1,000-record import limit")
        ordinal = len(entries) + 1
        fallback = f"{stem[:145]} · {ordinal}"
        block = raw[offset:match.start()]
        record = raw[offset:match.end()]
        offset = match.end()
        end_mol = END_MOL.search(block)
        if len(record) > MAX_RECORD_BYTES or end_mol is None:
            entries.append(SdfEntry(ordinal, fallback, error="Missing or oversized molecule block"))
            continue
        try:
            supplier = Chem.ForwardSDMolSupplier(BytesIO(record), sanitize=True, removeHs=False, strictParsing=True)
            molecule = next(supplier, None)
        except (ValueError, RuntimeError):
            molecule = None
        if molecule is None or not molecule.GetNumAtoms():
            entries.append(SdfEntry(ordinal, fallback, error="Invalid SDF molecule record"))
            continue
        property_name = _safe_label(molecule.GetProp(naming_property)) if naming_property and molecule.HasProp(naming_property) else ""
        title = _safe_label(molecule.GetProp("_Name")) if molecule.HasProp("_Name") else ""
        # Different labels or line endings do not make a new record. Geometry and
        # the serialized atom/bond table do; this is not a canonical chemical dedup.
        mol_lines = block[:end_mol.end()].rstrip(b"\r").replace(b"\r\n", b"\n").split(b"\n")
        digest = sha256(b"\n".join(mol_lines[3:])).hexdigest()
        entries.append(SdfEntry(ordinal, property_name or title or fallback, record, digest, descriptors=_descriptors(molecule)))
    if raw[offset:].strip():
        if len(entries) >= MAX_RECORDS:
            raise BundleError("SDF file exceeds the 1,000-record import limit")
        ordinal = len(entries) + 1
        entries.append(SdfEntry(ordinal, f"{stem[:145]} · {ordinal}", error="Record has no $$$$ terminator"))
    return entries


def _provider_changes(project, provenance, source, artifact):
    if provenance and not any(row.provider == provenance["provider"] and row.identifier == provenance["identifier"]
                              and row.source_path == source for row in project.provider_records):
        record = LibraryProviderRecord(**provenance, source_path=source, artifact_path=artifact)
        return {"provider_records": (*project.provider_records, record)}
    return {}


def import_sdf(store, project_id, filename: str, raw: bytes, naming_property: str, *, provenance=None, source_raw=None):
    label = _filename(filename)
    if Path(label).suffix.lower() != ".sdf":
        raise BundleError("Choose a valid SDF filename")
    if not raw or len(raw) > MAX_SDF_BYTES:
        raise BundleError("SDF file is empty or exceeds 24 MiB")
    entries = sdf_entries(raw, Path(label).stem, naming_property.strip())
    if not entries:
        raise BundleError("No SDF records were found")
    if provenance and (len(entries) != 1 or entries[0].error):
        raise BundleError("Expected one valid SDF record from the provider")
    project = store.read(project_id)
    existing = {row.mol_block_sha256: row.artifact_path for row in project.library_sdf_records}
    fresh = {}
    source_raw = raw if source_raw is None else source_raw
    if not source_raw or len(source_raw) > MAX_SDF_BYTES:
        raise BundleError("Source SDF file is empty or exceeds 24 MiB")
    source_digest = sha256(source_raw).hexdigest()
    source = next((item.path for item in project.artifacts if item.role == "structure_source"
                   and item.path.endswith(".sdf") and item.sha256 == source_digest), None)
    outputs = []
    labels = []
    for row in entries:
        if row.error is None and row.digest not in existing and row.digest not in fresh:
            fresh[row.digest] = row
    valid = any(row.error is None for row in entries)
    if valid and source is None:
        outputs.append(("structure_source", "sdf", source_raw))
        labels.append(label)
    for row in fresh.values():
        outputs.append(("ligand", "sdf", row.data))
        labels.append(row.label)

    current_source = source
    new_files = {}

    def attach(current, artifacts):
        nonlocal current_source
        if current.library_sdf_records != project.library_sdf_records or (
            source is None and any(item.role == "structure_source" and item.path.endswith(".sdf")
                                   and item.sha256 == source_digest for item in current.artifacts)
        ):
            raise BundleConflict("Library changed during import. Retry the batch.")
        current_source = source or artifacts[0].path
        derived = artifacts if source else artifacts[1:]
        additions = []
        for row, artifact in zip(fresh.values(), derived, strict=True):
            new_files[row.digest] = artifact.path
            additions.append(LibrarySdfRecord(artifact_path=artifact.path, source_path=current_source,
                                              source_ordinal=row.ordinal, mol_block_sha256=row.digest,
                                              descriptors=row.descriptors))
        return {"library_sdf_records": (*current.library_sdf_records, *additions),
                **_provider_changes(current, provenance, current_source, existing.get(entries[0].digest) or new_files.get(entries[0].digest))}

    if outputs:
        project = store.update_history(project_id, attach, tuple(outputs), labels=tuple(labels))
    elif provenance and valid and _provider_changes(project, provenance, source, existing[entries[0].digest]):
        project = store.update_history(project_id, lambda current, _: _provider_changes(current, provenance, source, existing[entries[0].digest]))
    receipt = []
    for row in entries:
        path = existing.get(row.digest) or new_files.get(row.digest)
        status = "rejected" if row.error else "imported" if fresh.get(row.digest) is row else "duplicate"
        reason = row.error or ("Already archived in this project; restore it from the library" if (
            status == "duplicate" and path in project.archived_structure_paths
        ) else None)
        receipt.append({"ordinal": row.ordinal, "label": row.label, "status": status, "reason": reason,
                        "artifact_path": path})
    return {"project": project, "source_path": current_source, "records": receipt}
