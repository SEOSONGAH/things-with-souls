"""TouchDesigner DAT module adapter for the shared, tested projection renderer.

Runtime state lives in this DAT module, not in persistent COMP storage. Opening
a saved .toe starts with no received object instead of reviving an old target.
"""
import importlib.util
import math
from pathlib import Path
import sys
import time

import numpy as np


_renderer = None
_renderer_key = None
_state = None
_calibration = None
_calibration_key = None


def reset():
    global _state, _calibration, _calibration_key
    _state, _calibration, _calibration_key = None, None, None


def _owner():
    return me.parent()


def _status(text):
    dat = _owner().op('status')
    if dat is not None and dat.text != text:
        dat.text = text


def _runtime():
    global _renderer, _renderer_key, _state
    source = Path(str(_owner().par.Sourcefolder.eval())).expanduser().resolve()
    filename = source / 'projection_render.py'
    stamp = filename.stat().st_mtime_ns
    key = (str(filename), stamp)
    if _renderer is None or key != _renderer_key:
        module_name = '_gemini_td_projection_renderer'
        spec = importlib.util.spec_from_file_location(module_name, filename)
        if spec is None or spec.loader is None:
            raise ImportError(f'Could not load renderer: {filename}')
        renderer = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = renderer
        spec.loader.exec_module(renderer)
        _renderer, _renderer_key, _state = renderer, key, None
    timeout = float(_owner().par.Timeout.eval())
    if not math.isfinite(timeout) or not .25 <= timeout <= 30:
        raise ValueError('Receiver timeout must be 0.25-30 seconds.')
    if _state is None:
        _state = _renderer.PacketState(timeout_s=timeout)
    else:
        _state.timeout_s = timeout
    return _renderer, _state


def _load_calibration(renderer):
    global _calibration, _calibration_key
    value = str(_owner().par.Calibrationfile.eval()).strip()
    if not value:
        raise ValueError('Choose a calibration JSON file before disabling Preview.')
    filename = Path(value).expanduser()
    if not filename.is_absolute():
        filename = Path(str(_owner().par.Sourcefolder.eval())) / filename
    filename = filename.resolve()
    key = (str(filename), filename.stat().st_mtime_ns)
    if key != _calibration_key:
        # Do not retain a previous calibration if the new file is invalid.
        _calibration, _calibration_key = None, None
        _calibration = renderer.load_calibration(filename)
        _calibration_key = key
    return _calibration


def receive(raw, peer=None):
    try:
        if peer is not None and str(peer.address) not in ('127.0.0.1', '::1'):
            _status('Rejected non-local sender. This first prototype accepts loopback only.')
            return False
        _, state = _runtime()
        accepted = state.accept(raw, now=time.monotonic())
        if not accepted:
            _status('Packet rejected: ' + str(state.last_error))
        return accepted
    except Exception as exc:
        # A malformed file or unsupported runtime should remain diagnosable in
        # the DAT instead of terminating the UDP callback in TouchDesigner.
        _status('Receiver error: ' + type(exc).__name__ + ': ' + str(exc))
        return False


def render(script_op):
    owner = _owner()
    width = max(64, min(1280, int(owner.par.Width.eval())))
    height = max(64, min(1280, int(owner.par.Height.eval())))
    image = np.zeros((height, width, 4), dtype=np.uint8)
    image[..., 3] = 255
    try:
        if not bool(owner.par.Outputenabled.eval()):
            _status('OUTPUT DISABLED: black frame')
        else:
            renderer, state = _runtime()
            now = time.monotonic()
            preview = bool(owner.par.Preview.eval())
            calibration_mode = bool(owner.par.Calibration.eval())
            calibration = None if preview or calibration_mode else _load_calibration(renderer)
            marker_kwargs = {}
            if calibration_mode:
                # Older saved networks have no marker parameters; retain their
                # original four points until the explicit migration is applied.
                marker_kwargs['marker_box'] = [
                    float(parameter.eval()) if parameter is not None else default
                    for name, default in zip(('Markerleft', 'Markertop', 'Markerright', 'Markerbottom'),
                                             renderer.DEFAULT_MARKER_BOX)
                    for parameter in [getattr(owner.par, name, None)]]
            image = renderer.render_frame(
                state, width=width, height=height, calibration=calibration,
                preview=preview, calibration_mode=calibration_mode, now=now, **marker_kwargs)
            mode = ('CALIBRATION MARKERS' if calibration_mode else
                    'SCREEN PREVIEW: not projector-calibrated' if preview else 'PLANAR CALIBRATED OUTPUT')
            status = f'{mode}\nReceiver: {state.status_at(now)}\nRender: {state.render_status}'
            if calibration_mode:
                status += '\nMarker box L/T/R/B: ' + ', '.join(f'{v:.3f}' for v in marker_kwargs['marker_box'])
            packet = state.current(now)
            if packet is not None:
                target = packet['target']
                held = packet['source'].get('held', False)
                status += f'\nObject #{target["id"]}: {target["label"]}; held snapshot={held}'
            _status(status)
    except Exception as exc:
        # Always replace the previous image, even if a renderer import fails
        # with an unexpected exception (e.g. SyntaxError after a local edit).
        image = np.zeros((height, width, 4), dtype=np.uint8)
        image[..., 3] = 255
        _status('OUTPUT BLACK: ' + type(exc).__name__ + ': ' + str(exc))
    # Protocol/rendering uses top-left origin; TOP array rows start at bottom.
    script_op.copyNumpyArray(np.ascontiguousarray(image[::-1]))
