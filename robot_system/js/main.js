// PC 시뮬레이터 = 본체(host). 디자인 로직은 그대로 두고, 실물 연동만 덧붙인다.
//  - 태블릿 명령 받기 (look/aim/say/move/scene/halt/speed/vol/off)
//  - 로봇 상태를 태블릿에 알리기 (state, 10Hz)
//  - 서보 목표를 server.py 로 보내기 → server.py 가 파이 tumbler(/api/servo)로 전달
//  - 프로젝터(output)로 표정/대사 큐 보내기
import { html, mount, Link, keepAwake, NAME } from './core.js';
import { MainLogic } from './design/main-logic.js';
import { camsTemplate, pipTemplate, mapTemplate, drawSpeakerOverlay, DepthSource, ourId } from './cams.js';
import { DemoKit, demoTemplate } from './demo.js';

const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const MAP = !!window.MAP_MODE; // mapping.html: 수동 맵핑 화면

class Host extends MainLogic {
  setState(p, cb) {
    if (p && typeof p === 'object') {
      try {
        if ('hw' in p) localStorage.setItem('gt.hw', p.hw ? '1' : '0');
        if ('camView' in p) localStorage.setItem('gt.cam', p.camView ? '1' : '0');
      } catch (e) { /* 저장 못 해도 동작엔 지장 없음 */ }
    }
    return super.setState(p, cb);
  }
  constructor(props) {
    super(props);
    // 실제 시스템 기본값: 목소리 켜기
    const keep = (k, d) => { try { const v = localStorage.getItem('gt.' + k); return v == null ? d : v === '1'; } catch (e) { return d; } };
    // 서버를 다시 열 때에는 항상 화면만 모드에서 시작한다.
    this.state = Object.assign(this.state, { voice: true, off: false, hw: false, net: 0, camView: MAP, spkFail: false, depUrlDraft: '', leftTab: 'face', ltab: 'move', kind: 'move', faceAll: new URLSearchParams(location.search).get('face') === 'smile' ? 'smile' : '' }); // 왼쪽 탭: 음성 / 행동 / 표정 ('장면'은 뺌)
    this.sent = { key: '', at: 0 }; this.lastState = 0; this.lastEyes = '';
    this.link = new Link('host', (m) => this.onCmd(m));
    this.link.watch((link) => {
      if (link.up && !this.wasUp && this.demo) this.demo.relink(); this.wasUp = link.up; // 서버가 다시 붙으면 표정 인식 다시 켜기
      if (this.state.hw && (!link.up || !link.info.ok)) {
        this.sent.key = '';
        this.setState({ hw: false, net: Date.now() });
      } else this.setState({ net: Date.now() });
    });
    // 시나리오 영상 (videos/ 폴더)
    this.state.videos = []; this.state.scenMsg = ''; this.state.scenTab = 1;
    this.state.scenDelay = 0; // 바로 재생으로 고정 (고르는 버튼은 뺌)
    this.state.scenTurn = true; this.state.scenLoop = false; // 사물 쪽으로 돌린 뒤 재생 = 항상 켜짐, 반복 재생 = 꺼짐
    this.loadVideos();
    if (!MAP) this.demo = new DemoKit(this); // 라이브 시연: S3 이어 재생, 자동 시작, 웃음 따라하기
    // 카메라 보기에서 ← → 로 머리 돌리기, Enter 로 저장
    window.addEventListener('keydown', (e) => {
      if (!this.state.camView || /INPUT|SELECT|TEXTAREA/.test((document.activeElement || {}).tagName || '')) return;
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') { e.preventDefault(); this.calJog(e.key === 'ArrowLeft' ? -1 : 1, e.shiftKey ? 5 : 1); }
      else if (e.key === 'Enter') { e.preventDefault(); this.calSave(); }
    });
    fetch('/api/info').then((r) => r.json()).then((j) => this.setState({ ips: j.ips || [], port: j.port })).catch(() => {});
    // 카메라
    this.spkTry = 0; this.cvs = {};
    this.spkCanvas = (n) => { this.cvs.big = n; }; this.pipCanvas = (n) => { this.cvs.pip = n; };
    this.depth = new DepthSource(() => this.setState({ net: Date.now() }));
    this.depVideo = (n) => { if (n) this.depth.attach(n); else this.depth.stop(); };
    // 창이 가려지거나 다른 앱을 봐도 로봇 명령이 멈추지 않게 (requestAnimationFrame 이 멈출 때 대신 돌림)
    this.bg = setInterval(() => {
      if (!document.hidden || !this.stage) { this.bgLast = 0; return; }
      const n = performance.now(); this.stage.frame(this.bgLast ? Math.min(0.06, (n - this.bgLast) / 1000) : 0); this.bgLast = n;
    }, 40);
  }

  // ---- 태블릿에서 온 명령
  onCmd(m) {
    if (m.type === 'config') { if (!this.sceneInit) { this.sceneInit = true; if (m.scene) this.state.scenTab = m.scene; } this.cfg = m; this.cfgPending = true; this.applyCfg(); if (this.demo) this.demo.syncScene(); this.setState({ net: Date.now() }); return; }
    if (!this.R) return;
    const s = this.state, R = this.R, ok = (id) => id && R.OBJ[id];
    if (m.type === 'pi') return; // 상태 표시는 Link.info 로
    if (m.type === 'emotion') { if (this.demo) this.demo.onEmotion(m); return; }
    if (s.off && m.cmd !== 'off' && m.cmd !== 'hello' && m.cmd !== 'speed' && m.cmd !== 'vol') return; // 힘 빠진 동안은 무시
    switch (m.cmd) {
      case 'hello': this.pushState(true); break;
      case 'demo': if (this.demo) this.demo.remote(m); break; // 조종기에서 인식 켜기/끄기, 시나리오 재생
      case 'look': if (ok(m.obj)) this.look(m.obj); break;
      case 'aim': this.goLive(clamp(+m.deg || 0, -R.LIMIT, R.LIMIT)); break;
      case 'say': {
        const id = ok(m.obj) ? m.obj : s.obj, t = String(m.text || '').trim().slice(0, 200); if (!t) break;
        this.sayArg = { from: this.deg, id, text: t }; this.load(true, { kind: 'say', obj: id, text: '' }); break;
      }
      case 'move': {
        if (!R.MOVES.find((x) => x.id === m.id)) break;
        const p = { kind: 'move', move: m.id, ltab: 'move' };
        if (ok(m.obj)) p.obj = m.obj; if (m.speed) p.speed = clamp(+m.speed, 3, 40);
        this.load(true, p); break;
      }
      case 'scene': if (R.SCENES[m.i]) this.load(true, { kind: 'scene', scene: m.i, ltab: 'scene' }); break;
      case 'halt': this.hush(); if (this.state.live) this.want = this.deg; else this.goLive(this.deg); break;
      case 'speed': this.tune({ speed: clamp(+m.v || 13, 3, 40) }); break;
      case 'vol': this.setState({ vol: clamp(+m.v || 0, 0, 100) }); break;
      case 'off': this.setOff(!!m.on); break;
    }
  }
  // ---- 설정 (서버 robot_config.json 에 저장, 태블릿과 공유)
  applyCfg() {
    if (!this.cfgPending || !this.R || !this.stage || !this.cfg) return;
    this.cfgPending = false;
    const pose = this.cfg.pose || {};
    Object.keys(pose).forEach((k) => { const g = this.stage.objs[k], q = pose[k] || {}; if (g) this.stage.place(k, g.az, q.r || g.r, q.yaw != null ? q.yaw : null); });
    const az = this.cfg.az; if (!az) return;
    const a = Object.assign({}, this.state.az); let ch = false;
    Object.keys(a).forEach((k) => { if (typeof az[k] === 'number' && az[k] !== a[k]) { a[k] = Math.max(-this.R.LIMIT, Math.min(this.R.LIMIT, az[k])); this.stage.place(k, a[k]); ch = true; } });
    if (ch) this.tune({ az: a });
  }
  saveCfg(patch) { this.link.send(Object.assign({ type: 'config' }, patch)); }
  moveObj(id, az, end) { super.moveObj(id, az, end); if (end) this.saveCfg({ az: { [id]: Math.round(az) } }); }
  // 파이 실제 펄스 → 우리 각도 (server.py from_us 와 같은 식)
  degOfUs(us) { const c = this.cfg || {}; let u = us - (c.trim || 0); if (c.invert) u = 2 * 1509 - u; return (u - 1509) * 0.09; }
  // 카메라 화면의 가로 위치(0~1)를 가운데로 오게 하는 각도
  degAtFrac(fx) {
    const pi = this.link.info || {}; if (pi.current == null) return null;
    const cam = pi.cam || { invert: true, upf: 520 }, sign = cam.invert ? -1 : 1;
    return this.degOfUs(pi.current + sign * (fx - 0.5) * (cam.upf || 520));
  }
  loadVideos() {
    if (location.protocol === 'file:') return;
    fetch('api/videos', { cache: 'no-store' }).then((r) => r.json()).then((j) => this.setState({ videos: j.videos || [] })).catch(() => {});
  }
  // 영상 재생: (사물 쪽으로 돌리기) → (지연) → 빔프로젝터 화면에 재생
  // objForce: 이어 재생이 사물을 직접 정할 때. fromSeq 가 아니면(사람이 누르면) 이어 재생을 그만둔다
  async playVideo(item, objForce, fromSeq) {
    if (!fromSeq && this.demo) this.demo.cancel();
    const token = (this.playToken = (this.playToken || 0) + 1), s = this.state;
    const say = (t) => { if (token === this.playToken) this.setState({ scenMsg: t }); };
    const obj = objForce || s.obj, az = obj && s.az ? s.az[obj] : null;
    if (s.scenTurn && typeof az === 'number') {
      say(NAME[obj] + ' 쪽으로 도는 중…');
      this.calGo(az);
      const t0 = Date.now();
      while (Date.now() - t0 < 4000) {
        await new Promise((r) => setTimeout(r, 120));
        if (token !== this.playToken) return;
        const pi = this.link.info || {}, simOk = Math.abs(this.deg - az) <= 1;
        const piOk = !pi.ok || typeof pi.deg !== 'number' || Math.abs(pi.deg - az) <= 1.5;
        if (simOk && piOk && Date.now() - t0 > 300) break; // 시뮬(과 실물)이 사물 앞에 도착하면 재생
      }
    }
    if (s.scenDelay > 0) {
      for (let k = s.scenDelay; k > 0; k--) { say(k + '초 뒤 재생'); await new Promise((r) => setTimeout(r, 1000)); if (token !== this.playToken) return; }
    }
    const info = this.link.info || {};
    const sent = this.link.send({ type: 'video', action: 'play', src: item.src, file: item.file, obj, loop: !!this.state.scenLoop });
    if (!sent) return say('서버 연결을 확인하고 다시 눌러 주세요.');
    say(info.workbench ? '투사 작업실로 전송 · ' + item.title :
        info.outputs ? '재생: ' + item.title : '재생 전송 · 투사 작업실을 확인하세요.');
  }
  // 음성: 시나리오 영상에 들어 있는 목소리만 PC 소리로 튼다 (빔 화면은 건드리지 않음). 켜져 있으면 스피커를 그 사물 쪽으로 먼저 돌린다
  async playVoice(x) {
    if (this.demo) this.demo.cancel();
    this.stopVoice();
    const token = (this.voiceToken = (this.voiceToken || 0) + 1), s = this.state, az = x.obj && s.az ? s.az[x.obj] : null;
    const a = this.voiceEl = new Audio(x.src); a.volume = Math.max(0, Math.min(1, (s.vol == null ? 100 : s.vol) / 100));
    a.onended = a.onerror = () => { if (this.voiceEl === a) { this.voiceEl = null; this.setState({ voiceOn: '' }); } };
    this.setState({ voiceOn: x.src, obj: x.obj || s.obj });
    if (s.scenTurn && typeof az === 'number') {
      this.calGo(az);
      const t0 = Date.now();
      while (Date.now() - t0 < 4000) {
        await new Promise((r) => setTimeout(r, 120));
        if (token !== this.voiceToken) return;
        const pi = this.link.info || {}, simOk = Math.abs(this.deg - az) <= 1, piOk = !pi.ok || typeof pi.deg !== 'number' || Math.abs(pi.deg - az) <= 1.5;
        if (simOk && piOk && Date.now() - t0 > 300) break;
      }
    }
    if (token !== this.voiceToken) return;
    a.play().catch(() => { if (this.voiceEl === a) { this.voiceEl = null; this.setState({ voiceOn: '' }); } });
  }
  stopVoice() { this.voiceToken = (this.voiceToken || 0) + 1; if (this.voiceEl) { this.voiceEl.pause(); this.voiceEl = null; } if (this.state.voiceOn) this.setState({ voiceOn: '' }); }
  // 표정: 같은 표정을 네 사물에 한꺼번에 띄운다 (사물마다 자기 영상)
  playFaceAll(kind) {
    if (this.demo) this.demo.cancel();
    this.playToken = (this.playToken || 0) + 1;
    const isPic = (x) => /\.(jpe?g|png)$/i.test(x.file);
    const all = (this.state.videos || []).filter((x) => x.scen === 'face' && x.obj && ((x.kind || (['basic', 'blink', 'left', 'right', 'smile'].find((k) => String(x.file || '').toLowerCase().includes(k)) || '')) === kind || (kind === 'basic' && /blink/i.test(String(x.file || '')))));
    const items = ['pot', 'cal', 'tum', 'alm'].map((o) => all.find((x) => x.obj === o && !isPic(x)) || all.find((x) => x.obj === o)).filter(Boolean); // 사물마다 하나, 영상이 있으면 영상
    let sent = 0;
    items.forEach((x) => { if (this.link.send({ type: 'video', action: 'play', src: x.src, file: x.file, obj: x.obj, keep: sent > 0, loop: !/\.(jpe?g|png)$/i.test(x.file) })) sent++; });
    this.setState({ faceAll: kind, scenMsg: !items.length ? '이 표정 파일이 없어요.' : !sent ? '서버 연결을 확인하고 다시 눌러 주세요.' : '네 사물에 띄움 · ' + items.length + '개' });
  }
  pauseVideo() { if (this.demo) this.demo.cancel(); this.playToken = (this.playToken || 0) + 1; this.link.send({ type: 'video', action: 'pause' }); this.setState({ scenMsg: '정지 · 그 장면에서 멈춤' }); }
  setLoop(on) { try { localStorage.setItem('gt.loop', on ? '1' : '0'); } catch (e) {} this.setState({ scenLoop: on }); this.link.send({ type: 'video', action: 'loop', loop: on }); }
  stopVideo() { if (this.demo) this.demo.cancel(); if (this.state.faceAll) this.setState({ faceAll: '' }); this.playToken = (this.playToken || 0) + 1; this.link.send({ type: 'video', action: 'stop' }); this.setState({ scenMsg: '화면 끔' }); }
  calGo(deg) { if (deg == null || !this.R) return; if (!this.state.hw && this.link.info.ok) this.setState({ hw: true }); this.sent.key = ''; this.goLive(Math.max(-this.R.LIMIT, Math.min(this.R.LIMIT, Math.round(deg * 2) / 2))); }
  calJog(dir, step) { // dir -1: 화면 왼쪽으로, +1: 오른쪽으로
    const base = this.state.live ? this.want : this.deg;
    const a = this.degAtFrac(0.4), b = this.degAtFrac(0.5), lsign = a != null && b != null && a !== b ? Math.sign(a - b) : -1;
    this.calGo(base + (dir < 0 ? lsign : -lsign) * step);
  }
  calSave() {
    const id = this.state.calObj || this.state.obj, d = Math.round((this.state.live ? this.want : this.deg) * 2) / 2;
    const a = Object.assign({}, this.state.az, { [id]: d }); if (this.stage) this.stage.place(id, d);
    this.tune({ az: a }); this.saveCfg({ az: { [id]: d } }); this.setState({ calSaved: id, calSavedAt: Date.now() });
  }
  setOff(on) {
    if (on === this.state.off) return;
    if (on) { this.hush(); if (!this.state.live) this.goLive(this.deg); this.sv.vel = 0; this.sv.cur = Math.round(1509 + this.deg * this.R.US); this.want = this.deg; }
    this.setState({ off: on }); this.sent.key = '';
  }

  // 페이지를 열자마자 장면이 재생되지 않게: 첫 load 는 멈춘 상태로
  load(play, patch) { if (!this.booted) { this.booted = true; play = false; } return super.load(play, patch); }

  // 지금 로봇에 보내는 목표 각도: 실시간이면 want, 재생 중이면 클립의 마지막 지난 키
  target() {
    const c = this.clip; if (!c || this.state.live) return this.want;
    let d = c.start || 0; for (const k of c.keys) { if (k[0] <= this.t + 1e-6) d = k[1]; else break; } return d;
  }

  frame(dt) {
    if (this.cfgPending) this.applyCfg();
    if (this.stage) { // 사물 배치 편집 (기즈모)
      if (!this.stage.o.onPose) this.stage.o.onPose = (id, p) => this.saveCfg({ pose: { [id]: p } });
      if (this.stage.editOn !== !!this.state.editObjs || this.stage.sel !== this.state.obj) this.stage.edit(!!this.state.editObjs, this.state.obj);
    }
    // 화면이 느려도(프레임이 적어도) 실제 시간대로 진행 → 실물 로봇 타이밍이 늦어지지 않게
    const n = performance.now(); if (this.lastN) dt = Math.min(0.25, (n - this.lastN) / 1000); this.lastN = n;
    super.frame(dt);
    // 사람이 웃는 동안은 3D 화면의 사물 눈도 모두 웃는 눈으로
    const fa = this.demo && this.demo.smiling ? 'smile' : ['smile', 'left', 'right'].includes(this.state.faceAll) ? this.state.faceAll : ''; // 표정 버튼(왼쪽·오른쪽 보기, 웃음)도 3D 눈에 반영
    if (this.stage && fa) this.stage.setEyes({ pot: { type: fa }, cal: { type: fa }, tum: { type: fa }, alm: { type: fa } });
    if (!this.R || !this.clip) return;
    const s = this.state, R = this.R, now = performance.now(), tg = this.target();
    // 서보 명령 (바뀔 때 + 2초마다 다시)
    if (s.hw && this.link.info.ok) {
      const us = R.usOf(tg), key = s.off ? 'off' : us + '/' + s.speed;
      if (key !== this.sent.key || now - this.sent.at > 2000) {
        this.link.send(s.off ? { type: 'servo', off: true } : { type: 'servo', controlId: this.link.info.controlId, us, deg: Math.round(tg * 10) / 10, speed: s.speed });
        this.sent = { key, at: now };
      }
    }
    // 태블릿용 상태 (10Hz)
    if (now - this.lastState > 100) this.pushState();
    // 스피커 카메라 위 표시
    const pi = this.link.info || {}, spk = this.q && this.q.who !== 'user' ? this.q.who : null;
    ['big', 'pip'].forEach((k) => {
      const c = this.cvs[k]; if (!c || !c.clientWidth) return;
      const r = Math.min(2, window.devicePixelRatio || 1), w = Math.round(c.clientWidth * r), h = Math.round(c.clientHeight * r);
      if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
      const st = this.state, cfgI = this.cfg || {}, sel = st.camView ? (st.calObj || st.obj) : null;
      const objs = ['pot', 'cal', 'tum', 'alm'].map((id) => ({ id, name: NAME[id], deg: (st.az || {})[id], sel: id === sel }));
      drawSpeakerOverlay(c.getContext('2d'), w, h, st.spkFail ? null : pi, spk, objs, !!cfgI.invert, MAP);
    });
    // 프로젝터용 표정 (바뀔 때만)
    const eyes = this.stage ? this.stage.eyes : {}, ek = JSON.stringify(eyes);
    if (ek !== this.lastEyes) { this.lastEyes = ek; this.link.send({ type: 'cue', event: 'eyes', eyes }); }
  }
  pushState() {
    this.lastState = performance.now();
    const s = this.state, c = this.clip, q = this.q;
    this.link.send({ type: 'state', deg: Math.round(this.deg * 10) / 10, target: Math.round(this.target() * 10) / 10, speed: s.speed, vol: s.vol, off: s.off, obj: s.obj,
      kind: s.kind, move: s.move, scene: s.scene, playing: s.playing, live: s.live, t: Math.round(this.t * 10) / 10, len: c ? c.len : 0,
      saying: q && q.who !== 'user' ? { who: q.who, text: q.text } : null, az: s.az, demo: this.demo ? this.demo.share() : null });
  }
  // 대사가 바뀌면 프로젝터에도 알린다
  componentDidUpdate(pp, ps) {
    super.componentDidUpdate && super.componentDidUpdate(pp, ps);
    if (ps && ps.bubble !== this.state.bubble) {
      const q = this.q;
      this.link.send(q ? { type: 'cue', event: 'speak', who: q.who, name: NAME[q.who], text: q.text } : { type: 'cue', event: 'end' });
      this.pushState();
    }
  }

  renderVals() {
    const v = super.renderVals(), s = this.state, L = this.link, pi = L.info || {};
    const tabs = (L.info.remotes || 0);
    const checking = pi.enabled == null || pi.checking;
    v.netDot = !L.up || !pi.enabled || checking ? '#b9c2c8' : pi.ok ? '#2f9e6a' : '#d08a1f';
    v.netText = !L.up ? (location.protocol === 'file:' ? '혼자 보기 (서버 없음)' : '서버 연결 중…')
      : checking ? '파이 확인 중 · 태블릿 ' + tabs
      : !pi.enabled ? '파이 연결 꺼짐 · 태블릿 ' + tabs
      : pi.ok ? '실물 연결됨' + (pi.current != null ? ' · ' + pi.deg + '°' : '') + ' · 태블릿 ' + tabs
      : '실물 응답 없음 · 태블릿 ' + tabs;
    v.netTitle = pi.enabled === false ? '파이 연결 꺼짐' : pi.msg || '';
    v.hwOn = !!pi.ok && s.hw;
    v.toggleHw = () => { if (!pi.ok) return; this.sent.key = ''; this.setState({ hw: !s.hw }); };
    v.hwName = v.hwOn ? '실물 따라 움직임' : '화면만';
    v.isOff = s.off; v.wake = () => this.setOff(false);
    // 보기 버튼에 "카메라" 추가
    v.views = v.views.map((x) => Object.assign({}, x, { on: x.on && !s.camView, bg: s.camView ? 'transparent' : x.bg, pick: () => { this.setState({ camView: false }); x.pick(); } }));
    v.views.push({ name: '카메라', on: s.camView, bg: s.camView ? '#e3e8eb' : 'transparent', pick: () => this.setState({ camView: !s.camView }) });
    v.views.push({ name: s.editObjs ? '배치 끝내기' : '사물 배치', on: !!s.editObjs, bg: s.editObjs ? '#f2c14e' : 'transparent', pick: () => this.setState({ editObjs: !s.editObjs, camView: false }) });
    v.camView = s.camView; v.openCams = () => this.setState({ camView: true });
    // 스피커 카메라 (파이 tumbler 영상을 server.py 가 중계)
    const camOk = L.up && pi.enabled;
    v.spkSrc = camOk ? '/cam/speaker?r=' + this.spkTry : null;
    v.spkLive = camOk && pi.ok && !s.spkFail;
    v.spkStatus = !L.up ? '서버 없음' : checking ? '파이 확인 중' : !pi.enabled ? '파이 연결 꺼짐' : !pi.ok ? '파이 응답 없음' : s.spkFail ? '다시 연결 중' : '실시간';
    v.spkEmpty = !L.up ? '서버(start)를 켜면 보여요' : pi.enabled === false ? 'PC에서 파이 연결을 꺼 두었어요' : '파이 카메라를 기다리는 중…';
    v.spkLoad = () => { if (s.spkFail) this.setState({ spkFail: false }); };
    v.spkErr = () => { this.setState({ spkFail: true }); clearTimeout(this.spkT); this.spkT = setTimeout(() => { this.spkTry++; this.setState({ spkFail: false }); }, 2500); };
    v.spkCanvas = this.spkCanvas; v.pipCanvas = this.pipCanvas;
    const mapped = (pi.objects || []).filter((o) => ourId(o) && typeof o.deg === 'number');
    v.canSync = mapped.length > 0;
    v.syncAz = () => {
      const a = Object.assign({}, s.az);
      mapped.forEach((o) => { const id = ourId(o); a[id] = Math.round(Math.max(-this.R.LIMIT, Math.min(this.R.LIMIT, o.deg))); if (this.stage) this.stage.place(id, a[id]); });
      this.tune({ az: a }); this.saveCfg({ az: a });
    };
    const r0 = v.resetObjs; v.resetObjs = () => { r0(); if (this.R) { const a = {}, po = {}; Object.keys(this.R.OBJ).forEach((k) => { a[k] = this.R.OBJ[k].az; po[k] = { r: this.R.OBJ[k].r, yaw: null }; if (this.stage) this.stage.place(k, a[k], po[k].r, null); }); this.saveCfg({ az: a, pose: po }); } };
    v.netText += ' ›';
    // 맞추기 (캘리브레이션)
    const cfg = this.cfg || {}, calId = s.calObj || s.obj;
    v.calObjs = ['pot', 'cal', 'tum', 'alm'].map((k) => ({ name: NAME[k], deg: (s.az[k] < 0 ? '−' : '') + Math.abs(s.az[k]) + '°', on: calId === k, pick: () => { this.setState({ calObj: k, obj: k }); this.calGo(s.az[k]); } }));
    v.calName = NAME[calId];
    v.calJog = (dir, step) => () => this.calJog(dir, step);
    v.calCenter = () => this.calGo(0);
    v.calSave = () => this.calSave();
    v.calDone = s.calSaved && Date.now() - s.calSavedAt < 2500 ? NAME[s.calSaved] + ' 저장됨' : '';
    if (v.calDone) { clearTimeout(this.calT); this.calT = setTimeout(() => this.setState({ net: Date.now() }), 2600); }
    v.camClick = (e) => { const b = e.currentTarget.getBoundingClientRect(); this.calGo(this.degAtFrac((e.clientX - b.left) / b.width)); };
    v.inv = !!cfg.invert; v.toggleInv = () => this.saveCfg({ invert: !cfg.invert });
    v.trimText = (cfg.trim > 0 ? '+' : cfg.trim < 0 ? '−' : '') + Math.abs(cfg.trim || 0) + 'µs';
    v.trimBy = (d) => () => { if (!s.hw && pi.ok) this.setState({ hw: true }); this.saveCfg({ trim: (cfg.trim || 0) + d }); };
    // 태블릿 주소
    v.showLinks = !!s.showLinks; v.toggleLinks = () => this.setState({ showLinks: !s.showLinks });
    const ip = (s.ips || [])[0], port = s.port || location.port;
    v.links = ip ? [['행동 고르기', 'http://' + ip + ':' + port + '/behaviors.html'], ['현장 조종기', 'http://' + ip + ':' + port + '/remote.html']] : [];
    // 깊이 카메라
    const D = this.depth, src = D.src;
    v.depKind = src.kind; v.depUrl = src.url || ''; v.depVideo = this.depVideo;
    v.depSel = src.kind === 'device' ? 'device:' + (src.id || '') : src.kind;
    v.depDevices = D.devices.map((d, i) => ({ id: d.deviceId, name: d.label || ('카메라 ' + (i + 1)) }));
    if (src.kind === 'device' && !v.depDevices.find((d) => d.id === src.id)) v.depDevices.push({ id: src.id || '', name: src.name || '고른 카메라' });
    v.depLive = (src.kind === 'device' && !!D.stream) || (src.kind === 'url' && !!src.url);
    v.depStatus = src.kind === 'none' ? '연결 전' : src.kind === 'url' ? (src.url ? '주소 영상' : '주소를 넣어 주세요') : D.err ? D.err : D.stream ? 'PC 카메라' : '여는 중…';
    v.depPick = (e) => {
      const val = e.target.value;
      if (val === 'none') D.set({ kind: 'none' });
      else if (val === 'url') { D.set({ kind: 'url', url: src.url || '' }); this.setState({ depUrlDraft: src.url || '' }); }
      else { const id = val.slice(7), d = v.depDevices.find((x) => x.id === id); D.set({ kind: 'device', id, name: d ? d.name : '' }); }
    };
    v.depUrlDraft = s.depUrlDraft; v.depUrlType = (e) => this.setState({ depUrlDraft: e.target.value });
    v.depUrlSet = (e) => { e.preventDefault(); D.set({ kind: 'url', url: s.depUrlDraft.trim() }); };
    v.mapMode = MAP;
    const show = this.demo ? this.demo.cfg.scens : null; // 시연 때 보여 줄 시나리오만 (demo/demo.json 의 scens)
    const vids = s.videos || [], nums = [...new Set([1, 2, 3, ...vids.map((x) => x.scen).filter((n) => n > 0)])].filter((n) => !show || !show.length || show.includes(n)).sort((a, b) => a - b);
    v.scens = nums.map((n) => ({ n, items: vids.filter((x) => x.scen === n).map((x) => ({ ...x, play: () => this.playVideo(x) })) }));
    // 오른쪽 패널: 탭 = 시나리오 1/2/3, 그 아래 = 그 번호의 영상 파일들
    // 표정 영상은 왼쪽 패널의 '표정' 탭으로
    // 왼쪽 탭: 음성(시나리오 영상의 목소리) / 행동 / 표정(표정별 버튼, 네 사물 같이)
    const lt = s.leftTab || 'face', ltab = (k, name, pick) => ({ name, on: lt === k, line: lt === k ? '#16191c' : 'transparent', ink: lt === k ? '#16191c' : '#5b656d', pick });
    v.leftTab = lt;
    v.ltabs = [ltab('face', '표정', () => this.setState({ leftTab: 'face' })), ltab('move', '행동', () => this.setState({ leftTab: 'move', ltab: 'move' })), ltab('voice', '음성', () => this.setState({ leftTab: 'voice' }))];
    const seenVoice = {};
    v.voices = vids.filter((x) => typeof x.scen === 'number' && x.scen > 0).map((x) => {
      const m = /^\s*\[?\s*(S\s*\d+(?:\s*-\s*\d+)?)\s*([LR])?\s*\]?\s*(.*)$/i.exec(x.name || ''), tag = m ? m[1].replace(/\s/g, '').toUpperCase() : x.title;
      const rest = (m ? m[3] : x.name || '').replace(/\.mp4$/i, '').replace(/_(left|right)$/i, '').split('_').map((t) => t.trim()).filter(Boolean);
      const line = rest.slice(1).join(' ') || rest[0] || x.title, on = s.voiceOn === x.src;
      return { key: tag, side: m && m[2] ? m[2].toUpperCase() : '', name: line, who: NAME[x.obj] || '', tag, on, bg: on ? '#16191c' : '#eceff1', ink: on ? '#fff' : '#16191c', sub: on ? '#c9d0d5' : '#5b656d', play: () => (on ? this.stopVoice() : this.playVoice(x)) };
    }).filter((x) => { if (this.demo && (this.demo.cfg.voiceSkip || []).includes(x.key)) return false; if (seenVoice[x.key]) return false; seenVoice[x.key] = 1; return true; }); // L/R 은 목소리가 같아서 하나만
    const kindOf = (x) => x.kind || (['basic', 'blink', 'left', 'right', 'smile'].find((k) => String(x.file || '').toLowerCase().includes(k)) || ''); // 서버가 kind 를 안 주면 파일 이름으로
    const fk = [['basic', '기본'], ['left', '왼쪽 보기'], ['right', '오른쪽 보기'], ['smile', '웃음']]; // '깜박'은 뺌: 기본이 깜박이는 눈
    v.faceKinds = fk.map(([k, name]) => ({ name, n: vids.filter((x) => x.scen === 'face' && x.obj && kindOf(x) === k).length, on: s.faceAll === k, play: () => this.playFaceAll(k) })).filter((x) => x.n);
    const keys = nums, cur = keys.includes(s.scenTab) ? s.scenTab : keys[0];
    // 오른쪽 패널: [시나리오 | 라이브 데모] 두 탭. 바꾸면 다른 쪽에서 돌던 것을 멈춘다
    const rm = s.rmode === 'live' ? 'live' : 'scen';
    const setMode = (m) => () => {
      if (m === rm) return;
      if (this.demo) this.demo.enter(m);
      if (m === 'scen') { this.stopVoice(); if (s.faceAll) this.stopVideo(); }
      this.setState({ rmode: m });
    };
    v.rmode = rm; v.isLive = rm === 'live';
    v.rtabs = [['scen', '시나리오'], ['live', '라이브 데모']].map(([k, name]) => ({ name, on: k === rm, bg: k === rm ? '#ffffff' : 'transparent', pick: setMode(k) }));
    v.rtabCols = 2;
    v.jogL = () => this.calJog(-1, 5); v.jogR = () => this.calJog(1, 5); const jd = Math.round(this.state.live ? this.want : this.deg); v.jogDeg = (jd < 0 ? '−' : '') + Math.abs(jd) + '°';
    v.scenCur = v.scens.find((g) => g.n === cur);
    v.isScen = true; v.isMotion = false; v.isFace = false; v.isSound = false;
    const so = s.obj, sd = (s.az || {})[so];
    v.scenObj = NAME[so] || '없음'; v.scenObjDeg = typeof sd === 'number' ? (sd < 0 ? '−' : '') + Math.abs(sd) + '°' : '';
    v.scenDelay = s.scenDelay; v.setDelay = (d) => () => { try { localStorage.setItem('gt.delay', String(d)); } catch (e) {} this.setState({ scenDelay: d }); };
    v.scenTurn = s.scenTurn; v.toggleTurn = () => { try { localStorage.setItem('gt.turn', s.scenTurn ? '0' : '1'); } catch (e) {} this.setState({ scenTurn: !s.scenTurn }); };
    v.beamCalib = !!s.beamCalib; v.toggleBeamCalib = () => { const on = !s.beamCalib; this.link.send({ type: 'video', action: 'calib', on, obj: s.obj }); this.setState({ beamCalib: on, scenMsg: on ? '빔 화면에서 ' + NAME[s.obj] + ' 네 모서리를 맞춰 주세요' : '빔 맞추기 끝 · 저장됨' }); };
    v.scenMsg = s.scenMsg; v.stopVideo = () => this.stopVideo(); v.pauseVideo = () => this.pauseVideo(); v.scenLoop = !!s.scenLoop; v.toggleLoop = () => this.setLoop(!s.scenLoop); v.reloadVideos = () => this.loadVideos();
    v.outputs = pi.outputs || 0;
    v.workbench = !!pi.workbench;
    v.demo = this.demo ? this.demo.vals() : null;
        return v;
  }

  template(v) {
    return html`
<main class=${MAP ? 'app map' : 'app'} style="box-sizing: border-box; font-family: Lexend, 'Gothic A1', 'Malgun Gothic', sans-serif; font-size: 14px; line-height: 1.45; color: #16191c; word-break: keep-all">

${MAP && html`<header class="maphead" style="display: flex; align-items: center; gap: 12px">
<a href="home.html" style="display: flex; align-items: center; min-height: 36px; padding: 0 14px; border-radius: 18px; background: #fff; color: #16191c; text-decoration: none; font-weight: 600">← 처음으로</a>
<div style="flex: 1; min-width: 0"><div style="font-size: 18px; font-weight: 600; letter-spacing: -.02em">1. 사물 맵핑 <span style="color: #5b656d; font-weight: 500">· 스피커</span></div>
<div style="color: #5b656d; font-size: 13px">사물을 고르고, 서보로 가운데 점을 사물에 맞춘 뒤 저장해요. 저장된 값은 시뮬레이터와 조종기에 그대로 쓰여요.</div></div>
<button type="button" onClick=${v.toggleHw} aria-pressed=${v.hwOn} style=${`min-height: 36px; padding: 0 14px; border: 0; border-radius: 18px; background: ${v.hwOn ? '#e3e8eb' : '#fbe6da'}; font-weight: 600`}>${v.hwName}</button>
<a href="index.html" style="display: flex; align-items: center; gap: 6px; min-height: 36px; padding: 0 16px; border-radius: 18px; background: #16191c; color: #fff; text-decoration: none; font-weight: 600">시뮬레이터로 →</a>
</header>`}
<div class="stage">
<canvas ref=${v.stageRef} role="img" aria-label="책상 위 로봇과 사물 네 개의 3D 화면. 끌어서 돌려 볼 수 있다" style="position: absolute; inset: 0; width: 100%; height: 100%; display: block"></canvas>
${v.objs.map((o) => html`<button type="button" ref=${o.tagRef} onClick=${o.look} style=${`position: absolute; left: 0; top: 0; min-height: 30px; padding: 0 11px; border: 0; border-radius: 15px; background: ${o.tagBg}; color: ${o.tagInk}; font-size: 13px; font-weight: 600; white-space: nowrap`}>${o.name}</button>`)}
<div ref=${v.bubbleRef} aria-live="polite" style="position: absolute; left: 0; top: 0; width: max-content; max-width: 250px; padding: 11px 15px; box-sizing: border-box; border-radius: 16px; background: #16191c; color: #fff; font-size: 15px; font-weight: 500; line-height: 1.4; pointer-events: none; visibility: hidden">${v.bubble}</div>
</div>

${MAP ? mapTemplate(v) : v.camView ? camsTemplate(v) : pipTemplate(v)}

${!MAP && html`<nav class="views" aria-label="보기" style="display: flex; justify-content: center; pointer-events: none">
<div style="display: flex; gap: 2px; padding: 4px; border-radius: 14px; background: rgba(255,255,255,.9); pointer-events: auto">
${v.views.map((x) => html`<button type="button" onClick=${x.pick} aria-pressed=${x.on} style=${`min-height: 36px; padding: 0 14px; border: 0; border-radius: 10px; background: ${x.bg}; font-weight: 500`}>${x.name}</button>`)}
</div>
</nav>`}

${!MAP && html`<section class="left" aria-label="장면과 행동" style="display: flex; flex-direction: column; gap: 16px; padding: 20px; box-sizing: border-box; border-radius: 22px; background: rgba(255,255,255,.93); overflow-y: auto">
<div>
<div style="display: flex; align-items: center; justify-content: space-between; gap: 8px"><h1 style="margin: 0; font-size: 20px; font-weight: 600; letter-spacing: -.02em; line-height: 1.2">Getting in Touch</h1><a href="home.html" style="flex: none; display: flex; align-items: center; min-height: 28px; padding: 0 10px; border-radius: 9px; background: #eceff1; color: #16191c; font-size: 12px; font-weight: 600; text-decoration: none">← 처음으로</a></div>
<p style="margin: 4px 0 0; color: #5b656d; font-size: 13px">로봇 행동 시뮬레이터</p>
<div style="display: flex; align-items: center; gap: 8px; margin-top: 10px; font-size: 13px">
<span title=${v.netTitle} onClick=${v.toggleLinks} style="display: flex; align-items: center; gap: 6px; flex: 1; min-width: 0; color: #3d464d; cursor: pointer"><span style=${`flex: none; width: 8px; height: 8px; border-radius: 4px; background: ${v.netDot}`}></span><span style="white-space: nowrap; overflow: hidden; text-overflow: ellipsis">${v.netText}</span></span>
<button type="button" onClick=${v.toggleHw} aria-pressed=${v.hwOn} style=${`flex: none; min-height: 28px; padding: 0 10px; border: 0; border-radius: 9px; background: ${v.hwOn ? '#e3e8eb' : '#fbe6da'}; font-size: 12px; font-weight: 600`}>${v.hwName}</button>
</div>
${v.showLinks && html`<div style="margin-top: 8px; padding: 10px 12px; border-radius: 12px; background: #eceff1; font-size: 13px">
${v.links.length ? v.links.map((l) => html`<div style="margin-bottom: 4px"><span style="display: block; color: #5b656d; font-size: 12px">${l[0]}</span><strong style="font-weight: 600; word-break: break-all; user-select: all">${l[1]}</strong></div>`) : html`<span style="color: #5b656d">서버를 켜면 태블릿 주소가 나와요.</span>`}
<span style="display: block; margin-top: 2px; color: #5b656d; font-size: 12px">태블릿을 같은 Wi-Fi에 연결하고 이 주소를 여세요.</span></div>`}
${v.isOff && html`<button type="button" onClick=${v.wake} style="width: 100%; margin-top: 8px; min-height: 36px; border: 0; border-radius: 10px; background: #c8322b; color: #fff; font-weight: 600">힘 빠짐 · 다시 켜기</button>`}
</div>
<div role="group" aria-label="목록 종류" style="display: flex; gap: 20px; border-bottom: 1px solid #dde2e5">
${v.ltabs.map((t) => html`<button type="button" onClick=${t.pick} aria-pressed=${t.on} style=${`min-height: 40px; padding: 0; border: 0; border-bottom: 2px solid ${t.line}; background: none; color: ${t.ink}; font-size: 15px; font-weight: 600`}>${t.name}</button>`)}
</div>
${v.leftTab === 'voice' && html`<div style="display: flex; flex-direction: column; gap: 4px">
${v.voices.length ? v.voices.map((x) => html`<button type="button" onClick=${x.play} aria-pressed=${x.on} style=${`display: flex; align-items: center; gap: 10px; min-height: 46px; padding: 4px 12px; border: 0; border-radius: 12px; background: ${x.bg}; color: ${x.ink}; text-align: left`}><span aria-hidden="true" style="flex: none; width: 12px; font-size: 11px">${x.on ? '■' : '▶'}</span><span style="flex: 1; min-width: 0"><span style="display: block; font-size: 14px; font-weight: 600">${x.name}</span><span style=${`display: block; color: ${x.sub}; font-size: 12px`}>${x.who}</span></span><span style=${`flex: none; color: ${x.sub}; font-size: 12px`}>${x.tag}</span></button>`)
    : html`<span style="color: #5b656d; font-size: 13px">videos 폴더에 시나리오 영상이 없어요.</span>`}
<span style="color: #5b656d; font-size: 12px">누르면 스피커가 그 사물 쪽으로 돈 뒤 목소리만 나와요. 다시 누르면 멈춰요.</span>
</div>`}
${v.leftTab === 'face' && html`<div style="display: flex; flex-direction: column; gap: 8px">
<div style="display: grid; grid-template-columns: 1fr 1fr; gap: 6px">
${v.faceKinds.map((x) => html`<button type="button" onClick=${x.play} aria-pressed=${x.on} style=${`min-height: 52px; padding: 0 8px; border: 0; border-radius: 12px; background: ${x.on ? '#16191c' : '#eceff1'}; color: ${x.on ? '#fff' : '#16191c'}; font-size: 14px; font-weight: 600`}>${x.name}</button>`)}
</div>
<span style="color: #5b656d; font-size: 12px">누르면 네 사물이 같은 표정을 함께 지어요.</span>
</div>`}
${v.leftTab === 'move' && html`<div style="display: flex; flex-direction: column; gap: 4px; margin: 0 -8px">
${v.items.map((i) => html`<button type="button" onClick=${i.pick} aria-pressed=${i.on} style=${`display: flex; align-items: center; gap: 12px; min-height: 52px; padding: 6px 12px; border: 0; border-radius: 12px; background: ${i.bg}; text-align: left`}>
<span style="flex: 1; min-width: 0"><span style="display: block; font-size: 15px; font-weight: 600">${i.name}</span><span style="display: block; color: #5b656d; font-size: 13px">${i.desc}</span></span>
<span style="color: #5b656d; font-size: 13px; white-space: nowrap">${i.len}</span>
</button>`)}
</div>`}
<div style="margin-top: auto; display: flex; flex-direction: column; gap: 4px">
<div style="display: flex; justify-content: space-between; align-items: center"><h2 style="margin: 0; font-size: 14px; font-weight: 600">책상 위 사물</h2><button type="button" onClick=${v.resetObjs} style="min-height: 32px; padding: 0; border: 0; background: none; color: #1f6f93; font-size: 13px; font-weight: 600">처음 자리로</button></div>
${v.objs.map((o) => html`<button type="button" onClick=${o.look} aria-pressed=${o.on} style=${`display: flex; align-items: center; justify-content: space-between; min-height: 40px; margin: 0 -8px; padding: 0 12px; border: 0; border-radius: 10px; background: ${o.bg}; text-align: left`}><span style="font-weight: 500">${o.name}</span><span style="color: #5b656d; font-size: 13px">${o.deg}</span></button>`)}
<p style="margin: 4px 0 0; color: #5b656d; font-size: 13px">누르면 로봇이 바라보고, 화면에서 끌면 자리가 바뀝니다.</p>
</div>
</section>`}

${!MAP && html`<section class="right" aria-label="세부 설정" style="display: flex; flex-direction: column; gap: 18px; padding: 20px; box-sizing: border-box; border-radius: 22px; background: rgba(255,255,255,.93); overflow-y: auto">
<div role="group" aria-label="모드" style=${`display: grid; grid-template-columns: repeat(${v.rtabCols}, minmax(0, 1fr)); gap: 2px; padding: 4px; border-radius: 13px; background: #eceff1`}>
${v.rtabs.map((t) => html`<button type="button" onClick=${t.pick} aria-pressed=${t.on} style=${`min-height: 36px; padding: 0; border: 0; border-radius: 10px; background: ${t.bg}; font-weight: 600`}>${t.name}</button>`)}
</div>

${v.isMotion && html`
<div>
<div style="display: flex; align-items: baseline; justify-content: space-between"><h2 style="margin: 0; font-size: 14px; font-weight: 600">머리 각도</h2><span ref=${v.stRef} style="font-size: 13px; color: #5b656d"></span></div>
<div style="display: flex; align-items: baseline; justify-content: space-between; margin-top: 2px"><span ref=${v.degRef} style="font-size: 46px; font-weight: 500; line-height: 1.15; letter-spacing: -.04em; font-variant-numeric: tabular-nums"></span><span ref=${v.usRef} style="font-size: 14px; color: #5b656d; font-variant-numeric: tabular-nums"></span></div>
<label style="display: block; margin-top: 8px"><span style="font-size: 13px; color: #5b656d">직접 돌리기</span><input class="rg" ref=${v.dialRef} type="range" min="-70" max="70" step="0.5" onInput=${v.onDial} style="background-size: 0 6px, 100% 6px" /></label>
<div aria-hidden="true" style="display: flex; justify-content: space-between; font-size: 12px; color: #5b656d"><span>−70°</span><span>0°</span><span>70°</span></div>
</div>
<div style="display: flex; flex-direction: column; gap: 10px">
<h2 style="margin: 0; font-size: 14px; font-weight: 600">${v.propTitle}</h2>
${v.sliders.map((x) => html`<label style="display: block"><span style="display: flex; justify-content: space-between"><span>${x.label}</span><span style="color: #5b656d; font-variant-numeric: tabular-nums">${x.text}</span></span><input class="rg" type="range" min=${x.min} max=${x.max} step=${x.step} value=${x.val} onInput=${x.set} style=${`background-size: ${x.fill} 6px, 100% 6px`} /></label>`)}
</div>
<div style=${`padding: 13px 15px; border-radius: 14px; background: ${v.noteBg}; color: ${v.noteInk}; font-size: 14px`}><strong style="display: block; font-weight: 600">${v.noteHead}</strong><span>${v.noteBody}</span></div>
<div style="margin-top: auto; display: flex; align-items: center; justify-content: space-between"><h2 style="margin: 0; font-size: 14px; font-weight: 600">본체 색</h2>
<div style="display: flex; gap: 10px"><button type="button" aria-label="흰색" aria-pressed=${v.isWhite} onClick=${v.setWhite} style=${`width: 44px; height: 44px; padding: 0; border-radius: 22px; border: ${v.ringW}; background: #e3e7ea`}></button><button type="button" aria-label="검정" aria-pressed=${v.isBlack} onClick=${v.setBlack} style=${`width: 44px; height: 44px; padding: 0; border-radius: 22px; border: ${v.ringB}; background: #26282b`}></button></div></div>
`}

${v.isFace && html`
<div style="display: flex; flex-direction: column; gap: 10px">
<h2 style="margin: 0; font-size: 14px; font-weight: 600">누구의 표정인가요?</h2>
<div style="display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px">
${v.objs.map((o) => html`<button type="button" onClick=${o.select} aria-pressed=${o.on} style=${`min-height: 44px; border: 0; border-radius: 12px; background: ${o.chipBg}; color: ${o.chipInk}; font-weight: 600`}>${o.name}</button>`)}
</div>
</div>
<div style="display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px">
${v.faces.map((f) => html`<button type="button" onClick=${f.pick} aria-pressed=${f.on} style=${`display: flex; flex-direction: column; align-items: center; gap: 2px; padding: 10px 4px 12px; border: 2px solid ${f.line}; border-radius: 14px; background: #eceff1; font-weight: 600`}><canvas ref=${f.ref} width="208" height="130" aria-hidden="true" style="width: 104px; height: 65px"></canvas><span>${f.name}</span></button>`)}
</div>
<p style="margin: 0; color: #5b656d; font-size: 13px">눈은 프로젝터가 사물 위에 비추는 그림입니다. 장면을 재생하면 장면에 정해 둔 표정이 나옵니다.</p>
`}

${v.isSound && html`
<div style="display: flex; flex-direction: column; gap: 6px">
<label style="display: flex; align-items: center; justify-content: space-between; min-height: 44px"><span><span style="display: block; font-weight: 600">목소리로 읽기</span><span style="display: block; color: #5b656d; font-size: 13px">브라우저의 한국어 음성</span></span><input type="checkbox" checked=${v.voice} onChange=${v.setVoice} style="width: 22px; height: 22px; accent-color: #1f6f93" /></label>
<label style="display: flex; align-items: center; justify-content: space-between; min-height: 44px"><span><span style="display: block; font-weight: 600">소리 길 보이기</span><span style="display: block; color: #5b656d; font-size: 13px">지향성 스피커가 향하는 곳</span></span><input type="checkbox" checked=${v.beamOn} onChange=${v.setBeamOn} style="width: 22px; height: 22px; accent-color: #1f6f93" /></label>
<label style="display: block; margin-top: 8px"><span style="display: flex; justify-content: space-between"><span style="font-weight: 600">음량</span><span style="color: #5b656d">${v.volText}</span></span><input class="rg" type="range" min="0" max="100" step="5" value=${v.vol} onInput=${v.setVol} style=${`background-size: ${v.volText} 6px, 100% 6px`} /></label>
</div>
<p style="margin: 0; color: #5b656d; font-size: 13px">로봇이 사물 쪽으로 소리를 쏘면, 사물이 직접 말하는 것처럼 들립니다.</p>
`}
${v.isScen && html`
${v.demo && demoTemplate(v.demo, v.rmode)}
${v.isLive && html`<div style="display: flex; flex-direction: column; gap: 8px; padding: 12px 14px; border-radius: 14px; background: #eceff1">
<div style="display: flex; align-items: baseline; justify-content: space-between"><span style="font-size: 14px; font-weight: 600">스피커 좌우로 돌리기</span><span style="color: #5b656d; font-size: 13px; font-variant-numeric: tabular-nums">${v.jogDeg}</span></div>
<div style="display: grid; grid-template-columns: 1fr 1fr; gap: 6px">
<button type="button" onClick=${v.jogL} style="min-height: 44px; border: 0; border-radius: 12px; background: #fff; font-size: 14px; font-weight: 600">◀ 왼쪽</button>
<button type="button" onClick=${v.jogR} style="min-height: 44px; border: 0; border-radius: 12px; background: #fff; font-size: 14px; font-weight: 600">오른쪽 ▶</button>
</div>
<span style="color: #5b656d; font-size: 12px">한 번에 5°씩 돌아요. 왼쪽 목록의 사물 이름을 누르면 그 사물 쪽으로 바로 돌아요.</span>
<a href="remote.html" target="_blank" style="display: flex; align-items: center; justify-content: center; min-height: 40px; border-radius: 12px; background: #16191c; color: #fff; font-size: 13px; font-weight: 600; text-decoration: none">현장 조종기 열기 →</a>
</div>`}
`}
</section>`}

${!MAP && v.demo && v.demo.running && !v.isLive && html`<section class="bot" aria-label="시나리오 진행" style="display: flex; flex-direction: column; justify-content: flex-end">
<div style="display: flex; flex-direction: column; gap: 10px; padding: 14px 18px 16px; border-radius: 22px; background: rgba(255,255,255,.93)">
<div style="display: flex; align-items: baseline; justify-content: space-between; gap: 12px"><strong style="font-size: 15px; font-weight: 600">시나리오 진행</strong><span aria-live="polite" style="color: #5b656d; font-size: 13px">${v.demo.msg}</span></div>
<div style="position: relative; height: 34px; border-radius: 10px; background: #eceff1">
${v.demo.prog.blocks.map((b) => html`<div style=${`position: absolute; top: 4px; bottom: 4px; left: ${b.x}%; width: ${b.w}%; padding: 0 8px; box-sizing: border-box; border-radius: 7px; background: ${b.on ? '#1f6f93' : b.done ? '#9fb8c5' : '#fff'}; color: ${b.on || b.done ? '#fff' : '#16191c'}; font-size: 12px; font-weight: 600; line-height: 26px; white-space: nowrap; overflow: hidden`}>${b.name}</div>`)}
<div aria-hidden="true" style=${`position: absolute; top: -3px; bottom: -3px; left: ${v.demo.prog.head}%; width: 2px; margin-left: -1px; border-radius: 1px; background: #16191c; transition: left .1s linear`}></div>
</div>
</div>
</section>`}
${!MAP && html`<section class="bot" aria-label="재생" style="display: none">
<div style="display: flex; flex-direction: column; gap: 10px; padding: 14px 18px 12px; border-radius: 22px; background: rgba(255,255,255,.93)">
<div style="display: flex; align-items: center; gap: 12px">
<button type="button" onClick=${v.toggle} aria-label=${v.playLabel} style="flex: none; width: 44px; height: 44px; padding: 0; border: 0; border-radius: 22px; background: #16191c; color: #fff; display: grid; place-items: center"><svg width="18" height="18" viewBox="0 0 18 18" fill="currentColor" aria-hidden="true"><path d=${v.playPath}></path></svg></button>
<div style="flex: 1; min-width: 0"><strong style="display: block; font-size: 15px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis">${v.clipName}</strong><span style="display: block; color: #5b656d; font-size: 13px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis">${v.caption}</span></div>
<span style="font-size: 14px; font-variant-numeric: tabular-nums; white-space: nowrap"><span ref=${v.timeRef}></span><span style="color: #5b656d"> / ${v.lenText}</span></span>
</div>
<div style="position: relative; height: 100px">
<div style="position: absolute; left: 0; right: 0; top: 0; height: 28px; border-radius: 8px; background: #eceff1">
${v.blocks.map((b) => html`<div style=${`position: absolute; top: 3px; bottom: 3px; left: ${b.x}; width: ${b.w}; padding: 0 7px; box-sizing: border-box; border-radius: 6px; background: ${b.bg}; color: ${b.ink}; font-size: 12px; font-weight: 600; line-height: 22px; white-space: nowrap; overflow: hidden`}>${b.name}</div>`)}
</div>
<svg viewBox="0 0 1000 60" preserveAspectRatio="none" role="img" aria-label="시간에 따른 머리 각도" style="position: absolute; left: 0; top: 32px; width: 100%; height: 64px; display: block"><path d="M0 30H1000" stroke="#c9d0d5" stroke-width="1" vector-effect="non-scaling-stroke"></path><path d=${v.pathWant} fill="none" stroke="#7d8a93" stroke-width="1.5" stroke-dasharray="3 4" vector-effect="non-scaling-stroke"></path><path d=${v.pathReal} fill="none" stroke="#1f6f93" stroke-width="2.5" stroke-linejoin="round" vector-effect="non-scaling-stroke"></path></svg>
<div ref=${v.headRef} aria-hidden="true" style="position: absolute; left: 0; top: -3px; bottom: 2px; width: 2px; margin-left: -1px; border-radius: 1px; background: #16191c; pointer-events: none"></div>
<input class="scrub" ref=${v.scrubRef} type="range" min="0" max="1000" step="1" aria-label="재생 위치" onInput=${v.onScrub} style="position: absolute; inset: 0; width: 100%; height: 100%; margin: 0" />
</div>
<div style="display: flex; flex-wrap: wrap; gap: 4px 18px; font-size: 12px; color: #5b656d"><span style="display: flex; align-items: center; gap: 6px"><svg width="20" height="4" aria-hidden="true"><path d="M0 2H20" stroke="#1f6f93" stroke-width="3"></path></svg>실제로 움직이는 각도</span><span style="display: flex; align-items: center; gap: 6px"><svg width="20" height="4" aria-hidden="true"><path d="M0 2H20" stroke="#7d8a93" stroke-width="2" stroke-dasharray="3 3"></path></svg>보낸 명령</span></div>
</div>
</section>`}
</main>`;
  }
}

keepAwake();
mount(Host, document.getElementById('app'), { shell: new URLSearchParams(location.search).get('shell') || 'white' });
