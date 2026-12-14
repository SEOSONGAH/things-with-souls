"""Offline-first Korean operator console for storyboard rehearsal and projection.

ZIP import only registers local media. Selecting a cue never starts playback;
the operator must explicitly play it. Physical output has a separate opt-in.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

from scenario_project import ROLES, new_project, load_project, save_project, import_zip
from scenario_playback import ScenarioPlayer
from scenario_runtime import LiveProjection
from scenario_setup import get_setup, calibration_path
from scenario_workflow_ui import SetupWorkflowUI
from scenario_starter import ensure_starter_project

ROOT = Path(__file__).resolve().parent
DEFAULT_PROJECT = ROOT / 'scenario_projects' / 'default' / 'project.json'
FRAME_PERIOD = 1.0 / 24  # All supplied clips are 24 fps.


def next_frame_tick(previous, now):
    """Budget rendering inside the frame interval and discard missed deadlines."""
    deadline = previous + FRAME_PERIOD
    if now >= deadline:
        return now, 1
    return deadline, max(1, round((deadline - now) * 1000))


def load_initial_project(project_path):
    """Seed only the default workspace; user-chosen new projects stay empty."""
    project_path = Path(project_path).resolve()
    if project_path == DEFAULT_PROJECT.resolve():
        ensure_starter_project(project_path)
    if project_path.exists():
        return load_project(project_path)
    project = new_project()
    save_project(project, project_path)
    return project


def asset_choices(project, kinds):
    """Display the relative path as well as the filename; basenames may repeat."""
    result = {'미등록 · 임시 표정 / 무음': None}
    for asset_id, asset in sorted(project.get('assets', {}).items(),
                                  key=lambda item: (item[1].get('name', ''), item[0])):
        if asset.get('kind') in kinds:
            label = f"{asset.get('name', asset_id)}  |  {asset['path']}  [{asset_id}]"
            result[label] = asset_id
    return result


def required_roles(scenario):
    return sorted({cue.get('role') for cue in scenario['cues'] if cue.get('role') in ROLES})


def import_summary(report):
    lines = [f"가져온 파일 {len(report.get('imported', []))}개 · 자동 연결 {len(report.get('matched', []))}개",
             f"미연결 {len(report.get('unmatched', []))}개 · 중복 후보 {len(report.get('ambiguous', []))}개 · 제외 {len(report.get('skipped', []))}개"]
    for item in report.get('ambiguous', [])[:8]:
        lines.append(f"연결 확인: {item.get('cue_id', '')} / {item.get('field', '')}")
    for item in report.get('skipped', [])[:8]:
        lines.append(f"제외: {item.get('name', '')} — {item.get('reason', '')}")
    lines.append('미연결 파일도 아래 영상·음성 목록에서 직접 연결할 수 있습니다.')
    return '\n'.join(lines)


class ScenarioConsole(SetupWorkflowUI):
    def __init__(self, project_path=DEFAULT_PROJECT, setup_overrides=None):
        import tkinter as tk
        from tkinter import ttk, filedialog, messagebox
        from PIL import Image, ImageTk
        from projection_display import enable_dpi_awareness
        enable_dpi_awareness()
        self.tk, self.ttk = tk, ttk
        self.filedialog, self.messagebox = filedialog, messagebox
        self.Image, self.ImageTk = Image, ImageTk
        self.project_path = Path(project_path).resolve()
        self.project = load_initial_project(self.project_path)
        self._init_workflow(setup_overrides)
        self.player = ScenarioPlayer(self.project, self.project_path)
        self.runtime = LiveProjection()
        self.busy = False
        self.closed = False
        self.selected_index = 0
        self._loading = False
        self._events = queue.Queue()
        from robot_bridge import RobotBridge
        self.robot = RobotBridge()
        self._photos = {}
        self._last_preview = 0.
        self._fps_start = None
        self._fps_count = 0
        self._fps_text = ''
        self._last_targets = None
        self._last_error = None
        self._camera_was_active = False
        self._setup_process = None
        self.root = tk.Tk()
        self.root.title('테이블 투사 작업실 · 배치부터 시나리오까지')
        self.root.geometry('1160x850+20+20')
        self.root.minsize(980, 640)
        self.root.option_add('*Font', ('맑은 고딕', 10))
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        shell = ttk.Frame(self.root, padding=12)
        shell.pack(fill='both', expand=True)
        ttk.Label(shell, text='테이블 투사 작업실', font=('맑은 고딕', 17, 'bold')).pack(anchor='w')
        ttk.Label(shell, text='배치 확인 → 위치 보정 → 왜곡 확인 → 역할 연결 → 시나리오 재생  |  영상·음성은 언제든 교체할 수 있습니다.').pack(anchor='w', pady=(4, 8))
        top = ttk.Frame(shell)
        top.pack(fill='x', pady=(0, 7))
        ttk.Button(top, text='프로젝트 열기…', command=self._open_project).pack(side='left')
        ttk.Button(top, text='새 프로젝트…', command=self._new_project).pack(side='left', padx=5)
        ttk.Button(top, text='프로젝트 저장', command=self._save).pack(side='left')
        self.project_label = tk.StringVar()
        ttk.Label(top, textvariable=self.project_label, wraplength=610).pack(side='left', padx=10)
        selection = ttk.Frame(shell)
        selection.pack(fill='x', pady=(0, 8))
        ttk.Label(selection, text='시나리오').pack(side='left')
        self.scenario_var = tk.StringVar()
        self.scenario_combo = ttk.Combobox(selection, textvariable=self.scenario_var, state='readonly', width=32)
        self.scenario_combo.pack(side='left', padx=8)
        self.scenario_combo.bind('<<ComboboxSelected>>', self._scenario_changed)
        self.output_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(selection, text='실제 사물에 투사', variable=self.output_var,
                        command=self._toggle_output).pack(side='right')
        self.tabs = ttk.Notebook(shell)
        self.tabs.pack(fill='both', expand=True)
        self.layout_tab = self._scroll_tab('1. 배치')
        self.position_tab = self._scroll_tab('2. 위치 보정')
        self.warp_tab = self._scroll_tab('3. 왜곡 확인')
        self.connection_tab = self._scroll_tab('4. 역할 연결')
        self.rehearsal_tab = self._scroll_tab('5. 시나리오 재생')
        self.content_tab = self._scroll_tab('영상·음성')
        self._build_setup_pages()
        self._build_content()
        self._build_connections()
        self._build_rehearsal()
        bottom = ttk.Frame(shell)
        bottom.pack(fill='x', pady=(9, 0))
        ttk.Button(bottom, text='전체 중지 · 빔 검정 / 음성 정지', command=self._stop).pack(side='right')
        self.status = tk.StringVar(value='1단계부터 실제 배치를 확인하세요. 장비 없이 콘텐츠만 볼 때는 5단계에서 재생하세요.')
        ttk.Label(bottom, textvariable=self.status, wraplength=790).pack(side='left', fill='x', expand=True)
        self._load_project_ui()
        self._refresh_displays()
        self._deadline = time.perf_counter() + FRAME_PERIOD
        self.root.after(round(FRAME_PERIOD * 1000), self._tick)

    def _scroll_tab(self, name):
        shell = self.ttk.Frame(self.tabs)
        self.tabs.add(shell, text=name)
        canvas = self.tk.Canvas(shell, highlightthickness=0)
        scrollbar = self.ttk.Scrollbar(shell, orient='vertical', command=canvas.yview)
        scrollbar.pack(side='right', fill='y')
        canvas.pack(side='left', fill='both', expand=True)
        canvas.configure(yscrollcommand=scrollbar.set)
        body = self.ttk.Frame(canvas, padding=12)
        inner = canvas.create_window((0, 0), window=body, anchor='nw')
        body.bind('<Configure>', lambda _e: canvas.configure(scrollregion=canvas.bbox('all')))
        def resize(event):
            canvas.itemconfigure(inner, width=event.width)
            def wrap_children(widget):
                for child in widget.winfo_children():
                    if isinstance(child, self.ttk.Label) and int(float(child.cget('wraplength') or 0)) > 250:
                        child.configure(wraplength=max(500, event.width - 50))
                    wrap_children(child)
            wrap_children(body)
        canvas.bind('<Configure>', resize)
        return body

    def _tree(self, parent, height=6):
        container = self.ttk.Frame(parent)
        container.pack(fill='x', pady=(6, 7))
        tree = self.ttk.Treeview(container, columns=('role', 'title', 'files'), show='tree headings',
                                 height=height, selectmode='browse')
        for key, title, width in (('#0', '장면 ID', 115), ('role', '사물', 85),
                                  ('title', '장면 / 기다리는 행동', 360), ('files', '영상 · 음성', 220)):
            tree.heading(key, text=title)
            tree.column(key, width=width, minwidth=70, stretch=key in ('title', 'files'))
        tree.pack(side='left', fill='x', expand=True)
        scroll = self.ttk.Scrollbar(container, orient='vertical', command=tree.yview)
        scroll.pack(side='right', fill='y')
        tree.configure(yscrollcommand=scroll.set)
        return tree

    def _build_content(self):
        ttk, tk, tab = self.ttk, self.tk, self.content_tab
        row = ttk.Frame(tab); row.pack(fill='x')
        self.import_button = ttk.Button(row, text='ZIP 파일 한 번에 가져오기…', command=self._import)
        self.import_button.pack(side='left')
        ttk.Label(row, text='원본 ZIP·파일은 변경하지 않고 프로젝트 안에 복사합니다.').pack(side='left', padx=10)
        ttk.Label(tab, text='파일명은 자유입니다. 자동 연결 예: intro_02_video.mp4 + intro_02_audio.wav 또는 초기_02_화분.mp4 + 초기_02_화분.wav\n'
                  '장면 ID가 없거나 같은 장면 후보가 여러 개이면 자동 연결하지 않습니다. 아래에서 직접 지정하세요.\n'
                  '음성은 WAV/MP3/OGG 별도 파일로 연결합니다. 영상에 포함된 소리는 재생하지 않습니다.', wraplength=1000).pack(anchor='w', pady=8)
        self.import_notice = tk.StringVar(value='영상·음성이 아직 없어도 임시 표정과 콘티 대사로 시험할 수 있습니다.')
        ttk.Label(tab, textvariable=self.import_notice, wraplength=1000).pack(anchor='w')
        self.content_tree = self._tree(tab)
        self.content_tree.bind('<<TreeviewSelect>>', lambda _e: self._select_tree(self.content_tree))
        self.asset_selection = {}
        form = ttk.LabelFrame(tab, text='선택한 장면의 콘텐츠', padding=10)
        form.pack(fill='x', pady=5)
        self.cue_edit_title = tk.StringVar()
        ttk.Label(form, textvariable=self.cue_edit_title).grid(row=0, column=0, columnspan=2, sticky='w', pady=(0, 8))
        self.video_var, self.audio_var = tk.StringVar(), tk.StringVar()
        self.video_combo = ttk.Combobox(form, textvariable=self.video_var, state='readonly')
        self.audio_combo = ttk.Combobox(form, textvariable=self.audio_var, state='readonly')
        self.cue_asset_note = tk.StringVar()
        for row, label, widget in ((1, '표정 영상 / 이미지', self.video_combo), (2, '대사 음성', self.audio_combo)):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky='w', padx=(0, 10), pady=4)
            widget.grid(row=row, column=1, sticky='ew', pady=4)
        ttk.Label(form, text='대사 / 행동 안내').grid(row=3, column=0, sticky='nw', pady=5)
        self.text_edit = tk.Text(form, height=3, wrap='word', undo=True)
        self.text_edit.grid(row=3, column=1, sticky='ew', pady=5)
        ttk.Button(form, text='선택 장면에 적용 · 저장', command=self._apply_cue).grid(row=4, column=1, sticky='e')
        ttk.Label(form, textvariable=self.cue_asset_note, wraplength=800).grid(row=5, column=0, columnspan=2, sticky='w', pady=(7, 0))
        form.columnconfigure(1, weight=1)
        idle = ttk.LabelFrame(tab, text='사물별 대기 표정 · 선택 사항', padding=9)
        idle.pack(fill='x', pady=8)
        self.idle_vars, self.idle_combos = {}, {}
        for row, (role, name) in enumerate(ROLES.items()):
            ttk.Label(idle, text=name, width=12).grid(row=row, column=0, sticky='w', pady=3)
            var = tk.StringVar()
            combo = ttk.Combobox(idle, textvariable=var, state='readonly')
            combo.grid(row=row, column=1, sticky='ew', pady=3)
            self.idle_vars[role], self.idle_combos[role] = var, combo
        idle.columnconfigure(1, weight=1)
        ttk.Button(idle, text='대기 표정 적용 · 저장', command=self._apply_idle).grid(row=4, column=1, sticky='e', pady=5)

    def _build_connections(self):
        self._build_role_connections()

    def _build_rehearsal(self):
        ttk, tk, tab = self.ttk, self.tk, self.rehearsal_tab
        self.rehearsal_tree = self._tree(tab, 5)
        self.rehearsal_tree.bind('<<TreeviewSelect>>', lambda _e: self._select_tree(self.rehearsal_tree))
        self.selected_label = tk.StringVar()
        ttk.Label(tab, textvariable=self.selected_label, font=('맑은 고딕', 12, 'bold')).pack(anchor='w', pady=4)
        self.dialogue_label = tk.StringVar()
        ttk.Label(tab, textvariable=self.dialogue_label, wraplength=1000).pack(anchor='w', pady=(0, 8))
        buttons = ttk.Frame(tab); buttons.pack(fill='x', pady=5)
        ttk.Button(buttons, text='선택 장면 재생', command=self._play).pack(side='left')
        self.next_text = tk.StringVar(value='다음 장면')
        ttk.Button(buttons, textvariable=self.next_text, command=self._next).pack(side='left', padx=5)
        ttk.Button(buttons, text='현재 장면 다시 재생', command=self._replay).pack(side='left')
        self.pause_text = tk.StringVar(value='일시정지')
        ttk.Button(buttons, textvariable=self.pause_text, command=self._pause).pack(side='left', padx=5)
        ttk.Button(tab, text='리허설: 타이머 즉시 종료', command=self._finish_timer).pack(anchor='w', pady=5)
        self.play_status = tk.StringVar()
        ttk.Label(tab, textvariable=self.play_status, wraplength=1000).pack(anchor='w', pady=5)
        previews = ttk.Frame(tab); previews.pack(fill='x', pady=8)
        self.preview_labels, self.preview_status = {}, {}
        for col, (role, name) in enumerate(ROLES.items()):
            box = ttk.LabelFrame(previews, text=name, padding=5)
            box.grid(row=0, column=col, sticky='nsew', padx=3)
            previews.columnconfigure(col, weight=1)
            image = ttk.Label(box, anchor='center'); image.pack(fill='both', expand=True)
            state = tk.StringVar(value='임시 대기 표정')
            ttk.Label(box, textvariable=state, wraplength=210).pack(anchor='center', pady=3)
            self.preview_labels[role], self.preview_status[role] = image, state
        ttk.Label(tab, text='위 네 화면은 콘텐츠 미리보기입니다. 실제 사물 외곽선으로 자른 결과와 크기는 다릅니다.\n'
                  '음성 파일은 Windows 기본 출력 장치로 한 번 재생됩니다. 파일 미등록은 무음이며, 대사는 위에서 확인합니다.\n'
                  '행동 대기 장면은 자동으로 넘어가지 않습니다. 행동을 마친 뒤 다음 장면을 누르세요.',
                  wraplength=1000).pack(anchor='w', pady=7)

    def _scenario(self):
        scenario_id = self.scenario_labels.get(self.scenario_var.get())
        return next((s for s in self.project['scenarios'] if s['id'] == scenario_id), self.project['scenarios'][0])

    def _cue(self):
        return self._scenario()['cues'][self.selected_index]

    def _load_project_ui(self, scenario_id=None):
        self._loading = True
        self.project_label.set(str(self.project_path))
        self.scenario_labels = {s['name']: s['id'] for s in self.project['scenarios']}
        self.scenario_combo.configure(values=list(self.scenario_labels))
        selected = next((s for s in self.project['scenarios'] if s['id'] == scenario_id), self.project['scenarios'][0])
        self.scenario_var.set(selected['name'])
        self.player.select_scenario(selected['id'])
        self.selected_index = min(self.selected_index, len(selected['cues']) - 1)
        self._refresh_assets()
        self._refresh_cues()
        self._loading = False

    def _refresh_assets(self):
        self.video_choices = asset_choices(self.project, {'video', 'image'})
        self.audio_choices = asset_choices(self.project, {'audio'})
        self.video_combo.configure(values=list(self.video_choices))
        self.audio_combo.configure(values=list(self.audio_choices))
        for role, combo in self.idle_combos.items():
            combo.configure(values=list(self.video_choices))
            self.idle_vars[role].set(self._asset_label(self.video_choices, self.project.get('idle', {}).get(role, {}).get('video')))

    @staticmethod
    def _asset_label(choices, asset_id):
        return next((label for label, value in choices.items() if value == asset_id), next(iter(choices)))

    def _refresh_cues(self):
        self._loading = True
        for tree in (self.content_tree, self.rehearsal_tree):
            tree.delete(*tree.get_children())
            for i, cue in enumerate(self._scenario()['cues']):
                content = ('영상 연결' if cue.get('video') else '임시 표정') + ' · ' + ('음성 연결' if cue.get('audio') else '무음')
                if cue['kind'] == 'wait': content = '사용자 행동 대기'
                tree.insert('', 'end', iid=str(i), text=cue['id'], values=(ROLES.get(cue.get('role'), '사용자'), cue['title'], content))
            tree.selection_set(str(self.selected_index)); tree.see(str(self.selected_index))
        self._loading = False
        self._load_cue_fields()

    def _load_cue_fields(self):
        cue = self._cue()
        title = f"{cue['id']} · {ROLES.get(cue.get('role'), '사용자 행동')} · {cue['title']}"
        self.cue_edit_title.set(title)
        self.selected_label.set('선택: ' + title)
        self.dialogue_label.set(cue.get('text') or '이 장면의 행동 안내를 확인하고 다음 장면으로 진행하세요.')
        self.video_var.set(self._asset_label(self.video_choices, cue.get('video')))
        self.audio_var.set(self._asset_label(self.audio_choices, cue.get('audio')))
        is_wait = cue['kind'] == 'wait'
        self.video_combo.configure(state='disabled' if is_wait else 'readonly')
        self.audio_combo.configure(state='disabled' if is_wait else 'readonly')
        self.cue_asset_note.set('사용자 행동을 기다리는 장면입니다. 영상·음성을 실행하지 않으며 행동 안내만 수정할 수 있습니다.' if is_wait
                               else '연결됨은 재생 확인 완료를 뜻하지 않습니다. 적용한 뒤 리허설에서 실제 파일을 재생해 확인하세요.')
        self.text_edit.delete('1.0', 'end'); self.text_edit.insert('1.0', cue.get('text', ''))
        self._update_next_text()

    def _select_tree(self, tree):
        if self._loading or self.busy or not tree.selection(): return
        self.selected_index = int(tree.selection()[0])
        self._loading = True
        other = self.rehearsal_tree if tree is self.content_tree else self.content_tree
        if other.selection() != (str(self.selected_index),):
            other.selection_set(str(self.selected_index))
        other.see(str(self.selected_index))
        self._loading = False
        self._load_cue_fields()

    def _scenario_changed(self, _event=None):
        if self._loading: return
        if self.busy:
            self.scenario_var.set(next(s['name'] for s in self.project['scenarios'] if s['id'] == self.player.scenario_id))
            return
        self._stop()
        self.selected_index = 0
        self.player.select_scenario(self._scenario()['id'])
        self._refresh_cues()

    def _error(self, message):
        self._stop()
        self.status.set(str(message))
        self.messagebox.showerror('확인 필요', str(message), parent=self.root)

    def _replace_player(self):
        scenario_id = self._scenario()['id']
        self.player.close()
        self.player = ScenarioPlayer(self.project, self.project_path)
        self._load_project_ui(scenario_id)

    def _save(self):
        if self.busy: return
        try:
            save_project(self.project, self.project_path)
            self.status.set('프로젝트를 저장했습니다. 현재 카메라 사물 번호는 저장하지 않습니다.')
        except (OSError, ValueError) as exc: self._error(exc)

    def _apply_cue(self):
        if self.busy: return
        self._stop()
        candidate = deepcopy(self.project)
        scenario = next(s for s in candidate['scenarios'] if s['id'] == self._scenario()['id'])
        cue = scenario['cues'][self.selected_index]
        cue['video'] = self.video_choices.get(self.video_var.get()) if cue['kind'] != 'wait' else None
        cue['audio'] = self.audio_choices.get(self.audio_var.get()) if cue['kind'] != 'wait' else None
        cue['text'] = self.text_edit.get('1.0', 'end-1c').strip()
        try:
            save_project(candidate, self.project_path)
            self.project = candidate
            self._replace_player()
            self.status.set(f"{cue['id']} 연결을 저장했습니다. 리허설에서 선택 장면을 재생하세요.")
        except (OSError, ValueError) as exc: self._error(exc)

    def _apply_idle(self):
        if self.busy: return
        self._stop()
        candidate = deepcopy(self.project)
        for role in ROLES:
            candidate.setdefault('idle', {}).setdefault(role, {})['video'] = self.video_choices.get(self.idle_vars[role].get())
        try:
            save_project(candidate, self.project_path)
            self.project = candidate
            self._replace_player()
            self.status.set('사물별 대기 표정을 저장했습니다.')
        except (OSError, ValueError) as exc: self._error(exc)

    def _import(self):
        if self.busy: return
        self._stop()
        path = self.filedialog.askopenfilename(parent=self.root, title='영상·음성 ZIP 묶음 선택', filetypes=[('ZIP 파일', '*.zip')])
        if not path: return
        self.busy = True
        self.import_button.configure(state='disabled')
        self.status.set('ZIP 안의 파일을 검사하고 복사하고 있습니다. 큰 파일은 잠시 걸릴 수 있습니다.')
        snapshot, project_path = deepcopy(self.project), self.project_path
        def worker():
            try:
                project, report = import_zip(Path(path), snapshot, project_path)
                save_project(project, project_path)
                self._events.put(('imported', (project, report)))
            except Exception as exc:
                self._events.put(('import_failed', str(exc)))
        threading.Thread(target=worker, name='scenario-zip-import', daemon=True).start()

    def _open_project(self):
        if self.busy: return
        self._stop_live()
        path = self.filedialog.askopenfilename(parent=self.root, title='프로젝트 JSON 열기', filetypes=[('프로젝트', '*.json')])
        if path: self._switch_project(Path(path))

    def _new_project(self):
        if self.busy: return
        self._stop_live()
        folder = self.filedialog.askdirectory(parent=self.root, title='새 프로젝트를 보관할 폴더')
        if not folder: return
        path = Path(folder) / 'project.json'
        try:
            if not path.exists(): save_project(new_project(), path)
            self._switch_project(path)
        except (OSError, ValueError) as exc: self._error(exc)

    def _switch_project(self, path):
        try:
            project = load_project(path)
            self.player.close()
            self.project_path, self.project = path.resolve(), project
            self._init_workflow()
            self.player = ScenarioPlayer(project, self.project_path)
            self.selected_index = 0
            self._load_project_ui()
            self._reload_setup_fields()
            self.import_notice.set('프로젝트의 콘텐츠 연결을 불러왔습니다.')
            self.status.set('프로젝트를 열었습니다. 실제 투사는 역할을 다시 연결한 뒤 켜세요.')
        except (OSError, ValueError) as exc: self._error(exc)

    def _refresh_displays(self):
        if self.busy or self.runtime.active or self.setup_process.active: return
        self._setup_loading = True
        try:
            displays = self.runtime.refresh_displays()
            self.displays = {f'{d.index}번 · {d.name} · {d.width}×{d.height}': d.index for d in displays if not d.primary}
            self.display_combo.configure(values=list(self.displays))
            saved = get_setup(self.project)['display_index']
            selected = next((name for name, index in self.displays.items() if index == saved), None)
            self.display_var.set(selected or next(iter(self.displays), '연결된 외부 화면 없음'))
            if saved is not None and self.displays.get(self.display_var.get()) != saved:
                self.readiness.reset()
                self._layout_seen = False
                self._surface_seen = None
                self.setup_status.set('저장된 프로젝터가 현재 목록에 없습니다. 화면 선택 후 배치를 다시 확인하세요.')
        except (OSError, ValueError) as exc:
            self.displays = {}
            self.display_var.set('외부 화면 확인 불가')
            self.live_status.set(str(exc))
        finally:
            self._setup_loading = False

    def _choose_calibration(self):
        self._import_position()

    def _start_live(self):
        if self.busy: return
        self._workflow_start_live()

    def _stop_live(self):
        try:
            self._stop()
            self._halt_setup()
            if self.runtime.active:
                self._persist_profiles()
        finally:
            try:
                self.runtime.stop()
            finally:
                self.readiness.invalidate_geometry()
                self._surface_seen = None
                self._camera_was_active = False

    def _open_setup(self):
        self._select_page(self.position_tab)

    def _bind(self, role):
        if self.busy: return
        self._stop()
        try:
            target = self.target_choices.get(self.role_vars[role].get())
            if target is None: raise ValueError('카메라에서 사물을 선택하고 P를 누른 뒤 목록에서 선택하세요.')
            self.runtime.bind(role, target)
            self._after_role_bind(role)
            self.status.set(f'{ROLES[role]} 역할을 사물 #{target}에 연결했습니다.')
        except (ValueError, RuntimeError) as exc: self._error(exc)

    def _unbind(self, role):
        self._stop()
        self.runtime.unbind(role)
        self.readiness.roles = None

    def _load_surface(self, role):
        if self.busy: return
        self._stop()
        path = self.filedialog.askopenfilename(parent=self.root, title=f'{ROLES[role]} 모양 보정 불러오기', filetypes=[('모양 보정', '*.json')])
        if not path: return
        try:
            self.runtime.load_surface_profile(role, Path(path))
            self._persist_profiles()
            self.readiness.invalidate_geometry()
            self._surface_seen = None
            self.status.set(f'{ROLES[role]} 모양 보정을 불러왔습니다. 실제 위치는 실물에서 확인하세요.')
        except (OSError, ValueError, RuntimeError) as exc: self._error(exc)

    def _toggle_output(self):
        if self.busy:
            self.output_var.set(False); return
        if not self.output_var.get():
            self.runtime.render({}, enabled=False)
            self.status.set('실제 빔은 검정입니다. 콘텐츠 리허설은 모니터에서 계속할 수 있습니다.'); return
        try:
            if not self.runtime.active: raise ValueError('3단계 사물 인식과 4단계 역할 연결을 먼저 완료하세요.')
            self._require_workflow()
            self.runtime.ensure_roles(required_roles(self._scenario()))
            self.status.set('실제 투사를 준비했습니다. 장면을 재생하고 사물 위 위치가 어긋나면 전체 중지를 누르세요.')
        except (ValueError, RuntimeError) as exc:
            self.output_var.set(False)
            self._error(exc)

    def _check_play(self):
        if self.busy: return False
        if getattr(self, 'setup_process', None) is not None and self.setup_process.active:
            raise ValueError('배치·위치 보정 작업을 먼저 마치세요.')
        if self.runtime.surface_active:
            raise ValueError('왜곡 조절을 마치고 실물 정합 확인 완료를 누르세요.')
        if self.output_var.get():
            self._require_workflow()
            self.runtime.ensure_roles(required_roles(self._scenario()))
        return True

    def _play(self):
        try:
            if self._check_play(): self.player.play(self.selected_index)
        except (OSError, ValueError, RuntimeError) as exc: self._error(exc)

    def _next(self):
        try:
            if not self._check_play(): return
            if self.player.status == 'stopped': self.player.play(self.selected_index)
            else: self.player.next()
            self._select_playing_cue()
        except (OSError, ValueError, RuntimeError) as exc: self._error(exc)

    def _replay(self):
        try:
            if self._check_play(): self.player.play()
        except (OSError, ValueError, RuntimeError) as exc: self._error(exc)

    def _pause(self):
        if self.busy: return
        try:
            if self.player.status == 'paused': self.player.resume()
            else: self.player.pause()
        except (ValueError, RuntimeError) as exc: self._error(exc)

    def _finish_timer(self):
        try:
            if not self._check_play(): return
            self.player.finish_timer()
            self._select_playing_cue()
        except (OSError, ValueError, RuntimeError) as exc: self._error(exc)

    def _select_playing_cue(self):
        index = self.player.cue_index
        if isinstance(index, int) and 0 <= index < len(self._scenario()['cues']):
            self.selected_index = index
            self._refresh_cues()

    def _stop(self):
        self.robot.stop()
        self.player.stop()
        self.output_var.set(False)
        self._halt_setup()
        self.runtime.close_surface_editor(apply=False)
        try: self.runtime.render({}, enabled=False)
        except (OSError, ValueError, RuntimeError): pass
        if hasattr(self, 'status'): self.status.set('전체 중지: 음성 정지 · 실제 빔 검정. 파일 연결과 사물 역할은 유지됩니다.')

    def _update_next_text(self):
        cues = self._scenario()['cues']
        if self.player.status == 'stopped':
            title = cues[self.selected_index]['title']
            self.next_text.set('시작: ' + (title[:18] + '…' if len(title) > 18 else title))
            return
        index = getattr(self.player, 'cue_index', -1)
        index = index if isinstance(index, int) else -1
        if 0 <= index + 1 < len(cues):
            title = cues[index + 1]['title']
            self.next_text.set('다음: ' + (title[:18] + '…' if len(title) > 18 else title))
        else: self.next_text.set('시나리오 끝')

    def _tick(self):
        if self.closed: return
        try:
            while True:
                event, payload = self._events.get_nowait()
                self.busy = False
                self.import_button.configure(state='normal')
                if event == 'imported':
                    self.project, report = payload
                    self._replace_player()
                    self.import_notice.set(import_summary(report))
                    self.status.set('ZIP 등록을 완료했습니다. 장면 연결을 확인하고 리허설에서 재생하세요.')
                else: self._error('ZIP을 가져오지 못했습니다: ' + payload)
        except queue.Empty: pass
        try:
            self._workflow_tick()
            self.runtime.pump()
            self.live_status.set(self.runtime.status + ('\n' + self.runtime.error if self.runtime.error else ''))
            targets = tuple((t['id'], t.get('label', '')) for t in self.runtime.targets)
            if targets != self._last_targets:
                self._last_targets = targets
                self.target_choices = {f'사물 #{i} · {label}': i for i, label in targets}
                for role, combo in self.role_combos.items():
                    combo.configure(values=list(self.target_choices))
                    if self.role_vars[role].get() not in self.target_choices: self.role_vars[role].set('')
            for role, status in self.role_status.items():
                target = self.runtime.bindings.get(role)
                status.set(f'#{target} 연결됨' if target is not None else '재선택 필요')
            if self.output_var.get():
                try:
                    self._require_workflow()
                    self.runtime.ensure_roles(required_roles(self._scenario()))
                except (ValueError, RuntimeError):
                    self._stop()
                    self.status.set('사물 연결이 변경되어 빔과 음성을 중지했습니다. 역할을 다시 확인하세요.')
            if self._camera_was_active and not self.runtime.active:
                self._stop()
                self.status.set('장비 연결이 종료되어 빔과 음성을 중지했습니다. 리허설은 다시 재생할 수 있습니다.')
            self._camera_was_active = self.runtime.active
            # frames() also advances the player clock.
            frames = self.player.frames()
            # Keep the workbench's own scenes visible during rehearsal.
            show_idle = self.player.status in ('stopped', 'finished')
            frames = self.robot.apply(frames, show_idle=show_idle)
            if self.player.status == 'error': self.output_var.set(False)
            if self.runtime.surface_active:
                self.runtime.render_surface()
            else:
                self.runtime.render(frames, enabled=self.output_var.get())
            now = time.perf_counter()
            if self.runtime.active and self.output_var.get() and not self.runtime.surface_active:
                if self._fps_start is None:
                    self._fps_start = now
                    self._fps_count = 0
                else:
                    self._fps_count += 1
                    elapsed = now - self._fps_start
                    if elapsed >= 1.0:
                        self._fps_text = f'  |  투사 갱신 {self._fps_count / elapsed:.1f} fps'
                        self._fps_start, self._fps_count = now, 0
            else:
                self._fps_start, self._fps_text = None, ''
            if now - self._last_preview >= .12 and self.rehearsal_tab.winfo_ismapped():
                self._last_preview = now
                for role, widget in self.preview_labels.items():
                    frame = frames.get(role)
                    if frame is not None:
                        image = self.Image.fromarray(frame)
                        image.thumbnail((190, 135))
                        photo = self.ImageTk.PhotoImage(image, master=self.root)
                        self._photos[role] = photo; widget.configure(image=photo)
                    if role in self.robot.active:
                        self.preview_status[role].set('시뮬레이터 · 선택한 표정/영상')
                        continue
                    sleeping = role == 'plant' and self.robot.scene == 1 and not self.robot.plant_awake
                    if show_idle and self.robot.idle.get(role) and not sleeping:
                        self.preview_status[role].set('시뮬레이터 · 대기 표정')
                        continue
                    cue = self.player.current_cue
                    active = cue and cue.get('role') == role and self.player.status in ('playing', 'paused')
                    asset = cue.get('video') if active else self.project.get('idle', {}).get(role, {}).get('video')
                    self.preview_status[role].set('출력 검정' if self.player.status in ('stopped', 'finished', 'error')
                                                 else ('발화 · ' if active else '대기 · ') + ('등록 콘텐츠' if asset else '임시 표정'))
            label = {'stopped': '정지', 'playing': '재생 중', 'paused': '일시정지', 'waiting': '다음 입력 대기', 'finished': '시나리오 종료', 'error': '재생 오류'}.get(self.player.status, self.player.status)
            current = self.player.current_cue
            playing = current.get('title', '') if current else ''
            remaining = self.player.timer_remaining
            timer = f' | 타이머 {int(remaining)//60:02d}:{int(remaining)%60:02d}' if getattr(self.player, 'timer_running', False) or remaining > 0 else ''
            message = getattr(self.player, 'error', '') or getattr(self.player, 'message', '')
            self.play_status.set(f'{label} · {playing}{timer}{self._fps_text}\n{message}')
            self.pause_text.set('재개' if self.player.status == 'paused' else '일시정지')
            self._update_next_text()
            self._last_error = None
        except Exception as exc:
            self.output_var.set(False)
            for cleanup in (self.robot.stop, self.player.stop,
                            lambda: self.runtime.close_surface_editor(apply=False),
                            lambda: self.runtime.render({}, enabled=False)):
                try: cleanup()
                except Exception: pass
            self.status.set('실행 중 오류: ' + str(exc))
            if str(exc) != self._last_error:
                print('Scenario console error: ' + str(exc), file=sys.stderr, flush=True)
            self._last_error = str(exc)
        self._deadline, delay_ms = next_frame_tick(self._deadline, time.perf_counter())
        self.root.after(delay_ms, self._tick)

    def close(self):
        if self.busy:
            self.status.set('ZIP 복사가 끝난 뒤 창을 닫아 주세요. 원본 파일은 변경하지 않습니다.')
            return
        try:
            self._stop_live()
        except (OSError, ValueError, RuntimeError):
            self._halt_setup()
            self.runtime.close()
        self.closed = True
        self.robot.close()
        self.player.close()
        self.root.destroy()

    def run(self):
        self.root.mainloop()
        return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, default=DEFAULT_PROJECT)
    parser.add_argument('--display', type=int)
    parser.add_argument('--calibration', type=Path)
    parser.add_argument('--device-index', type=int)
    parser.add_argument('--width', type=int)
    parser.add_argument('--fps', type=int)
    parser.add_argument('--imgsz', type=int)
    parser.add_argument('--confidence', type=float)
    parser.add_argument('--recognition-model', choices=('broad', 'standard'))
    parser.add_argument('--margin-px', type=int)
    args = parser.parse_args(argv)
    names = {'display':'display_index','calibration':'calibration_source','device_index':'device_index',
             'width':'camera_width','fps':'fps','imgsz':'imgsz','confidence':'confidence',
             'recognition_model':'recognition_model','margin_px':'margin_px'}
    overrides = {new:getattr(args,old) for old,new in names.items() if getattr(args,old) is not None}
    return ScenarioConsole(args.project, setup_overrides=overrides).run()


if __name__ == '__main__':
    raise SystemExit(main())
