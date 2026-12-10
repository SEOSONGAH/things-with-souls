"""Add adjustable marker bounds to an existing Gemini TouchDesigner network.

Run through runpy.run_path in the TouchDesigner Textport with init_globals
containing op and optionally MARKER_BOX=(left,top,right,bottom). The existing
network, projector window, output placement and saved calibration are retained.
"""
from pathlib import Path
import runpy


def update(op_lookup, marker_box=None):
    source = Path(__file__).resolve().parents[1]
    owner = op_lookup('/project1/gemini_projection')
    if owner is None:
        raise RuntimeError('Build /project1/gemini_projection before updating marker controls.')
    runtime = owner.op('runtime')
    effect = owner.op('effect')
    if runtime is None or effect is None:
        raise RuntimeError('The existing Gemini network is missing runtime or effect.')
    renderer = runpy.run_path(str(source / 'projection_render.py'))
    if marker_box is not None:
        renderer['marker_points_from_box'](marker_box)
    definitions = (
        ('Markerleft', 'Marker Left (0-1)', .15), ('Markertop', 'Marker Top (0-1)', .15),
        ('Markerright', 'Marker Right (0-1)', .85), ('Markerbottom', 'Marker Bottom (0-1)', .85))
    page = None
    for index, (name, label, default) in enumerate(definitions):
        par = getattr(owner.par, name, None)
        if par is None:
            if page is None:
                page = owner.appendCustomPage('Marker Region')
            par = page.appendFloat(name, label=label)[0]
            par.default = par.val = default
            par.min, par.max = 0., 1.
            par.clampMin = par.clampMax = True
        if marker_box is not None:
            par.val = float(marker_box[index])
    runtime.text = (source / 'touchdesigner' / 'runtime.py').read_text(encoding='utf-8')
    effect.cook(force=True)
    box = [float(getattr(owner.par, name).eval()) for name, _, _ in definitions]
    print('Gemini marker controls updated. L/T/R/B:', box)
    print('Restart the camera calibrator with --marker-box ' + ' '.join(str(value) for value in box))
    return box


if __name__ in ('<run_path>', '__main__'):
    if 'op' not in globals():
        raise RuntimeError('Run in TouchDesigner Textport with init_globals={"op": op}.')
    update(globals()['op'], marker_box=globals().get('MARKER_BOX'))
