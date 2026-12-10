"""Explicitly selected object contours over bounded, local UDP JSON.

No image stream, remote connection, or projector calibration is implied here.
P arms one or more short-term IDs. Loss removes that target from the next scene;
no unselected detection is substituted. v1 single-target packets remain supported.
"""
from __future__ import annotations

import json
import math
import socket
import time
import uuid

import cv2
import numpy as np

from rgbd_io import has_depth

MAX_PACKET_BYTES = 48000
MAX_VERTICES = 512
MAX_RINGS = 32
MAX_TARGETS = 8
MAX_TOTAL_VERTICES = 2048


def _contours(mask):
    contours, hierarchy = cv2.findContours(mask.copy(), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if hierarchy is None or not contours:
        raise ValueError('empty_outline')
    if len(contours) > MAX_RINGS:
        raise ValueError('too_many_outline_rings')
    # Keep holes and all components. Never discard holes to meet a packet cap.
    for epsilon in (.5, .75, 1., 1.5, 2.):
        result = []
        for index, contour in enumerate(contours):
            approx = cv2.approxPolyDP(contour, epsilon, True).reshape(-1, 2)
            if len(approx) < 3:
                approx = contour.reshape(-1, 2)
            if len(approx) < 3:
                raise ValueError('degenerate_outline_ring')
            result.append((approx, bool(hierarchy[0, index, 3] >= 0)))
        if sum(len(points) for points, _ in result) <= MAX_VERTICES:
            return result
    raise ValueError('outline_exceeds_vertex_limit')


def validate_object_outline(mask, image_shape, *, validate_contours=False):
    """Validate a complete projection outline before costly RGB refinement.

    This is the same object-mask contract used by ``projection_region``. There
    is no object-size ceiling or semantic class filter: a complete large object
    is valid, while a clipped frame-spanning background cannot be projected.
    """
    if (not isinstance(mask, np.ndarray) or mask.dtype != np.uint8 or mask.ndim != 2
            or mask.shape != tuple(image_shape[:2]) or np.count_nonzero(mask) < 9):
        raise ValueError('invalid_object_outline')
    if np.any(mask[[0, -1], :]) or np.any(mask[:, [0, -1]]):
        raise ValueError('clipped_object_outline')
    if validate_contours:
        _contours(mask)
    return mask


def projection_region(ui, object_id, *, validate_outline=False):
    """Choose the observed object outline independently of acoustic aim points."""
    obj = next((item for item in ui.objects if item.track_id == object_id), None)
    if obj is None or ui.frame is None:
        raise ValueError('armed_object_lost')
    mode = getattr(ui.args, 'project_region', 'aim')
    target = ui.targets.get(object_id)
    if mode == 'object':
        mask = ui.refined_masks.get(object_id)
        region = 'object'
        validate_object_outline(mask, ui.frame.color_bgr.shape,
                                validate_contours=validate_outline)
    else:
        if target is None or not target.valid:
            raise ValueError('invalid_aim_region:' + (target.status if target else 'missing'))
        mask = target.mask
        region = 'body' if object_id in ui.body_regions else 'object'
        if (mask is None or mask.dtype != np.uint8 or mask.ndim != 2
                or mask.shape != ui.frame.color_bgr.shape[:2]):
            raise ValueError('invalid_object_outline')
        if validate_outline:
            _contours(mask)
    return mask, region


def build_packet(ui, *, session_id, sequence, object_id=None, source_stale=False, now=None):
    """Create a complete replace-state packet from one analyzed, owned frame."""
    frame = ui.frame
    h, w = frame.color_bgr.shape[:2] if frame is not None else (480, 640)
    packet = {
        'schema': 'gemini_td_projection', 'version': 1,
        'session_id': str(session_id), 'sequence': int(sequence),
        'sent_at_unix': time.time() if now is None else float(now),
        'source': {'width': int(w), 'height': int(h),
                   'frame_id': frame.metadata.get('color_frame_index') if frame is not None else None,
                   'held': bool(ui.frozen), 'static': bool(ui.static),
                   'depth_used': frame is not None and has_depth(frame)},
        'target': None, 'reason': 'not_armed',
    }
    if source_stale:
        packet['reason'] = 'source_stale'
        return packet
    if frame is None or object_id is None:
        return packet
    obj = next((obj for obj in ui.objects if obj.track_id == object_id), None)
    target = ui.targets.get(object_id)
    if obj is None:
        packet['reason'] = 'armed_object_lost'
        return packet
    try:
        mask, region = projection_region(ui, object_id)
        rings = _contours(mask)
    except ValueError as exc:
        packet['reason'] = str(exc)
        return packet
    scale = np.array([w - 1., h - 1.])
    contours = [{'points': np.round(points / scale, 7).tolist(), 'hole': hole}
                for points, hole in rings]
    ys, xs = np.nonzero(mask)
    bbox = np.array([xs.min(), ys.min(), xs.max(), ys.max()], dtype=float) / np.tile(scale, 2)
    center = np.array([xs.mean(), ys.mean()]) / scale
    candidates = {}
    for name, pixel in (target.candidates.items() if target is not None and target.valid else ()):
        measurement = ui.depth_estimates.get(object_id, {}).get(name)
        candidates[name] = {
            'uv': np.round(np.asarray(pixel) / scale, 7).tolist(),
            'point_m': None if measurement is None or measurement.point_m is None else measurement.point_m.tolist(),
            'normal': None if measurement is None or measurement.normal is None else measurement.normal.tolist(),
            'depth_valid': bool(measurement is not None and measurement.depth_valid),
            'surface_valid': bool(measurement is not None and measurement.surface_valid),
            'normal_valid': bool(measurement is not None and measurement.normal_valid),
        }
    packet.update(reason='held_snapshot' if ui.frozen or ui.static else 'live', target={
        'id': int(object_id), 'label': obj.detection.class_name,
        'confidence': float(obj.detection.confidence),
        'region': region,
        'contours': contours, 'bbox_uv': np.round(bbox, 7).tolist(),
        'center_uv': np.round(center, 7).tolist(), 'candidates': candidates,
    })
    return packet


def encode_packet(packet):
    data = json.dumps(packet, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    if len(data) > MAX_PACKET_BYTES:
        raise ValueError('Projection packet exceeds 48000 bytes.')
    return data


def build_multi_packet(ui, *, session_id, sequence, object_ids=(), source_stale=False, now=None):
    """Replace all selected targets together; never substitute an unselected ID."""
    packet = build_packet(ui, session_id=session_id, sequence=sequence,
                          source_stale=source_stale, now=now)
    packet.pop('target')
    packet.update(version=2, targets=[])
    ids = list(object_ids)
    if (len(ids) > MAX_TARGETS or any(type(value) is not int or value < 0 for value in ids)
            or len(set(ids)) != len(ids)):
        packet['reason'] = 'invalid_target_ids'
        return packet
    if source_stale or ui.frame is None or not ids:
        return packet
    excluded = []
    for object_id in sorted(ids):
        single = build_packet(ui, session_id=session_id, sequence=sequence,
                              object_id=object_id, now=now)
        if single['target'] is None:
            excluded.append(object_id)
            continue
        target = single['target']
        content_id = getattr(ui, 'media_assignments', {}).get(object_id)
        if content_id is not None:
            if content_id not in tuple('ABCDEFGH'):
                excluded.append(object_id)
                continue
            target['content_id'] = content_id
        packet['targets'].append(target)
    packet['reason'] = ('partial_targets' if excluded else
                        'held_snapshot' if ui.frozen or ui.static else 'live')
    if not packet['targets']:
        packet['reason'] = 'no_valid_selected_targets'
    if excluded:
        packet['excluded_ids'] = excluded
    total = sum(len(ring['points']) for target in packet['targets'] for ring in target['contours'])
    if total > MAX_TOTAL_VERTICES:
        packet.update(targets=[], reason='selection_exceeds_vertex_limit')
    try:
        encode_packet(packet)
    except ValueError:
        packet.update(targets=[], reason='selection_exceeds_packet_limit')
    return packet


class ProjectionPublisher:
    """One localhost publisher; the receiver replaces state on every heartbeat."""
    def __init__(self, port=7000, rate_hz=5., *, sock=None, clock=time.monotonic):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('Projection port must be an integer from 1 to 65535.')
        if not math.isfinite(rate_hz) or not .5 <= rate_hz <= 30:
            raise ValueError('Projection rate must be 0.5-30 Hz.')
        self.port, self.rate_hz, self.clock = port, rate_hz, clock
        self.session_id = str(uuid.uuid4())
        self.sequence = 0
        self.armed_id = None
        self.armed_ids = ()
        self.last_sent = -math.inf
        self.last_packet = None
        self.last_error = ''
        self.closed = False
        self.sock = sock if sock is not None else socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setblocking(False)

    def toggle(self, object_id):
        self.armed_ids = ()
        self.armed_id = None if object_id == self.armed_id else object_id
        self.last_sent = -math.inf

    @property
    def active_ids(self):
        return self.armed_ids or (() if self.armed_id is None else (self.armed_id,))

    def disarm(self):
        self.armed_id, self.armed_ids = None, ()
        self.last_sent = -math.inf

    def toggle_many(self, object_ids):
        ids = tuple(sorted(object_ids))
        if (len(ids) > MAX_TARGETS or len(set(ids)) != len(ids)
                or any(type(value) is not int or value < 0 for value in ids)):
            raise ValueError('Select up to eight distinct objects.')
        self.armed_ids = () if ids == self.armed_ids else ids
        self.armed_id = None
        self.last_sent = -math.inf

    def publish(self, ui, *, source_stale=False, force=False):
        if self.closed:
            return False
        now = self.clock()
        if not force and now - self.last_sent < 1 / self.rate_hz:
            return False
        if getattr(ui.args, 'multi_object', False):
            packet = build_multi_packet(ui, session_id=self.session_id, sequence=self.sequence,
                                        object_ids=self.armed_ids, source_stale=source_stale)
        else:
            packet = build_packet(ui, session_id=self.session_id, sequence=self.sequence,
                                  object_id=self.armed_id, source_stale=source_stale)
        try:
            self.sock.sendto(encode_packet(packet), ('127.0.0.1', self.port))
        except (OSError, ValueError) as exc:
            self.last_error = str(exc)
            self.last_sent = now
            return False
        self.last_packet = packet
        self.last_sent = now
        self.sequence += 1
        self.last_error = ''
        return True

    def close(self, ui=None):
        if self.closed:
            return
        self.disarm()
        if ui is not None:
            self.publish(ui, source_stale=True, force=True)
        self.sock.close()
        self.closed = True
