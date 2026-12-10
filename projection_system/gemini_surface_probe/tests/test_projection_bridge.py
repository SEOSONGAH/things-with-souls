"""Projection transport contract and explicit selected-object control."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import AutoAimUI, parse_args
from projection_bridge import ProjectionPublisher, build_packet, encode_packet
from projection_render import PacketState, render_frame
from test_rgbd_app import Detector, plane_frame


class FakeSocket:
    def __init__(self):
        self.messages = []
        self.fail = False
        self.closed = False

    def setblocking(self, value):
        self.blocking = value

    def sendto(self, data, address):
        if self.fail:
            raise OSError('simulated UDP failure')
        self.messages.append((data, address))
        return len(data)

    def close(self):
        self.closed = True


class ProjectionBridgeTests(unittest.TestCase):
    def make_ui(self):
        ui = AutoAimUI(parse_args(['--no-refine']), Detector())
        ui.analyze(plane_frame())
        return ui

    def make_publisher(self, ui):
        sock = FakeSocket()
        moment = [100.]
        pub = ProjectionPublisher(sock=sock, clock=lambda: moment[0])
        ui.projection = pub
        self.addCleanup(pub.close)
        return pub, sock, moment

    def test_default_off_and_explicit_arm_accepts_real_protocol(self):
        ui = self.make_ui()
        pub, sock, _ = self.make_publisher(ui)
        pub.publish(ui)
        self.assertIsNone(json.loads(sock.messages[-1][0])['target'])
        ui.handle_key(ord('p'))
        packet = json.loads(sock.messages[-1][0])
        self.assertEqual(packet['target']['id'], ui.selected_id)
        self.assertEqual(sock.messages[-1][1], ('127.0.0.1', 7000))
        state = PacketState()
        self.assertTrue(state.accept(sock.messages[-1][0]), state.last_error)
        self.assertTrue(np.any(render_frame(state, width=160, height=120)[..., :3]))
        ui.handle_key(ord('p'))
        self.assertTrue(state.accept(sock.messages[-1][0]))
        self.assertFalse(np.any(render_frame(state, width=160, height=120)[..., :3]))

    def test_pixels_normalized_with_top_left_origin_and_exact_measurements(self):
        ui = self.make_ui()
        packet = build_packet(ui, session_id='test', sequence=0, object_id=ui.selected_id)
        item = packet['target']
        for name, candidate in item['candidates'].items():
            np.testing.assert_allclose(candidate['uv'], np.asarray(ui.target.candidates[name]) / [159, 119], atol=1e-7)
            self.assertEqual(candidate['point_m'], ui.depth_estimates[ui.selected_id][name].point_m.tolist())
        state = PacketState()
        self.assertTrue(state.accept(encode_packet(packet)), state.last_error)
        self.assertLess(len(encode_packet(packet)), 48000)

    def test_holes_survive_contour_transmission_and_rendering(self):
        ui = self.make_ui()
        ui.target.mask[30:40, 60:70] = 0
        packet = build_packet(ui, session_id='test', sequence=0, object_id=ui.selected_id)
        self.assertTrue(any(ring['hole'] for ring in packet['target']['contours']))
        state = PacketState()
        self.assertTrue(state.accept(encode_packet(packet)), state.last_error)
        frame = render_frame(state, width=160, height=120)
        self.assertFalse(np.any(frame[35, 65, :3]))
        self.assertTrue(np.any(frame[70, 65, :3]))

    def test_loss_or_invalid_target_clears_without_substituting_default(self):
        ui = self.make_ui()
        target_id = ui.selected_id
        ui.selected_id = 999
        packet = build_packet(ui, session_id='test', sequence=0, object_id=target_id)
        self.assertEqual(packet['target']['id'], target_id)
        ui.objects = []
        packet = build_packet(ui, session_id='test', sequence=1, object_id=target_id)
        self.assertIsNone(packet['target'])
        self.assertEqual(packet['reason'], 'armed_object_lost')
        ui = self.make_ui()
        ui.target.valid = False
        self.assertIsNone(build_packet(ui, session_id='test', sequence=2, object_id=ui.selected_id)['target'])

    def test_held_frame_heartbeat_is_explicit_but_stale_live_input_clears(self):
        ui = self.make_ui()
        pub, sock, moment = self.make_publisher(ui)
        ui.frozen = True
        ui.handle_key(ord('p'))
        first = deepcopy(json.loads(sock.messages[-1][0]))
        self.assertFalse(pub.publish(ui))
        moment[0] += .3
        self.assertTrue(pub.publish(ui))
        latest = json.loads(sock.messages[-1][0])
        self.assertTrue(latest['source']['held'])
        self.assertEqual(first['target'], latest['target'])
        self.assertGreater(latest['sequence'], first['sequence'])
        pub.publish(ui, source_stale=True, force=True)
        self.assertIsNone(json.loads(sock.messages[-1][0])['target'])

    def test_failed_send_retries_same_sequence_and_quit_clears(self):
        ui = self.make_ui()
        pub, sock, moment = self.make_publisher(ui)
        pub.toggle(ui.selected_id)
        sock.fail = True
        self.assertFalse(pub.publish(ui))
        self.assertEqual(pub.sequence, 0)
        self.assertTrue(pub.last_error)
        sock.fail = False
        moment[0] += 1
        self.assertTrue(pub.publish(ui))
        self.assertEqual(pub.sequence, 1)
        pub.close(ui)
        self.assertTrue(sock.closed)
        self.assertIsNone(json.loads(sock.messages[-1][0])['target'])
        self.assertEqual(json.loads(sock.messages[-1][0])['sequence'], 1)

    def test_degenerate_ring_fails_closed_instead_of_dropping_hole(self):
        ui = self.make_ui()
        ui.target.mask[:] = 0
        ui.target.mask[60, 79] = 255
        packet = build_packet(ui, session_id='test', sequence=0, object_id=ui.selected_id)
        self.assertIsNone(packet['target'])
        self.assertEqual(packet['reason'], 'degenerate_outline_ring')

    def test_projection_key_does_not_change_geometry_or_experiment(self):
        ui = self.make_ui()
        pub, _, _ = self.make_publisher(ui)
        before = {k: v.to_dict() for k, v in ui.depth_estimates[ui.selected_id].items()}
        row, inset = ui.row_fraction, ui.inset
        ui.handle_key(ord('p'))
        self.assertEqual(before, {k: v.to_dict() for k, v in ui.depth_estimates[ui.selected_id].items()})
        self.assertEqual((row, inset), (ui.row_fraction, ui.inset))
        self.assertEqual(ui.render().dtype, np.uint8)
        self.assertIsNone(ui.experiment)

    def test_cli_keeps_bridge_opt_in_and_validates_limits(self):
        self.assertFalse(parse_args([]).td)
        self.assertTrue(parse_args(['--td']).td)
        for argv in (['--td-port', '0'], ['--td-port', '65536'], ['--td-rate', 'nan'], ['--td-rate', '0']):
            with self.assertRaises(SystemExit):
                parse_args(argv)


if __name__ == '__main__':
    unittest.main()
