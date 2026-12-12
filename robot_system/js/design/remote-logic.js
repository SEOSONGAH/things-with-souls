// 디자인 캔버스 "로봇 행동 시뮬레이터"의 Remote 화면 로직 원본 (수정하지 않음). 실제 연동은 ../remote.js 에서 덧붙인다.
import { DCLogic } from '../core.js';
export class RemoteLogic extends DCLogic {
  constructor(props) {
    super(props);
    this.state = { obj: 'tum', speed: 13, vol: 70, off: false, text: '', saying: null, phase: '', ready: false };
    this.sv = { cur: 1509, vel: 0 }; this.want = 0; this.acc = 0; this.el = {};
    const keep = (k) => (n) => { this.el[k] = n; };
    this.r = { st: keep('st'), deg: keep('deg'), knob: keep('knob') };
    this.stageRef = (n) => { if (n && n !== this.cv) { this.cv = n; this.boot(); } };
  }
  componentDidMount() { this.up = true; this.boot(); }
  componentWillUnmount() { clearTimeout(this.wait); clearTimeout(this.done); if (this.stage) this.stage.destroy(); this.hush(); }
  componentDidUpdate() { const s = this.props.shell || 'white'; if (this.stage && s !== this.sh) { this.sh = s; this.stage.paint(s); } }
  boot() {
    if (this.stage || !this.cv || !this.up) return;
    const R = window.RobotSim; if (!R) { clearTimeout(this.wait); this.wait = setTimeout(() => this.boot(), 60); return; }
    this.R = R; this.sh = this.props.shell || 'white';
    this.stage = new R.Stage(this.cv, { dark: true, shell: this.sh, objects: false, orbit: false, fitAspect: 1, inset: [10, 0, 222, 0], views: { iso: { az: 0, el: 12, d: 880, t: [0, 128, 0] } }, onFrame: (dt) => this.frame(dt) });
    this.stage.arc.visible = false; this.want = R.OBJ.tum.az; this.setState({ ready: true });
  }
  hush() { try { if (window.speechSynthesis) window.speechSynthesis.cancel(); } catch (e) {} }
  stop() { clearTimeout(this.done); this.pending = null; this.hush(); if (this.state.saying) this.setState({ saying: null, phase: '' }); }
  frame(dt) {
    const R = this.R, s = this.state, tg = R.usOf(this.want);
    if (!s.off) { this.acc += dt; let n = 0; while (this.acc >= 0.02 && n < 5) { this.acc -= 0.02; R.tick(this.sv, tg, s.speed); n++; } if (n >= 5) this.acc = 0; }
    const d = (this.sv.cur - 1509) / R.US, still = this.sv.cur === tg, a = Math.round(d); this.stage.setDeg(d);
    if (this.pending && still) { const t = this.pending; this.pending = null; this.setState({ phase: '말하는 중' }); this.voice(t); clearTimeout(this.done); this.done = setTimeout(() => this.setState({ saying: null, phase: '' }), 900 + t.length * 160); }
    const E = this.el, set = (n, v) => { if (n && n.textContent !== v) n.textContent = v; };
    set(E.deg, (a < 0 ? '−' : '') + Math.abs(a) + '°'); set(E.st, s.off ? '힘이 빠짐' : still ? '멈춤' : '도는 중');
    if (E.knob) E.knob.setAttribute('transform', 'rotate(' + (-0.875 * d).toFixed(2) + ' 350 300)');
  }
  voice(t) { try { const u = new SpeechSynthesisUtterance(t); u.lang = 'ko-KR'; u.volume = this.state.vol / 100; u.pitch = { pot: 1.35, cal: 0.85, tum: 1.1, alm: 1.6 }[this.state.obj]; window.speechSynthesis.cancel(); window.speechSynthesis.speak(u); } catch (e) {} }
  say(t) { if (!this.R || this.state.off) return; this.hush(); clearTimeout(this.done); this.want = this.R.OBJ[this.state.obj].az; this.pending = t; this.setState({ saying: t, phase: '도는 중' }); }
  aim(e) { const b = e.currentTarget.getBoundingClientRect(), k = 700 / b.width, x = (e.clientX - b.left) * k - 350, y = (e.clientY - b.top) * k - 300; this.want = Math.max(-70, Math.min(70, Math.atan2(x, y) * 180 / Math.PI / 0.875)); }
  renderVals() {
    const s = this.state, R = this.R, N = { pot: '화분', cal: '캘린더', tum: '텀블러', alm: '알람시계' };
    const P = (deg, r) => { const a = deg * 0.875 * Math.PI / 180; return [350 + r * Math.sin(a), 300 + r * Math.cos(a)]; };
    let ticks = ''; for (let d = -70; d <= 70; d += 10) { const a = P(d, 222), b = P(d, d % 35 === 0 ? 204 : 212); ticks += 'M' + a[0].toFixed(1) + ' ' + a[1].toFixed(1) + 'L' + b[0].toFixed(1) + ' ' + b[1].toFixed(1); }
    const lines = []; if (R) R.SCENES.forEach((sc) => sc.says.forEach((x) => { if (x[0] === s.obj) lines.push(x[1]); }));
    const at = { pot: -33, cal: -11, tum: 12, alm: 33 };
    return {
      stageRef: this.stageRef, stRef: this.r.st, degRef: this.r.deg, knobRef: this.r.knob, ticks, dim: s.off ? 0.45 : 1,
      dialDown: (e) => { if (!R || s.off) return; this.stop(); this.drag = true; try { e.currentTarget.setPointerCapture(e.pointerId); } catch (_) {} this.aim(e); }, dialMove: (e) => { if (this.drag) this.aim(e); }, dialUp: () => { this.drag = false; },
      objs: Object.keys(at).map((k) => { const p = P(at[k], 322), on = s.obj === k; return { name: N[k], on, x: Math.round(Math.max(20, Math.min(572, p[0] - 54))) + 'px', y: Math.round(p[1] - 26) + 'px', bg: on ? '#eef3f5' : '#2a3137', ink: on ? '#111417' : '#eef3f5', look: () => { this.stop(); if (!s.off) this.want = at[k]; this.setState({ obj: k }); } }; }),
      off: () => { if (!s.off) { this.stop(); this.sv.vel = 0; this.want = (this.sv.cur - 1509) * 0.09; } this.setState({ off: !s.off }); }, isOff: s.off, offName: s.off ? '다시 켜기' : '멈추고 힘 빼기', offBg: s.off ? '#eef3f5' : '#c8322b', offInk: s.off ? '#111417' : '#ffffff',
      lineTitle: N[s.obj] + '의 말', sayState: s.phase, lines: lines.map((t) => ({ text: t, say: () => this.say(t), bg: s.saying === t ? '#8fd0ec' : '#262c31', ink: s.saying === t ? '#0e1a20' : '#eef3f5' })),
      text: s.text, setText: (e) => this.setState({ text: e.target.value }), sayOwn: (e) => { e.preventDefault(); const t = s.text.trim(); if (t) { this.say(t); this.setState({ text: '' }); } },
      speed: s.speed, speedText: '초당 ' + Math.round(s.speed * 4.5) + '°', speedFill: ((s.speed - 3) / 37 * 100) + '%', setSpeed: (e) => this.setState({ speed: +e.target.value }),
      vol: s.vol, volText: s.vol + '%', setVol: (e) => this.setState({ vol: +e.target.value })
    };
  }
}
