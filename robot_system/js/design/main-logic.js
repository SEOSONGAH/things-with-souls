// 디자인 캔버스 "로봇 행동 시뮬레이터"의 Main 화면 로직 원본 (수정하지 않음). 실제 연동은 ../main.js 에서 덧붙인다.
import { DCLogic } from '../core.js';
export class MainLogic extends DCLogic {
  constructor(props) {
    super(props);
    this.state = { ltab: 'scene', rtab: 'motion', scene: 0, move: 'look', kind: 'scene', obj: 'tum', speed: 13, lead: 1, amp: 25, hold: 1, repeat: 1, shell: null, voice: false, beamOn: true, vol: 70, playing: false, live: true, view: 'iso', text: '', faces: { pot: 'calm', cal: 'calm', tum: 'calm', alm: 'calm' }, az: { pot: -33, cal: -11, tum: 12, alm: 33 }, sayId: null, bubble: '', clip: null };
    this.t = 0; this.deg = 0; this.sv = { cur: 1509, vel: 0 }; this.want = 0; this.acc = 0; this.el = {}; this.tags = {}; this.tagRefs = {}; this.faceRef = {};
    const keep = (k) => (n) => { this.el[k] = n; };
    this.r = { bubble: keep('bubble'), st: keep('st'), deg: keep('deg'), us: keep('us'), time: keep('time'), head: keep('head'), dial: keep('dial'), scrub: keep('scrub') };
    this.stageRef = (n) => { if (n && n !== this.cv) { this.cv = n; this.boot(); } };
    ['pot', 'cal', 'tum', 'alm'].forEach((id) => { this.tagRefs[id] = (n) => { this.tags[id] = n; }; });
  }
  componentDidMount() { this.up = true; this.boot(); }
  componentWillUnmount() { clearTimeout(this.wait); if (this.stage) this.stage.destroy(); this.hush(); }
  componentDidUpdate() { const s = this.shell(); if (this.stage && s !== this.painted) { this.painted = s; this.stage.paint(s); } }
  shell() { return this.state.shell || this.props.shell || 'white'; }
  boot() {
    if (this.stage || !this.cv || !this.up) return;
    const R = window.RobotSim;
    if (!R) { clearTimeout(this.wait); this.wait = setTimeout(() => this.boot(), 60); return; }
    this.R = R; this.painted = this.shell();
    this.stage = new R.Stage(this.cv, { shell: this.painted, inset: this.inset(), onFrame: (dt) => this.frame(dt), onPick: (id) => this.look(id), onMove: (id, az, end) => this.moveObj(id, az, end) });
    this.load(true, {});
  }
  inset() { return this.cv.clientWidth > 1060 ? [56, 312, 256, 304] : [50, 0, 24, 0]; }
  par(s) { return { speed: s.speed, lead: s.lead, amp: s.amp, hold: s.hold, repeat: s.repeat }; }
  make(s) {
    const R = this.R, o = {};
    if (s.kind === 'say' && this.sayArg) return R.sayClip(this.sayArg.from, s.az[this.sayArg.id], this.sayArg.id, this.sayArg.text, this.par(s));
    if (s.kind === 'move') return R.moveClip(s.move, s.az[s.obj], this.par(s));
    Object.keys(s.az).forEach((k) => { o[k] = { az: s.az[k] }; });
    return R.sceneClip(R.SCENES[s.scene], o, this.par(s));
  }
  load(play, patch) {
    if (!this.R) return;
    this.clip = this.make(Object.assign({}, this.state, patch)); this.t = 0; this.hush();
    this.setState(Object.assign({}, patch, { clip: this.clip, live: !play, playing: !!play }));
  }
  tune(patch) {
    if (this.R) { this.clip = this.make(Object.assign({}, this.state, patch)); this.t = Math.min(this.t, this.clip.len); patch = Object.assign({}, patch, { clip: this.clip }); }
    this.setState(patch);
  }
  goLive(deg) { this.hush(); if (!this.state.live) { this.sv.cur = 1509 + this.deg * this.R.US; this.sv.vel = 0; this.setState({ live: true, playing: false }); } this.want = deg; }
  look(id) { if (!this.R) return; this.goLive(this.state.az[id]); if (this.state.obj !== id) { if (this.state.kind === 'move') this.tune({ obj: id }); else this.setState({ obj: id }); } }
  moveObj(id, az, end) {
    az = Math.round(az); if (az === this.state.az[id] && !end) return;
    const a = Object.assign({}, this.state.az); a[id] = az;
    if (end) this.tune({ az: a }); else this.setState({ az: a });
    if (this.state.live && this.state.obj === id) this.want = az;
  }
  hush() { try { if (window.speechSynthesis) window.speechSynthesis.cancel(); } catch (e) {} }
  voiceOut(q) {
    if (!this.state.voice || q.who === 'user') return;
    try { const u = new SpeechSynthesisUtterance(q.text); u.lang = 'ko-KR'; u.volume = this.state.vol / 100; u.pitch = { pot: 1.35, cal: 0.85, tum: 1.1, alm: 1.6 }[q.who] || 1; u.rate = 1.08; window.speechSynthesis.cancel(); window.speechSynthesis.speak(u); } catch (e) {}
  }
  frame(dt) {
    const R = this.R, s = this.state, S = this.stage, c = this.clip; if (!c || !S) return;
    const ins = this.inset(); if (String(ins) !== this.insKey) { this.insKey = String(ins); S.setInset(ins); }
    let q = null, moving = false;
    if (!s.live) {
      if (s.playing) { this.t += dt; if (this.t >= c.len) { this.t = c.len; this.setState({ playing: false }); } }
      const d = R.sample(c, this.t); moving = Math.abs(d - this.deg) > 0.02; this.deg = d; q = R.at(c.says, this.t);
    } else {
      this.acc += dt; let n = 0; const tg = R.usOf(this.want);
      while (this.acc >= 0.02 && n < 5) { this.acc -= 0.02; R.tick(this.sv, tg, s.speed); n++; }
      if (n >= 5) this.acc = 0;
      this.deg = (this.sv.cur - 1509) / R.US; moving = this.sv.cur !== tg;
    }
    S.setDeg(this.deg);
    const eyes = {};
    if (!s.live && c.kind === 'scene') c.eyes.forEach((e) => { if (this.t >= e[2] && this.t < e[3]) eyes[e[0]] = { type: e[1], at: e[4] }; });
    else Object.keys(s.faces).forEach((id) => { eyes[id] = { type: q && q.who === id && s.faces[id] === 'calm' ? 'talk' : s.faces[id] }; });
    S.setEyes(eyes);
    S.setOrb(!s.live && c.spirit && this.t >= c.spirit[0] && this.t < c.spirit[1] ? (this.t - c.spirit[0]) / (c.spirit[1] - c.spirit[0]) : null);
    const drag = c.drag && !s.live && this.t >= c.drag.t0 && this.t <= c.drag.t1;
    if (drag) { S.place(s.obj, c.drag.A * Math.sin(2 * Math.PI * (this.t - c.drag.t0) / c.drag.P)); this.dragged = s.obj; }
    else if (this.dragged) { S.place(this.dragged, s.az[this.dragged]); this.dragged = null; }
    S.speak(q && q.who !== 'user' && s.beamOn ? q.who : null);
    if (q !== this.q) { this.q = q; this.setState({ sayId: q ? q.who : null, bubble: q ? q.text : '' }); if (q && s.playing) this.voiceOut(q); }
    Object.keys(this.tags).forEach((id) => { const n = this.tags[id], p = S.foot(id); if (n && p) n.style.transform = 'translate(' + Math.round(p.x) + 'px,' + Math.round(p.y + 20) + 'px) translateX(-50%)'; });
    const b = this.el.bubble;
    if (b) {
      if (!q) b.style.visibility = 'hidden';
      else {
        const u = q.who === 'user', p = u ? { x: ins[3] + (S.w - ins[1] - ins[3]) / 2, y: S.h - ins[2] - 14 } : S.project(q.who, 18), w = b.offsetWidth / 2;
        const h = b.offsetHeight, k = S.robot.position.clone().set(0, 150, 0).project(S.cam), hx = (k.x * 0.5 + 0.5) * S.w, hy = (-k.y * 0.5 + 0.5) * S.h;
        if (!u && Math.abs(p.x - hx) < w + 60 && p.y > hy - 70 && p.y - h < hy + 60) { const g = S.foot(q.who); p.x = g.x + w + 62; p.y = g.y + 4; }
        const x = Math.max(ins[3] + w + 10, Math.min(S.w - ins[1] - w - 10, p.x));
        b.style.visibility = 'visible'; b.style.background = u ? '#ffffff' : '#16191c'; b.style.color = u ? '#16191c' : '#ffffff';
        b.style.transform = 'translate(' + Math.round(x) + 'px,' + Math.round(p.y) + 'px) translate(-50%,-100%)';
      }
    }
    const E = this.el, set = (n, v) => { if (n && n.textContent !== v) n.textContent = v; }, d0 = Math.round(this.deg);
    set(E.deg, (d0 < 0 ? '−' : '') + Math.abs(d0) + '°'); set(E.us, R.usOf(this.deg) + ' µs'); set(E.st, moving ? '움직이는 중' : '멈춤');
    set(E.time, this.t.toFixed(1) + '초');
    if (E.head) E.head.style.left = (this.t / c.len * 100) + '%';
    if (E.scrub && document.activeElement !== E.scrub) E.scrub.value = this.t / c.len * 1000;
    if (E.dial && (document.activeElement !== E.dial || !s.live)) E.dial.value = this.deg;
  }
  paths(c) {
    const y = (d) => (30 - d / 38 * 28).toFixed(1), n = c.track.length, st = Math.max(1, Math.round(n / 400));
    let a = '', b = 'M0 ' + y(c.start || 0);
    for (let i = 0; i < n; i += st) a += (i ? 'L' : 'M') + (i / (n - 1) * 1000).toFixed(1) + ' ' + y(c.track[i]);
    c.keys.forEach((k) => { b += 'H' + (k[0] / c.len * 1000).toFixed(1) + 'V' + y(k[1]); });
    return [a, b + 'H1000'];
  }
  renderVals() {
    const s = this.state, R = this.R, c = s.clip, INK = '#16191c', MUTE = '#5b656d', ON = '#e3e8eb';
    const ids = ['pot', 'cal', 'tum', 'alm'], NAME = { pot: '화분', cal: '캘린더', tum: '텀블러', alm: '알람시계', user: '사용자' };
    const sc = R ? R.SCENES : [], mv = R ? R.MOVES : [], M = mv.find((m) => m.id === s.move) || {};
    const fmt = (d) => (d < 0 ? '−' : '') + Math.abs(d) + '°';
    const S = (label, k, min, max, step, text) => ({ label, min, max, step, text, val: s[k], fill: ((s[k] - min) / (max - min) * 100) + '%', set: (e) => this.tune({ [k]: +e.target.value }) });
    const sl = [S('빠르기', 'speed', 3, 40, 1, 'S' + s.speed + ' · 초당 ' + Math.round(s.speed * 50 * 0.09) + '°')];
    if (s.kind === 'move') {
      if (!M.aim || s.move === 'follow') sl.push(S('움직임 폭', 'amp', 5, 35, 1, '±' + s.amp + '°'));
      if (s.move !== 'follow') sl.push(S('머무는 시간', 'hold', 0.2, 3, 0.1, s.hold.toFixed(1) + '초'));
      sl.push(S('반복', 'repeat', 1, 5, 1, s.repeat + '번'));
    } else sl.push(S('말하기 전에 미리 돌기', 'lead', 0, 2, 0.1, s.lead.toFixed(1) + '초'));
    const late = c ? c.says.filter((x) => x.late) : [], p = c ? this.paths(c) : ['M0 30H1000', 'M0 30'];
    let nh = '늦는 대사 없음', nb = '말하기 전에 모두 그 사물 앞에 도착합니다.';
    if (s.kind === 'move') { nh = '끝까지 ' + (c ? c.len.toFixed(1) : 0) + '초'; nb = '화분에서 알람시계까지 도는 데 ' + (R ? R.travel(s.az.pot, s.az.alm, s.speed).toFixed(1) : 0) + '초 걸립니다.'; }
    else if (late.length) { nh = '늦는 대사 ' + late.length + '개'; nb = NAME[late[0].who] + ' 대사에 ' + late[0].late.toFixed(1) + '초 늦습니다. 더 빠르게 하거나 더 일찍 돌려 주세요.'; }
    const name = s.kind === 'scene' ? (sc[s.scene] ? sc[s.scene].name : '') : s.kind === 'say' ? NAME[this.sayArg ? this.sayArg.id : s.obj] + ' 말하기' : M.name + (M.aim ? ' · ' + NAME[s.obj] : '');
    const tab = (cur, k, n, key) => ({ name: n, on: cur === k, bg: cur === k ? '#ffffff' : 'transparent', line: cur === k ? INK : 'transparent', ink: cur === k ? INK : MUTE, pick: () => this.setState({ [key]: k }) });
    return {
      stageRef: this.stageRef, bubbleRef: this.r.bubble, stRef: this.r.st, degRef: this.r.deg, usRef: this.r.us, timeRef: this.r.time, headRef: this.r.head, dialRef: this.r.dial, scrubRef: this.r.scrub,
      bubble: s.bubble,
      views: [['iso', '전체'], ['robot', '로봇'], ['front', '정면'], ['top', '위에서']].map(([k, n]) => ({ name: n, on: s.view === k, bg: s.view === k ? ON : 'transparent', pick: () => { this.setState({ view: k }); if (this.stage) this.stage.setView(k); } })),
      ltabs: [tab(s.ltab, 'scene', '장면', 'ltab'), tab(s.ltab, 'move', '행동', 'ltab')],
      rtabs: [tab(s.rtab, 'motion', '움직임', 'rtab'), tab(s.rtab, 'face', '표정', 'rtab'), tab(s.rtab, 'sound', '소리', 'rtab')],
      items: s.ltab === 'scene' ? sc.map((x, i) => { const on = s.kind === 'scene' && s.scene === i; return { name: x.name, desc: '대사 ' + x.says.length + '개', len: x.len + '초', on, bg: on ? ON : 'transparent', pick: () => this.load(true, { kind: 'scene', scene: i }) }; })
        : mv.map((x) => { const on = s.kind === 'move' && s.move === x.id; return { name: x.name, desc: x.desc, len: '', on, bg: on ? ON : 'transparent', pick: () => this.load(true, { kind: 'move', move: x.id }) }; }),
      objs: ids.map((id) => ({ name: NAME[id], deg: fmt(s.az[id]), on: s.obj === id, bg: s.obj === id ? ON : 'transparent', tagBg: s.sayId === id ? '#1f6f93' : 'rgba(255,255,255,.92)', tagInk: s.sayId === id ? '#ffffff' : INK, chipBg: s.obj === id ? INK : '#eceff1', chipInk: s.obj === id ? '#ffffff' : INK, tagRef: this.tagRefs[id], look: () => this.look(id), select: () => this.setState({ obj: id }) })),
      resetObjs: () => { if (!this.stage) return; const a = {}; ids.forEach((k) => { a[k] = R.OBJ[k].az; this.stage.place(k, a[k], R.OBJ[k].r); }); this.tune({ az: a }); },
      isMotion: s.rtab === 'motion', isFace: s.rtab === 'face', isSound: s.rtab === 'sound',
      onDial: (e) => { if (R) this.goLive(+e.target.value); },
      propTitle: s.kind === 'scene' ? '장면 움직임' : s.kind === 'say' ? '말할 때 움직임' : M.name || '',
      sliders: sl, noteHead: nh, noteBody: nb, noteBg: late.length ? '#fbe6da' : '#eceff1', noteInk: late.length ? '#7a2e0c' : INK,
      isWhite: this.shell() === 'white', isBlack: this.shell() === 'black', ringW: this.shell() === 'white' ? '3px solid #1f6f93' : '1px solid #9aa4ab', ringB: this.shell() === 'black' ? '3px solid #1f6f93' : '1px solid #9aa4ab',
      setWhite: () => this.setState({ shell: 'white' }), setBlack: () => this.setState({ shell: 'black' }),
      faces: R ? Object.keys(R.EXPR).map((k) => ({ name: R.EXPR[k].name, on: s.faces[s.obj] === k, line: s.faces[s.obj] === k ? INK : 'transparent', ref: this.faceRef[k] || (this.faceRef[k] = (n) => { if (n) R.drawEyes(n.getContext('2d'), n.width, n.height, { type: k }); }), pick: () => { this.setState({ faces: Object.assign({}, s.faces, { [s.obj]: k }) }); if (!s.live) this.goLive(this.deg); } })) : [],
      voice: s.voice, setVoice: (e) => { if (!e.target.checked) this.hush(); this.setState({ voice: e.target.checked }); }, beamOn: s.beamOn, setBeamOn: (e) => this.setState({ beamOn: e.target.checked }),
      vol: s.vol, volText: s.vol + '%', setVol: (e) => this.setState({ vol: +e.target.value }),
      toggle: () => { if (!c) return; if (s.playing) { this.hush(); this.setState({ playing: false }); } else { if (this.t >= c.len) this.t = 0; this.setState({ playing: true, live: false }); } },
      playLabel: s.playing ? '멈추기' : '재생', playPath: s.playing ? 'M4 2h4v14H4zM10 2h4v14h-4z' : 'M4 1.8v14.4L16 9z',
      clipName: name, lenText: c ? c.len.toFixed(1) + '초' : '', caption: s.bubble ? NAME[s.sayId] + ': ' + s.bubble : s.kind === 'scene' ? '말하기 ' + s.lead.toFixed(1) + '초 전에 그 사물 쪽으로 돕니다' : s.kind === 'move' ? M.desc || '' : '',
      blocks: c ? c.says.map((x) => ({ name: x.late ? x.late.toFixed(1) + '초 늦음' : NAME[x.who], x: (x.t0 / c.len * 100) + '%', w: ((x.t1 - x.t0) / c.len * 100) + '%', bg: x.late ? '#b8420f' : x.who === 'user' ? '#ffffff' : '#1f6f93', ink: !x.late && x.who === 'user' ? INK : '#ffffff' })) : [],
      pathReal: p[0], pathWant: p[1],
      onScrub: (e) => { if (!c) return; this.t = e.target.value / 1000 * c.len; this.hush(); if (s.live || s.playing) this.setState({ live: false, playing: false }); },
      obj: s.obj, setObj: (e) => this.setState({ obj: e.target.value }), text: s.text, setText: (e) => this.setState({ text: e.target.value }),
      say: (e) => { e.preventDefault(); const t = s.text.trim(); if (!t || !R) return; this.sayArg = { from: this.deg, id: s.obj, text: t }; this.load(true, { kind: 'say', text: '' }); }
    };
  }
}
