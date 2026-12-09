"""Check exact project pose operands before reading or changing saved Viewer scenes."""

from hashlib import sha256
from uuid import uuid4

from backend.models.project_scenes import PoseSceneBinding, SceneList, StoredSceneList
from backend.services.project_bundle import BundleConflict, BundleError, BundleMissing
from backend.services.project_pose_files import pose_attempt, review_coordinates, select_pose


def viewer_pose_binding(store, project, attempt_id, ordinal):
    attempt = pose_attempt(project, attempt_id)
    pose, raw = select_pose(store, project, attempt, ordinal)
    receptor, overlay = review_coordinates(store, project, attempt, raw)
    for run in project.runs:
        pair = next((row for row in run.pairs if row.job_id == attempt.job_id), None)
        if pair:
            return PoseSceneBinding(run_id=run.run_id, pair_id=pair.job_id, pose=pose.key,
                                    receptor_version_id=pair.receptor_version_id, ligand_version_id=pair.ligand_version_id,
                                    receptor_sha256=sha256(receptor).hexdigest(), overlay_sha256=sha256(overlay).hexdigest())
    raise BundleMissing("No run for this Viewer pose.")


def read_pose_scenes(store, project, attempt_id, ordinal):
    binding = viewer_pose_binding(store, project, attempt_id, ordinal)
    saved = next((row for row in project.pose_scenes if row.binding.pose == binding.pose), None)
    if saved and saved.binding != binding:
        raise BundleError("Saved Viewer scenes do not match the verified receptor and overlay. No scenes were changed.")
    return saved or SceneList(binding=binding, revision=None, scenes=())


def save_pose_scenes(store, project_id, attempt_id, ordinal, requested):
    def change(current, _):
        saved = read_pose_scenes(store, current, attempt_id, ordinal)
        if saved.binding != requested.binding:
            raise BundleConflict("The structure shown in the Viewer is not the saved project pose. Reopen it before saving scenes.")
        if saved.revision != requested.revision:
            raise BundleConflict("Scenes changed in another view. Reload saved scenes before trying again.")
        entries = tuple(row for row in current.pose_scenes if row.binding.pose != saved.binding.pose)
        if len(entries) >= 256:
            raise BundleError("This project has reached its saved pose scene limit.")
        record = StoredSceneList(binding=saved.binding, revision=uuid4(), scenes=requested.scenes)
        return {"pose_scenes": (*entries, record)}

    return store.update_history(project_id, change).pose_scenes[-1]
