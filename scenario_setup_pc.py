"""Seed the 2026-12-13 PC settings once and prepare local playback caches."""
from pathlib import Path
import json
import shutil
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
PROBE = ROOT / "projection_system" / "gemini_surface_probe"
PRESET = ROOT / "presets" / "20261213"
PROJECT = PROBE / "scenario_projects" / "default" / "project.json"
ROBOT = ROOT / "robot_system" / "robot_config.json"
sys.path.insert(0, str(PROBE))

from projection_render import load_calibration
from projection_surface_editor import parse_profile
from scenario_project import load_project, save_project
from scenario_setup import validate_setup
from scenario_starter import DEFAULT_STARTER, ensure_starter_project


def seed_project(destination):
    """Publish the preset and the starter assets together, preserving existing projects."""
    if destination.exists() or destination.is_symlink():
        return False
    setup = validate_setup(json.loads((PRESET / "projection_setup.json").read_text(encoding="utf-8")))
    source = PRESET / "calibration.json"
    calibration = load_calibration(source)
    for profile in setup["role_profiles"].values():
        parse_profile(profile, *calibration["projector_size"], calibration)

    with TemporaryDirectory() as tmp:
        staged = Path(tmp) / "scenario" / "project.json"
        shutil.copytree(DEFAULT_STARTER.parent, staged.parent)
        project = load_project(staged)
        project["projection_setup"] = setup
        save_project(project, staged)
        cal = staged.parent / setup["calibration_path"]
        cal.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, cal)
        return ensure_starter_project(destination, staged)


def seed_robot(destination):
    data = (PRESET / "robot_config.json").read_bytes()
    json.loads(data)
    try:
        with destination.open("xb") as output:
            output.write(data)
    except FileExistsError:
        return False
    return True


def main():
    from prepare_robot_frames import VIDEO_DIR, prepare
    from robot_frames import prepared_frames
    import cv2

    cv2.setNumThreads(1)
    print("Project:", "2026-12-13" if seed_project(PROJECT) else "kept existing project")
    print("Robot:", "2026-12-13" if seed_robot(ROBOT) else "kept existing settings")
    media = [p for p in sorted(VIDEO_DIR.rglob("*")) if p.suffix.lower() in
             {".jpg", ".jpeg", ".png", ".mp4", ".mov", ".m4v", ".webm"}]
    if not media:
        raise FileNotFoundError("robot_system/videos is empty. Extract the entire repository.")
    for path in media:
        prepare(path)
        if prepared_frames(path, 320) is None:
            raise RuntimeError(f"Failed to prepare {path.name}")
    print(f"Ready: {len(media)} media files. Launch start_pc.cmd.")


if __name__ == "__main__":
    main()
