"""Save and reopen verified PLIP reports without invoking external code."""

import csv
from dataclasses import fields
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO, StringIO
import json
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from backend.models.project_manifest import ContactReportRef, ManifestRecord, PoseKey
from backend.services.plip_pose_input import project_plip_input
from backend.services.plip_pose_report import checked_plip_sites, retained_reference_keys, validate_pose_report
from backend.services.plip_report import GROUPS, MAX_XML_BYTES, PlipReportError
from backend.services.plip_runtime import CLI_ARGS, METHOD, PlipRun
from backend.services.project_bundle import BundleConflict, BundleError, BundleMissing, PlipSiteReference
from backend.services.project_pose_files import pose_attempt, receptor_version, verified_bytes


Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
CLASSES = tuple(value[0] for value in GROUPS.values())
CSV_HEADER = (
    "project_id", "run_id", "job_id", "attempt_id", "source_ordinal", "model_serial", "receptor_version_id",
    "site", "method", "plip_version", "pose_sha256", "input_sha256", "xml_sha256", "status",
    "contact_class", "contact_id", "reason", "native_metrics", "coordinates_angstrom", "atom_indices", "attributes",
)
_ANGULAR = frozenset({"angle", "acc_angle", "don_angle", "water_angle"})
MAX_REFERENCE_BYTES = 512 * 1024


class StoredPlipReport(ManifestRecord):
    schema_version: Literal[1] = 1
    method: Literal["external-plip-local"] = METHOD
    pose: PoseKey
    receptor_version_id: UUID
    model_serial: int
    saved_at: datetime
    pose_sha256: Digest
    input_sha256: Digest
    conformer_sha256: Digest
    launcher_sha256: Digest
    xml_sha256: Digest
    arguments: tuple[str, ...] = Field(max_length=len(CLI_ARGS))
    xml: str = Field(min_length=1, max_length=MAX_XML_BYTES)


def _reference_molecule(data):
    from rdkit import Chem

    if not data or len(data) > MAX_REFERENCE_BYTES or data.count(b"$$$$") != 1 or not data.rstrip().endswith(b"$$$$"):
        raise PlipReportError("Select one molecular record in a 3D SDF file (up to 512 KiB).")
    supplier = Chem.ForwardSDMolSupplier(BytesIO(data), removeHs=False)
    molecule = next(supplier, None)
    if molecule is None or next(supplier, None) is not None:
        raise PlipReportError("The retained-site SDF could not be read as one molecule.")
    return molecule


def _references(store, project, source, receptor):
    references = {}
    for row in project.plip_site_references:
        if row.receptor_path != receptor.artifact_path:
            continue
        raw = verified_bytes(store, project, row.reference_path, role="structure_source")
        found = retained_reference_keys(source, [_reference_molecule(raw)])
        if row.site not in found:
            raise BundleError("The saved retained-site reference no longer matches its site.")
        references.update(found)
    return references


def _validate(record, source, pose, receptor, *, retained_references=None) -> dict:
    xml = record.xml.encode("utf-8")
    if (record.pose != pose.key or record.model_serial != pose.model_serial
        or record.receptor_version_id != receptor.version_id
        or record.pose_sha256 != source.pose_sha256 or record.conformer_sha256 != source.conformer_sha256
        or record.input_sha256 != sha256(source.data).hexdigest()
        or record.xml_sha256 != sha256(xml).hexdigest() or record.arguments != CLI_ARGS):
        raise BundleError("Saved PLIP report does not match the exact pose, receptor and analysis inputs")
    report = validate_pose_report(xml, source)
    sites, unavailable = checked_plip_sites(xml, source, report, retained_references=retained_references)
    receipt = PlipRun(report, record.input_sha256, record.launcher_sha256, record.pose_sha256,
                      record.conformer_sha256, unmet_prerequisites=sites[0].unmet_prerequisites)
    return {**{item.name: getattr(receipt, item.name) for item in fields(receipt) if item.name != "raw_xml"},
            "pose": record.pose, "receptor_version_id": record.receptor_version_id,
            "model_serial": record.model_serial, "saved_at": record.saved_at,
            "sites": sites, "unavailable_sites": unavailable}


def plip_report_for(store, project, attempt, ordinal, *, calculate=None) -> dict | None:
    if not 1 <= ordinal <= len(attempt.poses):
        raise BundleMissing("Pose not found")
    pose = attempt.poses[ordinal - 1]
    ref = next((row for row in project.contact_reports if row.pose == pose.key and row.method == METHOD), None)
    if ref is None and calculate is None:
        return None
    source = project_plip_input(store, project, attempt, ordinal)
    receptor = receptor_version(project, attempt)
    references = _references(store, project, source, receptor)
    if ref:
        try:
            record = StoredPlipReport.model_validate_json(verified_bytes(store, project, ref.artifact_path, role="contacts"))
        except ValueError as exc:
            raise BundleError("Saved PLIP report artifact is invalid") from exc
        return _validate(record, source, pose, receptor, retained_references=references)
    result = calculate(source)
    record = StoredPlipReport(
        pose=pose.key, receptor_version_id=receptor.version_id, model_serial=pose.model_serial,
        saved_at=datetime.now(timezone.utc), pose_sha256=result.pose_sha256,
        input_sha256=result.input_sha256, conformer_sha256=result.conformer_sha256,
        launcher_sha256=result.launcher_sha256, xml_sha256=result.report.xml_sha256,
        arguments=result.args, xml=result.raw_xml.decode("utf-8"),
    )
    response = _validate(record, source, pose, receptor, retained_references=references)

    def attach(current, artifacts):
        if any(row.pose == pose.key and row.method == METHOD for row in current.contact_reports):
            raise BundleConflict("PLIP report already saved")
        current_attempt = pose_attempt(current, attempt.attempt_id)
        current_source = project_plip_input(store, current, current_attempt, ordinal)
        if current_attempt.poses[ordinal - 1] != pose or current_source != source:
            raise BundleError("Project inputs changed before the PLIP report could be saved")
        entry = ContactReportRef(pose=pose.key, receptor_version_id=receptor.version_id, method=METHOD,
                                 artifact_path=artifacts[0].path)
        return {"contact_reports": (*current.contact_reports, entry)}

    try:
        store.update_history(project.project_id, attach, (("contacts", "json", record.model_dump_json().encode("utf-8")),),
                             labels=("PLIP report",))
    except BundleConflict:
        current = store.read(project.project_id)
        return plip_report_for(store, current, pose_attempt(current, attempt.attempt_id), ordinal)
    return response


def attach_plip_site_reference(store, project, attempt, ordinal, raw):
    """Keep an independently matched SDF only if it unlocks a verified XML site."""
    report = plip_report_for(store, project, attempt, ordinal)
    if report is None:
        raise BundleMissing("Analyze this saved pose before adding a retained-site reference.")
    source = project_plip_input(store, project, attempt, ordinal)
    receptor = receptor_version(project, attempt)
    if not receptor.artifact_path:
        raise BundleError("This run has no exact receptor artifact to attach a reference to.")
    found = retained_reference_keys(source, [_reference_molecule(raw)])
    (site, _), = found.items()
    if any(view.report.site == site for view in report["sites"]):
        raise BundleConflict("This retained site is already verified.")
    ref = next(row for row in project.contact_reports if row.pose == report["pose"] and row.method == METHOD)
    record = StoredPlipReport.model_validate_json(verified_bytes(store, project, ref.artifact_path, role="contacts"))
    preview, unavailable = checked_plip_sites(record.xml.encode("utf-8"), source, report["report"],
                                               retained_references=found)
    if not any(view.report.site == site for view in preview):
        raise PlipReportError(dict(unavailable).get(site, "PLIP did not report this retained site."))

    def attach(current, artifacts):
        current_attempt = pose_attempt(current, attempt.attempt_id)
        if (project_plip_input(store, current, current_attempt, ordinal) != source
                or ref not in current.contact_reports):
            raise BundleConflict("This pose or its saved PLIP report changed.")
        if any(row.receptor_path == receptor.artifact_path and row.site == site for row in current.plip_site_references):
            raise BundleConflict("This retained site already has a reference.")
        if len(current.plip_site_references) >= 64:
            raise BundleError("The project has reached its retained-site reference limit.")
        return {"plip_site_references": (*current.plip_site_references,
                                        PlipSiteReference(receptor_path=receptor.artifact_path,
                                                          reference_path=artifacts[0].path, site=site))}

    updated = store.update_history(project.project_id, attach, (("structure_source", "sdf", raw),),
                                   labels=(f"PLIP reference · {site}",))
    return plip_report_for(store, updated, pose_attempt(updated, attempt.attempt_id), ordinal)


def plip_contacts_csv(store, project, run_id, scope, attempt_id=None, ordinal=None, site=None, kind=None) -> str:
    """Export checked saved reports only, with one fixed schema for all classes."""
    run = next((row for row in project.runs if row.run_id == run_id), None)
    if run is None:
        raise BundleMissing("Project run not found")
    if scope not in {"table", "site", "best", "all"}:
        raise BundleError("Choose a supported PLIP export scope")
    pairs = {row.job_id: row for row in run.pairs}
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(CSV_HEADER)

    if scope in {"table", "site"}:
        if attempt_id is None or ordinal is None or not site or (scope == "table" and kind not in CLASSES):
            raise BundleError("Choose an exact pose, PLIP site and contact table")
        attempt = pose_attempt(project, attempt_id)
        if attempt.job_id not in pairs:
            raise BundleMissing("Pose does not belong to this run")
        selection = [(attempt, ordinal)]
    else:
        latest = {row.job_id: row for row in project.attempts if row.job_id in pairs}
        selection = []
        for pair in run.pairs:
            attempt = latest.get(pair.job_id)
            if not attempt or not attempt.poses:
                writer.writerow([project.project_id, run_id, pair.job_id, attempt.attempt_id if attempt else "",
                                 "", "", pair.receptor_version_id, "", METHOD, "", "", "", "",
                                 "no_reviewable_pose", *[""] * 7])
                continue
            poses = [min(attempt.poses, key=lambda pose: pose.score_kcal_mol)] if scope == "best" else attempt.poses
            selection.extend((attempt, pose.key.source_ordinal) for pose in poses)

    def encoded(values):
        return json.dumps(dict(values), separators=(",", ":"))

    for attempt, number in selection:
        result = plip_report_for(store, project, attempt, number)
        pose = attempt.poses[number - 1]
        prefix = [project.project_id, run_id, attempt.job_id, attempt.attempt_id,
                  number, pose.model_serial, pairs[attempt.job_id].receptor_version_id]
        if result is None:
            if scope in {"table", "site"}:
                raise BundleMissing("Analyze this pose with PLIP before exporting its contacts")
            writer.writerow([*prefix, "", METHOD, "", "", "", "", "not_assessed", *[""] * 7])
            continue
        windows = result["sites"]
        if scope in {"table", "site"}:
            windows = tuple(view for view in windows if view.report.site == site)
            if not windows:
                raise BundleMissing("Verified PLIP site not found for this pose")
        kinds = (kind,) if scope == "table" else CLASSES
        for view in windows:
            report = view.report
            row_key = [*prefix, report.site, METHOD, report.version, result["pose_sha256"],
                       result["input_sha256"], report.xml_sha256]
            prerequisites = dict(view.unmet_prerequisites)
            for cls in kinds:
                contacts = [row for row in report.contacts if row.kind == cls]
                for row in contacts:
                    metrics = {name: {"value": value, "unit": "degree" if name in _ANGULAR
                                       else "angstrom" if name != "rms" else "PLIP native geometry-fit RMS"}
                               for name, value in row.metrics}
                    writer.writerow([*row_key, "contact", cls, row.source_id, "", encoded(metrics),
                                     encoded(row.coordinates), encoded(row.atom_indices), encoded(row.attributes)])
                if not contacts:
                    reason = prerequisites.get(cls, "")
                    if reason:
                        status = "missing_prerequisite"
                    elif cls in result["unverified_classes"]:
                        status, reason = "not_verified", "No positive saved Helix pose fixture for this class."
                    else:
                        status = "no_contacts"
                    writer.writerow([*row_key, status, cls, "", reason, "", "", "", ""])
    return output.getvalue()
