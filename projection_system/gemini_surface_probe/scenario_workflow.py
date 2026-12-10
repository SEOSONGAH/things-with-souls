"""Session-only checks for the physical setup sequence.

Saved settings are reusable inputs, never proof that a physical arrangement is
still correct. No confirmation in this model is serialized into a project.
"""
from __future__ import annotations

import hashlib
import json


def scene_signature(runtime):
    from projection_surface_editor import target_fingerprint
    packet = runtime.scene.packet
    if not packet or not runtime.targets:
        return None
    value = [packet.get('session_id'),
             [(target['id'], target_fingerprint(packet, target))
              for target in sorted(runtime.targets, key=lambda item: item['id'])]]
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class WorkflowReadiness:
    def __init__(self):
        self.reset()

    def reset(self):
        self.layout = False
        self.position = None
        self.surface = None
        self.roles = None

    def confirm_layout(self):
        self.reset()
        self.layout = True

    def accept_position(self, fingerprint):
        if not self.layout:
            raise ValueError('1단계에서 카메라·빔·사물 배치를 먼저 확인하세요.')
        if not fingerprint:
            raise ValueError('유효한 위치 보정 파일이 필요합니다.')
        self.position, self.surface, self.roles = fingerprint, None, None

    def require_position(self, fingerprint):
        if not self.layout:
            raise ValueError('1단계 배치 확인을 먼저 완료하세요.')
        if not fingerprint or self.position != fingerprint:
            self.position, self.surface, self.roles = None, None, None
            raise ValueError('2단계에서 현재 위치 보정을 저장하거나 선택하세요.')

    def confirm_surface(self, geometry):
        if not self.position or not geometry:
            raise ValueError('위치 보정 후 사물을 선택하고 격자·원을 확인하세요.')
        self.surface, self.roles = geometry, None

    def invalidate_geometry(self):
        self.surface, self.roles = None, None

    def confirm_roles(self, geometry, bindings):
        if not geometry or self.surface != geometry:
            raise ValueError('3단계에서 현재 사물의 외곽선·왜곡을 먼저 확인하세요.')
        self.roles = (geometry, tuple(sorted(bindings.items())))

    def require_projection(self, fingerprint, geometry, bindings):
        self.require_position(fingerprint)
        if not geometry or self.surface != geometry:
            self.invalidate_geometry()
            raise ValueError('사물 선택이 바뀌었습니다. 3단계에서 외곽선·왜곡을 다시 확인하세요.')
        if self.roles != (geometry, tuple(sorted(bindings.items()))):
            self.roles = None
            raise ValueError('4단계에서 역할 연결과 보정 적용 결과를 확인하세요.')
