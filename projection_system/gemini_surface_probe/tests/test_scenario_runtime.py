"""Live role ownership and clipping without hardware."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scenario_runtime import LiveProjection, SceneBindings, render_roles, build_camera_command
from projection_render import PacketState, projected_target_mask
from projection_surface_editor import SurfaceSession, SurfaceEditor, make_profile
from test_projection_render import calibration


def scene_packet(session='first', number=3, held=True):
    return {'schema': 'gemini_td_projection', 'version': 1, 'session_id': session,
            'sequence': 1, 'sent_at_unix': 1., 'reason': 'held_snapshot',
            'source': {'width': 100, 'height': 80, 'frame_id': 1, 'held': held,
                       'static': False, 'depth_used': False},
            'target': {'id': number, 'label': 'candidate', 'confidence': .9, 'region': 'object',
                       'contours': [{'points': [[.1,.1],[.9,.1],[.9,.9],[.1,.9]], 'hole': False},
                                    {'points': [[.4,.4],[.6,.4],[.6,.6],[.4,.6]], 'hole': True}],
                       'bbox_uv': [.1,.1,.9,.9], 'center_uv': [.3,.3], 'candidates': {}}}


class ScenarioRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.packet = scene_packet()
        self.scene = SceneBindings()
        self.scene.sync(self.packet)
        self.scene.bind('clock', 3)

    def test_requires_held_geometry_and_unique_role_target(self):
        with self.assertRaises(ValueError):
            self.scene.bind('plant', 3)
        self.scene.sync(scene_packet(held=False))
        self.assertEqual(self.scene.bindings, {})
        with self.assertRaises(ValueError):
            self.scene.bind('clock', 3)

    def test_new_session_cannot_inherit_role_from_reused_number(self):
        self.assertTrue(self.scene.sync(scene_packet('second')))
        self.assertEqual(self.scene.bindings, {})
        self.assertEqual(self.scene.mapped_packet(['clock'])['targets'], [])

    def test_changed_contour_and_lost_target_expire_binding(self):
        new = deepcopy(self.packet)
        new['target']['contours'][0]['points'][0] = [.15,.1]
        self.assertTrue(self.scene.sync(new))
        self.scene.bind('clock', 3)
        self.assertTrue(self.scene.sync(None))
        self.assertEqual(self.scene.bindings, {})

    def test_heartbeat_does_not_clear_role_and_packet_is_owned(self):
        new = deepcopy(self.packet)
        new['sequence'] += 1
        self.assertFalse(self.scene.sync(new))
        new['target']['id'] = 50
        self.assertEqual(self.scene.bindings, {'clock': 3})
        self.assertEqual(self.scene.targets[0]['id'], 3)

    def test_output_gates_clip_holes_and_boundaries(self):
        white = np.full((40,40,3), 255, np.uint8)
        self.assertFalse(render_roles(self.scene, {'clock': white}, 100, 80)[...,:3].any())
        self.assertFalse(render_roles(self.scene, {'plant': white}, 100, 80, enabled=True)[...,:3].any())
        image = render_roles(self.scene, {'clock': white}, 100, 80, enabled=True, now=2)
        mask = projected_target_mask(self.packet, self.packet['target'], 100, 80, preview=True)
        self.assertTrue(image[...,:3].any())
        self.assertFalse(image[~mask,:3].any())
        self.assertFalse(image[34:46,42:58,:3].any())

    def test_target_keeps_role_slot_and_passes_receiver_validation(self):
        mapped = self.scene.mapped_packet(['clock'])
        self.assertEqual(mapped['targets'][0]['content_id'], 'C')
        state = PacketState()
        self.assertTrue(state.accept(json.dumps(mapped).encode()), state.last_error)
        self.assertNotIn('content_id', self.packet['target'])

    def test_repeated_held_frames_reuse_geometry_but_never_previous_pixels(self):
        frame = np.full((20, 20, 3), 255, np.uint8)
        def draw(mapping, margin=3):
            return render_roles(self.scene, {'clock': frame}, 100, 80, mapping,
                                enabled=True, margin_px=margin)
        first = draw(calibration())
        self.assertTrue(first[..., :3].any())
        child = self.scene._render_targets[3]
        mask, inset = child._render_cache, child._effect_cache
        frame.fill(0)
        second = draw(calibration())
        self.assertFalse(second[..., :3].any())
        self.assertTrue((second[..., 3] == 255).all())
        self.assertTrue(first[..., :3].any())
        self.assertIs(child, self.scene._render_targets[3])
        self.assertIs(child._render_cache, mask)
        self.assertIs(child._effect_cache, inset)
        draw(calibration(), margin=6)
        self.assertIsNot(child._effect_cache, inset)
        draw(calibration([[.5, 0, .25], [0, .5, .25], [0, 0, 1]]))
        self.assertIsNot(child._render_cache, mask)
        self.scene.sync(scene_packet('restart'))
        self.assertFalse(self.scene._render_targets)
        self.scene.bind('clock', 3)
        draw(calibration())
        self.assertIsNot(self.scene._render_targets[3], child)
        self.scene.clear()
        self.assertFalse(self.scene._render_targets)

    def test_cached_render_still_validates_each_snapshot(self):
        frames = {'clock': np.ones((10, 10, 3), np.uint8)}
        render_roles(self.scene, frames, 100, 80, enabled=True)
        self.scene.packet['sequence'] = -1
        with self.assertRaisesRegex(ValueError, 'sequence'):
            render_roles(self.scene, frames, 100, 80, enabled=True)

    def test_warped_media_remains_inside_the_original_mask(self):
        profile = {'mode':'media', 'quad_uv': [[0.,0.],[1.,.1],[.8,1.],[.05,.8]],
                   'center_uv':[.5,.5], 'aspect':1., 'duration_s':2., 'brightness':1.,
                   'softness':.1, 'started_at':0., 'enabled':True}
        image = render_roles(self.scene, {'clock':np.full((40,40,3),255,np.uint8)},100,80,
                             enabled=True, profiles={'clock':profile}, now=1)
        mask = projected_target_mask(self.packet,self.packet['target'],100,80,preview=True)
        self.assertTrue(image[...,:3].any())
        self.assertFalse(image[~mask,:3].any())

    def test_stop_closes_socket_and_log_even_if_signal_file_fails(self):
        live = LiveProjection()
        live.stop_file = Mock()
        live.stop_file.touch.side_effect = OSError('unavailable signal path')
        receiver, log = Mock(), Mock()
        live.receiver, live.log_handle = receiver, log
        live.stop()
        receiver.close.assert_called_once()
        log.close.assert_called_once()
        self.assertIsNone(live.receiver)
        self.assertFalse(live.active)
        self.assertIn('확인 필요', live.error)

    def live(self):
        live = LiveProjection()
        live.active = True
        live.width, live.height = 100, 80
        live.calibration = calibration()
        live.sync_scene(self.packet)
        live._present = Mock()
        return live

    def edited_surface(self, live):
        model = SurfaceSession(100, 80, live.calibration)
        model.sync(self.packet, 1.)
        model.change(3, brightness=.35, quad_uv=[[.1,.12],[.88,.15],[.82,.85],[.15,.88]])
        editor = SimpleNamespace(model=model, settings=model.settings, closed=False,
                                 paused=False, close=Mock())
        def update(packet, image, now):
            model.sync(packet, now)
        editor.update = update
        live._surface_editor = editor
        return editor

    def test_shared_recognition_settings_reach_existing_camera_command(self):
        command = build_camera_command(calibration(), 59111, Path('stop'), device_index=2,
            imgsz=1280, confidence=.35, recognition_model='standard', fps=15, margin_px=7)
        for key, value in {'--device-index':'2', '--imgsz':'1280', '--confidence':'0.35',
                           '--fps':'15', '--margin-px':'7', '--width':'100', '--project-port':'59111'}.items():
            self.assertEqual(command[command.index(key)+1], value)
        self.assertTrue(command[command.index('--model')+1].endswith('yolo11n-seg.pt'))
        default = build_camera_command(calibration(), 59111, Path('stop'))
        self.assertEqual(default[default.index('--imgsz')+1], '960')
        with self.assertRaises(ValueError):
            build_camera_command(calibration(), 59111, Path('stop'), confidence=float('nan'))

    def test_observer_path_reaches_existing_camera_without_new_capture(self):
        folder = Path('a session') / 'observer'
        command = build_camera_command(calibration(), 59111, Path('stop'), observe_dir=folder)
        self.assertEqual(command[command.index('--observe-dir') + 1], str(folder))
        self.assertEqual(command.count('--observe-dir'), 1)
        self.assertNotIn('--observe-dir', build_camera_command(calibration(), 59111, Path('stop')))

    def test_preview_export_binding_and_cancel_do_not_commit_edits(self):
        live = self.live()
        editor = self.edited_surface(live)
        live.render_surface(now=1.5)
        self.assertEqual(live._target_surfaces, {})
        self.assertEqual(live.export_role_profiles(), {})
        live.bind('calendar', 3)
        self.assertEqual(live.profiles, {})
        live.close_surface_editor()
        self.assertEqual(live._target_surfaces, {})
        self.assertEqual(live.export_role_profiles(), {})
        editor.close.assert_called_once()

    def test_confirming_untouched_grid_or_pattern_switch_preserves_saved_warp(self):
        source = self.live()
        saved_editor = self.edited_surface(source)
        saved = make_profile(saved_editor.settings[3], 100, 80, source.calibration)
        for mode in ('grid', 'ripple'):
            with self.subTest(mode=mode):
                live = self.live()
                editor = self.edited_surface(live)
                editor.model.reset(3, 9.)
                editor.model.change(3, mode=mode, started_at=10.)
                live.close_surface_editor(apply=True)
                self.assertEqual(live._target_surfaces, {})
                live.bind('calendar', 3)
                self.assertEqual(live.export_role_profiles(), {})
                self.assertEqual(live.apply_role_profiles({'calendar':saved}), ['calendar'])
                self.assertEqual(live.profiles['calendar']['brightness'], .35)

    def test_window_close_needs_explicit_applied_flag(self):
        for applied in (False, True):
            with self.subTest(applied=applied):
                live = self.live()
                editor = self.edited_surface(live)
                editor.closed, editor.applied = True, applied
                live.sync_scene(self.packet)
                self.assertIsNone(live._surface_editor)
                self.assertEqual(live.last_surface_applied, applied)
                live.bind('calendar', 3)
                self.assertEqual(bool(live.profiles), applied)

    def test_explicit_apply_gate_expires_on_cancel_and_geometry_change(self):
        live = self.live()
        self.edited_surface(live)
        live.close_surface_editor(apply=True)
        self.assertTrue(live.last_surface_applied)
        live.close_surface_editor(apply=False)  # No open draft: keep the completed confirmation.
        self.assertTrue(live.last_surface_applied)
        live.sync_scene(scene_packet('new'))
        self.assertFalse(live.last_surface_applied)
        live.sync_scene(self.packet)
        self.edited_surface(live)
        live.close_surface_editor(apply=False)
        self.assertFalse(live.last_surface_applied)

    def test_planar_applied_spec_survives_role_bind_export_and_final_clip(self):
        live = self.live()
        editor = self.edited_surface(live)
        original = deepcopy(editor.settings[3])
        live._surface_kind = 'planar'
        editor.observation_ready = True
        live._surface_baselines = {3:(live._target_identities()[3], original)}
        plane = {'camera_quad_uv':[[.1,.1],[.9,.1],[.9,.9],[.1,.9]],
                 'projector_quad_uv':[[.2,.2],[.8,.25],[.75,.8],[.25,.75]],
                 'camera_size':[100,80], 'projector_size':[100,80]}
        editor.settings[3]['plane'] = plane
        editor.settings[3]['quad_uv'] = deepcopy(plane['projector_quad_uv'])
        live.close_surface_editor(apply=True)
        self.assertTrue(live.last_surface_applied)
        live.bind('calendar',3)
        self.assertEqual(live.profiles['calendar']['plane'], plane)
        saved = live.export_role_profiles()
        self.assertEqual(saved['calendar']['surface']['plane'], plane)
        frame = np.full((40,40,3),255,np.uint8)
        image = live.render({'calendar':frame},enabled=True)
        mask = projected_target_mask(self.packet,self.packet['target'],100,80,live.calibration,
                                     preview=False,surface_spec=live.profiles['calendar'])
        self.assertTrue(image[...,:3].any())
        self.assertFalse(image[~mask,:3].any())

    def test_stale_planar_observation_cannot_apply_even_with_valid_geometry(self):
        live = self.live()
        editor = self.edited_surface(live)
        live._surface_kind = 'planar'
        live._surface_baselines = {3:(live._target_identities()[3],deepcopy(editor.settings[3]))}
        editor.model.change(3,brightness=.5)
        editor.observation_ready = False
        live.close_surface_editor(apply=True)
        self.assertFalse(live.last_surface_applied)
        self.assertEqual(live._target_surfaces,{})

    def test_saved_profile_loaded_during_edit_replaces_draft_baseline(self):
        live = self.live()
        editor = self.edited_surface(live)
        saved = make_profile(editor.settings[3], 100, 80, live.calibration)
        live.bind('calendar', 3)
        editor.model.change(3, brightness=.9)
        live.apply_role_profiles({'calendar':saved})
        self.assertEqual(editor.settings[3]['brightness'], .35)
        editor.model.change(3, mode='ripple', started_at=50.)
        live.close_surface_editor(apply=True)
        self.assertEqual(live.profiles['calendar']['brightness'], .35)
        self.assertEqual(live.profiles['calendar']['mode'], 'grid')

    def test_stop_releases_camera_resources_if_editor_close_fails(self):
        live = self.live()
        editor = self.edited_surface(live)
        editor.close.side_effect = RuntimeError('editor unavailable')
        live.receiver, live.log_handle = Mock(), Mock()
        receiver, log = live.receiver, live.log_handle
        live.stop()
        receiver.close.assert_called_once()
        log.close.assert_called_once()
        self.assertFalse(live.active)
        self.assertIsNone(live._surface_editor)
        self.assertEqual(live.profiles, {})
        self.assertIn('editor unavailable', live.error)

    def test_pre_role_warp_flows_into_role_profile_and_masked_video(self):
        live = self.live()
        editor = self.edited_surface(live)
        wanted = deepcopy(editor.settings[3])
        live.close_surface_editor(apply=True)
        self.assertFalse(live.surface_active)
        self.assertEqual(live.profiles, {})
        live.bind('calendar', 3)
        self.assertEqual(live.profiles['calendar'], wanted)
        image = live.render({'calendar':np.full((40,40,3),255,np.uint8)}, enabled=True)
        mask = projected_target_mask(self.packet, self.packet['target'], 100, 80, live.calibration, preview=False)
        self.assertTrue(image[...,:3].any())
        self.assertFalse(image[~mask,:3].any())
        saved = live.export_role_profiles()
        self.assertEqual(saved['calendar']['surface']['quad_uv'], wanted['quad_uv'])
        self.assertFalse(saved['calendar']['physical_alignment_verified'])

    def test_new_session_or_changed_shape_cannot_inherit_pending_warp(self):
        for new in (scene_packet('new'), scene_packet()):
            with self.subTest(session=new['session_id']):
                live = self.live()
                editor = self.edited_surface(live)
                live._capture_surface_edits()
                if new['session_id'] == 'first':
                    new['target']['contours'][0]['points'][0] = [.15,.1]
                live.sync_scene(new)
                editor.closed = True
                live.sync_scene(new)
                self.assertEqual(live._target_surfaces, {})
                live.bind('calendar', 3)
                self.assertEqual(live.profiles, {})

    def test_saved_profile_applies_only_after_role_bind_and_fresh_edit_wins(self):
        source = self.live()
        editor = self.edited_surface(source)
        profile = make_profile(editor.settings[3], 100, 80, source.calibration)
        live = self.live()
        self.assertEqual(live.apply_role_profiles({'calendar':profile}), [])
        self.assertEqual(live.bindings, {})
        live.bind('calendar', 3)
        self.assertEqual(live.apply_role_profiles({'calendar':profile}), ['calendar'])
        self.assertEqual(live.profiles['calendar']['brightness'], .35)
        live.profiles['calendar']['brightness'] = .8
        self.assertEqual(live.apply_role_profiles({'calendar':profile}), [])
        self.assertEqual(live.profiles['calendar']['brightness'], .8)
        self.assertEqual(live.apply_role_profiles({'calendar':profile}, overwrite=True), ['calendar'])
        self.assertEqual(live.profiles['calendar']['brightness'], .35)

    def test_incompatible_saved_calibration_does_not_partially_restore(self):
        live = self.live()
        editor = self.edited_surface(live)
        profile = make_profile(editor.settings[3], 100, 80, live.calibration)
        live.close_surface_editor(apply=False)
        live.bind('calendar', 3)
        bad = deepcopy(profile)
        bad['projector_size'] = [1920,1080]
        with self.assertRaises(ValueError):
            live.apply_role_profiles({'calendar':profile, 'plant':bad})
        self.assertEqual(live.profiles, {})

    def test_surface_grid_and_ripple_clip_holes_before_any_role_binding(self):
        live = self.live()
        editor = self.edited_surface(live)
        mask = projected_target_mask(self.packet, self.packet['target'], 100, 80, live.calibration, preview=False)
        for mode in ('grid', 'ripple'):
            with self.subTest(mode=mode):
                editor.model.change(3, mode=mode)
                image = live.render_surface(now=1.5)
                self.assertTrue(image[...,:3].any())
                self.assertFalse(image[~mask,:3].any())
                self.assertEqual(live.bindings, {})
        editor.paused = True
        self.assertFalse(live.render_surface(now=1.6)[...,:3].any())

    def test_planar_preview_outputs_only_selected_fresh_target(self):
        live = self.live()
        packet = deepcopy(self.packet)
        first, second = deepcopy(packet.pop('target')), deepcopy(self.packet['target'])
        second['id'] = 4
        packet.update(version=2, targets=[first, second])
        live.sync_scene(packet)
        editor = self.edited_surface(live)
        editor.model.sync(packet, 1.)
        editor.selected_id = 3
        editor.observation_ready = True
        editor.preview_settings = {3: deepcopy(editor.settings[3])}
        editor.preview_settings[3]['mode'] = 'media'
        live._surface_kind = 'planar'
        white = np.full((16, 16, 3), 255, np.uint8)
        rendered = np.full((80, 100, 4), 80, np.uint8)
        with patch('scenario_runtime.render_frame', return_value=rendered) as render:
            image = live.render_surface(now=1.5, content_frames={'__default__':white})
        self.assertIs(image, rendered)
        sent_packet = render.call_args.args[0].current(now=1.5)
        self.assertEqual(sent_packet['version'], 1)
        self.assertEqual(sent_packet['target']['id'], 3)
        self.assertNotIn('targets', sent_packet)
        self.assertEqual(set(render.call_args.kwargs['surface_settings']), {3})
        self.assertIs(render.call_args.kwargs['content_frame'], white)
        self.assertEqual(live._target_surfaces, {})
        for state in ('stale', 'paused', 'no_preview'):
            with self.subTest(state=state):
                editor.observation_ready = state != 'stale'
                editor.paused = state == 'paused'
                editor.preview_settings = {} if state == 'no_preview' else {3: editor.settings[3]}
                with patch('scenario_runtime.render_frame') as render:
                    self.assertFalse(live.render_surface(now=1.6)[..., :3].any())
                    render.assert_not_called()

    def test_planar_editor_receives_owned_initial_values_and_observation_folder(self):
        live = self.live()
        editor = self.edited_surface(live)
        live.close_surface_editor(apply=True)
        committed = deepcopy(live._target_surfaces[3])
        live.observer_dir = Path('session/observer')
        model = SurfaceSession(100, 80, live.calibration)
        model.sync(self.packet, 1.)
        new_editor = SimpleNamespace(settings=model.settings, model=model, closed=False,
                                     paused=True, applied=False, close=Mock())
        constructor = Mock(return_value=new_editor)
        frame = np.full((8, 8, 3), 240, np.uint8)
        with patch.dict(sys.modules, {'planar_surface_editor': SimpleNamespace(PlanarSurfaceEditor=constructor)}):
            live.open_planar_editor(parent='root', content_frames={'calendar':frame})
        args = constructor.call_args.kwargs
        self.assertEqual(args['observation_dir'], live.observer_dir)
        self.assertEqual(args['initial_settings'][3], committed)
        args['initial_settings'][3]['brightness'] = .1
        frame[:] = 0
        self.assertEqual(live._target_surfaces[3]['brightness'], committed['brightness'])
        self.assertTrue(live._planar_content_frames['calendar'].any())
        self.assertTrue(live.surface_active)
        live.close_surface_editor(apply=False)
        self.assertEqual(live._target_surfaces[3], committed)

    def test_new_planar_front_created_after_open_can_be_applied(self):
        from planar_surface_editor import PlanarSurfaceModel
        live = self.live()
        model = PlanarSurfaceModel(100,80,live.calibration,self.packet)
        editor = SimpleNamespace(settings=model.settings,model=model,closed=False,applied=False,
                                 observation_ready=True,close=Mock())
        constructor = Mock(return_value=editor)
        with patch('planar_surface_editor.PlanarSurfaceEditor', constructor):
            live.open_planar_editor(parent='root')
        self.assertEqual(editor.settings,{})
        for point in ([.15,.15],[.85,.15],[.85,.85],[.15,.85]):
            model.add_point(point)
        live.close_surface_editor(apply=True)
        self.assertTrue(live.last_surface_applied)
        self.assertIn('plane',live._target_surfaces[3])

    def test_explicit_removal_of_plane_is_a_change(self):
        live=self.live()
        editor=self.edited_surface(live)
        plane={'camera_quad_uv':[[.1,.1],[.9,.1],[.9,.9],[.1,.9]],
               'projector_quad_uv':deepcopy(editor.settings[3]['quad_uv']),
               'camera_size':[100,80],'projector_size':[100,80]}
        baseline=deepcopy(editor.settings[3]); baseline['plane']=plane
        live._target_surfaces[3]=deepcopy(baseline)
        live._target_surface_identities[3]=live._target_identities()[3]
        live._surface_baselines[3]=(live._target_identities()[3],baseline)
        live.close_surface_editor(apply=True)
        self.assertNotIn('plane',live._target_surfaces[3])

    def test_child_editor_update_does_not_pump_nested_tk_event_loop(self):
        editor = SurfaceEditor.__new__(SurfaceEditor)
        editor.closed = False
        editor._owns_root = False
        editor._pending_dialog = None
        editor._last_draw = 100.
        editor.settings = {3: {'mode':'grid'}}
        editor.model = SimpleNamespace(selected_id=3, fingerprints={3:'same'}, error='', sync=Mock())
        editor._last_selection, editor._last_geometry = 3, 'same'
        editor.tk = SimpleNamespace(TclError=RuntimeError)
        editor.root = SimpleNamespace(update=Mock(), update_idletasks=Mock())
        editor.update(self.packet, np.zeros((80,100,4),np.uint8), 1.)
        editor.root.update.assert_not_called()
        editor.root.update_idletasks.assert_not_called()


if __name__ == '__main__':
    unittest.main()
