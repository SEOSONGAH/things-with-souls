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
export function drawSpeakerOverlay(g, w, h, pi, speaking, objs, inv, grid) {
  g.clearRect(0, 0, w, h);
  if (grid) { // 맞추기용 격자 + 가운데 점
    const kk = w / 480; g.strokeStyle = 'rgba(255,255,255,.28)'; g.lineWidth = 1 * kk; g.beginPath();
    for (let i = 1; i < 8; i++) { const x = (w * i) / 8; g.moveTo(x, 0); g.lineTo(x, h); }
    for (let i = 1; i < 6; i++) { const y = (h * i) / 6; g.moveTo(0, y); g.lineTo(w, y); }
    g.stroke(); g.fillStyle = '#ff4d4d'; g.beginPath(); g.arc(w / 2, h / 2, 4.5 * kk, 0, 7); g.fill();
    g.strokeStyle = '#fff'; g.lineWidth = 1.5 * kk; g.stroke();
  }
  if (!pi || !pi.ok || pi.current == null) return;
  const cam = pi.cam || { invert: true, upf: 520 }, sign = cam.invert ? -1 : 1, upf = cam.upf || 520;
  const xOf = (pulse) => w * (0.5 + (pulse - pi.current) / (sign * upf));
  const k = w / 480, font = (px, wt) => (wt || 600) + ' ' + Math.round(px * k) + "px Lexend, 'Gothic A1', sans-serif";
  const t = performance.now() / 1000;
  // 사물 위치: 저장한 각도를 위쪽 이름표로만 표시 (인식 아님)
  (objs || []).forEach((o) => {
    if (typeof o.deg !== 'number' || pi.deg == null) return;
    const pulseOf = (d) => pi.current + (d - pi.deg) * 11.1 * (inv ? -1 : 1);
    const x = xOf(pulseOf(o.deg)), half = Math.abs(xOf(pulseOf(o.deg + 4)) - x);
    if (x + half < 0 || x - half > w) return;
    const on = (speaking && o.id === speaking) || o.sel;
    const col = speaking && o.id === speaking ? '#8fd0ec' : o.sel ? '#f2c14e' : 'rgba(255,255,255,.8)';
    // 박스 없이: 아래쪽에 이름표 + 짧은 눈금만
    g.strokeStyle = col; g.lineWidth = 2 * k;
    g.beginPath(); g.moveTo(x, h - 44 * k); g.lineTo(x, h - 32 * k); g.stroke();
    const label = o.name; g.font = font(12);
    const tw = g.measureText(label).width + 14 * k, bx = Math.max(4, Math.min(w - tw - 4, x - tw / 2)), by = h - 30 * k;
    g.fillStyle = on ? col : 'rgba(17,20,23,.78)'; roundRect(g, bx, by, tw, 20 * k, 10 * k); g.fill();
    g.fillStyle = on ? '#0e1a20' : '#eef3f5'; g.textBaseline = 'middle'; g.fillText(label, bx + 7 * k, by + 10 * k);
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
const SCREEN = 'position: relative; width: var(--scr, min(100%, max(240px, calc((100vh - 664px) * 4 / 3)))); margin: 0 auto; aspect-ratio: 4 / 3; border-radius: 14px; background: #16191c; overflow: hidden';
const CHIP = (on) => `display: flex; align-items: center; gap: 6px; font-size: 12px; color: ${on ? '#1f6f93' : '#5b656d'}; font-weight: 600; white-space: nowrap`;
const DOT = (c) => `width: 8px; height: 8px; border-radius: 4px; background: ${c}`;

// 카메라 보기: 두 패널
export function camsTemplate(v) {
  return html`
<div class="cams" aria-label="카메라" style=${`display: grid; grid-template-columns: ${v.mapMode ? '1fr' : 'repeat(2, minmax(0, 1fr))'}; gap: 12px; align-content: start`}>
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
<div style="display: flex; flex-direction: column; gap: 6px; padding-bottom: 10px; border-bottom: 1px solid #dde2e5">
<h3 style="margin: 0; font-size: 14px; font-weight: 600">1. 스피커 정면 맞추기</h3>
<div style="display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px; font-size: 13px">
<button type="button" onClick=${v.calCenter} style="min-height: 32px; padding: 0 12px; border: 0; border-radius: 10px; background: #eceff1; font-size: 13px; font-weight: 600">정면(0°)으로</button>
<span style="display: flex; align-items: center; gap: 4px"><span style="font-weight: 600">정면 보정</span>
<button type="button" onClick=${v.trimBy(-5)} aria-label="정면 보정 줄이기" style="width: 30px; min-height: 30px; padding: 0; border: 0; border-radius: 9px; background: #eceff1; font-weight: 600">−</button>
<span style="min-width: 52px; text-align: center; font-variant-numeric: tabular-nums">${v.trimText}</span>
<button type="button" onClick=${v.trimBy(5)} aria-label="정면 보정 늘리기" style="width: 30px; min-height: 30px; padding: 0; border: 0; border-radius: 9px; background: #eceff1; font-weight: 600">+</button></span>
<label style="display: flex; align-items: center; gap: 6px; font-weight: 600"><input type="checkbox" checked=${v.inv} onChange=${v.toggleInv} style="width: 18px; height: 18px; accent-color: #1f6f93" />좌우 반대로</label>
</div>
<p style="margin: 0; color: #5b656d; font-size: 12px">0°에서 로봇이 정면을 보도록 보정해요. 3D 화면과 실제 도는 방향이 반대면 '좌우 반대로'를 먼저 체크하세요.</p>
</div>
<div style="display: flex; align-items: center; justify-content: space-between; gap: 8px"><h3 style="margin: 0; font-size: 14px; font-weight: 600">2. 사물 위치 잡기</h3><span style="font-size: 12px; color: #1f6f93; font-weight: 600">${v.calDone}</span></div>
<div role="group" aria-label="맞출 사물" style="display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 4px">
${v.calObjs.map((o) => html`<button type="button" onClick=${o.pick} aria-pressed=${o.on} style=${`min-height: 40px; padding: 0 4px; border: 0; border-radius: 11px; background: ${o.on ? '#16191c' : '#eceff1'}; color: ${o.on ? '#fff' : '#16191c'}; font-size: 13px; font-weight: 600; line-height: 1.15`}>${o.name}<span style=${`display: block; font-size: 11px; font-weight: 500; opacity: .7`}>${o.deg}</span></button>`)}
</div>
<div style="display: flex; gap: 4px">
${[['«', -1, 5, '5° 왼쪽'], ['‹', -1, 1, '1° 왼쪽'], ['›', 1, 1, '1° 오른쪽'], ['»', 1, 5, '5° 오른쪽']].map((j, i) => html`${i === 2 && html`<button type="button" onClick=${v.calCenter} style="min-height: 40px; padding: 0 10px; border: 0; border-radius: 11px; background: #eceff1; font-size: 13px; font-weight: 600">정면</button>`}<button type="button" aria-label=${j[3]} onClick=${v.calJog(j[1], j[2])} style="flex: none; width: 40px; min-height: 40px; padding: 0; border: 0; border-radius: 11px; background: #eceff1; font-size: 20px; font-weight: 600; line-height: 1">${j[0]}</button>`)}
<button type="button" onClick=${v.calSave} style="flex: 1; min-width: 0; min-height: 40px; padding: 0 10px; border: 0; border-radius: 11px; background: #1f6f93; color: #fff; font-size: 13px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis">${v.calName} 위치로 저장</button>
</div>
<p style="margin: 0; color: #5b656d; font-size: 12px">사물을 고르면 저장된 각도로 돌아요. 이미 맞으면 그대로 두고, 어긋난 것만 영상을 누르거나 ‹ › (키보드 ← →, Shift는 5°)로 가운데 선을 사물에 맞춘 뒤 저장하세요(Enter). 영상의 박스가 저장된 위치예요.</p>
<div style="display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px; padding-top: 8px; border-top: 1px solid #dde2e5; font-size: 13px">
${v.canSync && html`<button type="button" onClick=${v.syncAz} style="min-height: 30px; padding: 0; border: 0; background: none; color: #1f6f93; font-size: 13px; font-weight: 600">파이 저장 위치 가져오기</button>`}
</div>
</div>
</section>

${!v.mapMode && html`<section style=${PANEL}>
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
</section>`}
</div>`;
}

// 사물 맵핑 화면(mapping.html): 가운데 = 큰 카메라 + 머리 각도 슬라이더, 오른쪽 = 사물 목록 + 저장
const MPANEL = 'display: flex; flex-direction: column; gap: 14px; padding: 20px; box-sizing: border-box; border-radius: 22px; background: rgba(255,255,255,.96); overflow-y: auto';
const SBTN = 'min-height: 32px; padding: 0 12px; border: 0; border-radius: 10px; background: #eceff1; font-size: 13px; font-weight: 600';
export function mapTemplate(v) {
  return html`
<section class="mapcam" aria-label="스피커 카메라와 머리 각도" style=${MPANEL}>
<div style="display: flex; align-items: baseline; justify-content: space-between; gap: 8px">
<h2 style="margin: 0; font-size: 15px; font-weight: 600">스피커 카메라</h2>
<span style=${CHIP(v.spkLive)}><span style=${DOT(v.spkLive ? '#2f9e6a' : '#b9c2c8')}></span>${v.spkStatus}</span>
</div>
<div style="position: relative; width: 100%; aspect-ratio: 4 / 3; border-radius: 16px; background: #16191c; overflow: hidden; cursor: crosshair; flex: none" onClick=${v.camClick} title="누르면 그곳이 가운데로 오게 돌아요">
${v.spkSrc && html`<img src=${v.spkSrc} alt="" onLoad=${v.spkLoad} onError=${v.spkErr} style="position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; display: block" />`}
<canvas ref=${v.spkCanvas} aria-hidden="true" style="position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none"></canvas>
${!v.spkLive && html`<div style="position: absolute; inset: 0; display: grid; place-items: center; padding: 20px; color: #a3afb7; font-size: 14px; text-align: center">${v.spkEmpty}</div>`}
</div>
<div>
<div style="display: flex; align-items: baseline; justify-content: space-between"><h2 style="margin: 0; font-size: 14px; font-weight: 600">머리 각도</h2><span ref=${v.stRef} style="font-size: 13px; color: #5b656d"></span></div>
<div style="display: flex; align-items: baseline; justify-content: space-between; margin-top: 2px"><span ref=${v.degRef} style="font-size: 46px; font-weight: 500; line-height: 1.15; letter-spacing: -.04em; font-variant-numeric: tabular-nums"></span><span ref=${v.usRef} style="font-size: 14px; color: #5b656d; font-variant-numeric: tabular-nums"></span></div>
<label style="display: block; margin-top: 8px"><span style="font-size: 13px; color: #5b656d">직접 돌리기</span><input class="rg" ref=${v.dialRef} type="range" min="-70" max="70" step="0.5" onInput=${v.onDial} style="background-size: 0 6px, 100% 6px" /></label>
<div aria-hidden="true" style="display: flex; justify-content: space-between; font-size: 12px; color: #5b656d"><span>−70°</span><span>0°</span><span>70°</span></div>
</div>
<div style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; padding-top: 12px; border-top: 1px solid #dde2e5; font-size: 13px">
<span style="font-weight: 600">1. 정면 맞추기</span>
<button type="button" onClick=${v.calCenter} style=${SBTN}>0°로</button>
<span style="display: flex; align-items: center; gap: 4px; color: #3d464d">보정
<button type="button" onClick=${v.trimBy(-5)} aria-label="정면 보정 줄이기" style=${SBTN + '; width: 32px; padding: 0'}>−</button>
<span style="min-width: 50px; text-align: center; font-variant-numeric: tabular-nums">${v.trimText}</span>
<button type="button" onClick=${v.trimBy(5)} aria-label="정면 보정 늘리기" style=${SBTN + '; width: 32px; padding: 0'}>+</button></span>
<label style="display: flex; align-items: center; gap: 6px; color: #3d464d"><input type="checkbox" checked=${v.inv} onChange=${v.toggleInv} style="width: 17px; height: 17px; accent-color: #1f6f93" />좌우 반대로</label>
</div>
</section>

<section class="mapobj" aria-label="사물 위치 잡기" style=${MPANEL}>
<div><h2 style="margin: 0; font-size: 15px; font-weight: 600">2. 사물 위치 잡기</h2>
<p style="margin: 4px 0 0; color: #5b656d; font-size: 13px">사물을 고르면 저장된 각도로 돌아요. 슬라이더로 가운데 점을 사물에 맞추고 저장하세요.</p></div>
<div role="group" aria-label="맞출 사물" style="display: flex; flex-direction: column; gap: 8px">
${v.calObjs.map((o) => html`<button type="button" onClick=${o.pick} aria-pressed=${o.on} style=${`display: flex; align-items: center; justify-content: space-between; min-height: 56px; padding: 0 18px; border: 0; border-radius: 16px; background: ${o.on ? '#16191c' : '#eceff1'}; color: ${o.on ? '#fff' : '#16191c'}; font-size: 16px; font-weight: 600; text-align: left`}><span>${o.name}</span><span style="font-size: 15px; font-weight: 500; opacity: .75; font-variant-numeric: tabular-nums">${o.deg}</span></button>`)}
</div>
<div style="margin-top: auto; display: flex; flex-direction: column; gap: 8px">
${v.calDone && html`<span style="font-size: 13px; color: #1f6f93; font-weight: 600; text-align: center">${v.calDone}</span>`}
<button type="button" onClick=${v.calSave} style="min-height: 52px; padding: 0 16px; border: 0; border-radius: 16px; background: #1f6f93; color: #fff; font-size: 15px; font-weight: 600">${v.calName} 위치로 저장</button>
<span style="color: #5b656d; font-size: 12px; text-align: center">Enter로도 저장돼요 · 키보드 ← → 로 1°씩</span>
</div>
</section>`;
}

// 3D 화면 위 작은 창 (누르면 카메라 보기)
export function pipTemplate(v) {
  if (!v.spkSrc || !v.spkLive) return null;
  return html`<button type="button" class="pip" onClick=${v.openCams} aria-label="카메라 크게 보기" style="padding: 6px; border: 0; border-radius: 16px; background: rgba(255,255,255,.93); text-align: left">
<span style="display: flex; align-items: center; justify-content: space-between; padding: 0 4px 5px; font-size: 12px; font-weight: 600"><span>스피커 카메라</span><span style="color: #1f6f93">크게 ›</span></span>
<span style="position: relative; display: block; width: 100%; aspect-ratio: 4 / 3; border-radius: 11px; background: #16191c; overflow: hidden"><img src=${v.spkSrc} alt="" style="position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain" /><canvas ref=${v.pipCanvas} style="position: absolute; inset: 0; width: 100%; height: 100%"></canvas></span>
</button>`;
}
