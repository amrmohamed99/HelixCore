"""Versioned, pose-bound analysis using the existing Helix distance rules."""

import csv
from itertools import product
from math import dist, floor
from io import StringIO
from hashlib import sha256
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import Field, FiniteFloat

from backend.models.project_manifest import ContactReportRef, ManifestRecord, PoseKey
from backend.routers.interactions import (
    HYDROPHOBIC_DIST, _classify_pair, _identify_ligand_donors, parse_pdbqt_atom_lines,
)
from backend.services.project_bundle import BundleConflict, BundleError, BundleMissing
from backend.services.project_pose_files import pose_attempt, receptor_version, review_coordinates, select_pose, verified_bytes


METHOD = "helix-distance-v1"
CLASSES = ("H-bond", "Hydrophobic", "Salt bridge")
CSV_HEADER = (
    "project_id", "run_id", "job_id", "attempt_id", "pose_ordinal", "model_serial", "receptor_version_id",
    "site_id", "chain", "method", "status", "contact_type", "residue", "receptor_atom", "receptor_record",
    "ligand_atom", "ligand_record", "distance_angstrom",
)


class ProjectContact(ManifestRecord):
    kind: str
    residue: str
    receptor_atom: str
    receptor_record: int
    ligand_atom: str
    ligand_record: int
    distance_angstrom: FiniteFloat
    receptor_xyz: tuple[FiniteFloat, FiniteFloat, FiniteFloat]
    ligand_xyz: tuple[FiniteFloat, FiniteFloat, FiniteFloat]


class ProjectSite(ManifestRecord):
    site_id: UUID
    chain: str
    contacts: tuple[ProjectContact, ...]


class ContactReport(ManifestRecord):
    method: str = METHOD
    pose: PoseKey
    receptor_version_id: UUID
    model_serial: int
    source_sha256: str
    sites: tuple[ProjectSite, ...] = Field(min_length=1)


def atom_contacts(receptor: bytes, ligand: bytes, version: UUID) -> tuple[ProjectSite, ...]:
    try:
        atoms = parse_pdbqt_atom_lines(receptor.decode("ascii").splitlines())
        ligands = parse_pdbqt_atom_lines(ligand.decode("ascii").splitlines())
    except UnicodeError as exc:
        raise BundleError("Prepared inputs contain unreadable PDBQT text") from exc
    if not atoms or not ligands:
        raise BundleError("Contact analysis requires readable receptor and ligand atom records")
    if len(atoms) > 250_000 or len(ligands) > 1_000:
        raise BundleError("Contact analysis exceeds the supported atom count")

    def coords(atom):
        return atom["x"], atom["y"], atom["z"]

    def bucket(point):
        return tuple(floor(component / HYDROPHOBIC_DIST) for component in point)

    chains = {atom["chain"]: [] for atom in atoms}
    bins = {}
    for atom in atoms:
        bins.setdefault(bucket(coords(atom)), []).append(atom)
    donors = _identify_ligand_donors(ligands)
    for li, ligand_atom in enumerate(ligands):
        xyz = coords(ligand_atom)
        cell = bucket(xyz)
        for neighbour in product(*(range(value - 1, value + 2) for value in cell)):
            for receptor_atom in bins.get(neighbour, ()):
                receptor_xyz = coords(receptor_atom)
                distance = dist(xyz, receptor_xyz)
                if distance > HYDROPHOBIC_DIST:
                    continue
                for label in _classify_pair(receptor_atom, ligand_atom, li, distance, donors):
                    chain = receptor_atom["chain"]
                    residue = f"{receptor_atom['resname']}{receptor_atom['resseq']}{receptor_atom['insertion']}"
                    chains[chain].append(ProjectContact(
                        kind=label, residue=residue, receptor_atom=receptor_atom["name"],
                        receptor_record=receptor_atom["record"], ligand_atom=ligand_atom["name"],
                        ligand_record=ligand_atom["record"], distance_angstrom=round(distance, 3),
                        receptor_xyz=receptor_xyz, ligand_xyz=xyz,
                    ))
    return tuple(ProjectSite(
        site_id=uuid5(NAMESPACE_URL, f"helixcore:{METHOD}:receptor:{version}:chain:{chain}"),
        chain=chain,
        contacts=tuple(sorted(contacts, key=lambda c: (c.receptor_record, c.ligand_record, c.kind))),
    ) for chain, contacts in sorted(chains.items()))


def report_for(store, project, attempt, ordinal: int, *, calculate: bool) -> ContactReport | None:
    ref = next((row for row in project.contact_reports
                if row.pose.attempt_id == attempt.attempt_id and row.pose.source_ordinal == ordinal and row.method == METHOD), None)
    if not 1 <= ordinal <= len(attempt.poses):
        raise BundleMissing("Pose not found")
    if ref is None and not calculate:
        return None
    pose, output = select_pose(store, project, attempt, ordinal)
    receptor = receptor_version(project, attempt)
    receptor_bytes, ligand_bytes = review_coordinates(store, project, attempt, output)
    source_hash = sha256(output).hexdigest()
    if ref:
        try:
            report = ContactReport.model_validate_json(verified_bytes(store, project, ref.artifact_path, role="contacts"))
        except ValueError as exc:
            raise BundleError("Saved contact report is invalid") from exc
        if (
            report.method != METHOD or report.pose != pose.key or report.model_serial != pose.model_serial
            or report.receptor_version_id != receptor.version_id or report.source_sha256 != source_hash
        ):
            raise BundleError("Saved contact report does not match the exact pose and receptor")
        return report
    report = ContactReport(
        pose=pose.key, receptor_version_id=receptor.version_id, model_serial=pose.model_serial,
        source_sha256=source_hash, sites=atom_contacts(receptor_bytes, ligand_bytes, receptor.version_id),
    )

    def attach(current, artifacts):
        if any(row.pose == pose.key and row.method == METHOD for row in current.contact_reports):
            raise BundleConflict("Contact report already saved")
        # Store report bytes and reference together; the source pose is never changed.
        entry = ContactReportRef(pose=pose.key, receptor_version_id=receptor.version_id, method=METHOD,
                                 artifact_path=artifacts[0].path)
        return {"contact_reports": (*current.contact_reports, entry)}

    try:
        store.update_history(project.project_id, attach, (("contacts", "json", report.model_dump_json().encode()),))
    except BundleConflict:
        return report_for(store, store.read(project.project_id), attempt, ordinal, calculate=False)
    return report


def render_contacts_csv(store, project, run_id, scope, attempt_id=None, ordinal=None, site_id=None, kind=None) -> str:
    run = next((row for row in project.runs if row.run_id == run_id), None)
    if run is None:
        raise BundleMissing("Project run not found")
    jobs = {row.job_id for row in run.pairs}
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(CSV_HEADER)

    def safe_cell(value):
        return "'" + value if isinstance(value, str) and (value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n"))) else value
    if scope in {"table", "site"}:
        if attempt_id is None or ordinal is None or site_id is None or (scope == "table" and kind not in CLASSES):
            raise BundleError("Choose a pose, site and contact table")
        attempt = pose_attempt(project, attempt_id)
        if attempt.job_id not in jobs:
            raise BundleMissing("Pose does not belong to this run")
        selection = [(attempt, ordinal)]
    else:
        latest = {row.job_id: row for row in project.attempts if row.job_id in jobs}
        selection = []
        for pair in run.pairs:
            attempt = latest.get(pair.job_id)
            if not attempt or not attempt.poses:
                writer.writerow([project.project_id, run_id, pair.job_id, attempt.attempt_id if attempt else "", "",
                                 "", pair.receptor_version_id, "", "", METHOD, "no_reviewable_pose", *[""] * 7])
                continue
            poses = [min(attempt.poses, key=lambda pose: pose.score_kcal_mol)] if scope == "best" else attempt.poses
            selection.extend((attempt, pose.key.source_ordinal) for pose in poses)
    for attempt, number in selection:
        report = report_for(store, project, attempt, number, calculate=False)
        pose = attempt.poses[number - 1]
        receptor = receptor_version(project, attempt)
        prefix = [project.project_id, run_id, attempt.job_id, attempt.attempt_id, number, pose.model_serial, receptor.version_id]
        if report is None:
            if scope in {"table", "site"}:
                raise BundleMissing("Analyze this pose before exporting its contact table")
            writer.writerow([*prefix, "", "", METHOD, "not_assessed", *[""] * 7])
            continue
        sites = report.sites if site_id is None or scope in {"all", "best"} else tuple(row for row in report.sites if row.site_id == site_id)
        if not sites:
            raise BundleMissing("Contact site not found for this pose")
        for site in sites:
            source = [*prefix, site.site_id, safe_cell(site.chain), METHOD]
            contacts = [row for row in site.contacts if scope != "table" or row.kind == kind]
            for contact in contacts:
                writer.writerow([*source, "contact", contact.kind, safe_cell(contact.residue), safe_cell(contact.receptor_atom),
                                 contact.receptor_record, safe_cell(contact.ligand_atom), contact.ligand_record, contact.distance_angstrom])
            if not contacts:
                writer.writerow([*source, "no_contacts", kind or "", *[""] * 6])
    return output.getvalue()
