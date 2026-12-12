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

<section aria-label="말과 설정" style="display: flex; flex-direction: column; gap: 14px; min-height: 0">
<div style="flex: 1; min-height: 0; display: flex; flex-direction: column; gap: 8px; padding: 22px; border-radius: 30px; background: #191d21">
<div style="display: flex; align-items: baseline; justify-content: space-between; margin-bottom: 4px"><h2 style="margin: 0; font-size: 18px; font-weight: 600">${v.lineTitle}</h2><span style="font-size: 15px; color: #8fd0ec">${v.sayState}</span></div>
${v.lines.map((l) => html`<button type="button" onClick=${l.say} style=${`min-height: 60px; padding: 8px 18px; border: 0; border-radius: 18px; background: ${l.bg}; color: ${l.ink}; font-size: 16px; font-weight: 500; line-height: 1.35; text-align: left`}>${l.text}</button>`)}
<form onSubmit=${v.sayOwn} style="display: flex; gap: 8px; margin: auto 0 0"><input type="text" aria-label="직접 쓴 말" placeholder="직접 쓰기" value=${v.text} onInput=${v.setText} style="flex: 1; min-width: 0; height: 52px; box-sizing: border-box; padding: 0 18px; border: 1px solid #59656d; border-radius: 18px; background: transparent" /><button type="submit" style="flex: none; height: 52px; padding: 0 20px; border: 0; border-radius: 18px; background: #8fd0ec; color: #0e1a20; font-weight: 600">말하기</button></form>
</div>
<div style="padding: 18px 22px 12px; border-radius: 30px; background: #191d21">
<label style="display: block"><span style="display: flex; justify-content: space-between; font-weight: 500"><span>도는 빠르기</span><span style="color: #a3afb7">${v.speedText}</span></span><input class="rd" type="range" min="3" max="40" step="1" value=${v.speed} onInput=${v.setSpeed} style=${`background-size: ${v.speedFill} 8px, 100% 8px`} /></label>
<label style="display: block; margin-top: 6px"><span style="display: flex; justify-content: space-between; font-weight: 500"><span>음량</span><span style="color: #a3afb7">${v.volText}</span></span><input class="rd" type="range" min="0" max="100" step="5" value=${v.vol} onInput=${v.setVol} style=${`background-size: ${v.volText} 8px, 100% 8px`} /></label>
</div>
</section>
</div>
</main>`;
  }
}

const el = document.getElementById('app');
fitFixed(el, 1180, 820); keepAwake();
mount(Remote, el, { shell: new URLSearchParams(location.search).get('shell') || 'white' });
