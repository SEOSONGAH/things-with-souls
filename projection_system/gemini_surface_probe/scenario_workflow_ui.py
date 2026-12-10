"""Setup pages in the same controller that owns scenario playback."""
from copy import deepcopy
import hashlib
from pathlib import Path

from scenario_project import ROLES, save_project
from scenario_setup import (SetupProcess, default_setup, get_setup, validate_setup,
                            calibration_path, import_calibration)
from scenario_workflow import WorkflowReadiness, scene_signature

ROOT = Path(__file__).resolve().parent


class SetupWorkflowUI:
    def _init_workflow(self, overrides=None):
        self.readiness = WorkflowReadiness()
        self._layout_seen = False
        self._surface_seen = None
        self._last_geometry = None
        self._setup_loading = False
        self.setup_process = SetupProcess(self.project_path)
        setup = get_setup(self.project)
        if 'projection_setup' not in self.project:
            legacy = ROOT / 'projector_calibration.json'
            if legacy.is_file():
                import_calibration(legacy, self.project_path)
        for key, value in (overrides or {}).items():
            if key == 'calibration_source':
                previous = calibration_path(self.project_path, setup)
                old_hash = hashlib.sha256(previous.read_bytes()).hexdigest() if previous.exists() else None
                import_calibration(Path(value), self.project_path)
                setup['calibration_path'] = default_setup()['calibration_path']
                if old_hash != hashlib.sha256(calibration_path(self.project_path, setup).read_bytes()).hexdigest():
                    setup['role_profiles'] = {}
            else:
                setup[key] = value
        self.project['projection_setup'] = validate_setup(setup)
        save_project(self.project, self.project_path)

    def _select_page(self, body):
        self.tabs.select(body.master.master)

    def _build_setup_pages(self):
        tk, ttk = self.tk, self.ttk
        self.setup_status = tk.StringVar(value='1단계부터 배치와 실제 투사 위치를 확인하세요.')
        self.setup_vars = {}
        setup = get_setup(self.project)
        self._setup_loading = True
        tab = self.layout_tab
        ttk.Label(tab, text='1. 카메라·빔·사물의 최종 배치를 정하세요.', font=('맑은 고딕', 15, 'bold')).pack(anchor='w')
        ttk.Label(tab, text='사물 전체가 카메라에 보이고 빔도 같은 면을 향하도록 놓습니다.\n'
                  '기울기·초점·키스톤은 이 단계와 다음 마커 화면에서 조정하고 이후 위치를 고정하세요.',
                  wraplength=1000).pack(anchor='w', pady=8)
        form = ttk.LabelFrame(tab, text='이 프로젝트에서 함께 사용하는 장비·인식 설정', padding=10)
        form.pack(fill='x')
        self.display_var = tk.StringVar()
        self.display_combo = ttk.Combobox(form, textvariable=self.display_var, state='readonly')
        ttk.Label(form, text='프로젝터 화면').grid(row=0, column=0, sticky='w')
        self.display_combo.grid(row=0, column=1, sticky='ew', padx=7, pady=4)
        ttk.Button(form, text='새로고침', command=self._refresh_displays).grid(row=0, column=2)
        self._setup_controls = [(self.display_combo, 'readonly')]
        entries = [('device_index', '카메라 번호', 0, 8, 1), ('camera_width', '카메라 가로 해상도', 160, 1920, 160),
                   ('fps', '카메라 FPS', 1, 30, 1), ('imgsz', '인식 크기', 320, 1920, 32),
                   ('confidence', '인식 기준값', .05, 1., .05), ('margin_px', '외곽선 안쪽 여백', 0, 100, 1)]
        for row, (key, title, low, high, increment) in enumerate(entries, 1):
            var = tk.StringVar(value=str(setup[key])); self.setup_vars[key] = var
            ttk.Label(form, text=title).grid(row=row, column=0, sticky='w', pady=3)
            control = ttk.Spinbox(form, textvariable=var, from_=low, to=high, increment=increment, width=14)
            control.grid(row=row, column=1, sticky='w', padx=7, pady=3)
            self._setup_controls.append((control, 'normal'))
            var.trace_add('write', self._setup_changed)
        self.device_var = self.setup_vars['device_index']
        self.setup_vars['recognition_model'] = tk.StringVar(value=setup['recognition_model'])
        ttk.Label(form, text='인식 모델').grid(row=7, column=0, sticky='w', pady=3)
        model = ttk.Combobox(form, textvariable=self.setup_vars['recognition_model'], state='readonly', values=('broad', 'standard'))
        model.grid(row=7, column=1, sticky='ew', padx=7, pady=3)
        ttk.Label(form, text='broad: 다양한 사물 / standard: 기본 사물').grid(row=7, column=2, sticky='w')
        self._setup_controls.append((model, 'readonly'))
        self.setup_vars['recognition_model'].trace_add('write', self._setup_changed)
        form.columnconfigure(1, weight=1)
        self.display_var.trace_add('write', self._setup_changed)
        row = ttk.Frame(tab); row.pack(fill='x', pady=12)
        ttk.Button(row, text='카메라로 배치 확인', command=self._start_layout).pack(side='left')
        ttk.Button(row, text='배치 고정 완료 → 위치 보정', command=self._confirm_layout).pack(side='left', padx=8)
        ttk.Button(tab, text='장비·인식 설정 저장', command=self._save_setup_clicked).pack(anchor='w')
        ttk.Label(tab, textvariable=self.setup_status, wraplength=1000).pack(anchor='w', pady=12)

        tab = self.position_tab
        ttk.Label(tab, text='2. 카메라와 빔의 위치를 맞춥니다.', font=('맑은 고딕', 15, 'bold')).pack(anchor='w')
        ttk.Label(tab, text='① 네 색 마커가 테스트할 평평한 면에 모두 비치도록 조정하세요.\n'
                  '② 보정 창에서 Space로 고정 → 빨강·초록·파랑·노랑 중심 클릭 → S 저장.\n'
                  '③ 저장하면 이 작업실로 돌아옵니다. 다음 단계에서 실제 외곽선·원을 확인하세요.',
                  wraplength=1000).pack(anchor='w', pady=10)
        self.calibration_var = tk.StringVar(value=str(calibration_path(self.project_path, setup)))
        ttk.Label(tab, textvariable=self.calibration_var, wraplength=1000).pack(anchor='w', pady=5)
        ttk.Button(tab, text='기존 위치 보정 파일 가져오기…', command=self._choose_calibration).pack(anchor='w', pady=5)
        bounds = ttk.LabelFrame(tab, text='마커 영역 · 0~1 사이 화면 비율', padding=8); bounds.pack(fill='x', pady=8)
        self.marker_vars = []
        for col, (label, value) in enumerate(zip(('왼쪽', '위', '오른쪽', '아래'), setup['marker_box'])):
            ttk.Label(bounds, text=label).grid(row=0, column=col * 2, padx=3)
            var = tk.StringVar(value=str(value)); self.marker_vars.append(var)
            entry = ttk.Entry(bounds, textvariable=var, width=7); entry.grid(row=0, column=col*2+1, padx=3)
            self._setup_controls.append((entry, 'normal'))
            var.trace_add('write', self._setup_changed)
        self.local_affine_var = tk.BooleanVar(value=setup['local_affine'])
        local_control = ttk.Checkbutton(tab, text='작은 전면 영역만 근사 보정 (고급)', variable=self.local_affine_var)
        local_control.pack(anchor='w', pady=5)
        self._setup_controls.append((local_control, 'normal'))
        self.local_affine_var.trace_add('write', self._setup_changed)
        ttk.Button(tab, text='네 점 위치 보정 시작', command=self._start_calibration).pack(anchor='w', pady=8, ipady=4)
        ttk.Button(tab, text='저장된 위치 보정으로 확인', command=self._use_saved_calibration).pack(anchor='w', pady=5)
        ttk.Label(tab, text='저장된 보정을 선택해도 실물 정합이 확인된 것으로 처리하지 않습니다.\n'
                  '다음 단계의 격자·원 확인을 마쳐야 시나리오의 실제 투사를 켤 수 있습니다.', wraplength=1000).pack(anchor='w', pady=10)
        ttk.Label(tab, textvariable=self.setup_status, wraplength=1000).pack(anchor='w', pady=8)

        tab = self.warp_tab
        ttk.Label(tab, text='3. 외곽선과 영상의 찌그러짐을 확인하세요.', font=('맑은 고딕', 15, 'bold')).pack(anchor='w')
        ttk.Label(tab, text='① 사물 외곽선 인식 시작 → 카메라에서 사용할 사물들을 클릭 → P로 고정 선택 전달.\n'
                  '② 앞면·위치 보정 → 카메라에서 앞면 네 점 지정 → 실제 빛의 네 점을 맞추세요.\n'
                  '③ 원·격자와 영상 확인 → 조절창에서 적용 → 아래 실물 정합 확인 완료.\n'
                  '선택 후에도 별도 원본 카메라 화면은 계속 갱신됩니다. 사물과 장비는 움직이지 마세요.', wraplength=1000).pack(anchor='w', pady=10)
        row = ttk.Frame(tab); row.pack(fill='x', pady=10)
        ttk.Button(row, text='사물 외곽선 인식 시작', command=self._start_live).pack(side='left')
        ttk.Button(row, text='앞면·위치 보정 · 실시간 카메라', command=self._open_surface).pack(side='left', padx=8)
        ttk.Button(tab, text='영상 모양·중심 확산 미세조절 (고급)', command=self._open_legacy_surface).pack(anchor='w', pady=5)
        ttk.Button(tab, text='실물 정합 확인 완료 → 역할 연결', command=self._confirm_surface).pack(anchor='w', pady=8, ipady=4)
        ttk.Button(tab, text='위치가 안 맞음 → 2단계로', command=self._back_to_position).pack(anchor='w', pady=5)
        ttk.Label(tab, textvariable=self.setup_status, wraplength=1000).pack(anchor='w', pady=12)
        self.live_status = tk.StringVar(value='장비 연결 전')
        ttk.Label(tab, textvariable=self.live_status, wraplength=1000).pack(anchor='w', pady=6)
        self._setup_loading = False

    def _build_role_connections(self):
        tk, ttk, tab = self.tk, self.ttk, self.connection_tab
        ttk.Label(tab, text='4. 선택한 사물을 시나리오 역할에 연결하세요.', font=('맑은 고딕', 15, 'bold')).pack(anchor='w')
        ttk.Label(tab, text='앞 단계의 사물 선택과 모양 보정이 그대로 이어집니다. 노트를 캘린더 역할로 시험해도 됩니다.\n'
                  '이름보다 외곽선과 사물 번호를 확인하세요. 초기 시나리오에는 화분·캘린더 두 역할이 필요합니다.', wraplength=1000).pack(anchor='w', pady=10)
        binding = ttk.LabelFrame(tab, text='카메라 사물 → 역할', padding=10); binding.pack(fill='x')
        self.role_vars, self.role_combos, self.role_status = {}, {}, {}
        for row, (role, name) in enumerate(ROLES.items()):
            ttk.Label(binding, text=name, width=10).grid(row=row, column=0, sticky='w', pady=7)
            var = tk.StringVar(); combo = ttk.Combobox(binding, textvariable=var, state='readonly', width=25)
            combo.grid(row=row, column=1, sticky='ew', padx=5)
            ttk.Button(binding, text='연결', command=lambda r=role:self._bind(r)).grid(row=row, column=2, padx=3)
            ttk.Button(binding, text='해제', command=lambda r=role:self._unbind(r)).grid(row=row, column=3, padx=3)
            ttk.Button(binding, text='보정 가져오기…', command=lambda r=role:self._load_surface(r)).grid(row=row, column=4, padx=3)
            status = tk.StringVar(value='연결 전'); ttk.Label(binding, textvariable=status).grid(row=row, column=5, padx=6)
            self.role_vars[role], self.role_combos[role], self.role_status[role] = var, combo, status
        binding.columnconfigure(1, weight=1)
        ttk.Button(tab, text='역할별 모양 다시 확인', command=self._open_surface).pack(anchor='w', pady=10)
        ttk.Button(tab, text='역할·보정 확인 완료 → 재생', command=self._confirm_roles).pack(anchor='w', pady=8, ipady=4)
        ttk.Label(tab, text='역할별 모양 보정과 장비 설정은 영상·음성과 함께 프로젝트에 저장됩니다.\n'
                  '새 실행이나 사물 재선택 후에는 실제 사물 연결과 정합을 다시 확인합니다.', wraplength=1000).pack(anchor='w', pady=10)
        ttk.Label(tab, textvariable=self.live_status, wraplength=1000).pack(anchor='w', pady=6)
        ttk.Label(tab, textvariable=self.setup_status, wraplength=1000).pack(anchor='w', pady=8)
        ttk.Button(tab, text='장비 연결 종료', command=self._stop_live).pack(anchor='w', pady=6)

    def _setup_changed(self, *_):
        if self._setup_loading:
            return
        self.readiness.reset()
        self._layout_seen = False
        self._surface_seen = None
        if hasattr(self, 'setup_status'):
            self.setup_status.set('장비 설정이 바뀌었습니다. 저장 후 1단계 배치를 다시 확인하세요.')

    def _collect_setup(self):
        setup = get_setup(self.project)
        for key, var in self.setup_vars.items():
            setup[key] = (var.get() if key == 'recognition_model' else
                          float(var.get()) if key == 'confidence' else int(var.get()))
        setup['display_index'] = self.displays.get(self.display_var.get())
        setup['marker_box'] = [float(var.get()) for var in self.marker_vars]
        setup['local_affine'] = bool(self.local_affine_var.get())
        return validate_setup(setup)

    def _persist_setup(self):
        if self.busy:
            raise ValueError('파일 가져오기가 끝난 뒤 설정을 저장하세요.')
        setup = self._collect_setup()
        self.project['projection_setup'] = setup
        save_project(self.project, self.project_path)
        return setup

    def _save_setup_clicked(self):
        try:
            if self.runtime.active or self.setup_process.active:
                raise ValueError('장비 연결을 종료한 뒤 장비 설정을 변경하세요.')
            self._persist_setup()
            self.setup_status.set('장비·인식 설정을 프로젝트에 저장했습니다.')
        except (OSError, ValueError) as exc:self._error(exc)

    def _position_fingerprint(self):
        from projection_render import load_calibration
        setup = get_setup(self.project)
        path = calibration_path(self.project_path, setup)
        load_calibration(path)
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def _halt_setup(self):
        worker = getattr(self, 'setup_process', None)
        if worker is None:
            return None
        result = worker.stop() if worker.active else worker.poll()
        if result and result['stage'] == 'layout' and result['returncode'] != 0 and not result.get('stopped'):
            self._layout_seen = False
        return result

    def _start_layout(self):
        try:
            self._stop_live()
            setup = self._persist_setup()
            self.readiness.reset()
            self.setup_process.start('layout', setup)
            self._layout_seen = True
            self.setup_status.set('카메라 원본에서 사물 전체를 확인하고 기울기·초점을 조정하세요. 배치가 끝나면 완료를 누르세요.')
        except (OSError, ValueError, RuntimeError) as exc:self._error(exc)

    def _confirm_layout(self):
        try:
            if not self._layout_seen:
                raise ValueError('먼저 「카메라로 배치 확인」을 열고 실제 배치를 확인하세요.')
            self._halt_setup()
            if not self._layout_seen:
                raise ValueError('배치 확인 작업이 정상 실행되지 않았습니다. 카메라 배치 확인을 다시 여세요.')
            self._persist_setup()
            self.readiness.confirm_layout()
            self.setup_status.set('배치 확인 완료. 네 점 보정을 시작하거나 저장된 보정을 선택해 실제 정합을 확인하세요.')
            self._select_page(self.position_tab)
        except (OSError, ValueError, RuntimeError) as exc:self._error(exc)

    def _start_calibration(self):
        try:
            if not self.readiness.layout:
                raise ValueError('1단계 배치 고정 완료를 먼저 누르세요.')
            self._stop_live()
            setup = self._persist_setup()
            self.readiness.position = None
            self.setup_process.start('calibrate', setup)
            self.setup_status.set('보정 창: Space → 빨강·초록·파랑·노랑 중심 클릭 → S 저장. 기존 보정은 백업합니다.')
        except (OSError, ValueError, RuntimeError) as exc:self._error(exc)

    def _use_saved_calibration(self):
        try:
            self._stop_live()
            self._persist_setup()
            self.readiness.accept_position(self._position_fingerprint())
            self.setup_status.set('저장된 보정을 선택했습니다. 3단계에서 실제 사물 위 격자·원을 반드시 확인하세요.')
            self._select_page(self.warp_tab)
        except (OSError, ValueError, RuntimeError) as exc:self._error(exc)

    def _import_position(self):
        if self.busy:return
        self._stop_live()
        path = self.filedialog.askopenfilename(parent=self.root, title='기존 위치 보정을 프로젝트에 복사', filetypes=[('보정 JSON','*.json')])
        if not path:return
        try:
            import_calibration(Path(path), self.project_path)
            setup = get_setup(self.project); setup['calibration_path'] = default_setup()['calibration_path']
            setup['role_profiles'] = {}
            self.project['projection_setup'] = setup
            save_project(self.project,self.project_path)
            self.calibration_var.set(str(calibration_path(self.project_path, setup)))
            self.readiness.position = None
            self.readiness.invalidate_geometry()
            self.setup_status.set('위치 보정을 프로젝트에 복사했습니다. 「저장된 위치 보정으로 확인」을 누르세요.')
        except (OSError, ValueError) as exc:self._error(exc)

    def _workflow_start_live(self):
        try:
            if self.runtime.active:
                self.setup_status.set('카메라가 이미 연결되어 있습니다. 사물을 선택하고 P를 누르세요.'); return
            self._halt_setup()
            setup = self._persist_setup()
            self.readiness.require_position(self._position_fingerprint())
            if setup['display_index'] is None:raise ValueError('1단계에서 프로젝터 화면을 선택하세요.')
            from projection_render import load_calibration
            calibrated = load_calibration(calibration_path(self.project_path, setup))
            if calibrated['camera_size'][0] != setup['camera_width']:
                raise ValueError('선택한 카메라 해상도와 위치 보정 해상도가 다릅니다. 2단계 위치 보정을 다시 맞추세요.')
            self._stop()
            self.runtime.start(setup['display_index'], calibration_path(self.project_path,setup),
                               device_index=setup['device_index'], imgsz=setup['imgsz'],
                               confidence=setup['confidence'],recognition_model=setup['recognition_model'],
                               fps=setup['fps'],margin_px=setup['margin_px'])
            self._camera_was_active = True
            self._surface_seen = None
            self.setup_status.set('카메라에서 사용할 사물들을 클릭 → P → 앞면·위치 보정 · 실시간 카메라 → 앞면 네 점과 실제 빔 점 맞추기 → 보정 적용 → 실물 정합 확인 순서로 진행하세요.')
        except (OSError, ValueError, RuntimeError) as exc:self._error(exc)

    def _open_surface(self):
        self._open_surface_kind(planar=True)

    def _open_legacy_surface(self):
        self._open_surface_kind(planar=False)

    def _calibration_test_frames(self):
        """Read representative registered frames without starting voice or cues."""
        import cv2
        result = {}
        assets = self.project.get('assets', {})
        for scenario in self.project['scenarios']:
            for cue in scenario['cues']:
                role, asset_id = cue.get('role'), cue.get('video')
                if role in result or asset_id not in assets:
                    continue
                path = self.project_path.parent / assets[asset_id]['path']
                capture = cv2.VideoCapture(str(path))
                try:
                    capture.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(capture.get(cv2.CAP_PROP_FRAME_COUNT) // 2)))
                    ok, frame = capture.read()
                    if ok: result[role] = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                finally:
                    capture.release()
        if 'calendar' in result: result['__default__'] = result['calendar']
        return result

    def _open_surface_kind(self, planar=True):
        try:
            if not self.runtime.active or not self.runtime.targets:
                raise ValueError('3단계에서 인식을 시작하고 카메라에서 사물을 선택한 뒤 P를 누르세요.')
            self._stop()
            self.readiness.invalidate_geometry()
            if planar:
                self.runtime.open_planar_editor(self.root, content_frames=self._calibration_test_frames())
            else:
                self.runtime.open_surface_editor(self.root)
            self._surface_seen = scene_signature(self.runtime)
            self.setup_status.set('앞면과 실제 투사 위치를 맞추고 조절창의 적용을 누르세요. 이후 이 작업실에서 실물 정합 확인을 완료합니다.')
        except (OSError, ValueError, RuntimeError) as exc:self._error(exc)

    def _confirm_surface(self):
        try:
            geometry = scene_signature(self.runtime)
            self.readiness.require_position(self._position_fingerprint())
            if not geometry or self._surface_seen != geometry:
                raise ValueError('현재 사물 선택으로 앞면·위치 보정을 먼저 열고 실물을 확인하세요.')
            if self.runtime.surface_active or not self.runtime.last_surface_applied:
                raise ValueError('조절창에서 실물 확인 후 「적용」을 먼저 누르세요. 취소한 보정은 완료 처리하지 않습니다.')
            self.runtime.render({},enabled=False)
            self.readiness.confirm_surface(geometry)
            self._persist_profiles()
            self.setup_status.set('현재 사물의 실물 정합을 확인했습니다. 같은 사물들을 역할에 연결하세요.')
            self._select_page(self.connection_tab)
        except (OSError, ValueError, RuntimeError) as exc:self._error(exc)

    def _back_to_position(self):
        self._stop_live()
        self.readiness.position = None
        self._select_page(self.position_tab)

    def _after_role_bind(self, role):
        self.readiness.roles = None
        current = self.runtime.export_role_profiles()
        saved = get_setup(self.project)['role_profiles']
        if role not in current and role in saved:
            self.runtime.apply_role_profiles({role:saved[role]})
            self.readiness.invalidate_geometry()
            self._surface_seen = None
            self.setup_status.set('저장된 역할 보정을 적용했습니다. 「역할별 모양 다시 확인」으로 격자를 확인하세요.')
        self._persist_profiles()

    def _persist_profiles(self):
        setup = get_setup(self.project)
        setup['role_profiles'].update(self.runtime.export_role_profiles())
        self.project['projection_setup'] = validate_setup(setup)
        save_project(self.project,self.project_path)

    def _confirm_roles(self):
        try:
            if self.runtime.surface_active:
                raise ValueError('조절창에서 「적용」을 누른 뒤 역할 확인을 완료하세요.')
            self.runtime.render({},enabled=False)
            from scenario_console import required_roles
            self.runtime.ensure_roles(required_roles(self._scenario()))
            geometry = scene_signature(self.runtime)
            if self._surface_seen == geometry and geometry and self.runtime.last_surface_applied:
                self.readiness.confirm_surface(geometry)
            self.readiness.confirm_roles(geometry,self.runtime.bindings)
            self._persist_profiles()
            self.setup_status.set('역할·모양 보정을 저장했습니다. 5단계에서 실제 투사를 켜고 장면을 재생하세요.')
            self._select_page(self.rehearsal_tab)
        except (OSError,ValueError,RuntimeError) as exc:self._error(exc)

    def _require_workflow(self):
        if self.setup_process.active or self.runtime.surface_active:
            raise ValueError('배치·보정 작업을 먼저 완료하세요.')
        self.readiness.require_projection(self._position_fingerprint(), scene_signature(self.runtime),self.runtime.bindings)

    def _workflow_tick(self):
        result = self.setup_process.poll()
        if result:
            if result['returncode'] != 0:
                self.setup_status.set(f"장비 작업 실패. 실행 기록: {result['log_path']}")
                if result['stage']=='layout':self._layout_seen=False
            elif result['stage']=='calibrate':
                if result.get('calibration_saved'):
                    self.readiness.accept_position(self._position_fingerprint())
                    setup=get_setup(self.project);setup['role_profiles']={}
                    self.project['projection_setup']=setup;save_project(self.project,self.project_path)
                    self.setup_status.set('위치 보정을 저장했습니다. 3단계에서 사물 인식과 격자·원을 확인하세요.')
                    self._select_page(self.warp_tab)
                else:self.setup_status.set('새 보정이 저장되지 않았습니다. 네 점 보정을 다시 시작하세요.')
            else:self.setup_status.set('카메라 배치 화면을 종료했습니다. 배치가 끝났다면 배치 고정 완료를 누르세요.')
        active=self.runtime.active or self.setup_process.active
        for control, normal in self._setup_controls:
            control.configure(state='disabled' if active else normal)
        geometry=scene_signature(self.runtime)
        if self.readiness.surface and self.readiness.surface!=geometry:
            self.readiness.invalidate_geometry()
            self._surface_seen=None
            self._stop()
            self.setup_status.set('사물 선택이 바뀌어 정합 확인을 해제했습니다. 3단계에서 다시 확인하세요.')

    def _reload_setup_fields(self):
        self.readiness.reset()
        self._layout_seen=False;self._surface_seen=None
        self.setup_process=SetupProcess(self.project_path)
        setup=get_setup(self.project)
        self._setup_loading=True
        for key,var in self.setup_vars.items():var.set(str(setup[key]))
        for var,value in zip(self.marker_vars,setup['marker_box']):var.set(str(value))
        self.local_affine_var.set(setup['local_affine'])
        self.calibration_var.set(str(calibration_path(self.project_path,setup)))
        self._setup_loading=False
        self._refresh_displays()
        self.setup_status.set('프로젝트 설정을 불러왔습니다. 현재 배치의 실물 확인은 1단계부터 다시 진행하세요.')
