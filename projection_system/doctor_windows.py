"""Read-only installation checks. Never open a camera, projector, window or mixer.

No model inference, network requests, project creation or calibration changes occur.
Use check_windows.cmd after setup_windows.cmd. A physical test is still required.
"""
from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
import importlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import struct
import subprocess


ROOT = Path(__file__).resolve().parent
APP = ROOT / 'gemini_surface_probe'


def default_project():
    local = APP / 'scenario_projects' / 'default' / 'project.json'
    return local if local.is_file() else APP / 'scenario_projects' / 'starter' / 'project.json'


def constraint_versions(path):
    versions = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        text = line.strip()
        if not text or text.startswith('#'):
            continue
        if not re.fullmatch(r'[A-Za-z0-9_.-]+==[A-Za-z0-9_.+!-]+', text):
            raise ValueError('Constraints must contain package==version entries only.')
        name, version = text.split('==', 1)
        versions[name] = version
    if not versions:
        raise ValueError('Constraints file is empty.')
    return versions


def inspect_installation(project_path=None, models_dir=None, *, scenario_pc=False):
    checks = []

    def record(status, name, detail):
        checks.append({'status': status, 'name': name, 'detail': str(detail)})

    def attempt(name, operation):
        try:
            result = operation()
        except Exception as exc:
            record('FAIL', name, f'{type(exc).__name__}: {exc}')
            return None
        record('PASS', name, result)
        return result

    supported = os.name == 'nt' and sys.version_info[:2] == (3, 12) and struct.calcsize('P') == 8
    record('PASS' if supported else 'FAIL', 'Python / platform',
           f'{platform.system()} {platform.machine()}, Python {platform.python_version()} {struct.calcsize("P") * 8}-bit; requires Windows x64 / Python 3.12')
    record('INFO', 'Interpreter', sys.executable)
    expected = ROOT / '.venv-gemini' / 'Scripts' / 'python.exe'
    if Path(sys.executable).resolve() != expected.resolve():
        record('WARN', 'Interpreter location', 'Using an external interpreter; this does not validate a fresh projection_system/.venv-gemini installation.')

    versions = attempt('Constraints file', lambda: constraint_versions(APP / 'constraints-windows-py312.txt'))
    if versions is not None:
        for name, expected_version in versions.items():
            try:
                actual = importlib.metadata.version(name)
                record('PASS' if actual == expected_version else 'FAIL', f'Package {name}',
                       f'{actual}; expected {expected_version}')
            except importlib.metadata.PackageNotFoundError:
                record('FAIL', f'Package {name}', f'Missing; expected {expected_version}')

    # Importing these modules verifies their native libraries. No device/context
    # constructors, display enumeration, Tk root or audio initialization is used.
    modules = {}
    os.environ.setdefault('PYGAME_HIDE_SUPPORT_PROMPT', '1')
    for name in ('numpy', 'cv2', 'PIL.Image', '_tkinter', 'pygame', 'av', 'torch', 'torchvision'):
        try:
            module = importlib.import_module(name)
            modules[name] = module
            detail = getattr(module, '__version__', 'import available')
            if name == '_tkinter':
                detail = f'Tcl {module.TCL_VERSION}, Tk {module.TK_VERSION}; no window created'
            elif name == 'torch':
                detail = f'{module.__version__}; compiled CUDA={module.version.cuda}'
            record('PASS', f'Import {name}', detail)
        except Exception as exc:
            record('FAIL', f'Import {name}', f'{type(exc).__name__}: {exc}')

    def inspect_sdk():
        # The native SDK prints a loader banner. Capture it in a subprocess so
        # --json stdout remains machine-readable, without opening any device.
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1')
        # Validate the base 2.1.3 package above, then check the same RGB module
        # that start_pc.cmd puts first on the camera workers' import path.
        if scenario_pc:
            env['PYTHONPATH'] = str(ROOT / '.runtime' / 'orbbec-2.0.15')
        script = """
import os, sys
from pathlib import Path
from importlib import metadata, util
if sys.argv[1] == 'scenario':
    folder = Path(os.environ['PYTHONPATH']).resolve()
    spec = util.find_spec('pyorbbecsdk')
    if (spec is None or not spec.origin or not Path(spec.origin).resolve().is_relative_to(folder)
            or metadata.version('pyorbbecsdk2') != '2.0.15'):
        raise RuntimeError('Missing scenario RGB SDK 2.0.15. Run setup_pc.cmd.')
import pyorbbecsdk as sdk
if not hasattr(sdk.Config, 'disable_all_stream'):
    raise RuntimeError('Unsupported Orbbec SDK v2 API')
print('SDK_MODULE_OK')
"""
        result = subprocess.run([sys.executable, '-P', '-X', 'utf8', '-c', script,
                                 'scenario' if scenario_pc else 'default'],
                                capture_output=True, text=True, encoding='utf-8', errors='replace',
                                timeout=30, env=env,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        if result.returncode or 'SDK_MODULE_OK' not in result.stdout:
            raise RuntimeError((result.stderr or result.stdout or 'Native SDK import failed.')[-2000:])
        sdk_name = 'Scenario RGB SDK 2.0.15' if scenario_pc else 'Orbbec SDK v2'
        return f'{sdk_name} module loaded; no Context/Pipeline/device opened'
    attempt('Import pyorbbecsdk', inspect_sdk)

    # Ultralytics creates configuration on import; avoid importing it here.
    spec = importlib.util.find_spec('ultralytics')
    record('PASS' if spec is not None else 'FAIL', 'Ultralytics module',
           'Module available; model inference was not started' if spec is not None else 'Module missing')

    cv2 = modules.get('cv2')
    if cv2 is not None:
        details = [line.strip() for line in cv2.getBuildInformation().splitlines()
                   if any(key in line for key in ('GUI:', 'FFMPEG:', 'avcodec:', 'avformat:'))]
        record('PASS' if any('WIN32UI' in line for line in details) else 'FAIL',
               'OpenCV Windows display backend', '; '.join(details))

    sys.path.insert(0, str(APP))
    try:
        from prepare_model import MODEL_SPECS, _validate
        folder = Path(models_dir).expanduser().resolve() if models_dir else APP / 'models'
        record('INFO', 'Model directory', folder)
        for name, item in MODEL_SPECS.items():
            attempt(f'Model {name}', lambda item=item: (
                f'{item["filename"]}: SHA256 {_validate(folder / item["filename"], item["sha256"])} verified'))
    except Exception as exc:
        record('FAIL', 'Model definitions', f'{type(exc).__name__}: {exc}')

    project_path = Path(project_path).expanduser().resolve() if project_path else default_project()
    record('INFO', 'Project checked', project_path)
    if project_path == APP / 'scenario_projects' / 'starter' / 'project.json':
        record('INFO', 'Starter project', 'No local project exists yet. Checking the versioned starter without copying or modifying it.')
    try:
        from scenario_project import load_project, resolve_asset
        from scenario_setup import calibration_path, get_setup
        project = load_project(project_path)
        record('PASS', 'Project schema', f'{len(project["scenarios"])} scenarios; {len(project["assets"])} registered media files')
        for asset_id, asset in project['assets'].items():
            def inspect_asset(asset_id=asset_id, asset=asset):
                source = resolve_asset(project, project_path, asset_id)
                if source.stat().st_size == 0:
                    raise ValueError('Media file is empty.')
                suffix = source.suffix.casefold()
                if asset['kind'] == 'audio':
                    av = modules.get('av')
                    if av is None:
                        raise RuntimeError('PyAV is required for the non-device audio decode check.')
                    with av.open(str(source)) as container:
                        if not container.streams.audio:
                            raise ValueError('No audio stream.')
                        frame = next(container.decode(audio=0), None)
                        if frame is None or frame.samples == 0:
                            raise ValueError('Cannot decode the first audio frame.')
                        detail = f'audio decoded, {frame.sample_rate} Hz; no audio device opened'
                elif suffix in ('.png', '.jpg', '.jpeg', '.webp', '.bmp'):
                    image_module = modules.get('PIL.Image')
                    if image_module is None:
                        raise RuntimeError('Pillow is unavailable.')
                    with image_module.open(source) as image:
                        image.verify()
                    detail = 'image decoded'
                else:
                    if cv2 is None:
                        raise RuntimeError('OpenCV is unavailable.')
                    capture = cv2.VideoCapture(str(source))  # Explicit local FILE, never camera index.
                    try:
                        ok, frame = capture.read()
                        if not ok or frame is None:
                            raise ValueError('Cannot decode the first video frame.')
                        detail = f'video decoded, {frame.shape[1]}x{frame.shape[0]}'
                    finally:
                        capture.release()
                return f'{asset["path"]}: {detail}'
            attempt(f'Media {asset_id}', inspect_asset)

        setup = get_setup(project)
        calibration = calibration_path(project_path, setup)
        if calibration.is_file():
            from projection_render import load_calibration
            attempt('Saved calibration', lambda: f'{calibration.name}: {load_calibration(calibration)["projector_size"]}; physical placement not verified')
            record('WARN', 'Physical setup', 'A saved calibration is not proof of current placement. Confirm camera/projector placement and each object before projection.')
        else:
            record('INFO', 'Calibration not created', 'Expected on a new PC. Complete placement and position calibration in the workbench before projection.')
    except Exception as exc:
        record('FAIL', 'Project', f'{type(exc).__name__}: {exc}')

    record('INFO', 'Scope', 'No hardware session, GUI, audio playback, model inference, network request or project write was performed. Physical projection remains untested.')
    errors = sum(item['status'] == 'FAIL' for item in checks)
    return {'ok': errors == 0, 'failed_checks': errors, 'checks': checks}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, help='Read a specific existing project without changing it')
    parser.add_argument('--models-dir', type=Path, help='Read model weights from another existing directory')
    parser.add_argument('--scenario-pc', action='store_true', help='Check the additional RGB SDK used by start_pc.cmd')
    parser.add_argument('--json', action='store_true', help='Print the report as JSON to stdout; no report file is created')
    args = parser.parse_args(argv)
    report = inspect_installation(args.project, args.models_dir, scenario_pc=args.scenario_pc)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in report['checks']:
            print(f'[{item["status"]}] {item["name"]}: {item["detail"]}')
        print(f'\nResult: {"PASS" if report["ok"] else "FAIL"} ({report["failed_checks"]} failed checks)')
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
