// 행동 고르기 (태블릿). 카드를 누르면 PC 본체로 move 명령을 보내 실제 로봇이 움직인다.
// 카드 안 미리보기 애니메이션은 디자인 그대로 이 기기에서 돈다.
import { html, mount, Link, fitFixed, keepAwake } from './core.js';
import { BehaviorsLogic } from './design/behaviors-logic.js';

class Behaviors extends BehaviorsLogic {
  constructor(props) {
    super(props);
    this.state.playing = false; // 처음 열었을 때 로봇이 혼자 움직이지 않게
    this.link = new Link('remote', (m) => this.onHost(m));
    this.link.watch((l) => { if (l.up) l.send({ cmd: 'hello' }); this.setState({ net: Date.now() }); });
  }
  onHost(m) {
    if (m.type !== 'state') return;
    this.host = m; this.hostAt = Date.now();
    // 본체에서 동작이 끝나면 버튼을 "움직이기"로 되돌린다
    const running = m.kind === 'move' && m.playing;
    if (this.state.playing && this.sentAt && Date.now() - this.sentAt > 800 && !running) this.setState({ playing: false });
  }
  send(o) { this.link.send(o); }
  go(p) { // 카드/사물/빠르기 → 바로 움직이기
    const s = Object.assign({}, this.state, p);
    this.sentAt = Date.now();
    this.send({ cmd: 'move', id: s.pick, obj: s.obj, speed: s.speed });
  }
  renderVals() {
    const v = super.renderVals(), s = this.state;
    // 디자인의 pick 핸들러를 감싸서, 고를 때마다 본체로도 보낸다
    v.cards = v.cards.map((c, i) => { const m = this.R && this.R.MOVES[s.page * 3 + i], f = c.pick; return Object.assign({}, c, { pick: () => { f(); if (m) this.go({ pick: m.id }); } }); });
    v.targets = v.targets.map((t, i) => { const k = ['pot', 'cal', 'tum', 'alm'][i], f = t.pick; return Object.assign({}, t, { pick: () => { f(); this.go({ obj: k }); } }); });
    v.speeds = v.speeds.map((t, i) => { const k = [7, 13, 26][i], f = t.pick; return Object.assign({}, t, { pick: () => { f(); this.go({ speed: k }); } }); });
    v.play = () => { if (s.playing) { this.setState({ playing: false }); this.send({ cmd: 'halt' }); } else { this.t = 0; this.setState({ playing: true }); this.go({}); } };
    const L = this.link, fresh = this.hostAt && Date.now() - this.hostAt < 3000;
    v.netDot = !L.up ? '#b9c2c8' : '#2f9e6a';
    v.netText = location.protocol === 'file:' ? '미리보기' : !L.up ? '연결 중…' : 'PC와 연결됨';
    v.netHint = L.up && !fresh ? 'PC 화면(시뮬레이터)을 열어 주세요' : '';
    return v;
  }
  template(v) {
    return html`
<main style="width: 1180px; height: 820px; box-sizing: border-box; padding: 32px 40px 32px; display: flex; flex-direction: column; background: #eff1f3; color: #16191c; font-family: Lexend, 'Gothic A1', 'Malgun Gothic', sans-serif; font-size: 16px; line-height: 1.4; word-break: keep-all">
<header style="display: flex; align-items: center; justify-content: space-between; height: 28px">
<strong style="font-size: 20px; font-weight: 600; letter-spacing: -.02em">Getting in Touch</strong>
<div style="display: flex; align-items: center; gap: 18px">
<span style="display: flex; align-items: center; gap: 7px; font-size: 14px; color: #555f67"><span style=${`width: 8px; height: 8px; border-radius: 4px; background: ${v.netDot}`}></span>${v.netHint || v.netText}</span>
<div style="display: flex; gap: 8px">${v.dots.map((d) => html`<span style=${`width: ${d.w}; height: 8px; border-radius: 4px; background: ${d.c}`}></span>`)}</div>
</div>
</header>
<div style="margin: 22px 0 24px; text-align: center">
<h1 style="margin: 0; font-size: 34px; font-weight: 600; letter-spacing: -.02em; line-height: 1.25">로봇이 어떻게 움직일까요?</h1>
<p style="margin: 6px 0 0; font-size: 17px; color: #555f67">카드를 누르면 로봇이 바로 움직입니다.</p>
</div>

<div style="display: flex; align-items: center; gap: 16px">
<button type="button" aria-label="앞 카드" onClick=${v.prev} style=${`flex: none; width: 52px; height: 52px; padding: 0; border: 0; border-radius: 26px; background: #ffffff; opacity: ${v.prevO}; display: grid; place-items: center`}><svg width="20" height="20" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12.5 4 6.5 10l6 6"></path></svg></button>
<div style="flex: 1; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px">
${v.cards.map((c) => html`<button type="button" onClick=${c.pick} aria-pressed=${c.on} style=${`display: flex; flex-direction: column; height: 468px; padding: 22px 22px 18px; box-sizing: border-box; border: 2px solid ${c.line}; border-radius: 28px; background: ${c.bg}; text-align: left; overflow: hidden`}>
<span style="display: flex; align-items: baseline; justify-content: space-between; width: 100%"><span style="font-size: 22px; font-weight: 600; letter-spacing: -.02em">${c.name}</span><span style="font-size: 15px; color: #555f67; font-variant-numeric: tabular-nums">${c.len}</span></span>
<span style="margin-top: 2px; font-size: 15px; color: #555f67">${c.desc}</span>
<canvas ref=${c.ref} aria-hidden="true" style="display: block; flex: none; width: calc(100% + 44px); height: 290px; margin: 2px -22px 0"></canvas>
<svg viewBox="0 0 280 56" preserveAspectRatio="none" aria-hidden="true" style="display: block; width: 100%; height: 56px; margin-top: auto"><path d="M0 28H280" stroke="#d3d9dd" stroke-width="1" vector-effect="non-scaling-stroke"></path><path d=${c.path} fill="none" stroke=${c.ink} stroke-width="2.5" stroke-linejoin="round" vector-effect="non-scaling-stroke"></path></svg>
</button>`)}
</div>
<button type="button" aria-label="다음 카드" onClick=${v.next} style=${`flex: none; width: 52px; height: 52px; padding: 0; border: 0; border-radius: 26px; background: #ffffff; opacity: ${v.nextO}; display: grid; place-items: center`}><svg width="20" height="20" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m7.5 4 6 6-6 6"></path></svg></button>
</div>

<div style="margin-top: auto; display: flex; align-items: center; gap: 28px; padding: 12px 12px 12px 26px; border-radius: 26px; background: #ffffff">
<div role="group" aria-label="바라볼 사물" style=${`display: flex; align-items: center; gap: 6px; opacity: ${v.aimO}`}><span style="margin-right: 8px; font-size: 15px; color: #555f67">볼 사물</span>
${v.targets.map((t) => html`<button type="button" onClick=${t.pick} aria-pressed=${t.on} style=${`min-height: 48px; padding: 0 16px; border: 0; border-radius: 16px; background: ${t.bg}; color: ${t.ink}; font-weight: 600`}>${t.name}</button>`)}
</div>
<div role="group" aria-label="빠르기" style="display: flex; align-items: center; gap: 6px"><span style="margin-right: 8px; font-size: 15px; color: #555f67">빠르기</span>
${v.speeds.map((t) => html`<button type="button" onClick=${t.pick} aria-pressed=${t.on} style=${`min-height: 48px; padding: 0 16px; border: 0; border-radius: 16px; background: ${t.bg}; color: ${t.ink}; font-weight: 600`}>${t.name}</button>`)}
</div>
<button type="button" onClick=${v.play} style="margin-left: auto; min-height: 56px; padding: 0 28px; border: 0; border-radius: 18px; background: #1f6f93; color: #ffffff; font-size: 17px; font-weight: 600">${v.playName}</button>
</div>
</main>`;
  }
}

const el = document.getElementById('app');
fitFixed(el, 1180, 820); keepAwake();
mount(Behaviors, el, { shell: new URLSearchParams(location.search).get('shell') || 'white' });
