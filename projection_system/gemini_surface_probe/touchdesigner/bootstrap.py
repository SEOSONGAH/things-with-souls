"""Build the Gemini projection receiver inside TouchDesigner.

Run in the TouchDesigner Textport, not the project's standalone Python:
    import runpy; runpy.run_path(r".../touchdesigner/bootstrap.py", init_globals={"op": op})

Only a new /project1/gemini_projection component is created. Existing networks,
windows and the global Perform Window selection are never changed.
"""
from pathlib import Path


def _required(operator, name):
    parameter = getattr(operator.par, name, None)
    if parameter is None:
        raise RuntimeError(f'This TouchDesigner build lacks {operator.path}.par.{name}. '
                           'The partially created component is left for inspection.')
    return parameter


def _value(operator, name, value):
    _required(operator, name).val = value


def _expression(operator, name, expression):
    _required(operator, name).expr = expression


def build(op_lookup, parent_path='/project1', name='gemini_projection', source_folder=None):
    source = Path(source_folder or Path(__file__).resolve().parents[1]).resolve()
    scripts = source / 'touchdesigner'
    for filename in ('runtime.py', 'udp_callbacks.py', 'top_callbacks.py', 'frame_callbacks.py'):
        if not (scripts / filename).is_file():
            raise FileNotFoundError(scripts / filename)
    if not (source / 'projection_render.py').is_file():
        raise FileNotFoundError(source / 'projection_render.py')
    parent = op_lookup(parent_path)
    if parent is None:
        raise RuntimeError(f'Parent network {parent_path} is missing. Open a new default project first.')
    if parent.op(name) is not None:
        raise RuntimeError(f'{parent_path}/{name} already exists. Reuse that network or pass a new name; nothing was replaced.')
    owner = parent.create('baseCOMP', name)
    page = owner.appendCustomPage('Gemini Projection')

    def integer(name, label, default, low, high):
        par = page.appendInt(name, label=label)[0]
        par.default = par.val = default
        par.min, par.max = low, high
        par.clampMin = par.clampMax = True

    def toggle(name, label, default):
        par = page.appendToggle(name, label=label)[0]
        par.default = par.val = default

    integer('Port', 'UDP Port', 7000, 1024, 65535)
    integer('Width', 'Output Width', 1280, 64, 1280)
    integer('Height', 'Output Height', 720, 64, 1280)
    toggle('Preview', 'Uncalibrated Screen Preview', True)
    toggle('Calibration', 'Show Four Calibration Markers', False)
    for marker_name, marker_label, default in (
            ('Markerleft', 'Marker Left (0-1)', .15), ('Markertop', 'Marker Top (0-1)', .15),
            ('Markerright', 'Marker Right (0-1)', .85), ('Markerbottom', 'Marker Bottom (0-1)', .85)):
        marker_par = page.appendFloat(marker_name, label=marker_label)[0]
        marker_par.default = marker_par.val = default
        marker_par.min, marker_par.max = 0., 1.
        marker_par.clampMin = marker_par.clampMax = True
    toggle('Outputenabled', 'Output Enabled', True)
    timeout = page.appendFloat('Timeout', label='Receiver Timeout (seconds)')[0]
    timeout.default = timeout.val = 2.0
    timeout.min, timeout.max = .25, 30.0
    timeout.clampMin = timeout.clampMax = True
    source_par = page.appendFolder('Sourcefolder', label='Gemini Source Folder')[0]
    source_par.default = source_par.val = str(source)
    calibration_par = page.appendFile('Calibrationfile', label='Projector Calibration JSON')[0]
    calibration_par.default = calibration_par.val = str(source / 'projector_calibration.json')

    # Embed callbacks in the project. Only projection_render.py remains external.
    dats = {}
    for name, filename in (('runtime', 'runtime.py'), ('udp_callbacks', 'udp_callbacks.py'),
                           ('top_callbacks', 'top_callbacks.py')):
        dat = owner.create('textDAT', name)
        dat.text = (scripts / filename).read_text(encoding='utf-8')
        dats[name] = dat
    status = owner.create('textDAT', 'status')
    status.text = 'Waiting for local UDP data. Preview is not projector calibration.'
    help_dat = owner.create('textDAT', 'read_me')
    help_dat.text = (
        'Gemini object projection\n'
        '1. Python: run_camera.cmd --td. Select object, then P to arm this object.\n'
        '2. out1 shows the received outline-clipped animated graphic.\n'
        '3. Preview is screen-only; physical projection needs four-point calibration.\n'
        '4. Calibration shows red, green, blue, yellow markers (clockwise from top-left).\n'
        '5. Set Calibrationfile, disable Calibration and Preview for mapped output.\n'
        '6. Select window1 to choose the projector display. No window opens automatically.\n'
        '7. Keep TouchDesigner processing frames: receiver timeout is checked on each frame.\n'
        '8. Save this project with Ctrl+S. Keep Sourcefolder/projection_render.py available.\n'
        'See README_TouchDesigner.md for exact connection and calibration steps.\n'
    )

    udp = owner.create('udpinDAT', 'udp_in')
    _value(udp, 'active', False)
    _value(udp, 'protocol', 'msging')
    _value(udp, 'localaddress', '127.0.0.1')
    _expression(udp, 'port', 'parent().par.Port')
    _value(udp, 'format', 'permessage')
    _value(udp, 'callbacks', dats['udp_callbacks'])
    _value(udp, 'bytes', True)
    _value(udp, 'clamp', True)
    _value(udp, 'maxlines', 5)

    effect = owner.create('scriptTOP', 'effect')
    _value(effect, 'callbacks', dats['top_callbacks'])
    _value(effect, 'outputresolution', 'custom')
    _expression(effect, 'resolutionw', 'parent().par.Width')
    _expression(effect, 'resolutionh', 'parent().par.Height')
    _value(effect, 'resmult', False)
    output = owner.create('nullTOP', 'out1')
    output.inputConnectors[0].connect(effect)
    output.viewer = True
    window = owner.create('windowCOMP', 'window1')
    _value(window, 'winop', output)
    _value(window, 'title', 'Gemini Object Projection')
    _value(window, 'size', 'automatic')
    _value(window, 'borders', True)
    _value(window, 'closeescape', True)

    tick = owner.create('executeDAT', 'frame_tick')
    _value(tick, 'active', False)
    tick.text = (scripts / 'frame_callbacks.py').read_text(encoding='utf-8')
    _value(tick, 'start', True)
    _value(tick, 'framestart', True)
    _value(tick, 'frameend', False)
    owner.layout(gridRows=3)
    _value(udp, 'active', True)
    _value(tick, 'active', True)
    effect.cook(force=True)
    print(f'Created {owner.path}. Select it for parameters; out1 is the graphic, status contains diagnostics.')
    print('No output window was opened. Save the project with Ctrl+S after checking the network.')
    return owner


if __name__ in ('<run_path>', '__main__'):
    if 'op' not in globals():
        raise RuntimeError('Run this script in the TouchDesigner Textport with init_globals={"op": op}.')
    build(globals()['op'])
