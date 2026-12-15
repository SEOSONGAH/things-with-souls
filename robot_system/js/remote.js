// 현장 조종기 (태블릿, 어두운 화면). PC 본체와 연결되면 모든 조작을 본체로 보내고,
// 화면 속 로봇은 본체가 보낸 목표 각도를 같은 펌웨어 움직임으로 따라간다.
// 본체가 없으면 디자인 그대로 이 기기 안에서만 시뮬레이션한다.
import { html, mount, Link, fitFixed, keepAwake } from './core.js';
import { RemoteLogic } from './design/remote-logic.js';

class Remote extends RemoteLogic {
  constructor(props) {
    super(props);
    this.link = new Link('remote', (m) => this.onHost(m));
    this.link.watch((l) => { if (l.up) l.send({ cmd: 'hello' }); this.setState({ net: Date.now() }); });
    this.aimAt = 0;
  }
  live() { return this.link.up && this.hostAt && Date.now() - this.hostAt < 3000; }
  onHost(m) {
    if (m.type !== 'state') return;
    const first = !this.live(); this.hostAt = Date.now(); this.host = m;
    const sig = JSON.stringify(m.demo || null); if (sig !== this.demoSig || first) { this.demoSig = sig; this.setState({ demoAt: Date.now() }); } // 인식 결과가 바뀌면 다시 그린다
    if (!this.R) return;
    if (!this.drag) this.want = m.target;
    const p = {};
    if (m.speed !== this.state.speed) p.speed = m.speed;
    if (m.vol !== this.state.vol) p.vol = m.vol;
    if (m.off !== this.state.off) p.off = m.off;
    if (first && m.obj && m.obj !== this.state.obj) p.obj = m.obj;
    // 말하는 중 표시는 본체 기준
    if (this.state.saying) {
      if (m.saying && m.saying.text === this.state.saying) { if (this.state.phase !== '말하는 중') p.phase = '말하는 중'; this.heard = true; }
      else if (this.heard && !m.saying) { p.saying = null; p.phase = ''; this.heard = false; }
    }
    if (Object.keys(p).length) this.setState(p);
  }
  // 디자인의 say: 돌고 나서 이 기기에서 말한다 → 본체가 있으면 본체가 돌고 말한다
  say(t) {
    if (!this.live()) return super.say(t);
    if (!this.R || this.state.off) return;
    this.heard = false; clearTimeout(this.done);
    this.link.send({ cmd: 'say', obj: this.state.obj, text: t });
    this.setState({ saying: t, phase: '도는 중' });
    this.done = setTimeout(() => this.setState({ saying: null, phase: '' }), 15000); // 안전장치
  }
  // 음성 입력 → 문장 → 캔커피 인식 → 상황 해석. 이 화면에만 보여 주는 표시이고, 캔커피 인식(3초 뒤 시나리오 시작)은 PC 쪽 기능을 그대로 켠다
  hear(on) {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (this.rec) { const r0 = this.rec; this.rec = null; try { r0.stop(); } catch (e) {} }
    if (!on) { this.setState({ vOn: false }); return; }
    if (!SR) { this.setState({ vNote: '이 브라우저는 음성 입력이 안 돼요. 문장을 직접 입력해 주세요.' }); return; }
    const r = new SR(); r.lang = 'ko-KR'; r.interimResults = true; r.continuous = false; this.rec = r;
    let said = '';
    r.onresult = (e) => { let t = ''; for (let i = 0; i < e.results.length; i++) t += e.results[i][0].transcript; said = t.trim(); this.setState({ vText: said }); };
    r.onerror = (e) => { const c = e.error; this.setState({ vNote: c === 'no-speech' ? '소리가 안 들렸어요. 다시 눌러 주세요.' : c === 'not-allowed' || c === 'service-not-allowed' ? '마이크를 쓸 수 없어요. 주소가 localhost 인지 확인하거나 직접 입력해 주세요.' : c === 'network' ? '음성 인식에는 인터넷이 필요해요. 직접 입력해 주세요.' : c === 'aborted' ? '' : '음성 입력 오류 · ' + c }); };
    r.onend = () => { const mine = this.rec === r; if (mine) this.rec = null; this.setState({ vOn: false }); if (mine && said) this.understand(said); };
    clearInterval(this.sitTick); this.setState({ vOn: true, vText: '', vNote: '', sit: null });
    try { r.start(); } catch (e) { this.rec = null; this.setState({ vOn: false, vNote: '음성 입력을 시작하지 못했어요. 직접 입력해 주세요.' }); }
  }
  understand(text) {
    text = String(text || '').trim(); if (!text) return;
    clearInterval(this.sitTick);
    const demo = () => (this.live() && this.host && this.host.demo) || null, d0 = demo();
    if (d0 && !d0.armed && d0.canArm && !d0.running) this.link.send({ cmd: 'demo', arm: true }); // 캔커피 인식을 켠다
    const t0 = Date.now(); let best = 0, thinkAt = 0;
    this.setState({ vText: text, vNote: '', sit: { stage: 'see', can: 0, has: false } });
    this.sitTick = setInterval(() => {
      const d = demo(), thr = d ? d.thr : 0.6, now = Date.now(), cur = this.state.sit;
      if (!cur) { clearInterval(this.sitTick); return; }
      const p = d ? Math.max(0, ...(d.hands || []).map((b) => b.p)) : 0; if (p > best) best = p;
      if (cur.stage === 'see') {
        if ((best >= thr && now - t0 > 1200) || now - t0 > 5000) { thinkAt = now; this.setState({ sit: { stage: 'think', can: best, has: best >= thr } }); }
        else if (Math.round(best * 100) !== Math.round(cur.can * 100)) this.setState({ sit: { stage: 'see', can: best, has: best >= thr } });
      } else if (cur.stage === 'think' && now - thinkAt > 1600) {
        clearInterval(this.sitTick); this.setState({ sit: { stage: 'done', can: cur.can, has: cur.has, text: situation(text, cur.has) } });
      }
    }, 150);
  }
  paintOverlay(d) {
    const cv = this.overlay; if (!cv || !cv.clientWidth) return;
    const W = cv.clientWidth * 2, H = cv.clientHeight * 2, g = cv.getContext('2d');
    if (cv.width !== W || cv.height !== H) { cv.width = W; cv.height = H; }
    g.clearRect(0, 0, W, H); if (!d || !d.view) return;
    const box = (b, color, text) => {
      const x = b.x * W, y = b.y * H, w = b.w * W, h = b.h * H;
      g.lineWidth = 6; g.strokeStyle = color; g.strokeRect(x, y, w, h);
      g.font = "600 28px 'Gothic A1', sans-serif"; const tw = g.measureText(text).width + 18, tx = Math.max(0, Math.min(W - tw, x - 3)), ty = y > 42 ? y - 40 : Math.min(H - 40, y + h + 2);
      g.fillStyle = color; g.fillRect(tx, ty, tw, 40); g.fillStyle = '#fff'; g.fillText(text, tx + 9, ty + 29);
    };
    (d.hands || []).forEach((b) => box(b, b.p >= d.thr ? '#1f9d62' : '#c98a1b', (b.p >= d.thr ? '캔 든 손 ' : '손 · 캔 ') + Math.round(b.p * 100) + '%'));
    if (d.face) box(d.face, d.smiling ? '#1f8fc0' : '#6b7780', d.face.text + (d.smiling ? ' · 웃는 중' : ''));
  }
  aim(e) {
    super.aim(e);
    const now = performance.now();
    if (now - this.aimAt > 60) { this.aimAt = now; this.link.send({ cmd: 'aim', deg: Math.round(this.want * 10) / 10 }); }
  }
  renderVals() {
    const v = super.renderVals(), s = this.state, L = this.link;
    const az = this.host && this.host.az; // PC에서 맞춘 사물 각도로 버튼 위치를 옮긴다
    v.objs = v.objs.map((o, i) => {
      const k = ['pot', 'cal', 'tum', 'alm'][i], f = o.look, p = {};
      if (az && typeof az[k] === 'number') { const a = az[k] * 1.75 * Math.PI / 180, x = 350 + 322 * Math.sin(a), y = 300 + 322 * Math.cos(a); p.x = Math.round(Math.max(20, Math.min(572, x - 54))) + 'px'; p.y = Math.round(y - 26) + 'px'; }
      return Object.assign({}, o, p, { look: () => { f(); if (az && typeof az[k] === 'number' && !s.off) this.want = az[k]; this.link.send({ cmd: 'look', obj: k }); } });
    });
    const dUp = v.dialUp; v.dialUp = (e) => { if (this.drag) this.link.send({ cmd: 'aim', deg: Math.round(this.want * 10) / 10 }); dUp(e); };
    const fo = v.off; v.off = () => { this.link.send({ cmd: 'off', on: !s.off }); fo(); };
    const fs = v.setSpeed; v.setSpeed = (e) => { fs(e); this.link.send({ cmd: 'speed', v: +e.target.value }); };
    const fv = v.setVol; v.setVol = (e) => { fv(e); this.link.send({ cmd: 'vol', v: +e.target.value }); };
    // 인식 결과 (PC 시뮬레이터가 보내 주는 것): 카메라 화면 위에 얼굴·손 네모와 결과를 겹쳐 그린다
    const d = (this.live() && this.host && this.host.demo) || null, send = (o) => () => this.link.send(Object.assign({ cmd: 'demo' }, o));
    v.recog = d; v.recogCam = d ? d.cam : 'speaker';
    v.camSrc = d && d.view ? '/cam/' + d.cam + '?remote=' + d.cam : '';
    v.overlayRef = (el) => { this.overlay = el; };
    v.pickCam = (e) => this.link.send({ cmd: 'demo', cam: e.target.value });
    v.toggleSmile = d ? send({ smile: !d.smileOn }) : null; v.toggleArm = d ? send({ arm: !d.armed }) : null; v.toggleRun = d ? send({ run: !d.running }) : null;
    const sit = s.sit, chip = (name, state) => ({ name, bg: state === 'ok' ? '#1f9d62' : state === 'run' ? '#c98a1b' : state === 'no' ? '#59656d' : '#2f373d', ink: state ? '#fff' : '#a3afb7' });
    v.vOn = !!s.vOn; v.vText = s.vText || '';
    v.vToggle = () => this.hear(!s.vOn);
    v.vInput = (e) => this.setState({ vText: e.target.value });
    v.vSubmit = (e) => { e.preventDefault(); this.hear(false); this.understand(s.vText); };
    v.vChips = [chip('음성 입력', s.vOn ? 'run' : sit ? 'ok' : ''),
      chip(!sit ? '캔커피 인식' : sit.has ? '캔커피 ' + Math.round(sit.can * 100) + '%' : sit.stage === 'see' ? '캔커피 확인 중 ' + Math.round(sit.can * 100) + '%' : '캔커피 안 보임', !sit ? '' : sit.has ? 'ok' : sit.stage === 'see' ? 'run' : 'no'),
      chip(sit && sit.stage === 'think' ? '상황 해석 중…' : '상황 해석', !sit || sit.stage === 'see' ? '' : sit.stage === 'think' ? 'run' : 'ok')];
    v.vResult = sit && sit.stage === 'done' ? '? ⇒ ' + sit.text : ''; v.vHint = s.vNote || (s.vOn ? '듣는 중… 말해 주세요' : sit ? '처리 중…' : '예: “아, 커피 한 잔 더 마실까?”');
    this.paintOverlay(d);
    const live = this.live();
    v.mode = location.protocol === 'file:' ? '시뮬레이션' : !L.up ? '연결 중…' : live ? '실물 조종 중' : 'PC 화면을 열어 주세요';
    v.modeInk = live ? '#8fd0ec' : '#a3afb7';
    return v;
  }
  template(v) {
    return html`
<main style="width: 1180px; height: 820px; box-sizing: border-box; padding: 28px 32px 32px; display: flex; flex-direction: column; gap: 20px; background: #111417; color: #eef3f5; font-family: Lexend, 'Gothic A1', 'Malgun Gothic', sans-serif; font-size: 16px; line-height: 1.4; word-break: keep-all">
<header style="display: flex; align-items: center; justify-content: space-between; height: 48px">
<div style="display: flex; align-items: baseline; gap: 14px"><h1 style="margin: 0; font-size: 20px; font-weight: 600; letter-spacing: -.02em">Getting in Touch</h1><span style=${`font-size: 15px; color: ${v.modeInk}`}>현장 조종기 · ${v.mode}</span></div>
<button type="button" onClick=${v.off} aria-pressed=${v.isOff} style=${`min-height: 48px; padding: 0 24px; border: 0; border-radius: 16px; background: ${v.offBg}; color: ${v.offInk}; font-weight: 600`}>${v.offName}</button>
</header>

<div style="flex: 1; min-height: 0; display: grid; grid-template-columns: minmax(0, 1fr) 392px; gap: 24px">
<section aria-label="머리 방향" style="position: relative; border-radius: 30px; background: #191d21; overflow: hidden">
<canvas ref=${v.stageRef} role="img" aria-label="지금 로봇이 보는 방향" style=${`position: absolute; inset: 0; width: 100%; height: 100%; display: block; opacity: ${v.dim}`}></canvas>
<div style="position: absolute; left: 28px; top: 24px"><span style="display: block; font-size: 15px; color: #a3afb7" ref=${v.stRef}></span><span ref=${v.degRef} style="display: block; font-size: 56px; font-weight: 500; letter-spacing: -.04em; line-height: 1.1; font-variant-numeric: tabular-nums"></span></div>
<svg viewBox="0 0 700 692" onPointerDown=${v.dialDown} onPointerMove=${v.dialMove} onPointerUp=${v.dialUp} onPointerCancel=${v.dialUp} aria-hidden="true" style="position: absolute; left: 0; top: 0; width: 700px; height: 692px; touch-action: none; cursor: pointer">
<path d="M139.7 415.1A240 240 0 0 0 560.3 415.1" fill="none" stroke="#333b41" stroke-width="10" stroke-linecap="round"></path>
<path d=${v.ticks} stroke="#7d8a93" stroke-width="2" stroke-linecap="round"></path>
<g ref=${v.knobRef}><circle cx="350" cy="540" r="32" fill="#191d21"></circle><circle cx="350" cy="540" r="23" fill="#eef3f5"></circle></g>
</svg>
${v.objs.map((o) => html`<button type="button" onClick=${o.look} aria-pressed=${o.on} style=${`position: absolute; left: ${o.x}; top: ${o.y}; width: 108px; height: 52px; padding: 0; border: 0; border-radius: 26px; background: ${o.bg}; color: ${o.ink}; font-weight: 600`}>${o.name}</button>`)}
</section>

<section aria-label="인식 결과와 설정" style="display: flex; flex-direction: column; gap: 14px; min-height: 0">
<div data-recog="recogPanel" style="flex: 1; min-height: 0; display: flex; flex-direction: column; gap: 10px; padding: 16px 20px; border-radius: 30px; background: #191d21">
<div style="display: flex; align-items: center; justify-content: space-between; gap: 8px"><h2 style="margin: 0; font-size: 18px; font-weight: 600">인식 결과</h2>
<select aria-label="인식에 쓸 카메라" value=${v.recogCam} onChange=${v.pickCam} disabled=${!v.recog} style="min-height: 36px; padding: 0 8px; border: 1px solid #59656d; border-radius: 12px; background: #191d21; color: #eef3f5; font: inherit; font-size: 14px"><option value="speaker">스피커 카메라</option><option value="pc">PC 카메라</option></select></div>
<div style="flex: none; display: flex; justify-content: center; border-radius: 16px; background: #0b0d0f; overflow: hidden"><div style="position: relative; height: 176px; aspect-ratio: 4 / 3">
${v.camSrc ? html`<img src=${v.camSrc} alt="" style="position: absolute; inset: 0; width: 100%; height: 100%; object-fit: fill; display: block" />` : html`<span style="position: absolute; inset: 0; display: grid; place-items: center; padding: 0 24px; color: #a3afb7; font-size: 13px; text-align: center">${v.recog ? '아래에서 인식을 켜면 카메라 화면과 결과가 보여요' : 'PC 시뮬레이터를 열면 여기에 인식 결과가 보여요'}</span>`}
<canvas ref=${v.overlayRef} aria-hidden="true" style="position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none"></canvas>
</div></div>
<div data-voice="voicePanel" style="flex: none; display: flex; flex-direction: column; gap: 8px; padding: 12px 14px; border-radius: 16px; background: #22282d">
<form onSubmit=${v.vSubmit} style="display: flex; gap: 8px; margin: 0">
<button type="button" onClick=${v.vToggle} aria-pressed=${v.vOn} style=${`flex: none; min-height: 40px; padding: 0 14px; border: 0; border-radius: 12px; font-size: 14px; font-weight: 600; background: ${v.vOn ? '#c8322b' : '#1f6f93'}; color: #fff`}>${v.vOn ? '듣는 중 ■' : '음성 입력'}</button>
<input aria-label="들린 문장" value=${v.vText} onInput=${v.vInput} placeholder="말하거나 직접 입력" style="flex: 1; min-width: 0; min-height: 40px; box-sizing: border-box; padding: 0 12px; border: 1px solid #59656d; border-radius: 12px; background: #191d21; color: #eef3f5; font: inherit; font-size: 15px" />
</form>
<div style="display: flex; flex-wrap: wrap; gap: 6px">${v.vChips.map((c) => html`<span style=${`padding: 3px 10px; border-radius: 999px; font-size: 13px; font-weight: 600; background: ${c.bg}; color: ${c.ink}`}>${c.name}</span>`)}</div>
<p aria-live="polite" style=${`margin: 0; min-height: 40px; font-size: ${v.vResult ? 15 : 14}px; font-weight: ${v.vResult ? 600 : 400}; color: ${v.vResult ? '#8fd0ec' : '#a3afb7'}`}>${v.vResult || v.vHint}</p>
</div>
<div style="display: flex; align-items: center; justify-content: space-between; gap: 10px"><span style="min-width: 0"><span style="display: block; font-weight: 600">웃으면 따라 웃기</span><span aria-live="polite" style=${`display: block; font-size: 14px; color: ${v.recog && v.recog.smiling ? '#8fd0ec' : '#a3afb7'}`}>${v.recog && v.recog.smileOn ? (v.recog.smileText || '준비 중…') : '꺼짐'}</span></span>
<button type="button" onClick=${v.toggleSmile} disabled=${!v.recog} aria-pressed=${!!(v.recog && v.recog.smileOn)} style=${`flex: none; min-height: 44px; padding: 0 16px; border: 0; border-radius: 14px; font-size: 15px; font-weight: 600; background: ${v.recog && v.recog.smileOn ? '#eef3f5' : '#2a3136'}; color: ${v.recog && v.recog.smileOn ? '#111417' : '#eef3f5'}; opacity: ${v.recog ? 1 : .5}`}>${v.recog && v.recog.smileOn ? '켜짐' : '켜기'}</button></div>
<div style="display: flex; align-items: center; justify-content: space-between; gap: 10px"><span style="min-width: 0"><span style="display: block; font-weight: 600">캔커피 든 손 → 시나리오</span><span aria-live="polite" style="display: block; font-size: 14px; color: #a3afb7">${v.recog && v.recog.armed ? v.recog.seen + ' / ' + v.recog.hold + '초 · ' + v.recog.top : '꺼짐'}</span></span>
<button type="button" onClick=${v.toggleArm} disabled=${!v.recog || !v.recog.canArm} aria-pressed=${!!(v.recog && v.recog.armed)} style=${`flex: none; min-height: 44px; padding: 0 16px; border: 0; border-radius: 14px; font-size: 15px; font-weight: 600; background: ${v.recog && v.recog.armed ? '#eef3f5' : '#2a3136'}; color: ${v.recog && v.recog.armed ? '#111417' : '#eef3f5'}; opacity: ${v.recog && v.recog.canArm ? 1 : .5}`}>${v.recog && v.recog.armed ? '대기 중' : '켜기'}</button></div>
<div style="display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-top: auto"><span style="min-width: 0"><span style="display: block; font-weight: 600">시나리오</span><span aria-live="polite" style="display: block; font-size: 14px; color: #a3afb7">${v.recog && v.recog.msg ? v.recog.msg : '대기'}</span></span>
<button type="button" onClick=${v.toggleRun} disabled=${!v.recog} style=${`flex: none; min-height: 44px; padding: 0 16px; border: 0; border-radius: 14px; font-size: 15px; font-weight: 600; background: ${v.recog && v.recog.running ? '#c8322b' : '#1f6f93'}; color: #fff; opacity: ${v.recog ? 1 : .5}`}>${v.recog && v.recog.running ? '■ 중단' : '▶ 재생'}</button></div>
</div>
<div style="padding: 18px 22px 12px; border-radius: 30px; background: #191d21">
<label style="display: block"><span style="display: flex; justify-content: space-between; font-weight: 500"><span>도는 빠르기</span><span style="color: #a3afb7">${v.speedText}</span></span><input class="rd" type="range" min="3" max="40" step="1" value=${v.speed} onInput=${v.setSpeed} style=${`background-size: ${v.speedFill} 8px, 100% 8px`} /></label>
</div>
</section>
</div>
</main>`;
  }
}

// 들린 문장과 캔커피 인식 결과로 상황을 한 줄로 (정해 둔 낱말 규칙)
function situation(text, has) {
  const t = text.replace(/\s+/g, ''), coffee = /커피|라떼|카페|coffee/i.test(t), more = /더|한잔|또/.test(t), wonder = /까|고민|어쩌지|\?/.test(t);
  if (coffee && (more || wonder)) return '사용자가 커피를 한 잔 더 마실지 말지 고민하는 상황';
  if (coffee || has) return '사용자가 커피를 마시려는 상황';
  return '상황을 알아내지 못했어요 · 다시 말해 주세요';
}

const el = document.getElementById('app');
fitFixed(el, 1180, 820); keepAwake();
mount(Remote, el, { shell: new URLSearchParams(location.search).get('shell') || 'white' });
