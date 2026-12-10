"""Per-object planar placement keeps artwork, silhouette, holes and face in sync."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from projection_plane import plane_homography, validate_plane
from projection_render import PacketState, projected_target_mask, render_frame
from test_projection_render import calibration, encode, packet
from test_projection_surface import full_spec


def uv(points, size=(100, 80)):
    return (np.asarray(points, dtype=float) / [size[0] - 1, size[1] - 1]).tolist()


def rectangle(left, top, right, bottom):
    return uv([[left, top], [right, top], [right, bottom], [left, bottom]])


def face(camera=None, projector=None):
    return {'camera_quad_uv': rectangle(10.5, 10.5, 40.5, 60.5) if camera is None else camera,
            'projector_quad_uv': rectangle(50.5, 15.5, 80.5, 65.5) if projector is None else projector,
            'camera_size': [100, 80], 'projector_size': [100, 80]}


def scene():
    data = packet()
    data['target']['contours'] = [
        {'points': rectangle(5.5, 5.5, 35.5, 70.5), 'hole': False},
        {'points': rectangle(20.5, 30.5, 25.5, 40.5), 'hole': True},
    ]
    data['target']['bbox_uv'] = [5 / 99, 5 / 79, 35 / 99, 70 / 79]
    data['target']['center_uv'] = [20 / 99, 20 / 79]
    return data


def plane_spec(plane, **changes):
    spec = full_spec(mode='media', quad_uv=deepcopy(plane['projector_quad_uv']), plane=deepcopy(plane))
    spec.update(changes)
    return spec


class ProjectionPlaneTests(unittest.TestCase):
    def state(self, data=None):
        result = PacketState()
        self.assertTrue(result.accept(encode(scene() if data is None else data), now=10.), result.last_error)
        return result

    def render(self, state=None, spec=None, mapping=None, **kwargs):
        return render_frame(self.state() if state is None else state, 100, 80,
                            calibration=calibration() if mapping is None else mapping,
                            preview=False, now=10.5, effect='media', margin_px=0,
                            content_frame=np.full((32, 32, 3), 220, np.uint8),
                            surface_settings={3: plane_spec(face()) if spec is None else spec}, **kwargs)

    def expected_translation_mask(self):
        # Boundaries sit between pixel centers to avoid ambiguous edge ownership.
        # Source x=5.5..35.5 is clipped to face x=10.5..40.5, y=10.5..60.5.
        # The independent face correspondence then translates it by (+40,+5).
        expected = np.zeros((80, 100), bool)
        expected[16:66, 51:76] = True
        expected[36:46, 61:66] = False
        return expected

    def test_homography_maps_all_four_correspondences_with_perspective(self):
        plane = face(projector=[[.35, .2], [.85, .1], [.7, .9], [.4, .8]])
        matrix = plane_homography(plane, [100, 80], [100, 80])
        mapped = cv2.perspectiveTransform(np.float64([plane['camera_quad_uv']]), matrix)[0]
        np.testing.assert_allclose(mapped, plane['projector_quad_uv'], atol=1e-6)
        copied = validate_plane(plane)
        copied['camera_quad_uv'][0][0] = .99
        self.assertNotEqual(plane['camera_quad_uv'][0][0], .99)

    def test_target_plane_overrides_different_global_mapping_for_both_mask_and_media(self):
        spec = plane_spec(face())
        data = scene()
        expected = self.expected_translation_mask()
        previous = None
        for mapping in (calibration(), calibration([[.4, 0, .05], [0, .4, .05], [0, 0, 1]])):
            with self.subTest(mapping=mapping['homography_camera_to_projector']):
                mask = projected_target_mask(data, data['target'], 100, 80, mapping, surface_spec=spec)
                image = self.render(spec=spec, mapping=mapping)
                np.testing.assert_array_equal(mask, expected)
                np.testing.assert_array_equal(image[..., :3].any(axis=2), expected)
                if previous is not None:
                    np.testing.assert_array_equal(image, previous)
                previous = image
        self.assertFalse(previous[20, 20, :3].any(), 'Old camera position must not remain lit.')
        self.assertTrue(previous[20, 55, :3].any(), 'Artwork must move together with the silhouette.')

    def test_original_contour_hole_and_selected_face_all_clip_final_output(self):
        expected = self.expected_translation_mask()
        for mode in ('media', 'grid', 'ripple', 'markers'):
            with self.subTest(mode=mode):
                image = self.render(spec=plane_spec(face(), mode=mode))
                self.assertTrue(image[..., :3].any())
                self.assertFalse(image[..., :3][~expected].any())
                self.assertFalse(image[36:46, 61:66, :3].any(), 'Transformed hole must stay black.')
                self.assertFalse(image[16:66, 76:81, :3].any(), 'Face outside the object is not a surface.')
                self.assertFalse(image[10:16, 50:76, :3].any(), 'Object outside the selected face stays black.')
                self.assertFalse(image[66:75, 50:76, :3].any(), 'Rear/other faces must not inherit local mapping.')

    def test_inward_margin_is_applied_after_face_mapping(self):
        data = scene()
        spec = plane_spec(face())
        state = self.state(data)
        image = render_frame(state, 100, 80, calibration=calibration(), preview=False,
                             now=10.5, effect='media', margin_px=3,
                             content_frame=np.full((32, 32, 3), 220, np.uint8), surface_settings={3: spec})
        self.assertTrue(image[25, 55, :3].any())
        self.assertFalse(image[:, 50:53, :3].any())
        self.assertFalse(image[15:18, :, :3].any())
        self.assertFalse(image[35:45, 58:68, :3].any(), 'Hole boundary must also receive an inward margin.')
        self.assertFalse(image[..., :3][~self.expected_translation_mask()].any())

    def test_two_objects_use_independent_planes_and_content_with_no_shared_cache(self):
        data = scene()
        first = deepcopy(data.pop('target'))
        first['content_id'] = 'A'
        second = deepcopy(first)
        second.update(id=8, content_id='B', contours=[{'points': rectangle(65, 10, 95, 70), 'hole': False}],
                      bbox_uv=[65 / 99, 10 / 79, 95 / 99, 70 / 79], center_uv=[80 / 99, 50 / 79])
        data.update(version=2, targets=[first, second])
        state = self.state(data)
        planes = {3: face(camera=rectangle(5, 10, 35, 70), projector=rectangle(10, 10, 30, 60)),
                  8: face(camera=rectangle(65, 10, 95, 70), projector=rectangle(70, 20, 90, 70))}
        settings = {key: plane_spec(value) for key, value in planes.items()}
        frames = {'A': np.full((20, 20, 3), (230, 0, 0), np.uint8),
                  'B': np.full((20, 20, 3), (0, 0, 230), np.uint8)}

        def draw():
            return render_frame(state, 100, 80, calibration=calibration(), preview=False, now=10.5,
                                effect='media', margin_px=0, content_frames=frames, surface_settings=settings)

        image = draw()
        np.testing.assert_array_equal(image[20, 15, :3], (230, 0, 0))
        np.testing.assert_array_equal(image[50, 85, :3], (0, 0, 230))
        masks = [projected_target_mask(data, item, 100, 80, calibration(), surface_spec=settings[item['id']])
                 for item in data['targets']]
        self.assertFalse(image[..., :3][~(masks[0] | masks[1])].any())
        moved = deepcopy(planes[3])
        moved['projector_quad_uv'] = rectangle(40, 10, 60, 60)
        settings[3] = plane_spec(moved)
        after = draw()
        self.assertFalse(after[:, 10:31, :3].any())
        self.assertTrue(after[20, 45, 0])
        np.testing.assert_array_equal(after[..., 2], image[..., 2], 'Moving the plant must not alter clock pixels.')

    def test_changing_only_plane_refreshes_mask_bounds_and_effect_cache(self):
        state = self.state()
        # Fixed full-screen artwork isolates the plane/cache change itself.
        spec = full_spec(mode='media', plane=face())
        before = self.render(state=state, spec=spec)
        spec['plane']['projector_quad_uv'] = rectangle(60.5, 15.5, 90.5, 65.5)
        after = self.render(state=state, spec=spec)
        expected = np.zeros((80, 100), bool)
        expected[:, 10:] = self.expected_translation_mask()[:, :-10]
        np.testing.assert_array_equal(after[..., :3].any(axis=2), expected)
        self.assertFalse(after[:, 50:60, :3].any())
        self.assertFalse(np.array_equal(before, after))
        np.testing.assert_array_equal(after, self.render(spec=spec), 'Reused state must match a fresh renderer.')

    def test_bad_resolution_and_nonconvex_planes_fail_black_without_retaining_old_image(self):
        cases = []
        for field, value in (
            ('camera_size', [101, 80]), ('projector_size', [200, 160]),
            ('camera_quad_uv', [[.1, .1], [.8, .8], [.8, .1], [.1, .8]]),
            ('projector_quad_uv', [[.2, .2]] * 4),
            ('projector_quad_uv', [[.1, .1], [.9, .1], [.4, .4], [.1, .9]]),
            ('camera_quad_uv', [[-.1, 0], [.4, 0], [.4, .8], [0, .8]]),
        ):
            invalid = face()
            invalid[field] = value
            cases.append((field, invalid))
        for field, invalid in cases:
            with self.subTest(field=field, plane=invalid):
                state = self.state()
                self.assertTrue(self.render(state=state)[..., :3].any())
                spec = full_spec(mode='media', plane=invalid)
                image = self.render(state=state, spec=spec)
                self.assertFalse(image[..., :3].any())
                self.assertEqual(state.render_status, 'invalid_surface_black')
                with self.assertRaises(ValueError):
                    projected_target_mask(scene(), scene()['target'], 100, 80, calibration(), surface_spec=spec)

    def test_invalid_plane_for_one_object_does_not_black_out_another_valid_plane(self):
        data = scene()
        first = deepcopy(data.pop('target'))
        second = deepcopy(first)
        second['id'] = 8
        data.update(version=2, targets=[first, second])
        good = face()
        bad = deepcopy(good)
        bad['projector_size'] = [640, 480]
        state = self.state(data)
        image = render_frame(state, 100, 80, calibration=calibration(), preview=False, now=10.5,
                             effect='media', margin_px=0,
                             content_frame=np.full((32, 32, 3), 220, np.uint8),
                             surface_settings={3: plane_spec(bad), 8: plane_spec(good)})
        np.testing.assert_array_equal(image[..., :3].any(axis=2), self.expected_translation_mask())
        self.assertIn('Object 3', state.last_error)

    def test_camera_resolution_change_cannot_reuse_a_cached_plane_from_old_resolution(self):
        for version in (1, 2):
            with self.subTest(version=version):
                data = scene()
                if version == 2:
                    data.update(version=2, targets=[data.pop('target')])
                state = self.state(data)
                self.assertTrue(self.render(state=state)[..., :3].any())
                data['source'].update(width=200, height=160)
                data['sequence'] = 1
                self.assertTrue(state.accept(encode(data), now=10.1), state.last_error)
                changed_mapping = calibration()
                changed_mapping['camera_size'] = [200, 160]
                image = self.render(state=state, mapping=changed_mapping)
                self.assertFalse(image[..., :3].any(),
                                 'A matching new global calibration cannot validate an old object plane.')
                self.assertEqual(state.render_status, 'invalid_surface_black')

    def test_removing_plane_restores_legacy_global_homography(self):
        state = self.state()
        mapping = calibration([[.5, 0, .25], [0, .5, .25], [0, 0, 1]])
        with_plane = self.render(state=state, mapping=mapping)
        legacy = self.render(state=state, spec=full_spec(mode='media'), mapping=mapping)
        expected = np.zeros((80, 100), bool)
        expected[23:55, 28:43] = True
        expected[35:40, 35:38] = False
        np.testing.assert_array_equal(legacy[..., :3].any(axis=2), expected)
        self.assertFalse(np.array_equal(with_plane, legacy))
        np.testing.assert_array_equal(legacy, self.render(spec=full_spec(mode='media'), mapping=mapping))

    def test_preview_keeps_camera_space_and_does_not_apply_projector_plane(self):
        data = scene()
        baseline = projected_target_mask(data, data['target'], 100, 80, preview=True)
        preview = projected_target_mask(data, data['target'], 100, 80, preview=True, surface_spec=plane_spec(face()))
        np.testing.assert_array_equal(preview, baseline)
        self.assertTrue(preview[20, 20])
        self.assertFalse(preview[20, 55])


if __name__ == '__main__':
    unittest.main()
