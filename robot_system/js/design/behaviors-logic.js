// 디자인 캔버스 "로봇 행동 시뮬레이터"의 Behaviors 화면 로직 원본 (수정하지 않음). 실제 연동은 ../behaviors.js 에서 덧붙인다.
import { DCLogic } from '../core.js';
export class BehaviorsLogic extends DCLogic {
  constructor(props) {
    super(props);
    this.state = { page: 0, pick: 'look', obj: 'pot', speed: 13, playing: true, clips: null };
    this.cv = {}; this.t = 0; this.refs_ = {}; this.drawn = {};
  }
  componentDidMount() { this.boot(); }
  componentWillUnmount() { clearTimeout(this.wait); cancelAnimationFrame(this.raf); }
  boot() {
    const R = window.RobotSim; if (!R) { this.wait = setTimeout(() => this.boot(), 60); return; }
    this.R = R; this.g = new R.Gallery(this.props.shell || 'white');
    this.setState({ clips: this.make(this.state) });
    let last = 0; const loop = (n) => { this.raf = requestAnimationFrame(loop); const dt = Math.min(0.06, (n - last) / 1000 || 0); last = n; this.frame(dt); }; this.raf = requestAnimationFrame(loop);
  }
  make(s) { const o = {}; this.R.MOVES.forEach((m) => { o[m.id] = this.R.moveClip(m.id, this.R.OBJ[s.obj].az, { speed: s.speed, amp: 28, hold: 0.8, repeat: 1 }); }); this.drawn = {}; return o; }
  frame(dt) {
    const s = this.state, R = this.R; if (!s.clips) return;
    const sh = this.props.shell || 'white'; if (sh !== this.sh) { this.sh = sh; this.g.robot.paint(sh); this.drawn = {}; }
    if (s.playing) { this.t += dt; if (this.t > s.clips[s.pick].len + 0.5) this.t = 0; }
    Object.keys(this.cv).forEach((id) => {
      const n = this.cv[id]; if (!n || !n.clientWidth) return;
      const c = s.clips[id], on = s.pick === id, az = R.OBJ[s.obj].az, rest = { look: az, glance: az * 0.7, hesitate: az * 0.4, scan: 28, shake: -12, follow: 16 }[id], d = on ? R.sample(c, Math.min(this.t, c.len)) : rest, key = d.toFixed(2) + n.clientWidth;
      if (this.drawn[id] === key && n._ok) return; this.drawn[id] = key; n._ok = true;
      this.g.draw(n, d, { az: 12, el: 8, d: 960, y: 124 });
    });
  }
  path(c) { const n = c.track.length, st = Math.max(1, Math.round(n / 160)); let a = ''; for (let i = 0; i < n; i += st) a += (i ? 'L' : 'M') + (i / (n - 1) * 280).toFixed(1) + ' ' + (28 - c.track[i] / 38 * 25).toFixed(1); return a; }
  renderVals() {
    const s = this.state, R = this.R, mv = R ? R.MOVES : [], INK = '#16191c', cur = mv.find((m) => m.id === s.pick) || {};
    const go = (p) => { const n = Object.assign({}, s, p); this.t = 0; if (R && (p.obj || p.speed)) p.clips = this.make(n); this.setState(Object.assign({ playing: true }, p)); };
    const chip = (name, on, p) => ({ name, on, bg: on ? INK : '#eceff1', ink: on ? '#ffffff' : INK, pick: () => go(p) });
    return {
      cards: mv.slice(s.page * 3, s.page * 3 + 3).map((m) => { const on = m.id === s.pick, c = s.clips && s.clips[m.id]; return { name: m.name, desc: m.desc, on, len: c ? c.len.toFixed(1) + '초' : '', line: on ? INK : 'transparent', bg: on ? '#ffffff' : '#f9fafa', ink: on ? '#1f6f93' : '#9aa6ae', path: c ? this.path(c) : 'M0 28H280', pick: () => go({ pick: m.id }), ref: this.refs_[m.id] || (this.refs_[m.id] = (n) => { this.cv[m.id] = n; }) }; }),
      dots: [0, 1].map((i) => ({ w: s.page === i ? '26px' : '8px', c: s.page === i ? INK : '#b9c2c8' })),
      prev: () => this.setState({ page: 0 }), next: () => this.setState({ page: 1 }), prevO: s.page === 0 ? 0.4 : 1, nextO: s.page === 1 ? 0.4 : 1,
      targets: [['pot', '화분'], ['cal', '캘린더'], ['tum', '텀블러'], ['alm', '알람시계']].map(([k, n]) => chip(n, s.obj === k, { obj: k })), aimO: cur.aim ? 1 : 0.4,
      speeds: [[7, '느리게'], [13, '보통'], [26, '빠르게']].map(([k, n]) => chip(n, s.speed === k, { speed: k })),
      play: () => { if (!s.playing) this.setState({ playing: true }); else this.setState({ playing: false }); }, playName: s.playing ? '멈추기' : '움직이기'
    };
  }
}
