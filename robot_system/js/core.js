// 공통: 디자인 캔버스(DC) 컴포넌트를 그대로 돌리기 위한 작은 바탕 + LAN 연결
import { h, html, render, Component } from './vendor/preact-htm.mjs';
export { html, render };

// 디자인의 `class Component extends DCLogic { renderVals() {...} }` 구조를 그대로 쓰기 위한 바탕.
// 각 화면은 template(v) 로 마크업을 돌려준다.
export class DCLogic extends Component {
  render() { return this.template(this.renderVals()); }
}

export function mount(Comp, el, props) { render(h(Comp, props || {}), el); }

// ---- LAN 연결 (server.py 의 /ws 중계)
//   role=host   : PC 시뮬레이터(본체). 로봇의 유일한 명령자.
//   role=remote : 태블릿(행동 고르기, 현장 조종기)
//   role=output : 프로젝터 등 출력
export class Link {
  constructor(role, onMsg) {
    this.role = role; this.onMsg = onMsg || (() => {}); this.ws = null; this.up = false; this.listeners = new Set(); this.info = {};
    if (location.protocol === 'file:') return; // 파일로 열면 연결 없이 혼자 동작
    this.open();
  }
  open() {
    const url = (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws?role=' + this.role;
    let ws; try { ws = new WebSocket(url); } catch (e) { this.retry(); return; }
    this.ws = ws;
    ws.onopen = () => { this.up = true; this.emit(); };
    ws.onclose = () => { this.up = false; this.info = {}; this.emit(); this.retry(); };
    ws.onerror = () => {};
    ws.onmessage = (ev) => {
      let m; try { m = JSON.parse(ev.data); } catch (e) { return; }
      if (m.type === 'clients' || m.type === 'pi') { Object.assign(this.info, m); this.emit(); }
      this.onMsg(m);
    };
  }
  retry() { clearTimeout(this.rt); this.rt = setTimeout(() => this.open(), 1500); }
  send(o) { if (this.ws && this.ws.readyState === 1) { this.ws.send(JSON.stringify(o)); return true; } return false; }
  watch(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); }
  emit() { this.listeners.forEach((f) => f(this)); }
}

// 고정 크기(1180×820) 태블릿 화면을 기기 화면에 맞게 키우거나 줄인다.
export function fitFixed(el, w, h) {
  const go = () => {
    const k = Math.min(window.innerWidth / w, window.innerHeight / h);
    el.style.transformOrigin = '0 0';
    el.style.transform = 'translate(' + Math.max(0, (window.innerWidth - w * k) / 2) + 'px,' + Math.max(0, (window.innerHeight - h * k) / 2) + 'px) scale(' + k + ')';
  };
  window.addEventListener('resize', go); go();
}

// 화면 잠자기 막기 (태블릿에서 시연 중 꺼지지 않게). 지원 안 하면 조용히 넘어간다.
export function keepAwake() {
  let lock = null;
  const req = async () => { try { if ('wakeLock' in navigator && document.visibilityState === 'visible') lock = await navigator.wakeLock.request('screen'); } catch (e) {} };
  document.addEventListener('visibilitychange', req); document.addEventListener('pointerdown', req, { once: true }); req();
}

export const NAME = { pot: '화분', cal: '캘린더', tum: '텀블러', alm: '알람시계', user: '사용자' };
