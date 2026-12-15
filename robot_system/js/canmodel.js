// "손에 든 캔커피" 판별기. 손 인식(MediaPipe)으로 손을 찾고, 손 주변을 잘라
// MobileNet 특징으로 바꾼 뒤, 저장해 둔 예시(캔 / 캔 아님)와 얼마나 닮았는지로 판단한다.
//  - 기본 예시: demo/can/examples.json (사진으로 미리 만들어 둔 것. 이 파일만 바꾸면 다른 물건으로 교체)
//  - 현장 예시: 시뮬레이터 화면에서 찍어 이 브라우저에 저장 (localStorage)
const LS = 'gt.demo.examples';
const script = (src) => new Promise((ok, no) => { const s = document.createElement('script'); s.src = src; s.onload = ok; s.onerror = () => no(new Error(src + ' 를 읽지 못했어요')); document.head.appendChild(s); });
const b64 = (i8) => { let s = ''; const u = new Uint8Array(i8.buffer, i8.byteOffset, i8.length); for (let i = 0; i < u.length; i++) s += String.fromCharCode(u[i]); return btoa(s); };
const unb64 = (s) => { const r = atob(s), u = new Uint8Array(r.length); for (let i = 0; i < r.length; i++) u[i] = r.charCodeAt(i); return new Int8Array(u.buffer); };
function unit(a) { const v = new Float32Array(a.length); let n = 0; for (let i = 0; i < a.length; i++) n += a[i] * a[i]; n = Math.sqrt(n) || 1; for (let i = 0; i < a.length; i++) v[i] = a[i] / n; return v; }
export function pack(v) { let m = 0; for (let i = 0; i < v.length; i++) m = Math.max(m, Math.abs(v[i])); const q = new Int8Array(v.length); for (let i = 0; i < v.length; i++) q[i] = Math.round(v[i] / (m || 1) * 127); return b64(q); }
const unpack = (s) => unit(unb64(s));

export class CanModel {
  constructor() { this.base = { pos: [], neg: [] }; this.local = { pos: [], neg: [] }; this.net = null; this.k = 5; this.cv = document.createElement('canvas'); this.cv.width = this.cv.height = 224; }
  async load(root, examples) {
    if (!window.tf) await script(root + 'js/vendor/tf.min.js');
    const tf = window.tf;
    if (!this.net) {
      const m = await tf.loadLayersModel(root + 'demo/mobilenet/model.json');
      this.net = tf.model({ inputs: m.inputs, outputs: m.getLayer('out_relu').output });
      tf.tidy(() => this.net.predict(tf.zeros([1, 224, 224, 3]))); // 첫 계산을 미리 해 둔다
    }
    this.base = { pos: [], neg: [] };
    if (examples) {
      const r = await fetch(examples, { cache: 'no-store' });
      if (r.ok) { const j = await r.json(); this.base = { pos: (j.pos || []).map(unpack), neg: (j.neg || []).map(unpack) }; this.name = j.name || ''; }
    }
    try { const j = JSON.parse(localStorage.getItem(LS) || '{}'); this.local = { pos: (j.pos || []).map(unpack), neg: (j.neg || []).map(unpack) }; this.raw = { pos: j.pos || [], neg: j.neg || [] }; }
    catch (e) { this.local = { pos: [], neg: [] }; this.raw = { pos: [], neg: [] }; }
    if (!this.raw) this.raw = { pos: [], neg: [] };
  }
  get ready() { return !!this.net && this.count('pos') > 0 && this.count('neg') > 0; }
  count(l) { return this.base[l].length + this.local[l].length; }
  // src 의 (x, y, s) 정사각형을 224 로 줄여 특징 벡터로
  embed(src, x, y, s) {
    const tf = window.tf, g = this.cv.getContext('2d', { willReadFrequently: true });
    g.fillStyle = '#808080'; g.fillRect(0, 0, 224, 224); g.drawImage(src, x, y, s, s, 0, 0, 224, 224);
    const out = tf.tidy(() => this.net.predict(tf.browser.fromPixels(this.cv).toFloat().div(127.5).sub(1).expandDims(0)).mean([1, 2]).squeeze());
    const v = unit(out.dataSync()); out.dispose(); return v;
  }
  // 가장 닮은 예시 k 개 가운데 "캔" 쪽 비중 (0~1)
  score(v) {
    const all = [];
    const push = (list, pos) => { for (const e of list) { let d = 0; for (let i = 0; i < v.length; i++) d += v[i] * e[i]; all.push([d, pos]); } };
    push(this.base.pos, 1); push(this.local.pos, 1); push(this.base.neg, 0); push(this.local.neg, 0);
    all.sort((a, b) => b[0] - a[0]);
    let p = 0, n = 0; for (const [d, pos] of all.slice(0, this.k)) { const w = Math.max(0, d) ** 4; n += w; if (pos) p += w; }
    return n ? p / n : 0;
  }
  add(label, v) { this.local[label].push(v); this.raw[label].push(pack(v)); }
  save() { try { localStorage.setItem(LS, JSON.stringify(this.raw)); return true; } catch (e) { return false; } }
  clearLocal() { this.local = { pos: [], neg: [] }; this.raw = { pos: [], neg: [] }; try { localStorage.removeItem(LS); } catch (e) { /* 무시 */ } }
}

// 손 관절 21개(0~1 좌표) → 손과 손에 든 물건이 들어오는 정사각형 (픽셀)
export function handBox(marks, w, h, scale) {
  let x0 = 1, y0 = 1, x1 = 0, y1 = 0;
  for (const p of marks) { x0 = Math.min(x0, p.x); y0 = Math.min(y0, p.y); x1 = Math.max(x1, p.x); y1 = Math.max(y1, p.y); }
  const s = Math.max((x1 - x0) * w, (y1 - y0) * h) * (scale || 2.2);
  return { x: (x0 + x1) / 2 * w - s / 2, y: (y0 + y1) / 2 * h - s / 2, s };
}

export async function makeHands(root, n) {
  const mp = await import(new URL(root + 'js/vendor/mediapipe/vision_bundle.mjs', location.href).href);
  const files = await mp.FilesetResolver.forVisionTasks(root + 'js/vendor/mediapipe/wasm');
  const make = (delegate) => mp.HandLandmarker.createFromOptions(files, { baseOptions: { modelAssetPath: root + 'js/vendor/mediapipe/hand_landmarker.task', delegate }, runningMode: 'IMAGE', numHands: n || 2, minHandDetectionConfidence: 0.4 });
  try { return await make('GPU'); } catch (e) { return make('CPU'); }
}
