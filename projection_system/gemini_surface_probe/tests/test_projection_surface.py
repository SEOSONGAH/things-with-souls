"""Artwork warp and expanding light preserve the independent object boundary."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from projection_render import (PacketState, render_frame, projected_target_mask, _inset_mask)
from projection_surface import (default_surface_settings, validate_surface_settings,
                                surface_source, render_surface)
from test_projection_render import packet, encode, calibration


def full_spec(**changes):
    spec = dict(quad_uv=[[0., 0.], [1., 0.], [1., 1.], [0., 1.]],
                center_uv=[.5, .5], aspect=1., mode='grid', duration_s=2.,
                brightness=1., softness=.1, started_at=10., enabled=True)
    spec.update(changes)
    return spec


class SurfaceSettingsTests(unittest.TestCase):
    def test_brightness_preserves_float32_rounding_at_every_channel_value(self):
        source = np.arange(512 * 512 * 3, dtype=np.uint8).reshape(512, 512, 3)
        for brightness in (0., .35, .5, .7, 1.):
            with self.subTest(brightness=brightness):
                actual = surface_source(full_spec(mode='media', brightness=brightness),
                                        now=10., content_frame=source)
                expected = np.rint(source.astype(np.float32) * brightness).astype(np.uint8)
                np.testing.assert_array_equal(actual, expected)

    def test_default_origin_is_inside_body_and_outside_handle_hole(self):
        mask = np.zeros((100, 160), bool)
        mask[10:90, 60:130] = True
        mask[25:70, 25:65] = True
        mask[32:61, 32:60] = False
        spec = default_surface_settings(mask, now=123.)
        self.assertEqual(spec['mode'], 'grid')
        q = np.array(spec['quad_uv']) * [159, 99]
        c = q[0] + np.array(spec['center_uv']) * (q[2] - q[0])
        self.assertTrue(mask[round(c[1]), round(c[0])])
        self.assertGreater(c[0], 60, 'The body, rather than the handle, should be the initial center.')
        self.assertEqual(spec['started_at'], 123.)

    def test_folded_reversed_nonfinite_and_invalid_parameters_are_rejected(self):
        invalid = [
            {'quad_uv': [[.1, .1], [.9, .9], [.9, .1], [.1, .9]]},
            {'quad_uv': list(reversed(full_spec()['quad_uv']))},
            {'quad_uv': [[.1, .1]] * 4},
            {'quad_uv': [[-.1, 0], [1, 0], [1, 1], [0, 1]]},
            {'quad_uv': [[0, 0], [1, 0], [float('nan'), 1], [0, 1]]},
            {'aspect': float('inf')}, {'aspect': 0}, {'duration_s': 0},
            {'softness': -.1}, {'brightness': 2}, {'enabled': 1},
            {'center_uv': [1.1, .5]}, {'started_at': float('nan')}, {'mode': 'unknown'},
        ]
        for change in invalid:
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    validate_surface_settings(full_spec(**change))

    def test_grid_circle_has_equal_axes_in_wide_canonical_surface(self):
        source = surface_source(full_spec(aspect=2.), now=10.)
        y, x = np.nonzero(np.all(source > 220, axis=2))
        self.assertLess(abs((x.max() - x.min()) - (y.max() - y.min())), 3)
        self.assertEqual(source.shape, (256, 512, 3))

    def test_ripple_expands_from_selected_center_and_fades_before_repeat(self):
        spec = full_spec(mode='ripple', center_uv=[.25, .5])
        start = surface_source(spec, now=10.)
        early = surface_source(spec, now=10.25)
        later = surface_source(spec, now=11.1)
        end = surface_source(spec, now=11.99)
        self.assertFalse(start.any())
        self.assertGreater(np.count_nonzero(later[..., 2]), np.count_nonzero(early[..., 2]) * 2)
        y, x = np.nonzero(early[..., 2] > 100)
        self.assertAlmostEqual(x.mean() / 511, .25, delta=.015)
        self.assertAlmostEqual(y.mean() / 511, .5, delta=.015)
        self.assertLess(int(end.max()), 15)
        np.testing.assert_array_equal(early, surface_source(spec, now=12.25))


class SurfaceRendererTests(unittest.TestCase):
    def state(self, data=None):
        state = PacketState()
        self.assertTrue(state.accept(encode(packet() if data is None else data), now=10.))
        return state

    def test_warp_is_applied_to_texture_with_known_trapezoid_center(self):
        data = packet()
        data['target']['contours'] = data['target']['contours'][:1]
        spec = full_spec(quad_uv=[[.2, .2], [.8, .2], [.7, .8], [.3, .8]])
        image = render_frame(self.state(data), 100, 80, now=10., effect='grid', margin_px=0,
                             surface_settings={3: spec})
        cyan = (image[..., 0] < 150) & (image[..., 1] > 170) & (image[..., 2] > 190)
        y, x = np.nonzero(cyan)
        self.assertGreater(len(x), 2)
        # A canonical center maps to (.5,.56) in this known projective trapezoid.
        self.assertAlmostEqual(x.mean(), .5 * 99, delta=2.)
        self.assertAlmostEqual(y.mean(), .56 * 79, delta=2.)

    def test_large_quad_never_changes_final_boundary_holes_or_margin(self):
        data = packet()
        expected = _inset_mask(projected_target_mask(data, data['target'], 100, 80, preview=True), 3)
        for mode in ('media', 'grid', 'ripple'):
            with self.subTest(mode=mode):
                image = render_frame(self.state(data), 100, 80, now=11., effect=mode, margin_px=3,
                                     content_frame=np.full((64, 64, 3), 255, np.uint8),
                                     surface_settings={3: full_spec(mode=mode)})
                self.assertFalse(image[..., :3][~expected].any())
                self.assertTrue(image[..., :3][expected].any())

    def test_clipping_and_editor_mask_share_camera_to_projector_transform(self):
        data = packet()
        mapping = calibration([[.5, 0, .25], [0, .5, .25], [0, 0, 1]])
        mask = projected_target_mask(data, data['target'], 100, 80, mapping)
        image = render_frame(self.state(data), 100, 80, calibration=mapping, preview=False, now=10.,
                             effect='media', content_frame=np.full((12, 12, 3), 255, np.uint8),
                             surface_settings={3: full_spec(mode='media')}, margin_px=0)
        np.testing.assert_array_equal(np.any(image[..., :3], axis=2), mask)
        self.assertFalse(mask[20, 20])
        self.assertTrue(mask[30, 38])
        self.assertFalse(mask[40, 50])

    def test_manual_surface_still_respects_local_calibration_support(self):
        from projection_calibrate import fit_calibration
        data = packet()
        mapping = fit_calibration([[10, 8], [40, 8], [40, 72], [10, 72]], [100, 80], [100, 80],
                                  projector_points_uv=[[10/99, 8/79], [40/99, 8/79], [40/99, 72/79], [10/99, 72/79]],
                                  local_affine=True)
        image = render_frame(self.state(data), 100, 80, calibration=mapping, preview=False, now=11.,
                             effect='ripple', surface_settings={3: full_spec(mode='ripple')})
        self.assertTrue(image[:, 15:35, :3].any())
        self.assertFalse(image[:, 41:, :3].any())

    def test_disabled_invalid_and_stale_surface_are_black(self):
        for spec in (full_spec(enabled=False), full_spec(quad_uv=[[.5, .5]] * 4), None):
            with self.subTest(spec=spec):
                state = self.state()
                image = render_frame(state, 100, 80, now=10., effect='grid', surface_settings={3: spec})
                self.assertFalse(image[..., :3].any())
                self.assertIn(state.render_status, ('surface_disabled_black', 'invalid_surface_black'))
        state = self.state()
        self.assertFalse(render_frame(state, 100, 80, now=12.1, effect='grid',
                                     surface_settings={3: full_spec()})[..., :3].any())
        self.assertEqual(state.render_status, 'stale')

    def test_invalid_one_object_does_not_suppress_other_or_retain_removed_object(self):
        data = packet()
        first = deepcopy(data['target'])
        second = deepcopy(first)
        first['contours'] = [{'points': [[.05, .1], [.45, .1], [.45, .9], [.05, .9]], 'hole': False}]
        second['id'] = 8
        second['contours'] = [{'points': [[.55, .1], [.95, .1], [.95, .9], [.55, .9]], 'hole': False}]
        data.pop('target')
        data.update(version=2, targets=[first, second])
        state = self.state(data)
        settings = {3: full_spec(quad_uv=[[.5, .5]] * 4), 8: full_spec(mode='media')}
        image = render_frame(state, 100, 80, now=10., effect='media', surface_settings=settings,
                             content_frame=np.full((10, 10, 3), 200, np.uint8))
        self.assertFalse(image[:, :50, :3].any())
        self.assertTrue(image[:, 55:95, :3].any())
        self.assertIn('Object 3', state.last_error)
        data.update(sequence=1, targets=[])
        self.assertTrue(state.accept(encode(data), now=10.1))
        self.assertFalse(render_frame(state, 100, 80, now=10.1, effect='grid',
                                     surface_settings=settings)[..., :3].any())

    def test_media_alpha_composited_before_warp_and_missing_source_black(self):
        spec = full_spec(mode='media')
        content = np.full((20, 20, 4), 255, np.uint8)
        content[:, 10:, 3] = 0
        image = render_surface(spec, np.ones((80, 100), bool), output_size=(100, 80),
                               now=10., content_frame=content)
        self.assertGreater(image[40, 20, 0], 240)
        self.assertFalse(image[40, 80].any())
        state = self.state()
        missing = render_frame(state, 100, 80, now=10., effect='grid', surface_settings={3: spec})
        self.assertFalse(missing[..., :3].any())
        self.assertEqual(state.render_status, 'missing_content_black')

    def test_default_grid_and_ripple_work_without_manual_spec(self):
        state = self.state()
        self.assertTrue(render_frame(state, 100, 80, now=10., effect='grid')[..., :3].any())
        self.assertTrue(render_frame(state, 100, 80, now=11., effect='ripple')[..., :3].any())


if __name__ == '__main__':
    unittest.main()
