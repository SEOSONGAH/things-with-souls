"""Actionable guidance for the recognition and physical projection steps."""
from korean_ui import KoreanCanvas


def draw_object_guidance(ui, canvas, has_points):
    if ui.multi_object:
        return draw_multi_guidance(ui, canvas)
    painter = KoreanCanvas(canvas)
    left, width = ui.view_width + 18, canvas.shape[1] - ui.view_width - 36
    ready = ui.outline_ready()
    projecting = ui.projection is not None
    armed = projecting and ui.projection.armed_id is not None
    surface_test = projecting and getattr(ui.args, 'surface_test', False)
    content_name = getattr(ui.args, 'project_content_name', None) if projecting else None
    content_word = '영상' if content_name else '점'
    painter.text(left, 18, '수동 왜곡 · 확산 테스트' if surface_test else ('3단계 · 실제 사물에 투사' if projecting else '1단계 · 외곽선 확인'),
                 size=24, color=(117, 217, 255))
    painter.text(left, 58, '화면 고정됨 · 사물을 움직이지 마세요' if ui.frozen else '실시간 카메라 · 사물을 클릭하세요',
                 size=17, color=(157, 230, 179), max_width=width)
    if not projecting:
        title = '외곽선과 점이 보이면 확인 완료' if ready and has_points else '사물 전체가 보이게 놓아 주세요'
        action = ('① 노란 선이 원하는 사물을 감싸는지 확인\n'
                  '② 아래 「확인 완료」를 클릭\n'
                  '③ 제어창에서 「2. 투사 위치 맞추기」\n'
                  '④ 보정을 저장한 뒤 「3. 실제 사물에 투사」')
        notice = '지금 빔이 검정인 것은 정상입니다.\n이 단계는 카메라 화면에서만 확인합니다.'
    elif surface_test and armed:
        title = '외곽선 전송 중 · 조절창으로 이동'
        action = ('① 「사물 왜곡·확산 조절」 창으로 이동\n'
                  '② 실제 사물의 원·격자를 보며 모서리 조절\n'
                  '③ 조절창에서 「중심 확산」 선택\n'
                  '④ 중심·주기·밝기를 바꿔 확인')
        notice = '외곽 위치가 어긋나면 먼저 출력을 끄고\n제어창의 2단계 위치 보정을 다시 하세요.'
    elif armed:
        title = '투사 데이터 전송 중'
        action = ('① 모니터 대신 실제 사물을 보세요\n'
                  '② 빛이 원하는 면 안쪽에 비치는지 확인\n'
                  '③ 어긋나면 아래 「출력 중지」\n'
                  '④ 제어창에서 같은 대상 면으로 다시 보정')
        notice = '실물에 비친 위치를 직접 확인해야 합니다.\n카메라·빔·사물을 움직이면 다시 맞추세요.'
    else:
        title = '선택한 사물로 투사할 준비' if ready else '먼저 원하는 사물을 선택하세요'
        action = ('① 카메라 화면에서 사물을 클릭\n'
                  '② 노란 외곽선이 사물과 맞는지 확인\n'
                  '③ 아래 「실제 빔 출력 시작」 클릭\n'
                  f'④ 실제 사물에 {content_word}이 비치는지 확인')
        notice = '버튼을 누르기 전에는 빔이 검정입니다.\n이 단계에서도 처음에는 출력이 꺼져 있습니다.'
        if surface_test:
            action = ('① 노트 또는 시계를 클릭\n'
                      '② 노란 외곽선이 사물과 맞는지 확인\n'
                      '③ 아래 「실제 빔 출력 시작」 클릭\n'
                      '④ 「사물 왜곡·확산 조절」 창으로 이동')
    painter.text(left, 104, title, size=20, max_width=width)
    painter.text(left, 151, action, size=18, max_width=width)
    painter.text(left, 291, notice, size=17, color=(255, 211, 135), max_width=width)
    if not ready:
        detail = '사물이 잘리거나 선이 배경까지 잡히면 배치·조명을 바꾸고 다시 인식하세요.'
    elif surface_test:
        detail = '카메라의 점은 영역 확인용입니다.\n실제 격자·확산은 빔과 별도 조절창에서 확인하세요.'
    elif content_name:
        name = str(content_name).replace('\n', ' ').replace('\r', ' ')
        if len(name) > 32:
            name = name[:29] + '…'
        detail = f'실제 출력: {name}\n카메라의 점은 영역 확인용입니다. 영상은 빔에 나옵니다.'
    elif not has_points:
        detail = '점이 들어갈 영역이 작습니다. 제어창 설정에서 점 반경·여백을 줄여 보세요.'
    else:
        detail = '카메라의 점은 예시입니다. 실제 빔의 점은 위치·개수·크기가 다를 수 있습니다.'
    painter.text(left, 357, detail, size=16, color=(185, 196, 210), max_width=width)
    ui.projection_buttons = []

    def button(top, label, key, enabled=True, accent=False):
        rect = (left, top, left + width, top + 43)
        painter.button(rect, label, enabled=enabled, accent=accent)
        ui.projection_buttons.append((rect, key, enabled))

    if projecting:
        button(427, '출력 중지 (P)' if armed else '실제 빔 출력 시작 (P)', ord('p'),
               enabled=ready or armed, accent=True)
    else:
        button(427, '확인 완료 · 제어창으로 돌아가기', ord('q'), accent=True)
    button(482, '움직였어요 · 다시 인식 (Space)' if ui.frozen else '화면 고정 (Space)', 32)
    button(537, '카메라 배경 다시 보기 (M)' if ui.show_mask else '배경 숨기기 · 외곽선만 보기 (M)', ord('m'))
    if projecting:
        button(592, '출력 종료 · 제어창으로 돌아가기', ord('q'))
    else:
        painter.text(left, 597, 'Q: 돌아가기   S: 인식 화면 저장\nS는 투사 위치 보정을 저장하지 않습니다.', size=16, max_width=width)
    footer_y = ui.view_height + 12
    painter.text(14, footer_y, '초록 선·번호 = 외곽 후보  |  노란 선 = 선택됨  |  점 = 카메라 미리보기', size=17,
                 max_width=max(130, ui.view_width - 28))
    painter.text(14, footer_y + 30, '텀블러의 곡면 전체는 네 점 보정으로 맞출 수 없습니다.', size=16,
                 color=(255, 211, 135), max_width=max(130, ui.view_width - 28))
    if ui.source_message:
        painter.text(14, footer_y + 60, '새 카메라 영상이 없습니다. USB 연결을 확인하세요.', size=16,
                     color=(255, 151, 151), max_width=max(130, ui.view_width - 28))
    elif projecting and ui.projection.last_error:
        painter.text(14, footer_y + 60, '출력 전송 오류: ' + str(ui.projection.last_error), size=16,
                     color=(255, 151, 151), max_width=max(130, ui.view_width - 28))
    elif str(ui.message).startswith('Action failed:'):
        painter.text(14, footer_y + 60, ui.message, size=15, color=(255, 151, 151),
                     max_width=max(130, ui.view_width - 28))
    else:
        painter.text(14, footer_y + 60, '자동 추정한 경계입니다. 실제 외곽과 손잡이 구멍이 맞는지 확인하세요.',
                     size=16, max_width=max(130, ui.view_width - 28))
    return painter.finish()


def draw_multi_guidance(ui, canvas):
    painter = KoreanCanvas(canvas)
    left, width = ui.view_width + 18, canvas.shape[1] - ui.view_width - 36
    selected = sorted(ui.selected_ids)
    projecting = ui.projection is not None
    armed = projecting and bool(ui.projection.active_ids)
    slots = sorted(ui.media_library)
    painter.text(left, 18, '3단계 · 사물별 영상 투사' if projecting else '1단계 · 여러 사물 선택',
                 size=23, color=(117, 217, 255))
    painter.text(left, 58, f'선택 {len(selected)}개 / 최대 8개  ·  ' + ('전송 중' if armed else '출력 꺼짐'),
                 size=18, color=(157, 230, 179))
    painter.text(left, 88, '화면 고정 · 카메라와 사물을 움직이지 마세요' if ui.frozen else '사물을 처음 클릭하면 화면이 고정됩니다',
                 size=15, color=(185, 196, 210), max_width=width)
    painter.text(left, 120, '사물 클릭: 추가 / 다시 클릭: 선택 해제\n아래 사물 행 클릭: 사용할 영상 바꾸기',
                 size=17, max_width=width)
    painter.text(left, 177, ('등록 영상: ' + ', '.join(slots) if slots else '기본 효과 사용 · 영상은 제어창 설정에서 등록'),
                 size=14, color=(255, 211, 135), max_width=width)
    ui.projection_buttons = []
    for index, object_id in enumerate(selected):
        slot = ui.media_assignments.get(object_id)
        path = ui.media_library.get(slot)
        name = path.name if path else (getattr(ui.args, 'project_content_name', None) or '기본 효과')
        if len(name) > 18:
            name = name[:15] + '…'
        label = f'{index+1}. 사물 #{object_id} → {slot or "기본"} · {name}'
        rect = (left, 207 + index * 27, left + width, 232 + index * 27)
        painter.button(rect, label, accent=False)
        ui.projection_buttons.append((rect, ord('1') + index, True))
    if not selected:
        painter.text(left, 239, '왼쪽 영상에서 투사할 사물을 클릭하세요.\n녹색 선이 노란색으로 바뀌면 선택된 것입니다.',
                     size=17, max_width=width)
    elif len(slots) == 1 and len(selected) < 7:
        painter.text(left, 240 + len(selected) * 27, '다른 영상은 제어창 「설정」에서 B~H에 등록하세요.',
                     size=15, color=(185, 196, 210), max_width=width)

    def button(y, text, key, enabled=True, accent=False):
        rect = (left, y, left + width, y + 43)
        painter.button(rect, text, enabled=enabled, accent=accent)
        ui.projection_buttons.append((rect, key, enabled))

    if projecting:
        button(445, '전체 출력 중지 (P)' if armed else f'선택한 {len(selected)}개 사물에 출력 시작 (P)',
               ord('p'), enabled=ui.selection_ready or armed, accent=True)
    else:
        button(445, '선택 확인 완료 · 제어창으로 돌아가기', ord('q'), accent=True)
    button(498, '전체 출력 중지 · 다시 인식 (Space)' if ui.frozen else '화면 고정 (Space)', 32)
    button(551, '카메라 배경 다시 보기 (M)' if ui.show_mask else '배경 숨기기 · 외곽선만 보기 (M)', ord('m'))
    button(604, '출력 종료 · 제어창으로 돌아가기' if projecting else '제어창으로 돌아가기', ord('q'))
    footer_y = ui.view_height + 12
    painter.text(14, footer_y, '초록 선·번호 = 외곽 후보 · 노란 선 = 선택됨 · 점은 카메라 미리보기입니다.',
                 size=17, max_width=max(130, ui.view_width - 28))
    painter.text(14, footer_y + 29, '공통 평면 보정 사용 · 높이·각도·곡면이 다르면 실제 위치가 어긋날 수 있습니다.',
                 size=15, color=(255, 211, 135), max_width=max(130, ui.view_width - 28))
    notice = ui.multi_notice or '자동 추정한 경계입니다. 실제 외곽과 손잡이 구멍이 맞는지 확인한 뒤 선택하세요.'
    if ui.source_message:
        notice = '새 카메라 영상이 없습니다. USB 연결을 확인하세요.'
    elif projecting and ui.projection.last_error:
        notice = '출력 전송 오류: ' + ui.projection.last_error
    painter.text(14, footer_y + 58, notice, size=15, color=(157, 230, 179),
                 max_width=max(130, ui.view_width - 28))
    return painter.finish()
