// 카메라 두 개: 스피커(로봇 머리) 카메라 + 프로젝터 쪽 깊이 카메라
import { html, NAME } from './core.js';

// tumbler 사물 이름/키 → 우리 사물 id
export function ourId(o) {
  const k = ((o.key || '') + ' ' + (o.name || '')).toLowerCase();
  if (/tum|텀블|cup|bottle/.test(k)) return 'tum';
  if (/pot|plant|화분/.test(k)) return 'pot';
  if (/cal|캘린|달력/.test(k)) return 'cal';
  if (/alarm|clock|알람|시계/.test(k)) return 'alm';
  return null;
}

// 스피커 카메라 위에 그리는 것: 조준선(카메라가 머리에 달려 있어 화면 가운데 = 스피커가 향하는 곳),
// tumbler 에 저장된 사물 위치, 움직일 목표, 말하는 중 표시
export function drawSpeakerOverlay(g, w, h, pi, speaking) {
  g.clearRect(0, 0, w, h);
  if (!pi || !pi.ok || pi.current == null) return;
  const cam = pi.cam || { invert: true, upf: 520 }, sign = cam.invert ? -1 : 1, upf = cam.upf || 520;
  const xOf = (pulse) => w * (0.5 + (pulse - pi.current) / (sign * upf));
  const k = w / 480, font = (px, wt) => (wt || 600) + ' ' + Math.round(px * k) + "px Lexend, 'Gothic A1', sans-serif";
  const t = performance.now() / 1000;
  // 사물 위치 (화면 아래 띠)
  (pi.objects || []).forEach((o) => {
    if (typeof o.pulse !== 'number') return;
    const x = xOf(o.pulse); if (x < -40 || x > w + 40) return;
    const on = speaking && ourId(o) === speaking;
    g.strokeStyle = on ? 'rgba(143,208,236,.95)' : 'rgba(255,255,255,.55)'; g.lineWidth = 2 * k; g.setLineDash([4 * k, 5 * k]);
    g.beginPath(); g.moveTo(x, h * 0.12); g.lineTo(x, h - 34 * k); g.stroke(); g.setLineDash([]);
    const label = o.name || o.key; g.font = font(12);
    const tw = g.measureText(label).width + 16 * k, bx = Math.max(4, Math.min(w - tw - 4, x - tw / 2));
    g.fillStyle = on ? '#8fd0ec' : 'rgba(17,20,23,.78)'; roundRect(g, bx, h - 30 * k, tw, 22 * k, 11 * k); g.fill();
    g.fillStyle = on ? '#0e1a20' : '#eef3f5'; g.textBaseline = 'middle'; g.fillText(label, bx + 8 * k, h - 19 * k);
  });
  // 목표 (움직이는 중일 때)
  if (typeof pi.target === 'number' && Math.abs(pi.target - pi.current) > 2) {
    const x = Math.max(14 * k, Math.min(w - 14 * k, xOf(pi.target))), dir = xOf(pi.target) > w / 2 ? 1 : -1;
    g.strokeStyle = '#f2c14e'; g.lineWidth = 2.5 * k;
    g.beginPath(); g.moveTo(w / 2, h * 0.5); g.lineTo(x, h * 0.5); g.stroke();
    g.fillStyle = '#f2c14e'; g.beginPath(); g.moveTo(x, h * 0.5); g.lineTo(x - dir * 10 * k, h * 0.5 - 6 * k); g.lineTo(x - dir * 10 * k, h * 0.5 + 6 * k); g.fill();
  }
  // 조준선
  const cx = w / 2, cy = h * 0.5;
  g.strokeStyle = 'rgba(255,255,255,.9)'; g.lineWidth = 1.5 * k;
  g.beginPath(); g.moveTo(cx, 6 * k); g.lineTo(cx, cy - 22 * k); g.moveTo(cx, cy + 22 * k); g.lineTo(cx, h - 40 * k); g.stroke();
  g.beginPath(); g.arc(cx, cy, 14 * k, 0, 7); g.stroke();
  if (speaking) { // 소리 나가는 중: 퍼지는 고리
    for (let i = 0; i < 3; i++) { const u = (t * 0.9 + i / 3) % 1; g.strokeStyle = 'rgba(143,208,236,' + (1 - u) * 0.9 + ')'; g.lineWidth = 2.5 * k; g.beginPath(); g.arc(cx, cy, (16 + u * 46) * k, 0, 7); g.stroke(); }
  }
  // 왼쪽 위 숫자
  const d = pi.deg == null ? '' : (pi.deg < 0 ? '−' : '') + Math.abs(Math.round(pi.deg)) + '°';
  g.font = font(13); const txt = d + '  ' + Math.round(pi.current) + 'µs' + (speaking ? '  · ' + NAME[speaking] + ' 쪽으로 소리' : '');
  const tw = g.measureText(txt).width + 18 * k;
  g.fillStyle = 'rgba(17,20,23,.72)'; roundRect(g, 8 * k, 8 * k, tw, 24 * k, 12 * k); g.fill();
  g.fillStyle = '#eef3f5'; g.textBaseline = 'middle'; g.fillText(txt, 17 * k, 20 * k);
}
function roundRect(g, x, y, w, h, r) { g.beginPath(); g.moveTo(x + r, y); g.arcTo(x + w, y, x + w, y + h, r); g.arcTo(x + w, y + h, x, y + h, r); g.arcTo(x, y + h, x, y, r); g.arcTo(x, y, x + w, y, r); g.closePath(); }

// 깊이 카메라 소스: 없음 / 이 PC 에 꽂은 카메라 / 영상 주소(MJPEG·이미지)
export class DepthSource {
  constructor(onChange) {
    this.onChange = onChange; this.devices = []; this.stream = null; this.err = '';
    try { this.src = JSON.parse(localStorage.getItem('depthSrc') || 'null') || { kind: 'none' }; } catch (e) { this.src = { kind: 'none' }; }
    this.list();
    if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) navigator.mediaDevices.addEventListener('devicechange', () => this.list());
  }
  async list() {
    try { const all = await navigator.mediaDevices.enumerateDevices(); this.devices = all.filter((d) => d.kind === 'videoinput'); } catch (e) { this.devices = []; }
    this.onChange();
  }
  set(src) { this.src = src; localStorage.setItem('depthSrc', JSON.stringify(src)); this.stop(); this.err = ''; this.onChange(); }
  stop() { if (this.stream) { this.stream.getTracks().forEach((t) => t.stop()); this.stream = null; } }
  async attach(video) { // 장치 카메라를 <video> 에 연결
    if (!video || this.src.kind !== 'device' || this.stream) return;
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({ video: this.src.id ? { deviceId: { exact: this.src.id } } : true, audio: false });
      video.srcObject = this.stream; video.play().catch(() => {}); this.err = ''; this.list();
    } catch (e) { this.err = '카메라를 열 수 없어요: ' + (e.name || e.message); this.onChange(); }
  }
}

const PANEL = 'display: flex; flex-direction: column; gap: 10px; min-width: 0; padding: 14px; box-sizing: border-box; border-radius: 22px; background: rgba(255,255,255,.93)';
// 화면 높이에 맞춰 영상 크기를 줄인다 (위 76px + 아래 재생 패널 308px + 패널 안 버튼들 약 280px 를 뺀 높이)
const SCREEN = 'position: relative; width: min(100%, max(240px, calc((100vh - 664px) * 4 / 3))); margin: 0 auto; aspect-ratio: 4 / 3; border-radius: 14px; background: #16191c; overflow: hidden';
const CHIP = (on) => `display: flex; align-items: center; gap: 6px; font-size: 12px; color: ${on ? '#1f6f93' : '#5b656d'}; font-weight: 600; white-space: nowrap`;
const DOT = (c) => `width: 8px; height: 8px; border-radius: 4px; background: ${c}`;

// 카메라 보기: 두 패널
export function camsTemplate(v) {
  return html`
<div class="cams" aria-label="카메라" style="display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; align-content: start">
<section style=${PANEL}>
<div style="display: flex; align-items: baseline; justify-content: space-between; gap: 8px">
<h2 style="margin: 0; font-size: 15px; font-weight: 600">스피커 카메라</h2>
<span style=${CHIP(v.spkLive)}><span style=${DOT(v.spkLive ? '#2f9e6a' : '#b9c2c8')}></span>${v.spkStatus}</span>
</div>
<div style=${SCREEN + '; cursor: crosshair'} onClick=${v.camClick} title="누르면 그곳이 가운데로 오게 돌아요">
${v.spkSrc && html`<img src=${v.spkSrc} alt="" onLoad=${v.spkLoad} onError=${v.spkErr} style="position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; display: block" />`}
<canvas ref=${v.spkCanvas} aria-hidden="true" style="position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none"></canvas>
${!v.spkLive && html`<div style="position: absolute; inset: 0; display: grid; place-items: center; padding: 20px; color: #a3afb7; font-size: 14px; text-align: center">${v.spkEmpty}</div>`}
</div>
<div style="display: flex; flex-direction: column; gap: 8px">
<div style="display: flex; align-items: center; justify-content: space-between; gap: 8px"><h3 style="margin: 0; font-size: 14px; font-weight: 600">사물 위치 맞추기</h3><span style="font-size: 12px; color: #1f6f93; font-weight: 600">${v.calDone}</span></div>
<div role="group" aria-label="맞출 사물" style="display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 4px">
${v.calObjs.map((o) => html`<button type="button" onClick=${o.pick} aria-pressed=${o.on} style=${`min-height: 40px; padding: 0 4px; border: 0; border-radius: 11px; background: ${o.on ? '#16191c' : '#eceff1'}; color: ${o.on ? '#fff' : '#16191c'}; font-size: 13px; font-weight: 600; line-height: 1.15`}>${o.name}<span style=${`display: block; font-size: 11px; font-weight: 500; opacity: .7`}>${o.deg}</span></button>`)}
</div>
<div style="display: flex; gap: 4px">
${[['«', -1, 5, '5° 왼쪽'], ['‹', -1, 1, '1° 왼쪽'], ['›', 1, 1, '1° 오른쪽'], ['»', 1, 5, '5° 오른쪽']].map((j, i) => html`${i === 2 && html`<button type="button" onClick=${v.calCenter} style="min-height: 40px; padding: 0 10px; border: 0; border-radius: 11px; background: #eceff1; font-size: 13px; font-weight: 600">정면</button>`}<button type="button" aria-label=${j[3]} onClick=${v.calJog(j[1], j[2])} style="flex: none; width: 40px; min-height: 40px; padding: 0; border: 0; border-radius: 11px; background: #eceff1; font-size: 20px; font-weight: 600; line-height: 1">${j[0]}</button>`)}
<button type="button" onClick=${v.calSave} style="flex: 1; min-width: 0; min-height: 40px; padding: 0 10px; border: 0; border-radius: 11px; background: #1f6f93; color: #fff; font-size: 13px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis">${v.calName} 위치로 저장</button>
</div>
<p style="margin: 0; color: #5b656d; font-size: 12px">사물을 고르고, 영상을 누르거나 ‹ › (키보드 ← →, Shift는 5°)로 가운데 선을 사물에 맞춘 뒤 저장하세요. Enter도 저장이에요.</p>
<div style="display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px; padding-top: 8px; border-top: 1px solid #dde2e5; font-size: 13px">
<label style="display: flex; align-items: center; gap: 6px; font-weight: 600"><input type="checkbox" checked=${v.inv} onChange=${v.toggleInv} style="width: 18px; height: 18px; accent-color: #1f6f93" />좌우 반대로</label>
<span style="display: flex; align-items: center; gap: 4px"><span style="font-weight: 600">정면 보정</span>
<button type="button" onClick=${v.trimBy(-5)} aria-label="정면 보정 줄이기" style="width: 30px; min-height: 30px; padding: 0; border: 0; border-radius: 9px; background: #eceff1; font-weight: 600">−</button>
<span style="min-width: 52px; text-align: center; font-variant-numeric: tabular-nums">${v.trimText}</span>
<button type="button" onClick=${v.trimBy(5)} aria-label="정면 보정 늘리기" style="width: 30px; min-height: 30px; padding: 0; border: 0; border-radius: 9px; background: #eceff1; font-weight: 600">+</button></span>
${v.canSync && html`<button type="button" onClick=${v.syncAz} style="min-height: 30px; padding: 0; border: 0; background: none; color: #1f6f93; font-size: 13px; font-weight: 600">파이 저장 위치 가져오기</button>`}
</div>
</div>
</section>

<section style=${PANEL}>
<div style="display: flex; align-items: baseline; justify-content: space-between; gap: 8px">
<h2 style="margin: 0; font-size: 15px; font-weight: 600">프로젝터 깊이 카메라</h2>
<span style=${CHIP(v.depLive)}><span style=${DOT(v.depLive ? '#2f9e6a' : '#b9c2c8')}></span>${v.depStatus}</span>
</div>
<div style=${SCREEN}>
${v.depKind === 'device' && html`<video key=${v.depSel} ref=${v.depVideo} muted playsinline autoplay style="position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; display: block"></video>`}
${v.depKind === 'url' && v.depUrl && html`<img src=${v.depUrl} alt="" style="position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; display: block" />`}
${v.depKind === 'none' && html`<div style="position: absolute; inset: 0; display: grid; place-items: center; padding: 20px; color: #a3afb7; font-size: 14px; text-align: center; line-height: 1.5">아직 연결 전이에요.<br />아래에서 카메라를 고르면 바로 보여요.</div>`}
</div>
<label style="display: flex; align-items: center; gap: 8px; font-size: 13px"><span style="color: #5b656d; white-space: nowrap">영상</span>
<select value=${v.depSel} onChange=${v.depPick} style="flex: 1; min-width: 0; min-height: 34px; padding: 0 8px; border: 0; border-radius: 10px; background: #eceff1; font: inherit; font-weight: 600; color: inherit">
<option value="none">연결 안 함</option>
${v.depDevices.map((d) => html`<option value=${'device:' + d.id}>${d.name}</option>`)}
<option value="url">영상 주소 입력…</option>
</select></label>
${v.depKind === 'url' && html`<form onSubmit=${v.depUrlSet} style="display: flex; gap: 6px; margin: 0"><input type="text" placeholder="http://…/stream (MJPEG 또는 이미지)" value=${v.depUrlDraft} onInput=${v.depUrlType} style="flex: 1; min-width: 0; min-height: 34px; padding: 0 10px; border: 0; border-radius: 10px; background: #eceff1; font-size: 13px" /><button type="submit" style="min-height: 34px; padding: 0 12px; border: 0; border-radius: 10px; background: #1f6f93; color: #fff; font-size: 13px; font-weight: 600">보기</button></form>`}
</section>
</div>`;
}

// 3D 화면 위 작은 창 (누르면 카메라 보기)
export function pipTemplate(v) {
  if (!v.spkSrc || !v.spkLive) return null;
  return html`<button type="button" class="pip" onClick=${v.openCams} aria-label="카메라 크게 보기" style="padding: 6px; border: 0; border-radius: 16px; background: rgba(255,255,255,.93); text-align: left">
<span style="display: flex; align-items: center; justify-content: space-between; padding: 0 4px 5px; font-size: 12px; font-weight: 600"><span>스피커 카메라</span><span style="color: #1f6f93">크게 ›</span></span>
<span style="position: relative; display: block; width: 100%; aspect-ratio: 4 / 3; border-radius: 11px; background: #16191c; overflow: hidden"><img src=${v.spkSrc} alt="" style="position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain" /><canvas ref=${v.pipCanvas} style="position: absolute; inset: 0; width: 100%; height: 100%"></canvas></span>
</button>`;
}
