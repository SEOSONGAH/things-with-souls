"""Receiver and rasterizer checks without TouchDesigner, camera or projector."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from projection_render import (PacketState, render_frame, calibration_pattern,
                               load_calibration, validate_calibration, MARKER_POINTS,
                               marker_points_from_box, packet_targets, MAX_PACKET_BYTES,
                               MAX_TARGETS, MAX_VERTICES, MAX_TOTAL_VERTICES)


def packet(sequence=0, session='test-session', target=True):
    data = {
        'schema': 'gemini_td_projection', 'version': 1,
        'session_id': session, 'sequence': sequence, 'sent_at_unix': 12345.,
        'source': {'width': 100, 'height': 80, 'frame_id': 7,
                   'held': False, 'static': False, 'depth_used': True},
        'reason': 'selected_target',
        'target': {'id': 3, 'label': '텀블러', 'confidence': .91, 'region': 'body',
                   'contours': [{'points': [[.1, .1], [.9, .1], [.9, .9], [.1, .9]], 'hole': False},
                                {'points': [[.4, .4], [.6, .4], [.6, .6], [.4, .6]], 'hole': True}],
                   'bbox_uv': [.1, .1, .9, .9], 'center_uv': [.5, .5],
                   'candidates': {'C': {'uv': [.5, .5], 'point_m': [0., 0., .5],
                                        'normal': [0., 0., -1.], 'depth_valid': True,
                                        'surface_valid': True, 'normal_valid': True}}},
    }
    if not target:
        data['target'], data['reason'] = None, 'no_selected_object'
    return data


def encode(value):
    return json.dumps(value, ensure_ascii=False).encode('utf-8')


def calibration(matrix=None):
    matrix = np.eye(3) if matrix is None else np.asarray(matrix)
    source = np.array(MARKER_POINTS)
    transformed = np.column_stack((source, np.ones(4))) @ matrix.T
    output = transformed[:, :2] / transformed[:, 2, None]
    return {'schema': 'gemini_projector_calibration', 'version': 1, 'coords_top_left': True,
            'camera_size': [100, 80], 'projector_size': [100, 80],
            'method': 'manual_four_point_planar',
            'homography_camera_to_projector': matrix.tolist(),
            'source_points_uv': source.tolist(), 'projector_points_uv': output.tolist()}


class ProjectionReceiverTests(unittest.TestCase):
    def state(self, data=None, now=10.):
        state = PacketState(timeout_s=2)
        self.assertTrue(state.accept(encode(packet() if data is None else data), now=now), state.last_error)
        return state

    def test_unicode_ownership_and_no_invented_measurements(self):
        source = packet()
        source['target']['candidates']['C'].update(point_m=None, normal=None,
            depth_valid=False, surface_valid=False, normal_valid=False)
        state = self.state(source)
        result = state.packet
        self.assertEqual(result['target']['label'], '텀블러')
        self.assertIsNone(result['target']['candidates']['C']['point_m'])
        result['target']['contours'][0]['points'][0][0] = .99
        self.assertEqual(state.packet['target']['contours'][0]['points'][0][0], .1)
        self.assertTrue(state.visible(now=11.))

    def test_out_of_order_packets_do_not_refresh_timeout(self):
        state = self.state(packet(sequence=5))
        self.assertFalse(state.accept(encode(packet(sequence=4)), now=11.5))
        self.assertFalse(state.accept(encode(packet(sequence=5)), now=11.6))
        self.assertEqual(state.packet['sequence'], 5)
        self.assertFalse(state.visible(now=12.01))
        self.assertEqual(state.status_at(12.01), 'stale')

    def test_restart_session_retires_old_packets_and_null_target_clears(self):
        state = self.state(packet(sequence=9, session='old'))
        self.assertTrue(state.accept(encode(packet(session='new')), now=10.1))
        self.assertFalse(state.accept(encode(packet(sequence=10, session='old')), now=10.2))
        self.assertTrue(state.accept(encode(packet(sequence=1, session='new', target=False)), now=10.3))
        self.assertIsNone(state.current(10.3))
        self.assertEqual(state.status_at(10.3), 'no_target')
        self.assertFalse(render_frame(state, 100, 80, now=10.3)[..., :3].any())

    def test_malformed_nonfinite_oversized_and_invalid_geometry_rejected(self):
        state = PacketState()
        bad_packets = [b'not JSON', b'\xff', b'x' * 48001, b'{"x":NaN}']
        for key, value in [('schema', 'other'), ('version', True), ('sequence', -1),
                           ('sequence', True), ('sent_at_unix', float('nan'))]:
            bad = packet(); bad[key] = value; bad_packets.append(encode(bad))
        mutations = [
            lambda d: d['target']['contours'][0]['points'][0].__setitem__(0, 1.1),
            lambda d: d['target'].__setitem__('contours', [{'points': [[0., 0.], [.5, .5], [1., 1.]], 'hole': False}]),
            lambda d: d['target']['contours'][0].__setitem__('points', [[.1, .1]] * 513),
            lambda d: d['source'].__setitem__('held', 1),
            lambda d: d['target']['candidates']['C'].__setitem__('point_m', None),
            lambda d: d['target'].__setitem__('bbox_uv', [.9, .1, .1, .9]),
        ]
        for mutation in mutations:
            bad = packet(); mutation(bad); bad_packets.append(encode(bad))
        for bad in bad_packets:
            with self.subTest(raw=bad[:70]):
                self.assertFalse(state.accept(bad, now=10.))
                self.assertIsNone(state.packet)
        self.assertTrue(state.accept(encode(packet()), now=10.))

    def test_preview_preserves_holes_and_coordinates_have_top_left_origin(self):
        state = self.state()
        image = render_frame(state, 100, 80, now=10.)
        self.assertEqual(image.shape, (80, 100, 4))
        self.assertEqual(image.dtype, np.uint8)
        self.assertTrue((image[..., 3] == 255).all())
        self.assertTrue(image[20, 20, :3].any())
        self.assertFalse(image[40, 50, :3].any())
        self.assertFalse(image[0, 0, :3].any())
        data = packet(1)
        data['target']['contours'] = [{'points': [[.1, .1], [.4, .1], [.1, .4]], 'hole': False}]
        self.assertTrue(state.accept(encode(data), now=10.1))
        asymmetric = render_frame(state, 100, 80, now=10.1)
        self.assertTrue(asymmetric[12, 15, :3].any())
        self.assertFalse(asymmetric[65, 15, :3].any())

    def test_projector_mode_is_black_until_matching_calibration_exists(self):
        state = self.state()
        self.assertFalse(render_frame(state, 100, 80, preview=False, now=10.)[..., :3].any())
        self.assertEqual(state.render_status, 'uncalibrated_black')
        bad = calibration(); bad['camera_size'] = [200, 160]
        self.assertFalse(render_frame(state, 100, 80, calibration=bad, preview=False, now=10.)[..., :3].any())
        self.assertEqual(state.render_status, 'calibration_mismatch_black')
        good = render_frame(state, 100, 80, calibration=calibration(), preview=False, now=10.)
        self.assertTrue(good[20, 20, :3].any())
        self.assertEqual(state.render_status, 'calibrated_planar')

    def test_homography_moves_and_scales_contour_including_hole(self):
        state = self.state()
        mapping = calibration([[.5, 0, .25], [0, .5, .25], [0, 0, 1]])
        image = render_frame(state, 100, 80, calibration=mapping, preview=False, now=10.)
        self.assertFalse(image[20, 20, :3].any())
        self.assertTrue(image[30, 38, :3].any())
        self.assertFalse(image[40, 50, :3].any())
        self.assertFalse(image[60, 80, :3].any())

    def test_timeout_blacks_out_even_held_frame_and_heartbeat_renews(self):
        data = packet(); data['source']['held'] = True
        state = self.state(data)
        self.assertTrue(render_frame(state, 100, 80, now=11.9)[..., :3].any())
        self.assertFalse(render_frame(state, 100, 80, now=12.1)[..., :3].any())
        data['sequence'] = 1
        self.assertTrue(state.accept(encode(data), now=12.2))
        self.assertTrue(render_frame(state, 100, 80, now=12.3)[..., :3].any())

    def test_calibration_markers_render_without_sender(self):
        state = PacketState()
        image = render_frame(state, 100, 80, calibration_mode=True)
        self.assertEqual(state.render_status, 'calibration_pattern')
        for uv in MARKER_POINTS:
            x, y = np.rint(np.array(uv) * [99, 79]).astype(int)
            np.testing.assert_array_equal(image[y, x], [255, 255, 255, 255])
        self.assertFalse(image[40, 50, :3].any())

    def test_compact_marker_box_retains_color_order_and_default_positions(self):
        np.testing.assert_allclose(marker_points_from_box(), MARKER_POINTS)
        self.assertEqual(marker_points_from_box((.35, .65, .65, .85)),
                         [[.35, .65], [.65, .65], [.65, .85], [.35, .85]])
        # Every call returns independent data; changing it cannot move defaults.
        changed = marker_points_from_box()
        changed[0][0] = .99
        np.testing.assert_allclose(marker_points_from_box(), MARKER_POINTS)

    def test_invalid_marker_box_cannot_silently_move_calibration_correspondences(self):
        invalid = [[], (.1, .2, .8), (.1, .2, .8, 1.1),
                   (-.1, .2, .8, .9), (.8, .2, .1, .9),
                   (.1, .8, .9, .2), (.1, .2, .11, .9),
                   (.1, .2, .9, .21), (.1, float('nan'), .9, .8),
                   (.1, .2, float('inf'), .8), (True, .2, .9, .8)]
        for box in invalid:
            with self.subTest(box=box), self.assertRaises(ValueError):
                marker_points_from_box(box)

    def test_compact_marker_pattern_and_render_frame_use_the_same_centers(self):
        box = (.35, .65, .65, .85)
        expected = calibration_pattern(100, 80, marker_box=box)
        actual = render_frame(PacketState(), 100, 80, calibration_mode=True, marker_box=box)
        np.testing.assert_array_equal(actual, expected)
        for uv in marker_points_from_box(box):
            x, y = np.rint(np.asarray(uv) * [99, 79]).astype(int)
            np.testing.assert_array_equal(actual[y, x], [255, 255, 255, 255])
        for uv in MARKER_POINTS:
            x, y = np.rint(np.asarray(uv) * [99, 79]).astype(int)
            self.assertFalse(actual[y, x, :3].any())

    def test_calibration_validation_and_file_loading_reject_bad_mapping(self):
        good = calibration()
        checked = validate_calibration(good, [100, 80], [100, 80])
        checked['camera_size'][0] = 20
        self.assertEqual(good['camera_size'], [100, 80])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '보정.json'
            path.write_text(json.dumps(good), encoding='utf-8')
            self.assertEqual(load_calibration(path), good)
        mutations = [
            lambda d: d.__setitem__('coords_top_left', False),
            lambda d: d.__setitem__('homography_camera_to_projector', [[0.] * 3] * 3),
            lambda d: d['homography_camera_to_projector'][0].__setitem__(2, .5),
            lambda d: d.__setitem__('source_points_uv', [[.1, .1], [.2, .2], [.3, .3], [.4, .4]]),
        ]
        for mutation in mutations:
            bad = deepcopy(good); mutation(bad)
            with self.assertRaises(ValueError):
                validate_calibration(bad)

    def test_headless_preview_waits_through_unarmed_heartbeat_until_target(self):
        import projection_preview

        class Receiver:
            def __init__(self):
                self.messages = iter([encode(packet(target=False)), None,
                                      encode(packet(sequence=1)), None])
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def bind(self, address):
                pass
            def setblocking(self, value):
                pass
            def recvfrom(self, maximum):
                raw = next(self.messages, None)
                if raw is None:
                    raise BlockingIOError()
                return raw, ('127.0.0.1', 7000)

        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'preview.png'
            with patch('projection_preview.socket.socket', return_value=Receiver()), patch('projection_preview.time.sleep'):
                result = projection_preview.main(['--headless', '--width', '100', '--height', '80',
                                                  '--output', str(output), '--frames', '1'])
            self.assertEqual(result, 0)
            record = json.loads(output.with_suffix('.json').read_text(encoding='utf-8'))
            self.assertEqual(record['accepted_packets'], 2)
            self.assertEqual(record['render_status'], 'uncalibrated_preview')
            self.assertTrue(output.is_file())


class BoundaryContentTests(unittest.TestCase):
    def state(self, rings=None):
        data = packet()
        if rings is not None:
            data['target']['contours'] = rings
        state = PacketState()
        self.assertTrue(state.accept(encode(data), now=10.))
        return state

    def rectangle(self, left=.1, top=.1, right=.9, bottom=.9):
        return [{'points': [[left, top], [right, top], [right, bottom], [left, bottom]], 'hole': False}]

    def test_points_are_separate_stable_disks_and_do_not_fill_object(self):
        state = self.state(self.rectangle())
        a = render_frame(state, 100, 80, now=10., effect='points', point_radius=4, margin_px=3)
        b = render_frame(state, 100, 80, now=11., effect='points', point_radius=4, margin_px=3)
        np.testing.assert_array_equal(a, b)
        lit = a[..., :3].any(axis=2)
        self.assertGreater(lit.sum(), 100)
        self.assertLess(lit.sum(), 400)  # Five disks, not a filled silhouette.
        self.assertTrue((a[..., 3] == 255).all())
        self.assertFalse(lit[:11].any())
        self.assertFalse(lit[:, :13].any())
        self.assertTrue(np.any(np.all(a[..., :3] == [255, 255, 255], axis=2)))
        self.assertTrue(np.any(np.all(a[..., :3] == [70, 225, 255], axis=2)))

    def test_points_respect_holes_and_requested_margin(self):
        state = self.state()
        image = render_frame(state, 100, 80, now=10., effect='points', point_radius=3, margin_px=4)
        lit = image[..., :3].any(axis=2)
        self.assertTrue(lit.any())
        # Hole spans x40..59, y32..47 in the rasterized polygon; dark padding
        # must remain around it, not only at the dot center.
        self.assertFalse(lit[28:52, 36:64].any())
        self.assertFalse(lit[:12].any())
        self.assertFalse(lit[:, :14].any())

    def test_concave_contour_does_not_place_dots_in_missing_corner(self):
        rings = [{'points': [[.1, .1], [.9, .1], [.9, .4], [.4, .4], [.4, .9], [.1, .9]], 'hole': False}]
        image = render_frame(self.state(rings), 100, 80, now=10., effect='points', point_radius=3, margin_px=2)
        self.assertTrue(image[..., :3].any())
        self.assertFalse(image[32:, 40:, :3].any())

    def test_tiny_or_fully_holed_masks_stay_black_instead_of_spilling(self):
        for rings in (self.rectangle(.4, .4, .48, .48),
                      self.rectangle() + [{'points': self.rectangle()[0]['points'], 'hole': True}]):
            state = self.state(rings)
            image = render_frame(state, 100, 80, now=10., effect='points', point_radius=8, margin_px=3)
            self.assertFalse(image[..., :3].any())
            self.assertEqual(state.render_status, 'points_no_room_black')

    def test_transformed_points_and_media_use_same_transformed_exterior_and_hole(self):
        mapping = calibration([[.5, 0, .25], [0, .5, .25], [0, 0, 1]])
        for effect in ('points', 'media'):
            image = render_frame(self.state(), 100, 80, mapping, preview=False, now=10.,
                                 effect=effect, point_radius=2, margin_px=1,
                                 content_frame=np.full((30, 40, 3), 255, np.uint8))
            with self.subTest(effect=effect):
                self.assertTrue(image[..., :3].any())
                self.assertFalse(image[:24, :, :3].any())
                self.assertFalse(image[:, :30, :3].any())
                self.assertFalse(image[36:44, 45:55, :3].any())
                self.assertFalse(image[56:, :, :3].any())

    def test_media_contains_aspect_ratio_and_letterboxes_without_stretch(self):
        state = self.state(self.rectangle(.1, .1, .9, .9))
        content = np.zeros((10, 40, 3), np.uint8)
        content[:, :20] = [255, 0, 0]
        content[:, 20:] = [0, 255, 0]
        image = render_frame(state, 100, 80, now=10., effect='media', content_frame=content, margin_px=0)
        # Target is 80 by 64. A 4:1 image is 80 by 20, vertically centered.
        self.assertFalse(image[:30, :, :3].any())
        self.assertFalse(image[50:, :, :3].any())
        np.testing.assert_array_equal(image[35, 25, :3], [255, 0, 0])
        np.testing.assert_array_equal(image[35, 75, :3], [0, 255, 0])

    def test_media_alpha_and_boundary_holes_compose_onto_black(self):
        content = np.full((80, 100, 4), 255, np.uint8)
        content[..., 3] = 128
        image = render_frame(self.state(), 100, 80, now=10., effect='media',
                             content_frame=content, margin_px=3)
        np.testing.assert_array_equal(image[20, 20], [128, 128, 128, 255])
        self.assertFalse(image[29:51, 37:63, :3].any())
        self.assertFalse(image[:, :13, :3].any())

    def test_new_content_never_revives_stale_unarmed_or_mismatched_target(self):
        for effect in ('points', 'media'):
            state = self.state()
            kwargs = dict(effect=effect, content_frame=np.full((30, 40, 3), 255, np.uint8))
            self.assertFalse(render_frame(state, 100, 80, now=13., **kwargs)[..., :3].any())
            bad = calibration(); bad['projector_size'] = [200, 160]
            self.assertFalse(render_frame(state, 100, 80, bad, preview=False, now=10., **kwargs)[..., :3].any())
            self.assertTrue(state.accept(encode(packet(sequence=1, target=False)), now=10.5))
            self.assertFalse(render_frame(state, 100, 80, now=10.5, **kwargs)[..., :3].any())

    def test_missing_or_invalid_content_does_not_leave_previous_media_frame(self):
        state = self.state(self.rectangle())
        good = np.full((30, 40, 3), 255, np.uint8)
        self.assertTrue(render_frame(state, 100, 80, now=10., effect='media', content_frame=good)[..., :3].any())
        for invalid in (None, np.ones((30, 40, 3)), np.ones((30, 40, 2), np.uint8)):
            image = render_frame(state, 100, 80, now=10., effect='media', content_frame=invalid)
            self.assertFalse(image[..., :3].any())


class MultiObjectRenderTests(unittest.TestCase):
    def target(self, object_id, left, right, top=.2, bottom=.8, content_id=None):
        target = deepcopy(packet()['target'])
        target.update(id=object_id, region='object', bbox_uv=[left, top, right, bottom],
                      center_uv=[(left+right)/2, (top+bottom)/2], candidates={},
                      contours=[{'points': [[left, top], [right, top], [right, bottom], [left, bottom]], 'hole': False}])
        if content_id is not None:
            target['content_id'] = content_id
        return target

    def scene(self, targets=None, sequence=0):
        data = packet(sequence)
        data.pop('target')
        data.update(version=2, targets=targets if targets is not None else
                    [self.target(1, .05, .3), self.target(2, .375, .625), self.target(3, .7, .95)])
        return data

    def state(self, data=None):
        state = PacketState()
        self.assertTrue(state.accept(encode(data or self.scene()), now=10.), state.last_error)
        return state

    def render(self, state, **kwargs):
        return render_frame(state, 100, 80, now=10., margin_px=0, **kwargs)

    def test_same_media_is_repeated_in_each_of_three_target_boxes(self):
        content = np.zeros((10, 20, 3), np.uint8)
        content[:, :10] = [220, 0, 0]
        content[:, 10:] = [0, 180, 0]
        image = self.render(self.state(), effect='media', content_frame=content)
        for left_sample, right_sample in ((10, 25), (42, 57), (75, 90)):
            np.testing.assert_array_equal(image[39, left_sample, :3], [220, 0, 0])
            np.testing.assert_array_equal(image[39, right_sample, :3], [0, 180, 0])
        self.assertFalse(image[:, 31:37, :3].any())
        self.assertFalse(image[:, 63:69, :3].any())
        self.assertFalse(image[:30, :, :3].any())  # Each portrait box letterboxes independently.

    def test_distinct_content_slots_and_legacy_default_are_independent(self):
        targets = [self.target(1, .05, .3, content_id='A'),
                   self.target(2, .375, .625, content_id='B'), self.target(3, .7, .95)]
        frames = {'A': np.full((10, 10, 3), [200, 0, 0], np.uint8),
                  'B': np.full((10, 10, 3), [0, 0, 180], np.uint8)}
        image = self.render(self.state(self.scene(targets)), effect='media', content_frames=frames,
                            content_frame=np.full((10, 10, 3), [0, 160, 0], np.uint8))
        for x, color in ((17, [200, 0, 0]), (50, [0, 0, 180]), (82, [0, 160, 0])):
            np.testing.assert_array_equal(image[39, x, :3], color)

    def test_missing_slot_blacks_only_that_object_without_default_fallback(self):
        targets = [self.target(1, .1, .4, content_id='A'), self.target(2, .6, .9, content_id='B')]
        state = self.state(self.scene(targets))
        default = np.full((10, 10, 3), 255, np.uint8)
        for frames in ({'B': default}, {'A': None, 'B': default}):
            image = self.render(state, effect='media', content_frame=default, content_frames=frames)
            self.assertFalse(image[:, :45, :3].any())
            self.assertTrue(image[:, 60:, :3].any())
            self.assertEqual(state.render_status, 'uncalibrated_preview')
            self.assertIn('content A', state.last_error)

    def test_each_objects_hole_and_margin_remain_dark(self):
        targets = [self.target(1, .05, .4, .1, .9), self.target(2, .6, .95, .1, .9)]
        for target, left, right in ((targets[0], .16, .29), (targets[1], .71, .84)):
            target['contours'].append({'points': [[left, .4], [right, .4], [right, .6], [left, .6]], 'hole': True})
        image = render_frame(self.state(self.scene(targets)), 100, 80, now=10., effect='media',
                             content_frame=np.full((40, 20, 3), 230, np.uint8), margin_px=2)
        self.assertTrue(image[20, 20, :3].any())
        self.assertTrue(image[20, 75, :3].any())
        self.assertFalse(image[30:50, 14:31, :3].any())
        self.assertFalse(image[30:50, 69:86, :3].any())
        self.assertFalse(image[:, 40:60, :3].any())

    def test_overlap_uses_max_without_brightness_gain_and_ignores_order(self):
        first, second = self.target(1, .1, .7, content_id='A'), self.target(2, .3, .9, content_id='B')
        frames = {'A': np.full((10, 10, 3), [90, 80, 40], np.uint8),
                  'B': np.full((10, 10, 3), [70, 100, 50], np.uint8)}
        forward = self.render(self.state(self.scene([first, second])), effect='media', content_frames=frames)
        reverse = self.render(self.state(self.scene([second, first])), effect='media', content_frames=frames)
        np.testing.assert_array_equal(forward, reverse)
        np.testing.assert_array_equal(forward[39, 50, :3], [90, 100, 50])

    def test_removal_replaces_scene_immediately_and_discards_only_removed_cache(self):
        targets = [self.target(1, .1, .4), self.target(2, .6, .9)]
        state = self.state(self.scene(targets))
        content = np.full((10, 10, 3), 190, np.uint8)
        self.render(state, effect='media', content_frame=content)
        kept_cache = state._target_render_states[2]._render_cache
        self.assertTrue(state.accept(encode(self.scene([targets[1]], sequence=1)), now=10.))
        self.assertEqual(set(state._target_render_states), {2})
        image = self.render(state, effect='media', content_frame=content)
        self.assertFalse(image[:, :45, :3].any())
        self.assertTrue(image[:, 60:, :3].any())
        self.assertIs(state._target_render_states[2]._render_cache, kept_cache)
        self.assertTrue(state.accept(encode(self.scene([], sequence=2)), now=10.))
        self.assertFalse(state._target_render_states)
        self.assertEqual(state.status_at(10.), 'no_target')
        self.assertFalse(self.render(state, effect='media', content_frame=content)[..., :3].any())

    def test_stale_and_wrong_global_calibration_black_out_every_object(self):
        state = self.state()
        content = np.full((10, 10, 3), 190, np.uint8)
        self.assertFalse(render_frame(state, 100, 80, now=13., effect='media', content_frame=content)[..., :3].any())
        bad = calibration(); bad['camera_size'] = [200, 160]
        self.assertFalse(render_frame(state, 100, 80, now=10., preview=False, calibration=bad,
                                     effect='media', content_frame=content)[..., :3].any())
        self.assertEqual(state.render_status, 'calibration_mismatch_black')

    def test_local_affine_support_constrains_all_objects(self):
        from projection_calibrate import fit_calibration
        mapping = fit_calibration([[10, 8], [40, 8], [40, 72], [10, 72]], [100, 80], [100, 80],
                                  projector_points_uv=[[10/99, 8/79], [40/99, 8/79], [40/99, 72/79], [10/99, 72/79]],
                                  local_affine=True)
        targets = [self.target(1, .15, .35), self.target(2, .6, .9)]
        image = render_frame(self.state(self.scene(targets)), 100, 80, now=10., calibration=mapping,
                             preview=False, effect='media', content_frame=np.full((10, 10, 3), 190, np.uint8), margin_px=0)
        self.assertTrue(image[:, 15:35, :3].any())
        self.assertFalse(image[:, 41:, :3].any())

    def test_v1_single_target_output_remains_identical_to_one_object_v2(self):
        legacy = packet()
        scene = self.scene([deepcopy(legacy['target'])])
        for effect in ('bands', 'points', 'media'):
            args = dict(effect=effect, content_frame=np.full((40, 50, 3), [40, 120, 200], np.uint8), point_radius=3)
            a = self.render(self.state(legacy), **args)
            b = self.render(self.state(scene), **args)
            np.testing.assert_array_equal(a, b)
        state = self.state(scene)
        self.render(state, effect='points', point_radius=3)
        legacy['sequence'] = 1
        self.assertTrue(state.accept(encode(legacy), now=10.))
        self.assertFalse(state._target_render_states)
        self.assertEqual(len(packet_targets(state.packet)), 1)

    def test_malformed_v2_and_bad_content_ids_are_rejected(self):
        bad = []
        for value in (None, {}, [None]):
            data = self.scene(); data['targets'] = value; bad.append(data)
        data = self.scene(); data.pop('targets'); bad.append(data)
        data = self.scene(); data['target'] = None; bad.append(data)
        data = self.scene(); data['targets'][1]['id'] = data['targets'][0]['id']; bad.append(data)
        for content_id in ('Z', 'a', None, '', 1, ['A'], 'C:/movie.mp4'):
            data = self.scene(); data['targets'][0]['content_id'] = content_id; bad.append(data)
        for data in bad:
            with self.subTest(data=data):
                state = PacketState()
                self.assertFalse(state.accept(encode(data), now=10.))
                self.assertIsNone(state.packet)

    def test_object_ring_per_target_and_scene_vertex_limits_are_enforced(self):
        targets = [self.target(i, .1, .9) for i in range(MAX_TARGETS)]
        self.assertTrue(PacketState().accept(encode(self.scene(targets)), now=10.))
        self.assertFalse(PacketState().accept(encode(self.scene(targets + [self.target(99, .1, .9)])), now=10.))
        target = self.target(1, .1, .9)
        target['contours'] = [deepcopy(target['contours'][0]) for _ in range(33)]
        self.assertFalse(PacketState().accept(encode(self.scene([target])), now=10.))
        target = self.target(1, .1, .9)
        target['contours'][0]['points'] *= MAX_VERTICES // 4
        self.assertTrue(PacketState().accept(encode(self.scene([target])), now=10.))
        target['contours'][0]['points'].append([.1, .2])
        self.assertFalse(PacketState().accept(encode(self.scene([target])), now=10.))
        targets = []
        for i in range(MAX_TOTAL_VERTICES // MAX_VERTICES):
            target = self.target(i, .1, .9)
            target['contours'][0]['points'] *= MAX_VERTICES // 4
            targets.append(target)
        raw = encode(self.scene(targets))
        self.assertLess(len(raw), MAX_PACKET_BYTES)
        self.assertTrue(PacketState().accept(raw, now=10.))
        raw = encode(self.scene(targets + [self.target(99, .1, .9)]))
        self.assertLess(len(raw), MAX_PACKET_BYTES)
        state = PacketState()
        self.assertFalse(state.accept(raw, now=10.))
        self.assertIn('total', state.last_error)
        data = self.scene(); data['reason'] = 'x' * MAX_PACKET_BYTES
        self.assertFalse(PacketState().accept(encode(data), now=10.))


if __name__ == '__main__':
    unittest.main()
