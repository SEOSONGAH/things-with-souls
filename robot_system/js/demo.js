// 라이브 시연 묶음 (2026-12-15 시연용). main.js 의 Host 에 덧붙여 쓴다.
//  1) 시나리오를 버튼 하나로 처음부터 끝까지 이어서 재생
//  2) 카메라(스피커 카메라 또는 PC 카메라)에 "캔커피를 든 손"이 정해 둔 시간(기본 3초) 동안 보이면 1)을 자동으로 시작
//  3) 사람이 웃으면 고른 사물이 따라 웃는 표정을 띄움
// 설정은 demo/demo.json 에서 바꾼다(없으면 아래 기본값). 인식 모델은 demo/can 폴더의 파일만 바꾸면 교체된다.
import { html, NAME } from './core.js';
import { CanModel, handBox, makeHands } from './canmodel.js';

const DEFAULTS = {
  scens: [3], // 오른쪽에 보여 줄 시나리오 탭. 전부 다시 보려면 [1, 2, 3]
  voiceSkip: ['S1-1', 'S1-4', 'S2-1', 'S2-6', 'S2-7', 'S3-3'], // 대사가 아니거나 소리가 없는 영상 (왼쪽 '음성' 목록에서 뺀다)
  side: 'L', // L/R 두 가지가 있는 영상에서 기본으로 쓸 쪽
  // 이어서 재생할 순서. tag = 영상 이름 앞머리, obj = 띄울 사물, gap = 끝난 뒤 쉬는 시간(초)
  steps: [
    { tag: 'S3-1', obj: 'tum', gap: 0.5 },
    { tag: 'S3-2', obj: 'cal', gap: 0.3 },
    { tag: 'S3-3', obj: 'tum', gap: 2.5 },
    { tag: 'S3', obj: 'tum', gap: 0 },
  ],
  trigger: {
    examples: 'demo/can/examples.json', // "이 물건" 예시 파일. 이 파일을 바꾸면 다른 물건으로 교체된다
    threshold: 0.6, // 손 주변이 캔일 점수(0~1)가 이 이상이면 "보인다"
    hold: 3, // 이 시간(초) 동안 계속 보이면 시작
    miss: 0.6, // 잠깐(초) 놓쳐도 이어서 센다
    crop: 2.2, // 손 크기의 몇 배를 잘라 볼지
  },
  smile: { threshold: 0.5, on: 0.3, off: 1.2 }, // 웃음 점수 기준, 켜지기까지/꺼지기까지 시간(초)
};

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const keep = (k, d) => { try { const v = localStorage.getItem('gt.demo.' + k); return v == null ? d : v; } catch (e) { return d; } };
const put = (k, v) => { try { localStorage.setItem('gt.demo.' + k, String(v)); } catch (e) { /* 저장 못 해도 동작엔 지장 없음 */ } };

export class DemoKit {
  constructor(host) {
    this.host = host;
    this.cfg = JSON.parse(JSON.stringify(DEFAULTS));
    this.side = keep('side', '');
    this.seq = 0; this.running = false; this.step = -1; this.msg = '';
    // 자동 시작
    this.armed = false; // 페이지를 열 때는 항상 꺼진 채로 (준비 중에 저절로 시작하지 않게)
    this.can = null; this.hands = null; this.cap = null; this.modelMsg = '인식 모델 확인 중…';
    this.seen = 0; this.since = 0; this.lastHit = 0; this.top = '';
    // 웃음 따라하기
    this.smileOn = false; this.smileCam = keep('smileCam', 'speaker') === 'speaker' ? 'speaker' : 'pc'; // 인식에 쓸 카메라: speaker = 스피커 카메라, pc = 이 PC 카메라(서버가 열어 /cam/pc 로 줌)
    this.view = null; this.boxes = []; this.smileMode = keep('smileMode', 'fer'); this.fer = null; this.ferAt = 0; // fer = emotion(FER+, 서버에서 인식), mp = 브라우저 기본 웃음 인식 this.face = null; this.faceMsg = '';
    this.smileScore = 0; this.smileSince = 0; this.smileLast = 0; this.smiling = false; this.smileObj = null;
    this.busy = false;
    this.scv = document.createElement('canvas');
    this.img = null;
    this.ready = this.init();
    this.timer = setInterval(() => this.tick(), 200);
  }
  paint() { this.host.setState({ net: Date.now() }); }

  async init() {
    try {
      const r = await fetch('demo/demo.json', { cache: 'no-store' });
      if (r.ok) {
        const j = await r.json();
        ['scens', 'side', 'steps', 'voiceSkip'].forEach((k) => { if (j[k] != null) this.cfg[k] = j[k]; });
        Object.assign(this.cfg.trigger, j.trigger || {}); Object.assign(this.cfg.smile, j.smile || {});
      }
    } catch (e) { /* 설정 파일이 없거나 잘못되면 기본값 */ }
    this.cfgLoaded = true;
    if (!this.side) this.side = this.cfg.side === 'R' ? 'R' : 'L';
    this.syncScene(); this.paint();
    await this.loadModel();
  }

  // 숨긴 시나리오가 골라져 있으면 보이는 첫 시나리오로 맞춘다 (시나리오 1 은 작업실에서 화분 눈을 끄기 때문)
  syncScene() {
    const H = this.host, show = this.cfg.scens || [], c = H.cfg;
    if (!this.cfgLoaded || !c || !show.length || show.includes(c.scene)) return;
    H.saveCfg({ scene: show[0] }); H.setState({ scenTab: show[0] });
  }
  // ---- 1) 시나리오 이어서 재생
  pick(step) {
    const vids = (this.host.state.videos || []).filter((x) => typeof x.scen === 'number');
    const head = (x) => String(x.title || '').split(' ')[0];
    return vids.find((x) => head(x) === step.tag + this.side) || vids.find((x) => head(x) === step.tag) || vids.find((x) => head(x).startsWith(step.tag) && /^[LR]?$/.test(head(x).slice(step.tag.length)));
  }
  length(item) {
    this.len = this.len || {};
    if (this.len[item.src]) return Promise.resolve(this.len[item.src]);
    return new Promise((ok) => {
      const v = document.createElement('video'); let done = false;
      const end = (d) => { if (done) return; done = true; if (d) this.len[item.src] = d; v.removeAttribute('src'); ok(d || 5); };
      v.preload = 'metadata'; v.muted = true;
      v.onloadedmetadata = () => end(isFinite(v.duration) ? v.duration : 0); v.onerror = () => end(0);
      setTimeout(() => end(0), 3000); v.src = item.src;
    });
  }
  async run(why) {
    if (this.running) return;
    const H = this.host, my = ++this.seq, steps = this.cfg.steps || [];
    const items = steps.map((s) => this.pick(s));
    if (!steps.length || items.some((x) => !x)) { this.msg = '영상 목록에서 시나리오 영상을 찾지 못했어요.'; this.paint(); return; }
    this.running = true; this.smileEnd(); this.why = why || '';
    const lens = await Promise.all(items.map((x) => this.length(x)));
    this.plan = steps.map((s, i) => ({ name: (i + 1) + ' ' + NAME[s.obj], len: lens[i] + (s.gap || 0) })); this.stepAt = 0;
    for (let i = 0; i < steps.length && my === this.seq; i++) {
      const s = steps[i];
      this.step = i; this.stepAt = 0; this.msg = (i + 1) + '/' + steps.length + ' · ' + items[i].title; H.setState({ obj: s.obj });
      await H.playVideo(items[i], s.obj, true);
      if (my !== this.seq) return;
      this.stepAt = Date.now(); // 영상이 나가기 시작한 때 (아래 진행 표시용)
      const until = Date.now() + (lens[i] + (s.gap || 0)) * 1000;
      while (Date.now() < until) { await sleep(100); if (my !== this.seq) return; this.paint(); }
    }
    if (my !== this.seq) return;
    this.running = false; this.step = -1; this.msg = '시연 끝'; this.paint();
  }
  // 사람이 정지·화면 끄기·다른 영상을 누르면 이어 재생을 그만둔다
  cancel() { if (!this.running) return; this.seq++; this.running = false; this.step = -1; this.msg = '시연 중단'; this.paint(); }
  stop() { this.cancel(); this.host.stopVideo(); }
  setSide(s) { this.side = s; put('side', s); this.paint(); }

  // ---- 2) 캔커피 + 손 자동 시작 (손 인식 + 손 주변이 캔인지 판별)
  async loadModel() {
    const t = this.cfg.trigger;
    try {
      this.modelMsg = '인식 모델 여는 중…'; this.paint();
      if (!this.can) this.can = new CanModel();
      await this.can.load('', t.examples);
      if (!this.hands) this.hands = await makeHands('', 2);
      this.modelMsg = this.can.ready ? '' : '예시가 없어요 · ' + t.examples + ' 를 넣거나 아래에서 찍어 주세요';
    } catch (e) { this.modelMsg = '인식 모델을 열지 못했어요 · ' + (e.message || e); }
    this.paint();
  }
  get canReady() { return !!(this.can && this.can.ready && this.hands); }
  arm(on) { this.armed = on && this.canReady; this.since = 0; this.seen = 0; this.paint(); }
  get camName() { return this.smileCam === 'speaker' ? '스피커 카메라' : 'PC 카메라'; }
  // 고른 카메라의 영상(서버가 /cam/speaker, /cam/pc 로 흘려 줌)
  camera() {
    const pi = this.host.link.info || {}, cam = this.smileCam;
    if (!this.host.link.up || (cam === 'speaker' && !pi.enabled)) { this.dropCam(); return null; }
    if (this.img && this.imgCam !== cam) this.dropCam();
    if (!this.img) { const i = this.img = new Image(); this.imgCam = cam; i.onerror = () => { if (this.img === i) this.img = null; }; i.src = '/cam/' + cam + '?demo=' + Date.now(); }
    return this.img.naturalWidth ? this.img : null;
  }
  dropCam() { if (this.img) { this.img.onerror = null; this.img.src = ''; this.img = null; } }
  // 한 장에서 손을 찾고, 손마다 "캔을 들었는지" 점수(0~1)를 낸다. 가장 높은 손을 돌려준다
  look(frame) {
    const w = frame.width, h = frame.height, r = this.hands.detect(frame), t = this.cfg.trigger;
    let best = null; const list = [];
    for (const lm of r.landmarks || []) {
      const b = handBox(lm, w, h, t.crop), v = this.can.embed(frame, b.x, b.y, b.s), p = this.can.score(v);
      list.push({ x: b.x / w, y: b.y / h, w: b.s / w, h: b.s / h, p });
      if (!best || p > best.p) best = { p, v };
    }
    return { hands: list.length, best, list };
  }
  // 현장 보강: 5초 동안 손 주변을 예시로 모은다 (pos = 캔 든 손, neg = 빈 손이나 다른 물건)
  capture(label) {
    if (!this.can || !this.hands || this.cap) return;
    this.cap = { label, until: Date.now() + 5000, n: 0, last: 0 }; this.paint();
  }
  clearLocal() { if (this.can) this.can.clearLocal(); this.paint(); }
  feed(prob, now) { // 캔 점수를 받아 3초 세기
    const t = this.cfg.trigger;
    if (prob >= t.threshold) { if (!this.since) this.since = now; this.lastHit = now; }
    else if (this.since && now - this.lastHit > t.miss * 1000) this.since = 0;
    this.seen = this.since ? (now - this.since) / 1000 : 0;
    if (this.since && this.seen >= t.hold && !this.running) { this.armed = false; this.since = 0; this.seen = 0; this.run('auto'); }
  }

  // ---- 3) 웃음 따라하기 (MediaPipe 얼굴 표정 점수)
  // emotion(FER+) 은 서버가 인식한다 (스피커 카메라 또는 서버 PC 에 달린 카메라)
  get ferOn() { return this.smileOn && this.smileMode === 'fer'; }
  ferSend() { this.host.link.send({ type: 'emotion', on: this.ferOn, cam: this.smileCam === 'speaker' ? 'speaker' : 'pc' }); }
  async setSmile(on) {
    this.smileOn = on; this.fer = null; this.ferSend();
    if (!on) { this.smileEnd(); this.paint(); return; }
    if (this.ferOn) { this.ferAt = Date.now(); this.faceMsg = 'emotion 인식 켜는 중…'; this.paint(); return; }
    this.faceMsg = '얼굴 인식 준비 중…'; this.paint();
    try {
      if (!this.face) {
        const mp = await import('./vendor/mediapipe/vision_bundle.mjs');
        const files = await mp.FilesetResolver.forVisionTasks('js/vendor/mediapipe/wasm');
        const make = (delegate) => mp.FaceLandmarker.createFromOptions(files, { baseOptions: { modelAssetPath: 'js/vendor/mediapipe/face_landmarker.task', delegate }, outputFaceBlendshapes: true, runningMode: 'IMAGE', numFaces: 1 });
        try { this.face = await make('GPU'); } catch (e) { this.face = await make('CPU'); }
      }
      this.faceMsg = '';
    } catch (e) { this.smileOn = false; this.faceMsg = '얼굴 인식을 켜지 못했어요 · ' + (e.message || e); }
    this.paint();
  }
  setSmileMode(m) { this.smileMode = m; put('smileMode', m); if (this.smileOn) return this.setSmile(true); this.paint(); }
  // 서버(emotion.py)가 보낸 인식 결과
  onEmotion(m) {
    if (!this.ferOn) return;
    if (m.error) { // emotion 을 못 쓰면 기본 웃음 인식으로 바꿔 계속한다
      this.smileMode = 'mp'; this.setSmile(true).then(() => { this.faceMsg = this.faceMsg || ''; this.ferFail = 'emotion 을 켜지 못해 기본 인식으로 바꿨어요 · ' + m.error; this.paint(); });
      return;
    }
    this.ferAt = Date.now(); this.fer = m; this.faceMsg = ''; this.ferFail = '';
    this.hasFace = !!m.face; this.feedSmile(m.face && m.probs ? m.probs[1] : 0, this.ferAt); this.paint();
  }
  // 서버와 다시 연결되면 인식을 다시 켠다
  relink() { if (this.ferOn) this.ferSend(); }
  async setSmileCam(id) { this.smileCam = id === 'speaker' ? 'speaker' : 'pc'; put('smileCam', this.smileCam); this.since = 0; this.seen = 0; this.fer = null; this.hasFace = false; if (!this.smileOn) return this.paint(); await this.setSmile(true); }
  smileItem(obj) {
    const all = (this.host.state.videos || []).filter((x) => x.scen === 'face' && x.obj === obj && /smile|웃/i.test(x.file));
    return all.find((x) => !/\.(jpe?g|png)$/i.test(x.file)) || all[0]; // 웃는 영상이 있으면 영상, 없으면 그림
  }
  // 웃음: 3D 화면의 사물 네 개가 모두 웃고, 빔으로는 사물마다 웃는 눈을 띄운다(고른 사물을 맨 마지막에 보냄)
  smileStart() {
    const H = this.host, sel = H.state.obj, ids = ['pot', 'cal', 'tum', 'alm'].filter((k) => k !== sel).concat(sel);
    this.smiling = true; this.smileObj = sel; this.playMark = H.playToken;
    let sent = 0;
    ids.forEach((obj) => {
      const item = this.smileItem(obj); if (!item) return;
      H.link.send({ type: 'video', action: 'play', src: item.src, file: item.file, obj, keep: sent > 0, loop: !/\.(jpe?g|png)$/i.test(item.file) }); sent++;
    });
    if (!sent) this.faceMsg = '웃는 표정 파일이 없어요 (videos/face/사물 smile)';
  }
  smileEnd() {
    const H = this.host; this.smiling = false;
    if (this.smileObj && this.playMark === H.playToken && !this.running) H.link.send({ type: 'video', action: 'stop' }); // 그 사이 다른 영상을 틀었으면 건드리지 않는다
    this.smileObj = null;
  }
  feedSmile(score, now) {
    const c = this.cfg.smile; this.smileScore = score;
    if (score >= c.threshold) { if (!this.smileSince) this.smileSince = now; this.smileLast = now; if (!this.smiling && !this.running && now - this.smileSince >= c.on * 1000) this.smileStart(); }
    else { this.smileSince = 0; if (this.smiling && now - this.smileLast >= c.off * 1000) this.smileEnd(); }
  }

  // ---- 카메라 한 장씩 보기 (0.2초마다)
  grab(src, cv) {
    const w = src.naturalWidth || src.videoWidth, h = src.naturalHeight || src.videoHeight;
    if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
    cv.getContext('2d', { willReadFrequently: true }).drawImage(src, 0, 0); return cv;
  }
  tick() {
    const cap = this.cap;
    if (!this.armed && !this.smileOn && !cap) { this.dropCam(); this.lastHands = null; this.lastFace = null; return; } // 아무것도 안 켜져 있으면 카메라도 놓는다
    if (this.busy) return;
    this.busy = true;
    try {
      const now = Date.now(), cam = this.camera(), frame = cam ? this.grab(cam, this.scv) : null;
      let hands = [], face = null;
      if (this.canReadyOrCap()) { // 카메라 화면이 켜져 있는 동안은 손과 캔 점수를 계속 보여 준다 (3초 세기는 '대기 중'일 때만)
        if (frame) {
          const r = this.look(frame); hands = r.list;
          if (cap) {
            if (r.best && now - cap.last > 250 && cap.n < 16) { this.can.add(cap.label, r.best.v); cap.n++; cap.last = now; }
            if (now >= cap.until) { this.can.save(); this.capMsg = (cap.label === 'pos' ? '캔 든 손 ' : '빈 손 ') + cap.n + '장 추가' + (cap.n ? '' : ' · 손이 안 보였어요'); this.cap = null; if (this.can.ready) this.modelMsg = ''; }
            this.top = r.hands ? '손 보임' : '손이 안 보여요';
          } else {
            this.top = !r.hands ? '손이 안 보여요' : '손 보임 · 캔 ' + Math.round(r.best.p * 100) + '%';
            if (this.armed) this.feed(r.best ? r.best.p : 0, now);
          }
        } else { this.top = this.camName + '를 기다리는 중'; this.since = 0; this.seen = 0; if (cap && now >= cap.until) { this.cap = null; this.capMsg = '카메라가 없어 찍지 못했어요'; } }
      }
      if (this.ferOn) {
        if (now - this.ferAt > 4000) { this.fer = null; this.hasFace = false; this.faceMsg = 'emotion 응답을 기다리는 중…'; this.feedSmile(0, now); }
        else if (this.fer && this.fer.face && this.fer.box) { const b = this.fer.box; face = { x: b[0], y: b[1], w: b[2], h: b[3], text: this.fer.ko + ' ' + Math.round(Math.max(...this.fer.probs) * 100) + '%' }; }
      } else if (this.smileOn && this.face) {
        const r = frame ? this.face.detect(frame) : null, b = r && r.faceBlendshapes && r.faceBlendshapes[0];
        if (b) {
          const get = (n) => (b.categories.find((c) => c.categoryName === n) || {}).score || 0; this.hasFace = true; this.feedSmile((get('mouthSmileLeft') + get('mouthSmileRight')) / 2, now);
          let x0 = 1, y0 = 1, x1 = 0, y1 = 0; for (const p of r.faceLandmarks[0]) { x0 = Math.min(x0, p.x); y0 = Math.min(y0, p.y); x1 = Math.max(x1, p.x); y1 = Math.max(y1, p.y); }
          face = { x: x0, y: y0, w: x1 - x0, h: y1 - y0, text: '웃음 ' + Math.round(this.smileScore * 100) + '%' };
        } else { this.hasFace = false; this.feedSmile(0, now); }
      }
      this.lastHands = hands; this.lastFace = face; // 조종기(보조 화면)에도 같은 결과를 보낸다
      this.draw(frame, hands, face);
    } catch (e) { this.top = '인식 오류 · ' + (e.message || e); }
    this.busy = false; this.paint();
  }
  // 카메라 화면 위에 찾은 얼굴·손과 결과를 겹쳐 그린다
  draw(frame, hands, face) {
    const cv = this.view; if (!cv) return;
    const W = 480, H = frame ? Math.round(W * frame.height / frame.width) : 270, g = cv.getContext('2d');
    if (cv.width !== W || cv.height !== H) { cv.width = W; cv.height = H; }
    if (!frame) { g.fillStyle = '#16191c'; g.fillRect(0, 0, W, H); g.fillStyle = '#aab3ba'; g.font = "600 15px 'Gothic A1', sans-serif"; g.textAlign = 'center'; g.fillText(this.camName + '를 기다리는 중', W / 2, H / 2); g.textAlign = 'left'; return; }
    g.drawImage(frame, 0, 0, W, H);
    const t = this.cfg.trigger;
    const box = (b, color, text) => {
      const x = b.x * W, y = b.y * H, w = b.w * W, h = b.h * H;
      g.lineWidth = 5; g.strokeStyle = color; g.strokeRect(x, y, w, h);
      g.font = "600 24px 'Gothic A1', sans-serif"; const tw = g.measureText(text).width + 16, tx = Math.max(0, Math.min(W - tw, x - 2.5)), ty = y > 36 ? y - 34 : Math.min(H - 34, y + h + 2);
      g.fillStyle = color; g.fillRect(tx, ty, tw, 34); g.fillStyle = '#fff'; g.fillText(text, tx + 8, ty + 25);
    };
    hands.forEach((b) => box(b, b.p >= t.threshold ? '#1f9d62' : '#c98a1b', (b.p >= t.threshold ? '캔 든 손 ' : '손 · 캔 ') + Math.round(b.p * 100) + '%'));
    if (face) box(face, this.smiling ? '#1f6f93' : '#5b656d', face.text + (this.smiling ? ' · 웃는 중' : ''));
  }
  canReadyOrCap() { return !!(this.can && this.can.net && this.hands); }

  // 조종기(보조 화면)로 보내는 인식 상태
  share() {
    const on = this.armed || this.smileOn || !!this.cap, t = this.cfg.trigger, v = this.vals(), r1 = (b) => ({ x: +b.x.toFixed(3), y: +b.y.toFixed(3), w: +b.w.toFixed(3), h: +b.h.toFixed(3) });
    return {
      cam: this.smileCam, view: on, smileOn: this.smileOn, smiling: this.smiling, smileText: v.smileText,
      armed: this.armed, canArm: this.canReady, seen: v.seen, hold: t.hold, fill: v.fill, top: this.armed ? this.top : '', thr: t.threshold,
      running: this.running, msg: this.msg, step: this.step, steps: v.steps.map((s) => s.name),
      face: on && this.lastFace ? Object.assign(r1(this.lastFace), { text: this.lastFace.text }) : null,
      hands: on && this.lastHands ? this.lastHands.map((b) => Object.assign(r1(b), { p: +b.p.toFixed(2) })) : [],
    };
  }
  // 조종기(보조 화면)에서 온 켜기/끄기
  remote(m) {
    const H = this.host, go = (mode) => { if ((H.state.rmode === 'live' ? 'live' : 'scen') !== mode) { this.enter(mode); if (mode === 'scen') { H.stopVoice(); if (H.state.faceAll) H.stopVideo(); } H.setState({ rmode: mode }); } };
    if (m.cam === 'speaker' || m.cam === 'pc') this.setSmileCam(m.cam);
    if (typeof m.smile === 'boolean') { if (m.smile) go('live'); this.setSmile(m.smile); }
    if (typeof m.arm === 'boolean') { if (m.arm) go('scen'); this.arm(m.arm); }
    if (typeof m.run === 'boolean') { if (m.run) { go('scen'); this.run('remote'); } else this.stop(); }
  }
  // 오른쪽 탭을 바꿀 때: 다른 쪽에서 돌던 것을 멈춘다
  enter(mode) {
    if (mode === 'live') { if (this.running) this.stop(); if (this.armed) this.arm(false); this.cap = null; }
    else if (this.smileOn) this.setSmile(false);
  }
  // 아래 진행 표시: 단계별 막대와 지금 위치(%)
  progress() {
    const plan = this.plan || [], total = plan.reduce((a, b) => a + b.len, 0) || 1; let x = 0, head = 0;
    const blocks = plan.map((b, i) => {
      const o = { name: b.name, x: x / total * 100, w: Math.max(0, b.len / total * 100 - 0.6), on: i === this.step, done: this.step > i };
      if (i === this.step) head = (x + Math.min(b.len, this.stepAt ? (Date.now() - this.stepAt) / 1000 : 0)) / total * 100;
      x += b.len; return o;
    });
    return { blocks, head };
  }
  vals() {
    const t = this.cfg.trigger, steps = this.cfg.steps || [];
    return {
      running: this.running, start: () => this.run('button'), stop: () => this.stop(),
      steps: steps.map((s, i) => ({ name: (i + 1) + ' ' + NAME[s.obj], on: i === this.step })),
      side: this.side, setL: () => this.setSide('L'), setR: () => this.setSide('R'),
      msg: this.msg, prog: this.running ? this.progress() : { blocks: [], head: 0 },
      armed: this.armed, canArm: this.canReady, toggleArm: () => this.arm(!this.armed), modelMsg: this.modelMsg, reload: () => this.loadModel(),
      capOk: this.canReadyOrCap(), capPos: () => this.capture('pos'), capNeg: () => this.capture('neg'), capClear: () => this.clearLocal(), capping: this.cap ? this.cap.label : '', capLeft: this.cap ? Math.max(0, Math.ceil((this.cap.until - Date.now()) / 1000)) : 0, capN: this.cap ? this.cap.n : 0, capMsg: this.capMsg || '',
      local: this.can ? this.can.local.pos.length + this.can.local.neg.length : 0, localText: this.can ? '현장 예시 · 캔 ' + this.can.local.pos.length + ' · 빈 손 ' + this.can.local.neg.length : '',
      hold: t.hold, seen: Math.min(t.hold, this.seen).toFixed(1), fill: Math.round(Math.min(1, this.seen / t.hold) * 100) + '%', top: this.top,
      smileOn: this.smileOn, toggleSmile: () => this.setSmile(!this.smileOn), smileCam: this.smileCam, pickCam: (e) => this.setSmileCam(e.target.value),
      camName: this.camName, viewOn: this.armed || this.smileOn || !!this.cap, viewRef: (el) => { this.view = el; },
      smiling: this.smiling, smileMode: this.smileMode, pickMode: (e) => this.setSmileMode(e.target.value), ferFail: this.ferFail || '',
      smileText: this.faceMsg || (!this.smileOn ? '' : this.ferOn ? (!this.fer ? '' : this.fer.cam === false ? '카메라를 기다리는 중' : !this.hasFace ? '얼굴을 찾는 중' : this.fer.ko + ' ' + Math.round(Math.max(...this.fer.probs) * 100) + '%' + (this.smiling ? ' · 웃는 중' : '')) : !this.face ? '' : !this.hasFace ? '얼굴을 찾는 중' : (this.smiling ? '웃는 중 · ' : '웃음 ') + Math.round(this.smileScore * 100) + '%'),
      smileObj: NAME[this.host.state.obj] || '',
    };
  }
}

const card = 'display: flex; flex-direction: column; gap: 8px; padding: 12px 14px; border-radius: 14px; background: #eceff1';
const pill = (on) => `flex: none; min-height: 30px; padding: 0 12px; border: 0; border-radius: 15px; background: ${on ? '#16191c' : '#fff'}; color: ${on ? '#fff' : '#16191c'}; font-size: 12px; font-weight: 600`;

export function demoTemplate(d, mode) { // mode: 'scen' = 시나리오 탭, 'live' = 라이브 데모 탭
  return html`
<div style="display: flex; flex-direction: column; gap: 8px">
${mode !== 'live' && html`<div style=${card}>
<div style="display: flex; align-items: center; justify-content: space-between; gap: 8px"><h2 style="margin: 0; font-size: 14px; font-weight: 600">시나리오 시연</h2>
<div role="group" aria-label="눈 방향 영상" style="display: flex; gap: 2px; padding: 3px; border-radius: 10px; background: #dde2e5">
<button type="button" onClick=${d.setL} aria-pressed=${d.side === 'L'} style=${`min-width: 34px; min-height: 26px; padding: 0; border: 0; border-radius: 8px; background: ${d.side === 'L' ? '#fff' : 'transparent'}; font-size: 12px; font-weight: 600`}>L</button>
<button type="button" onClick=${d.setR} aria-pressed=${d.side === 'R'} style=${`min-width: 34px; min-height: 26px; padding: 0; border: 0; border-radius: 8px; background: ${d.side === 'R' ? '#fff' : 'transparent'}; font-size: 12px; font-weight: 600`}>R</button>
</div></div>
${d.running
    ? html`<button type="button" onClick=${d.stop} style="min-height: 48px; border: 0; border-radius: 12px; background: #c8322b; color: #fff; font-size: 15px; font-weight: 600">■ 시연 중단</button>`
    : html`<button type="button" onClick=${d.start} style="min-height: 48px; border: 0; border-radius: 12px; background: #16191c; color: #fff; font-size: 15px; font-weight: 600">▶ 처음부터 이어서 재생</button>`}
<div style="display: flex; flex-wrap: wrap; gap: 4px">${d.steps.map((s) => html`<span style=${`padding: 2px 8px; border-radius: 9px; background: ${s.on ? '#1f6f93' : '#fff'}; color: ${s.on ? '#fff' : '#5b656d'}; font-size: 11px; font-weight: 600`}>${s.name}</span>`)}</div>
${d.msg && html`<span aria-live="polite" style="color: #5b656d; font-size: 12px">${d.msg}</span>`}
</div>`}

<div style=${card}>
<div style="display: flex; align-items: center; justify-content: space-between; gap: 8px"><span style="font-size: 14px; font-weight: 600">인식 카메라</span>
<select aria-label="인식에 쓸 카메라" value=${d.smileCam} onChange=${d.pickCam} style="flex: none; min-height: 30px; border: 0; border-radius: 9px; background: #fff; font-size: 12px; font-weight: 600">
<option value="speaker">스피커 카메라</option><option value="pc">PC 카메라</option>
</select></div>
${d.viewOn
    ? html`<canvas ref=${d.viewRef} width="480" height="270" role="img" aria-label="카메라 화면과 인식 결과" style="display: block; width: 100%; height: auto; border-radius: 10px; background: #16191c"></canvas>`
    : html`<span style="color: #5b656d; font-size: 12px">아래 인식을 켜면 카메라 화면과 찾은 얼굴·손이 여기에 보여요</span>`}
</div>

${mode !== 'live' && html`<div style=${card}>
<div style="display: flex; align-items: center; justify-content: space-between; gap: 8px"><span><span style="display: block; font-size: 14px; font-weight: 600">캔커피 든 손 → 자동 시작</span><span style="display: block; color: #5b656d; font-size: 12px">${d.camName}에 ${d.hold}초 보이면 시작</span></span>
<button type="button" onClick=${d.toggleArm} disabled=${!d.canArm} aria-pressed=${d.armed} style=${pill(d.armed) + (d.canArm ? '' : '; opacity: .5; cursor: default')}>${d.armed ? '대기 중' : '꺼짐'}</button></div>
${d.armed && html`<div aria-hidden="true" style="height: 6px; border-radius: 3px; background: #dde2e5; overflow: hidden"><div style=${`width: ${d.fill}; height: 100%; background: #1f6f93; transition: width .2s linear`}></div></div>`}
<span aria-live="polite" style="color: #5b656d; font-size: 12px">${d.modelMsg || (d.armed ? d.seen + ' / ' + d.hold + '초 · ' + d.top : '켜면 손과 캔을 찾기 시작해요')}</span>
<details style="font-size: 12px"><summary style="min-height: 24px; color: #1f6f93; font-weight: 600; cursor: pointer">현장에서 찍어 보강하기</summary>
<div style="display: flex; flex-direction: column; gap: 6px; margin-top: 6px">
<span style="color: #5b656d">${d.camName} 앞에서 버튼을 누르고 5초 동안 조금씩 움직여 주세요.</span>
<div style="display: grid; grid-template-columns: 1fr 1fr; gap: 6px">
<button type="button" onClick=${d.capPos} disabled=${!d.capOk || !!d.capping} style=${`min-height: 36px; border: 0; border-radius: 10px; background: ${d.capping === 'pos' ? '#1f6f93' : '#fff'}; color: ${d.capping === 'pos' ? '#fff' : '#16191c'}; font-size: 12px; font-weight: 600`}>${d.capping === 'pos' ? d.capLeft + '초 · ' + d.capN + '장' : '캔 든 손 찍기'}</button>
<button type="button" onClick=${d.capNeg} disabled=${!d.capOk || !!d.capping} style=${`min-height: 36px; border: 0; border-radius: 10px; background: ${d.capping === 'neg' ? '#1f6f93' : '#fff'}; color: ${d.capping === 'neg' ? '#fff' : '#16191c'}; font-size: 12px; font-weight: 600`}>${d.capping === 'neg' ? d.capLeft + '초 · ' + d.capN + '장' : '빈 손 찍기'}</button>
</div>
<div style="display: flex; align-items: baseline; justify-content: space-between; gap: 8px; color: #5b656d"><span aria-live="polite">${d.capping ? d.top : d.capMsg || d.localText}</span>
${d.local > 0 && html`<button type="button" onClick=${d.capClear} style="flex: none; min-height: 24px; padding: 0; border: 0; background: none; color: #1f6f93; font-size: 12px; font-weight: 600">현장 예시 지우기</button>`}</div>
</div></details>
</div>`}

${mode === 'live' && html`<div style=${card}>
<div style="display: flex; align-items: center; justify-content: space-between; gap: 8px"><span><span style="display: block; font-size: 14px; font-weight: 600">웃으면 따라 웃기</span><span style="display: block; color: #5b656d; font-size: 12px">사람이 웃으면 사물들이 따라 웃어요</span></span>
<button type="button" onClick=${d.toggleSmile} aria-pressed=${d.smileOn} style=${pill(d.smileOn)}>${d.smileOn ? '켜짐' : '꺼짐'}</button></div>
<div style="display: flex; align-items: center; gap: 8px; font-size: 12px">
<select aria-label="표정 인식 방식" value=${d.smileMode} onChange=${d.pickMode} style="flex: none; min-height: 30px; border: 0; border-radius: 9px; background: #fff; font-size: 12px; font-weight: 600">
<option value="fer">emotion (FER+)</option><option value="mp">기본 웃음 인식</option>
</select>
<span aria-live="polite" style=${`flex: 1; min-width: 0; text-align: right; color: ${d.smiling ? '#1f6f93' : '#5b656d'}; font-weight: ${d.smiling ? 600 : 400}`}>${d.smileText}</span></div>
${d.ferFail && html`<span style="color: #9a4a1c; font-size: 12px">${d.ferFail}</span>`}
</div>`}
</div>`;
}
