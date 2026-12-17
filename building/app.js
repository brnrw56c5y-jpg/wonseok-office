/* ============================================================
   Clay Studio — 3D 필드맵 & 방 꾸미기
   Three.js r169 (로컬 번들) · GitHub Pages 정적 배포
   모드 A: 미니어처 필드맵(건물 배치·증축·회전·삭제 + 실내 진입)
   모드 B: 건물 실내 3D 방·데스크테리어 꾸미기
   ============================================================ */
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';

/* ────────────────────────── 0. 기초 유틸 ────────────────────────── */
const $ = (id) => document.getElementById(id);
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const lerp = (a, b, t) => a + (b - a) * t;
const rnd = (a, b) => a + Math.random() * (b - a);

const PAL = {
  cream: '#F7EFE3', cream2: '#EFE1CE', white: '#FCFBF7',
  wood: '#C79A6B', wood2: '#A9764C', wood3: '#8A5E3B',
  mint: '#9FDDC6', mint2: '#68C4A5',
  coral: '#F79C86', coral2: '#EE7B62',
  sky: '#A8CDF2', sky2: '#7FB4E8',
  butter: '#F8D98A', butter2: '#EFC25C',
  pink: '#F5BFCB', pink2: '#E995A9',
  navy: '#3E4A63', navy2: '#2C3549',
  gray: '#B9B3AC', gray2: '#8E8880',
  moss: '#8FC07E', moss2: '#6BA35B',
  lav: '#BEA6E8', teal: '#79C6CC', ink: '#3B3B44',
  ginger: '#E2A96F', terracotta: '#D9896A',
};

const matCache = new Map();
function mat(color, o) {
  const opts = o || {};
  const key = color + '|' + JSON.stringify(opts);
  let m = matCache.get(key);
  if (!m) {
    m = new THREE.MeshStandardMaterial(Object.assign({
      color: new THREE.Color(color), roughness: 0.84, metalness: 0.02,
    }, opts));
    m.userData.shared = true;
    matCache.set(key, m);
  }
  return m;
}
function rbox(w, h, d, r, c, o) {
  const rad = Math.max(0.001, Math.min(r, Math.min(w, h, d) / 2 - 0.002));
  return new THREE.Mesh(new RoundedBoxGeometry(w, h, d, 2, rad), (c instanceof THREE.Material) ? c : mat(c, o));
}
function cyl(rt, rb, h, c, seg, open) {
  return new THREE.Mesh(new THREE.CylinderGeometry(rt, rb, h, seg || 24, 1, !!open),
    (c instanceof THREE.Material) ? c : mat(c));
}
function sph(r, c, seg) {
  return new THREE.Mesh(new THREE.SphereGeometry(r, seg || 18, Math.max(8, Math.round((seg || 18) * 0.7))),
    (c instanceof THREE.Material) ? c : mat(c));
}
function plane(w, h, material) {
  return new THREE.Mesh(new THREE.PlaneGeometry(w, h), material);
}
function shade(g) {
  g.traverse((o) => {
    if (o.isMesh) {
      const no = o.userData.noShadow;
      o.castShadow = !no;
      o.receiveShadow = !no;
    }
  });
  return g;
}
function noCast(g) {
  g.traverse((o) => { if (o.isMesh) { o.castShadow = false; o.receiveShadow = true; } });
  return g;
}
/* GPU 메모리 정리: 지오메트리는 항상, 재질은 공유본이 아닐 때만 해제 */
function disposeObj(obj) {
  if (!obj) return;
  obj.traverse((o) => {
    if (o.geometry) o.geometry.dispose();
    const ms = Array.isArray(o.material) ? o.material : (o.material ? [o.material] : []);
    ms.forEach((m) => {
      if (m && (!m.userData || !m.userData.shared)) m.dispose();
    });
  });
}

function put(parent, obj, x, y, z, ry) {
  obj.position.set(x, y, z);
  if (ry) obj.rotation.y = ry;
  parent.add(obj);
  return obj;
}

/* ────────────────────────── 1. 캔버스 텍스처 ────────────────────────── */
const texCache = new Map();
function canvasTex(key, w, h, draw, repeat) {
  if (texCache.has(key)) return texCache.get(key);
  const c = document.createElement('canvas');
  c.width = w; c.height = h;
  draw(c.getContext('2d'), w, h);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  if (repeat) {
    t.wrapS = t.wrapT = THREE.RepeatWrapping;
    t.repeat.set(repeat[0], repeat[1]);
  }
  texCache.set(key, t);
  return t;
}

function screenTexture() {
  return canvasTex('screen', 256, 160, (x, w, h) => {
    const g = x.createLinearGradient(0, 0, w, h);
    g.addColorStop(0, '#20305A'); g.addColorStop(1, '#33538C');
    x.fillStyle = g; x.fillRect(0, 0, w, h);
    x.fillStyle = 'rgba(255,255,255,.10)'; x.fillRect(0, 0, w, 16);
    const cols = ['rgba(150,225,255,.9)', 'rgba(255,206,120,.85)', 'rgba(180,255,200,.8)', 'rgba(255,255,255,.55)'];
    for (let i = 0; i < 9; i++) {
      x.fillStyle = cols[i % 4];
      const ind = (i % 3) * 12;
      x.fillRect(12 + ind, 28 + i * 14, 40 + ((i * 37) % 130), 6);
    }
    x.fillStyle = 'rgba(140,190,255,.5)'; x.fillRect(w - 78, 26, 62, 44);
    x.strokeStyle = 'rgba(160,220,255,.6)'; x.lineWidth = 2;
    x.beginPath(); x.moveTo(w - 72, 62); x.lineTo(w - 60, 48); x.lineTo(w - 48, 58); x.lineTo(w - 34, 40); x.lineTo(w - 22, 52); x.stroke();
  });
}

function rugTexture(kind) {
  return canvasTex('rug-' + kind, 256, 256, (x, w, h) => {
    if (kind === 'dots') {
      x.fillStyle = '#EFD9C6'; x.fillRect(0, 0, w, h);
      for (let i = 0; i < 90; i++) {
        x.fillStyle = ['#E2B79A', '#F3E3D4', '#D9A98C'][i % 3];
        x.beginPath(); x.arc((i * 53) % w, (i * 97) % h, 7 + (i % 3) * 3, 0, Math.PI * 2); x.fill();
      }
      x.strokeStyle = '#DDBFA6'; x.lineWidth = 14; x.strokeRect(7, 7, w - 14, h - 14);
    } else if (kind === 'stripe') {
      x.fillStyle = '#F1E7DA'; x.fillRect(0, 0, w, h);
      for (let i = 0; i < 12; i++) {
        x.fillStyle = i % 2 ? '#CFE3D8' : '#F7EFE3';
        x.fillRect(0, i * (h / 12), w, h / 24);
      }
    } else {
      x.fillStyle = '#E8CFC0'; x.fillRect(0, 0, w, h);
      x.strokeStyle = '#F7EEE4'; x.lineWidth = 10;
      for (let r = 20; r < 200; r += 26) { x.beginPath(); x.arc(w / 2, h / 2, r, 0, Math.PI * 2); x.stroke(); }
    }
    x.globalAlpha = 0.08;
    for (let i = 0; i < 2000; i++) {
      x.fillStyle = i % 2 ? '#000' : '#fff';
      x.fillRect(Math.random() * w, Math.random() * h, 2, 2);
    }
    x.globalAlpha = 1;
  });
}

function artTexture() {
  return canvasTex('art', 256, 190, (x, w, h) => {
    x.fillStyle = '#FBF3E7'; x.fillRect(0, 0, w, h);
    x.fillStyle = '#F2A88B';
    x.beginPath(); x.arc(w * 0.34, h * 0.42, 42, 0, Math.PI * 2); x.fill();
    x.fillStyle = '#8EC9BC';
    x.beginPath(); x.moveTo(w * 0.55, h * 0.82); x.quadraticCurveTo(w * 0.78, h * 0.2, w * 0.95, h * 0.78); x.closePath(); x.fill();
    x.fillStyle = '#F5D07A'; x.fillRect(w * 0.1, h * 0.68, 60, 34);
    x.strokeStyle = '#4A4458'; x.lineWidth = 3;
    x.beginPath(); x.moveTo(w * 0.08, h * 0.2); x.bezierCurveTo(w * 0.3, h * 0.05, w * 0.45, h * 0.35, w * 0.72, h * 0.16); x.stroke();
  });
}

function neonTexture(text, color, key) {
  return canvasTex('neon-' + (key || text), 512, 200, (x, w, h) => {
    x.clearRect(0, 0, w, h);
    x.textAlign = 'center'; x.textBaseline = 'middle';
    x.shadowColor = color; x.shadowBlur = 34;
    x.fillStyle = color;
    x.font = '800 66px "Apple SD Gothic Neo","Pretendard","Noto Sans KR",sans-serif';
    x.fillText(text, w / 2, h / 2);
    x.shadowBlur = 14; x.fillStyle = '#FFF7FF';
    x.fillText(text, w / 2, h / 2);
  });
}

function signTexture(top, sub, bg, fg, key) {
  return canvasTex('sign-' + (key || (top + sub)) + bg, 512, 140, (x, w, h) => {
    x.fillStyle = bg; x.fillRect(0, 0, w, h);
    x.strokeStyle = 'rgba(255,255,255,.55)'; x.lineWidth = 6;
    x.strokeRect(10, 10, w - 20, h - 20);
    x.textAlign = 'center'; x.textBaseline = 'middle';
    x.fillStyle = fg;
    x.font = '800 52px "Apple SD Gothic Neo","Pretendard","Noto Sans KR",sans-serif';
    x.fillText(top, w / 2, sub ? h * 0.42 : h * 0.52);
    if (sub) {
      x.font = '700 26px "Apple SD Gothic Neo","Pretendard","Noto Sans KR",sans-serif';
      x.globalAlpha = .82;
      x.fillText(sub, w / 2, h * 0.76);
      x.globalAlpha = 1;
    }
  });
}

function floorTexture(kind) {
  const rep = (kind === 'carpet') ? [3, 3] : [2, 2];
  return canvasTex('floor-' + kind, 512, 512, (x, w, h) => {
    if (kind === 'wood' || kind === 'walnut') {
      const base = kind === 'wood' ? ['#D9B183', '#CFA678', '#E0BA8C'] : ['#A9764C', '#9C6B44', '#B58055'];
      x.fillStyle = base[0]; x.fillRect(0, 0, w, h);
      const rows = 6;
      for (let r = 0; r < rows; r++) {
        const y0 = r * (h / rows);
        x.fillStyle = base[r % 3];
        x.fillRect(0, y0, w, h / rows - 2);
        x.strokeStyle = 'rgba(90,60,35,.20)'; x.lineWidth = 3;
        x.beginPath(); x.moveTo(0, y0); x.lineTo(w, y0); x.stroke();
        const off = (r % 2) * (w / 3);
        for (let s = 0; s < 3; s++) {
          const px = (off + s * (w / 3)) % w;
          x.beginPath(); x.moveTo(px, y0); x.lineTo(px, y0 + h / rows); x.stroke();
        }
        x.strokeStyle = 'rgba(120,80,45,.13)'; x.lineWidth = 1.6;
        for (let gi = 0; gi < 12; gi++) {
          const gy = y0 + rnd(6, h / rows - 6);
          x.beginPath(); x.moveTo(0, gy);
          x.bezierCurveTo(w * .3, gy + rnd(-4, 4), w * .6, gy + rnd(-4, 4), w, gy);
          x.stroke();
        }
      }
    } else if (kind === 'carpet') {
      x.fillStyle = '#DDE4EA'; x.fillRect(0, 0, w, h);
      for (let i = 0; i < 9000; i++) {
        x.fillStyle = ['rgba(255,255,255,.5)', 'rgba(180,195,210,.4)', 'rgba(210,220,232,.5)'][i % 3];
        x.fillRect(Math.random() * w, Math.random() * h, 3, 3);
      }
    } else if (kind === 'concrete') {
      x.fillStyle = '#CCC8C2'; x.fillRect(0, 0, w, h);
      for (let i = 0; i < 7000; i++) {
        const g = 160 + Math.random() * 70;
        x.fillStyle = 'rgba(' + g + ',' + (g - 4) + ',' + (g - 10) + ',.5)';
        x.fillRect(Math.random() * w, Math.random() * h, rnd(2, 7), rnd(2, 7));
      }
      x.strokeStyle = 'rgba(120,115,108,.35)'; x.lineWidth = 3;
      x.strokeRect(0, 0, w / 2, h / 2); x.strokeRect(w / 2, h / 2, w / 2, h / 2);
    } else if (kind === 'marble') {
      x.fillStyle = '#F2EFE8'; x.fillRect(0, 0, w, h);
      for (let i = 0; i < 16; i++) {
        x.strokeStyle = 'rgba(150,150,160,' + rnd(0.08, 0.24) + ')';
        x.lineWidth = rnd(1, 4);
        let px = rnd(-40, w), py = rnd(-40, h);
        x.beginPath(); x.moveTo(px, py);
        for (let s = 0; s < 5; s++) {
          px += rnd(-90, 130); py += rnd(30, 110);
          x.quadraticCurveTo(px + rnd(-40, 40), py + rnd(-40, 40), px, py);
        }
        x.stroke();
      }
    } else if (kind === 'checker') {
      const n = 4, s = w / n;
      for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) {
        x.fillStyle = (i + j) % 2 ? '#EDE4D6' : '#C7B49B';
        x.fillRect(i * s, j * s, s, s);
      }
      x.strokeStyle = 'rgba(120,100,80,.2)'; x.lineWidth = 2;
      for (let i = 0; i <= n; i++) {
        x.beginPath(); x.moveTo(i * s, 0); x.lineTo(i * s, h); x.stroke();
        x.beginPath(); x.moveTo(0, i * s); x.lineTo(w, i * s); x.stroke();
      }
    }
  }, rep);
}

/* 필드 잔디 + 그리드 (GRID_N×GRID_N 슬롯 · 바깥 MARGIN 여백) */
function fieldGroundTexture() {
  return canvasTex('field-ground-v2', 1024, 1024, (x, w, h) => {
    const span = GRID_N * SLOT + MARGIN * 2;      // 잔디 전체 폭
    const pad = (MARGIN / span) * w;              // 그리드 바깥 여백(px)
    const gw = w - pad * 2;                       // 슬롯 그리드 영역(px)
    const s = gw / GRID_N;
    x.fillStyle = '#A7CC8B'; x.fillRect(0, 0, w, h);
    for (let i = 0; i < 16000; i++) {
      const c = ['#9EC583', '#B2D495', '#96BE7C', '#AED08F'][i % 4];
      x.fillStyle = c;
      x.fillRect(Math.random() * w, Math.random() * h, rnd(2, 6), rnd(2, 6));
    }
    for (let i = 0; i < GRID_N; i++) for (let j = 0; j < GRID_N; j++) {
      if ((i + j) % 2 === 0) { x.fillStyle = 'rgba(255,255,255,.055)'; x.fillRect(pad + i * s, pad + j * s, s, s); }
    }
    x.strokeStyle = 'rgba(255,255,255,.22)'; x.lineWidth = 2;
    for (let i = 0; i <= GRID_N; i++) {
      x.beginPath(); x.moveTo(pad + i * s, pad); x.lineTo(pad + i * s, pad + gw); x.stroke();
      x.beginPath(); x.moveTo(pad, pad + i * s); x.lineTo(pad + gw, pad + i * s); x.stroke();
    }
    /* 중앙 광장 */
    x.fillStyle = 'rgba(236,224,205,.92)';
    x.beginPath(); x.arc(w / 2, h / 2, s * 0.82, 0, Math.PI * 2); x.fill();
    x.strokeStyle = 'rgba(210,193,168,.95)'; x.lineWidth = 7; x.stroke();
    x.fillStyle = 'rgba(214,197,172,.75)';
    x.beginPath(); x.arc(w / 2, h / 2, s * 0.44, 0, Math.PI * 2); x.fill();
  });
}

function plotTexture() {
  return canvasTex('plot-lock', 256, 256, (x, w, h) => {
    x.fillStyle = 'rgba(240,232,214,.55)'; x.fillRect(0, 0, w, h);
    x.strokeStyle = '#B9A98E'; x.lineWidth = 6;
    x.setLineDash([16, 12]);
    x.strokeRect(10, 10, w - 20, h - 20);
    x.setLineDash([]);
    x.fillStyle = 'rgba(150,130,100,.35)';
    for (let i = 0; i < 120; i++) {
      x.fillRect(Math.random() * w, Math.random() * h, rnd(3, 9), rnd(3, 9));
    }
  });
}

/* ────────────────────────── 2. 가구 빌더 ────────────────────────── */
function bDesk() {
  const g = new THREE.Group();
  const top = rbox(1.7, 0.09, 0.82, 0.045, PAL.wood);
  top.position.set(0, 0.755, 0); top.userData.surface = true; g.add(top);
  [[-0.74, -0.32], [0.74, -0.32], [-0.74, 0.32], [0.74, 0.32]].forEach(([x, z]) => {
    const l = rbox(0.075, 0.71, 0.075, 0.028, PAL.wood2);
    l.position.set(x, 0.355, z); g.add(l);
  });
  const dr = rbox(0.46, 0.42, 0.74, 0.05, '#F2E6D4');
  dr.position.set(0.56, 0.46, 0); g.add(dr);
  const knob = sph(0.032, '#C9A77E');
  knob.position.set(0.56, 0.5, 0.38); g.add(knob);
  const mug = cyl(0.055, 0.048, 0.11, PAL.pink, 16);
  mug.position.set(-0.52, 0.855, 0.18); g.add(mug);
  const nb = rbox(0.26, 0.03, 0.34, 0.008, '#7C9BD6');
  nb.position.set(-0.14, 0.818, -0.1); nb.rotation.y = 0.18; g.add(nb);
  const pencil = rbox(0.02, 0.02, 0.2, 0.008, PAL.butter2);
  pencil.position.set(-0.14, 0.845, 0.06); pencil.rotation.y = 0.5; g.add(pencil);
  return shade(g);
}

function bMonitor() {
  const g = new THREE.Group();
  const base = cyl(0.25, 0.29, 0.05, PAL.navy, 28);
  base.position.y = 0.025; g.add(base);
  const pole = cyl(0.038, 0.045, 1.0, PAL.navy, 18);
  pole.position.y = 0.5; g.add(pole);
  const bar = rbox(1.06, 0.06, 0.06, 0.024, PAL.navy);
  bar.position.y = 1.0; g.add(bar);
  [-0.52, 0.52].forEach((x) => {
    const neck = rbox(0.06, 0.14, 0.05, 0.014, PAL.navy);
    neck.position.set(x, 1.05, 0); g.add(neck);
    const frame = rbox(0.54, 0.36, 0.045, 0.02, PAL.navy2);
    frame.position.set(x, 1.22, 0); g.add(frame);
    const st = screenTexture();
    const scr = new THREE.Mesh(new THREE.PlaneGeometry(0.49, 0.31), new THREE.MeshStandardMaterial({
      map: st, emissive: new THREE.Color('#9FD4FF'), emissiveMap: st, emissiveIntensity: 0.75, roughness: 0.35, metalness: 0.05,
    }));
    scr.position.set(x, 1.22, 0.026); g.add(scr);
  });
  return shade(g);
}

function bChair() {
  const g = new THREE.Group();
  for (let i = 0; i < 5; i++) {
    const a = i * Math.PI * 2 / 5;
    const arm = rbox(0.055, 0.045, 0.3, 0.02, PAL.navy);
    arm.position.set(Math.sin(a) * 0.15, 0.06, Math.cos(a) * 0.15);
    arm.rotation.y = a; g.add(arm);
    const wheel = sph(0.045, '#555261', 12);
    wheel.position.set(Math.sin(a) * 0.28, 0.045, Math.cos(a) * 0.28); g.add(wheel);
  }
  const pole = cyl(0.05, 0.06, 0.3, '#6E6B7B', 18);
  pole.position.y = 0.23; g.add(pole);
  const seat = rbox(0.56, 0.11, 0.54, 0.05, PAL.coral2);
  seat.position.y = 0.43; g.add(seat);
  const back = rbox(0.54, 0.66, 0.12, 0.05, PAL.coral2);
  back.position.set(0, 0.78, -0.22); back.rotation.x = -0.14; g.add(back);
  const head = rbox(0.3, 0.16, 0.1, 0.05, PAL.navy2);
  head.position.set(0, 1.13, -0.28); head.rotation.x = -0.14; g.add(head);
  [-0.31, 0.31].forEach((x) => {
    const a = rbox(0.07, 0.06, 0.34, 0.03, PAL.navy);
    a.position.set(x, 0.6, 0.02); g.add(a);
  });
  return shade(g);
}

function bLaptop() {
  const g = new THREE.Group();
  const base = rbox(0.44, 0.035, 0.3, 0.012, '#C8CCD6');
  base.position.y = 0.018; g.add(base);
  const kb = rbox(0.36, 0.008, 0.2, 0.004, '#9AA0AE');
  kb.position.set(0, 0.037, 0.02); g.add(kb);
  const hinge = new THREE.Group();
  hinge.position.set(0, 0.035, -0.14); hinge.rotation.x = -0.28;
  const lid = rbox(0.44, 0.3, 0.018, 0.01, '#C8CCD6');
  lid.position.set(0, 0.15, 0); hinge.add(lid);
  const st = screenTexture();
  const scr = new THREE.Mesh(new THREE.PlaneGeometry(0.4, 0.26), new THREE.MeshStandardMaterial({
    map: st, emissive: new THREE.Color('#9FD4FF'), emissiveMap: st, emissiveIntensity: 0.7, roughness: 0.4,
  }));
  scr.position.set(0, 0.15, 0.011); hinge.add(scr);
  g.add(hinge);
  return shade(g);
}

function bBed() {
  const g = new THREE.Group();
  const frame = rbox(1.94, 0.22, 1.34, 0.06, PAL.wood2);
  frame.position.y = 0.11; g.add(frame);
  const mattress = rbox(1.84, 0.22, 1.26, 0.06, '#FBF6EC');
  mattress.position.y = 0.33; g.add(mattress);
  const duvet = rbox(1.87, 0.17, 0.86, 0.07, PAL.pink);
  duvet.position.set(0, 0.48, 0.2); g.add(duvet);
  const fold = rbox(1.88, 0.07, 0.14, 0.035, '#FDEFF1');
  fold.position.set(0, 0.56, -0.2); g.add(fold);
  [-0.42, 0.42].forEach((x) => {
    const p = rbox(0.5, 0.14, 0.44, 0.06, '#FDFBF6');
    p.position.set(x, 0.5, -0.38); g.add(p);
  });
  const hb = rbox(1.98, 0.74, 0.1, 0.05, PAL.wood2);
  hb.position.set(0, 0.56, -0.7); g.add(hb);
  const hbTop = rbox(1.98, 0.09, 0.14, 0.04, '#F2E3CF');
  hbTop.position.set(0, 0.93, -0.68); g.add(hbTop);
  return shade(g);
}

function bSofa() {
  const g = new THREE.Group();
  const base = rbox(1.9, 0.34, 0.86, 0.08, PAL.mint);
  base.position.y = 0.29; g.add(base);
  [-0.45, 0.45].forEach((x) => {
    const c = rbox(0.86, 0.18, 0.7, 0.08, '#A9E3CE');
    c.position.set(x, 0.52, 0.02); g.add(c);
  });
  const back = rbox(1.9, 0.56, 0.18, 0.07, PAL.mint2);
  back.position.set(0, 0.6, -0.34); g.add(back);
  [-0.95, 0.95].forEach((x) => {
    const a = rbox(0.17, 0.42, 0.8, 0.07, PAL.mint2);
    a.position.set(x, 0.48, 0); g.add(a);
  });
  [[-0.82, 0.3], [0.82, 0.3], [-0.82, -0.3], [0.82, -0.3]].forEach(([x, z]) => {
    const l = cyl(0.03, 0.03, 0.14, PAL.wood3, 12);
    l.position.set(x, 0.07, z); g.add(l);
  });
  const pil = rbox(0.34, 0.32, 0.12, 0.05, PAL.coral);
  pil.position.set(-0.55, 0.6, -0.16); pil.rotation.z = 0.18; g.add(pil);
  const pil2 = rbox(0.3, 0.28, 0.12, 0.05, PAL.butter);
  pil2.position.set(0.58, 0.58, -0.16); pil2.rotation.z = -0.14; g.add(pil2);
  return shade(g);
}

function bTable() {
  const g = new THREE.Group();
  const top = cyl(0.44, 0.44, 0.07, PAL.wood, 30);
  top.position.y = 0.43; top.userData.surface = true; g.add(top);
  for (let i = 0; i < 3; i++) {
    const a = i * Math.PI * 2 / 3 + 0.4;
    const l = cyl(0.028, 0.032, 0.42, PAL.wood2, 12);
    l.position.set(Math.sin(a) * 0.3, 0.21, Math.cos(a) * 0.3); g.add(l);
  }
  const book = rbox(0.26, 0.03, 0.2, 0.006, '#7C9BD6');
  book.position.set(-0.1, 0.48, 0.05); book.rotation.y = 0.3; g.add(book);
  const cup = cyl(0.045, 0.04, 0.09, PAL.white, 16);
  cup.position.set(0.16, 0.51, -0.06); g.add(cup);
  return shade(g);
}

function bWoodChair() {
  const g = new THREE.Group();
  const seat = rbox(0.5, 0.06, 0.5, 0.025, PAL.wood);
  seat.position.y = 0.44; g.add(seat);
  [[-0.2, -0.2], [0.2, -0.2], [-0.2, 0.2], [0.2, 0.2]].forEach(([x, z]) => {
    const l = rbox(0.05, 0.44, 0.05, 0.015, PAL.wood2);
    l.position.set(x, 0.22, z); g.add(l);
  });
  [-0.21, 0.21].forEach((x) => {
    const p = rbox(0.05, 0.5, 0.05, 0.015, PAL.wood2);
    p.position.set(x, 0.7, -0.22); g.add(p);
  });
  [0.62, 0.84].forEach((y) => {
    const s = rbox(0.44, 0.07, 0.04, 0.015, PAL.wood2);
    s.position.set(0, y, -0.22); g.add(s);
  });
  const cush = rbox(0.42, 0.05, 0.42, 0.03, PAL.mint);
  cush.position.y = 0.49; g.add(cush);
  return shade(g);
}

function bShelf() {
  const g = new THREE.Group();
  [-0.44, 0.44].forEach((x) => {
    const s = rbox(0.06, 1.66, 0.34, 0.02, PAL.wood2);
    s.position.set(x, 0.83, 0); g.add(s);
  });
  const back = rbox(0.9, 1.62, 0.03, 0.01, '#F0E4D2');
  back.position.set(0, 0.83, -0.16); g.add(back);
  const shelves = [0.06, 0.55, 1.0, 1.62];
  shelves.forEach((y) => {
    const s = rbox(0.94, 0.05, 0.34, 0.015, PAL.wood2);
    s.position.set(0, y, 0); g.add(s);
  });
  const bookCols = ['#E88F7A', '#7C9BD6', '#8FC07E', '#F5D07A', '#B49BDC', '#79C6CC', '#F3A9B8'];
  shelves.slice(0, 3).forEach((y, si) => {
    let x = -0.38;
    const n = 5 + (si % 2);
    for (let i = 0; i < n && x < 0.34; i++) {
      const h = rnd(0.22, 0.34), w = rnd(0.05, 0.09);
      const b = rbox(w, h, rnd(0.16, 0.22), 0.006, bookCols[(i + si * 3) % bookCols.length]);
      b.position.set(x + w / 2, y + 0.025 + h / 2, rnd(-0.03, 0.03));
      b.rotation.z = Math.random() < 0.15 ? rnd(-0.12, 0.12) : 0;
      g.add(b);
      x += w + 0.014;
    }
  });
  const pot = cyl(0.09, 0.07, 0.12, PAL.terracotta, 16);
  pot.position.set(-0.24, 1.71, 0); g.add(pot);
  [-0.02, 0.03].forEach((dx, i) => {
    const leaf = sph(0.09, PAL.moss, 14);
    leaf.scale.set(1, 1.5, 0.45);
    leaf.position.set(-0.24 + dx, 1.83 + i * 0.05, 0);
    leaf.rotation.z = i ? 0.5 : -0.4; g.add(leaf);
  });
  return shade(g);
}

function bPlant() {
  const g = new THREE.Group();
  const pot = cyl(0.2, 0.15, 0.3, PAL.terracotta, 24);
  pot.position.y = 0.15; g.add(pot);
  const rim = cyl(0.21, 0.21, 0.045, '#C97C5F', 24);
  rim.position.y = 0.3; g.add(rim);
  const soil = cyl(0.18, 0.18, 0.03, '#6B4A34', 20);
  soil.position.y = 0.3; g.add(soil);
  const greens = [PAL.moss, PAL.moss2, '#A5CF8A', PAL.mint2];
  for (let i = 0; i < 7; i++) {
    const a = i * 0.9;
    const stem = cyl(0.014, 0.018, rnd(0.3, 0.62), PAL.moss2, 8);
    const hh = stem.geometry.parameters.height;
    stem.position.set(Math.sin(a) * 0.05, 0.3 + hh / 2, Math.cos(a) * 0.05);
    stem.rotation.z = Math.sin(a) * 0.25; stem.rotation.x = Math.cos(a) * 0.25;
    g.add(stem);
    const leaf = sph(rnd(0.11, 0.16), greens[i % 4], 14);
    leaf.scale.set(1.25, 0.28, 0.9);
    leaf.position.set(Math.sin(a) * (0.12 + hh * 0.3), 0.3 + hh, Math.cos(a) * (0.12 + hh * 0.3));
    leaf.rotation.set(rnd(-0.3, 0.3), a, rnd(-0.3, 0.3));
    g.add(leaf);
  }
  return shade(g);
}

function bLamp() {
  const g = new THREE.Group();
  const base = cyl(0.17, 0.2, 0.06, PAL.navy, 24);
  base.position.y = 0.03; g.add(base);
  const pole = cyl(0.022, 0.022, 1.42, PAL.navy, 12);
  pole.position.y = 0.77; g.add(pole);
  const shadeMat = new THREE.MeshStandardMaterial({
    color: new THREE.Color(PAL.butter), roughness: 0.9, side: THREE.DoubleSide,
    emissive: new THREE.Color('#FFD27A'), emissiveIntensity: 0.35,
  });
  const shadeM = new THREE.Mesh(new THREE.CylinderGeometry(0.17, 0.28, 0.3, 26, 1, true), shadeMat);
  shadeM.position.y = 1.56; g.add(shadeM);
  const bulb = sph(0.085, new THREE.MeshStandardMaterial({
    color: 0xFFF3D0, emissive: new THREE.Color('#FFCE7A'), emissiveIntensity: 1.6, roughness: 0.4,
  }), 14);
  bulb.position.y = 1.5; bulb.userData.noShadow = true; g.add(bulb);
  g.userData.glow = [shadeMat, bulb.material];
  return shade(g);
}

function bRug() {
  const g = new THREE.Group();
  const m = new THREE.MeshStandardMaterial({ map: rugTexture('dots'), roughness: 0.96 });
  const r = rbox(2.2, 0.035, 1.5, 0.02, m);
  r.position.y = 0.018; g.add(r);
  return shade(g);
}

function bCat() {
  const g = new THREE.Group();
  const body = sph(0.22, PAL.ginger, 18);
  body.scale.set(1, 0.88, 1.22); body.position.y = 0.19; g.add(body);
  const chest = sph(0.15, '#F6E3CB', 14);
  chest.scale.set(1, 0.8, 0.7); chest.position.set(0, 0.15, 0.14); g.add(chest);
  const head = sph(0.15, PAL.ginger, 18);
  head.position.set(0, 0.33, 0.22); g.add(head);
  [-0.075, 0.075].forEach((x) => {
    const ear = new THREE.Mesh(new THREE.ConeGeometry(0.055, 0.1, 4), mat(PAL.ginger));
    ear.position.set(x, 0.45, 0.21); ear.rotation.y = Math.PI / 4; g.add(ear);
  });
  [-0.055, 0.055].forEach((x) => {
    const eye = sph(0.021, '#3B3B44', 10);
    eye.position.set(x, 0.35, 0.36); eye.userData.noShadow = true; g.add(eye);
  });
  const nose = sph(0.02, PAL.pink2, 10);
  nose.position.set(0, 0.315, 0.37); g.add(nose);
  const tail = new THREE.Mesh(new THREE.TorusGeometry(0.17, 0.032, 8, 18, Math.PI * 1.15), mat(PAL.ginger));
  tail.position.set(0.16, 0.18, -0.16);
  tail.rotation.set(Math.PI / 2, 0, -0.5);
  g.add(tail);
  [[-0.13, 0.1], [0.13, 0.1], [-0.13, -0.12], [0.13, -0.12]].forEach(([x, z]) => {
    const p = sph(0.06, '#F6E3CB', 10);
    p.scale.set(1, 0.7, 1.2); p.position.set(x, 0.05, z); g.add(p);
  });
  g.userData.tick = (t) => { tail.rotation.z = -0.5 + Math.sin(t * 1.6) * 0.28; };
  return shade(g);
}

function bToy() {
  const g = new THREE.Group();
  const base = cyl(0.13, 0.15, 0.03, PAL.wood, 22);
  base.position.y = 0.015; g.add(base);
  const body = sph(0.14, PAL.butter, 16);
  body.scale.set(1, 1.05, 0.92); body.position.y = 0.17; g.add(body);
  const belly = sph(0.09, '#FFF0C9', 12);
  belly.scale.set(1, 1, 0.55); belly.position.set(0, 0.16, 0.1); g.add(belly);
  const head = sph(0.115, PAL.butter, 16);
  head.position.y = 0.38; g.add(head);
  [-0.085, 0.085].forEach((x) => {
    const ear = sph(0.045, PAL.butter, 12);
    ear.position.set(x, 0.47, 0); g.add(ear);
  });
  [-0.14, 0.14].forEach((x) => {
    const arm = sph(0.05, PAL.butter, 12);
    arm.position.set(x, 0.2, 0.02); g.add(arm);
  });
  [-0.07, 0.07].forEach((x) => {
    const leg = sph(0.055, PAL.butter, 12);
    leg.position.set(x, 0.05, 0.05); g.add(leg);
    const eye = sph(0.015, '#3B3B44', 8);
    eye.position.set(x * 0.6, 0.4, 0.105); eye.userData.noShadow = true; g.add(eye);
  });
  const snout = sph(0.035, '#FFF0C9', 10);
  snout.scale.set(1, 0.8, 0.7); snout.position.set(0, 0.355, 0.1); g.add(snout);
  const nose = sph(0.014, '#7A5A4A', 8);
  nose.position.set(0, 0.365, 0.128); g.add(nose);
  return shade(g);
}

function bSpeaker() {
  const g = new THREE.Group();
  const body = rbox(0.3, 0.46, 0.28, 0.05, PAL.navy2);
  body.position.y = 0.23; g.add(body);
  const top = rbox(0.26, 0.05, 0.24, 0.02, PAL.navy);
  top.position.y = 0.47; g.add(top);
  [0.31, 0.13].forEach((y, i) => {
    const c = cyl(0.09 - i * 0.025, 0.09 - i * 0.025, 0.015, '#1E2432', 20);
    c.rotation.x = Math.PI / 2; c.position.set(0, y, 0.145); g.add(c);
    const cone = sph(0.05 - i * 0.012, PAL.gray2, 12);
    cone.scale.set(1, 1, 0.5); cone.position.set(0, y, 0.152); g.add(cone);
  });
  const knob = cyl(0.02, 0.02, 0.02, PAL.butter2, 12);
  knob.rotation.x = Math.PI / 2; knob.position.set(0.09, 0.42, 0.145); g.add(knob);
  return shade(g);
}

function bCoffee() {
  const g = new THREE.Group();
  const body = rbox(0.34, 0.4, 0.3, 0.05, '#EDE3D3');
  body.position.y = 0.2; g.add(body);
  const top = rbox(0.3, 0.07, 0.26, 0.02, '#D8C9B4');
  top.position.y = 0.435; g.add(top);
  const group = cyl(0.05, 0.05, 0.09, '#8E8880', 16);
  group.position.set(0, 0.31, 0.17); group.rotation.x = Math.PI / 2; g.add(group);
  const handle = rbox(0.14, 0.03, 0.03, 0.012, '#4A4458');
  handle.position.set(0.08, 0.29, 0.23); g.add(handle);
  const cup = cyl(0.045, 0.038, 0.08, PAL.white, 16);
  cup.position.set(0, 0.09, 0.2); g.add(cup);
  const tray = rbox(0.26, 0.02, 0.14, 0.008, '#B7B0A6');
  tray.position.set(0, 0.06, 0.18); g.add(tray);
  const wand = cyl(0.012, 0.012, 0.2, '#8E8880', 8);
  wand.position.set(-0.12, 0.28, 0.17); g.add(wand);
  const light = sph(0.016, new THREE.MeshStandardMaterial({ color: 0xFF9C7A, emissive: 0xFF6A44, emissiveIntensity: 1.4 }), 8);
  light.position.set(0.1, 0.4, 0.155); light.userData.noShadow = true; g.add(light);
  return shade(g);
}

function bArt() {
  const g = new THREE.Group();
  const frame = rbox(0.94, 0.7, 0.06, 0.02, PAL.wood3);
  g.add(frame);
  const pic = plane(0.8, 0.56, new THREE.MeshStandardMaterial({ map: artTexture(), roughness: 0.9 }));
  pic.position.z = 0.032; g.add(pic);
  return shade(g);
}

function bClock() {
  const g = new THREE.Group();
  const rim = new THREE.Mesh(new THREE.TorusGeometry(0.27, 0.032, 10, 32), mat(PAL.navy));
  g.add(rim);
  const face = cyl(0.26, 0.26, 0.035, '#FBF6EC', 32);
  face.rotation.x = Math.PI / 2; g.add(face);
  for (let i = 0; i < 12; i++) {
    const a = i * Math.PI / 6;
    const tick = rbox(0.016, 0.035, 0.008, 0.004, i % 3 === 0 ? PAL.navy : PAL.gray2);
    tick.position.set(Math.sin(a) * 0.21, Math.cos(a) * 0.21, 0.022);
    tick.rotation.z = -a; g.add(tick);
  }
  const hh = rbox(0.02, 0.13, 0.01, 0.004, PAL.navy2);
  hh.position.set(0, 0.065, 0.028); hh.rotation.z = -0.6; g.add(hh);
  const mh = rbox(0.014, 0.19, 0.01, 0.004, PAL.coral2);
  mh.position.set(0.045, 0.09, 0.03); mh.rotation.z = 0.9; g.add(mh);
  const dot = sph(0.022, PAL.coral2, 10);
  dot.position.z = 0.03; g.add(dot);
  return shade(g);
}

function bNeon() {
  const g = new THREE.Group();
  const board = rbox(1.34, 0.54, 0.05, 0.03, '#2B2740');
  g.add(board);
  const t = neonTexture('STAY PLAYFUL', '#FF6FB5');
  const m = new THREE.MeshStandardMaterial({
    map: t, transparent: true, emissive: new THREE.Color('#FF6FB5'), emissiveMap: t,
    emissiveIntensity: 1.9, roughness: 0.6, depthWrite: false,
  });
  const p = plane(1.2, 0.47, m);
  p.position.z = 0.032; p.userData.noShadow = true; g.add(p);
  g.userData.glow = [m];
  return shade(g);
}

const ITEMS = {
  desk: { name: '책상', emoji: '🪵', build: bDesk, w: 1.7, d: 0.85 },
  monitor: { name: '듀얼모니터', emoji: '🖥️', build: bMonitor, w: 1.1, d: 0.5 },
  chair: { name: '게이밍체어', emoji: '💺', build: bChair, w: 0.7, d: 0.7 },
  laptop: { name: '노트북', emoji: '💻', build: bLaptop, w: 0.5, d: 0.35, stack: true },
  bed: { name: '침대', emoji: '🛏️', build: bBed, w: 2.0, d: 1.4 },
  sofa: { name: '소파', emoji: '🛋️', build: bSofa, w: 1.95, d: 0.9 },
  table: { name: '커피테이블', emoji: '☕', build: bTable, w: 0.95, d: 0.95 },
  woodchair: { name: '우드체어', emoji: '🪑', build: bWoodChair, w: 0.55, d: 0.55 },
  shelf: { name: '책장', emoji: '📚', build: bShelf, w: 0.95, d: 0.4 },
  plant: { name: '화분', emoji: '🪴', build: bPlant, w: 0.5, d: 0.5 },
  lamp: { name: '스탠드', emoji: '💡', build: bLamp, w: 0.55, d: 0.55 },
  rug: { name: '러그', emoji: '🟫', build: bRug, w: 2.2, d: 1.5 },
  cat: { name: '고양이', emoji: '🐈', build: bCat, w: 0.55, d: 0.55 },
  toy: { name: '곰인형', emoji: '🧸', build: bToy, w: 0.35, d: 0.35 },
  speaker: { name: '스피커', emoji: '🔊', build: bSpeaker, w: 0.35, d: 0.35 },
  coffee: { name: '커피머신', emoji: '☕', build: bCoffee, w: 0.4, d: 0.4 },
  art: { name: '액자', emoji: '🖼️', build: bArt, w: 0.95, d: 0.1, wall: true },
  clock: { name: '벽시계', emoji: '🕐', build: bClock, w: 0.6, d: 0.1, wall: true },
  neon: { name: '네온사인', emoji: '💜', build: bNeon, w: 1.35, d: 0.1, wall: true },
};
const CATALOG = ['desk', 'monitor', 'chair', 'laptop', 'bed', 'sofa', 'table', 'woodchair',
  'shelf', 'plant', 'lamp', 'rug', 'cat', 'toy', 'speaker', 'coffee', 'art', 'clock', 'neon'];

/* ────────────────────────── 3. 앱 · 렌더러 ────────────────────────── */
const stageEl = $('stage');
const canvas = $('cv');
const clock = new THREE.Clock();

let renderer, camera, controls;
let fieldScene = null, roomScene = null, scene = null;
let mode = 'field';
const raycaster = new THREE.Raycaster();
const pointer = new THREE.Vector2();

function initRenderer() {
  canvas.addEventListener('webglcontextrestored', function () {
    if (window.__clayDiag) window.__clayDiag.contextLost = false;
    var fb2 = document.getElementById('fallback');
    if (fb2) fb2.hidden = true;
    resize();
  });
  canvas.addEventListener('webglcontextlost', function (ev) {
    ev.preventDefault();
    if (window.__clayDiag) window.__clayDiag.contextLost = true;
    var fb = document.getElementById('fallback');
    if (fb) fb.hidden = false;
  });
  renderer = new THREE.WebGLRenderer({
    canvas, antialias: true, alpha: true, preserveDrawingBuffer: true, powerPreference: 'high-performance',
    logarithmicDepthBuffer: true,   // 넓어진 필드에서도 원거리 깊이 정밀도 유지(모바일 Safari 잔디 떨림 방지)
  });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.03;
  renderer.outputColorSpace = THREE.SRGBColorSpace;

  camera = new THREE.PerspectiveCamera(36, 1, 0.5, 560);
  camera.position.set(40, 36, 50);

  controls = new OrbitControls(camera, canvas);
  controls.enableDamping = true;
  controls.dampingFactor = 0.075;
  controls.enablePan = false;
  controls.rotateSpeed = 0.78;
  controls.zoomSpeed = 0.85;
  controls.minPolarAngle = 0.18;
  controls.maxPolarAngle = 1.42;
  controls.autoRotateSpeed = 0.5;
}

let camTween = null;
function setCamera(pos, target, fov, instant) {
  const aspect = camera.aspect || 1;
  const k = aspect < 1.15 ? clamp(1.15 / aspect, 1, 2.05) : 1;
  const t = new THREE.Vector3(target.x, target.y, target.z);
  const p = t.clone().add(new THREE.Vector3(pos.x, pos.y, pos.z).sub(t).multiplyScalar(k));
  camera.fov = fov;
  camera.updateProjectionMatrix();
  if (instant) {
    camera.position.copy(p);
    controls.target.copy(t);
    controls.update();
    camTween = null;
  } else {
    camTween = { p0: camera.position.clone(), p1: p.clone(), t0: controls.target.clone(), t1: t.clone(), k: 0 };
  }
}
function updateCameraTween(dt) {
  if (!camTween) return;
  camTween.k = Math.min(1, camTween.k + dt / 0.72);
  const e = 1 - Math.pow(1 - camTween.k, 3);
  camera.position.lerpVectors(camTween.p0, camTween.p1, e);
  controls.target.lerpVectors(camTween.t0, camTween.t1, e);
  if (camTween.k >= 1) camTween = null;
}

const tweens = [];
function tween(obj, props, dur, ease, done) {
  const from = {};
  for (const k in props) from[k] = obj[k];
  tweens.push({ obj, from, to: props, t: 0, dur: dur / 1000, ease: ease || 'outCubic', done });
}
const EASE = {
  outCubic: (x) => 1 - Math.pow(1 - x, 3),
  outBack: (x) => 1 + 2.7 * Math.pow(x - 1, 3) + 1.7 * Math.pow(x - 1, 2),
};
function stepTweens(dt) {
  for (let i = tweens.length - 1; i >= 0; i--) {
    const tw = tweens[i];
    tw.t += dt;
    const k = clamp(tw.t / tw.dur, 0, 1);
    const e = EASE[tw.ease](k);
    for (const key in tw.to) tw.obj[key] = tw.from[key] + (tw.to[key] - tw.from[key]) * e;
    if (k >= 1) {
      tweens.splice(i, 1);
      if (tw.done) tw.done();
    }
  }
}

/* ────────────────────────── 4. 토스트 / 저장 ────────────────────────── */
let toastTimer = null;
function toast(msg) {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 2200);
}
const LS = {
  get(key, fb) {
    try { const v = localStorage.getItem(key); return v ? JSON.parse(v) : fb; } catch (e) { return fb; }
  },
  set(key, val) {
    try { localStorage.setItem(key, JSON.stringify(val)); return true; } catch (e) { return false; }
  },
};
const KEY_FIELD = 'clay-studio.field.v1';
const KEY_ROOMS = 'clay-studio.rooms.v1';

/* ────────────────────────── 5. 공용 소품 ────────────────────────── */
function makeTree(h, s) {
  h = h || 2.0; s = s || 1;
  const g = new THREE.Group();
  const trunk = cyl(0.07, 0.1, h * 0.5, PAL.wood3, 10);
  trunk.position.y = h * 0.25; g.add(trunk);
  const greens = ['#8FC07E', '#A5CF8A', '#7CB06C'];
  for (let i = 0; i < 3; i++) {
    const b = sph(0.46 * s, greens[i], 16);
    b.scale.set(1, 0.86, 1);
    b.position.set(rnd(-0.14, 0.14), h * 0.48 + i * 0.28 * s, rnd(-0.14, 0.14));
    g.add(b);
  }
  return shade(g);
}

function makePerson(coat, pants, skin, hairColor) {
  const g = new THREE.Group();
  const body = new THREE.Mesh(new THREE.CapsuleGeometry(0.165, 0.24, 4, 14), mat(coat));
  body.position.y = 0.45; g.add(body);
  const head = sph(0.155, skin || '#F3C9A8', 18);
  head.position.y = 0.78; g.add(head);
  const hair = new THREE.Mesh(
    new THREE.SphereGeometry(0.162, 18, 12, 0, Math.PI * 2, 0, Math.PI * 0.62),
    mat(hairColor || '#3A3040'));
  hair.position.y = 0.785; g.add(hair);
  [-0.055, 0.055].forEach((x) => {
    const eye = sph(0.019, '#3B3B44', 8);
    eye.position.set(x, 0.79, 0.15); eye.userData.noShadow = true; g.add(eye);
  });
  [-0.08, 0.08].forEach((x) => {
    const leg = new THREE.Mesh(new THREE.CapsuleGeometry(0.062, 0.16, 3, 10), mat(pants || PAL.navy));
    leg.position.set(x, 0.16, 0); g.add(leg);
    const shoe = sph(0.062, '#4A4458', 10);
    shoe.scale.set(1, 0.7, 1.3); shoe.position.set(x, 0.04, 0.03); g.add(shoe);
  });
  return shade(g);
}

function glowMat(color, intensity) {
  return new THREE.MeshStandardMaterial({
    color: new THREE.Color(color), emissive: new THREE.Color(color),
    emissiveIntensity: intensity === undefined ? 1.4 : intensity, roughness: 0.45,
  });
}

function stringLights(g, x1, z1, x2, z2, y, n, store) {
  for (let i = 0; i <= n; i++) {
    const t = i / n;
    const b = sph(0.05, glowMat('#FFE0A0', 1.9), 10);
    b.userData.noShadow = true;
    b.position.set(lerp(x1, x2, t), y - Math.sin(t * Math.PI) * 0.24, lerp(z1, z2, t));
    g.add(b);
    if (store) store.push(b.material);
  }
}

/* ────────────────────────── 6. 층 모듈 (건물 인테리어) ────────────────────────── */
const FW = 5.2, FD = 5.2, WH = 2.6, FLOOR_H = 2.95, SLAB = 0.3;

let glowRegistry = [];   // 필드/방에서 깜빡일 발광 재질
let winRegistry = [];    // 창문 재질
let tickRegistry = [];   // 프레임마다 실행할 애니메이션

function makeFloorModule(kind, lv, spec, opts) {
  const simple = !!(opts && opts.simple);
  const g = new THREE.Group();
  const struct = new THREE.Group();
  const inner = new THREE.Group();
  g.add(struct); g.add(inner);

  const accent = (spec && spec.accent) || '#EE7B62';

  /* 슬래브 */
  const slabColor = lv % 2 ? '#F0E3D0' : '#EFE7DA';
  const slab = rbox(FW + 0.34, SLAB, FD + 0.34, 0.09, slabColor);
  slab.position.y = -SLAB / 2; struct.add(slab);
  const lip = rbox(FW + 0.42, 0.1, FD + 0.42, 0.05, '#DCCBB2');
  lip.position.y = -SLAB + 0.04; struct.add(lip);

  /* 바닥재 */
  const fk = kind === 'ajit' ? 'wood' : kind === 'cafe' ? 'checker' : kind === 'studio' ? 'concrete' : kind === 'office' ? 'carpet'
    : kind === 'mart' ? 'checker' : kind === 'terrace' ? 'wood' : kind === 'gallery' ? 'marble' : 'walnut';
  const fmat = new THREE.MeshStandardMaterial({ map: floorTexture(fk), roughness: 0.92 });
  const surf = rbox(FW - 0.2, 0.08, FD - 0.2, 0.03, fmat);
  surf.position.y = 0.04; struct.add(surf);

  /* 벽 */
  const wallColor = kind === 'pent' ? '#F3F0EA' : '#F8F0E4';
  const back = rbox(FW, WH, 0.16, 0.06, wallColor);
  back.position.set(0, WH / 2, -FD / 2 + 0.08); struct.add(back);
  const left = rbox(0.16, WH, FD, 0.06, wallColor);
  left.position.set(-FW / 2 + 0.08, WH / 2, 0); struct.add(left);
  const crown = rbox(FW, 0.09, 0.2, 0.04, '#EADDC8');
  crown.position.set(0, WH - 0.04, -FD / 2 + 0.1); struct.add(crown);

  /* 창문 */
  const winY = 1.55, winH = 1.05, winW = 1.0;
  [-1.2, 1.2].forEach((wx) => {
    const paneMat = new THREE.MeshStandardMaterial({
      color: new THREE.Color('#FFE7BC'), emissive: new THREE.Color('#FFD79A'),
      emissiveIntensity: 0.85, roughness: 0.35, metalness: 0.1,
    });
    winRegistry.push(paneMat);
    const pane = plane(winW - 0.12, winH - 0.12, paneMat);
    pane.position.set(wx, winY, -FD / 2 + 0.17);
    pane.userData.noShadow = true; struct.add(pane);
    const fr = '#FFFFFF';
    const t1 = rbox(winW, 0.07, 0.1, 0.02, fr); t1.position.set(wx, winY + winH / 2, -FD / 2 + 0.18); struct.add(t1);
    const b1 = rbox(winW, 0.09, 0.16, 0.02, fr); b1.position.set(wx, winY - winH / 2, -FD / 2 + 0.2); struct.add(b1);
    [-winW / 2, 0, winW / 2].forEach((dx) => {
      const bar = rbox(0.055, winH, 0.09, 0.02, fr);
      bar.position.set(wx + dx, winY, -FD / 2 + 0.18); struct.add(bar);
    });
    const mid = rbox(winW, 0.05, 0.09, 0.02, fr);
    mid.position.set(wx, winY + winH * 0.18, -FD / 2 + 0.18); struct.add(mid);
  });

  /* 내부 */
  if (simple) {
    /* 고층 반복층: 구조·창문·바닥은 그대로 두고 가구만 가볍게 */
    put(inner, bPlant(), 2.05, 0.08, -1.8, 0.3);
    put(inner, bPlant(), -2.0, 0.08, 1.7, -0.4);
    stringLights(inner, -2.3, -2.1, 2.3, -2.1, 2.35, 7, glowRegistry);
    const desk = rbox(1.5, 0.06, 0.62, 0.03, PAL.wood);
    desk.position.set(0.55, 0.72, -1.35); inner.add(desk);
    [-0.08, 1.18].forEach((dx) => {
      const l = rbox(0.06, 0.7, 0.5, 0.02, PAL.wood3); l.position.set(dx, 0.36, -1.35); inner.add(l);
    });
  } else if (kind === 'ajit') {
    put(inner, bRug(), 0.2, 0.09, 0.85);
    put(inner, bDesk(), -0.55, 0.08, -1.32, 0);
    put(inner, bChair(), -0.55, 0.08, -2.12, 0);
    put(inner, bLaptop(), -0.75, 0.88, -1.3, 0.2);
    put(inner, bPlant(), 1.95, 0.08, -1.85, 0.4);
    put(inner, bShelf(), -1.9, 0.08, -2.05, 0);
    const cat = bCat(); put(inner, cat, 1.25, 0.08, 0.55, -0.7);
    if (cat.userData.tick) tickRegistry.push({ fn: cat.userData.tick, ph: 0 });
    const bean = sph(0.42, PAL.pink, 20);
    bean.scale.set(1.15, 0.68, 1.15); bean.position.set(1.35, 0.36, -0.55); inner.add(bean);
    const bean2 = sph(0.3, PAL.pink2, 18);
    bean2.scale.set(1.1, 0.55, 1.1); bean2.position.set(1.5, 0.2, -0.2); inner.add(bean2);
    put(inner, bArt(), 0.7, 1.75, -FD / 2 + 0.2);
    stringLights(inner, -2.3, -2.2, 2.3, -2.2, 2.35, 9, glowRegistry);
    const cup = cyl(0.09, 0.075, 0.12, PAL.white, 14); cup.position.set(1.7, 0.14, -2.2); inner.add(cup);
    const cactus = cyl(0.05, 0.06, 0.2, PAL.moss2, 12); cactus.position.set(1.7, 0.3, -2.2); inner.add(cactus);
    const cactus2 = sph(0.055, PAL.moss2, 10); cactus2.scale.set(1, 0.8, 1); cactus2.position.set(1.79, 0.36, -2.2); inner.add(cactus2);
  } else if (kind === 'cafe') {
    const counter = rbox(3.2, 0.78, 0.66, 0.06, '#E9D9C2');
    counter.position.set(-0.5, 0.47, -1.95); inner.add(counter);
    const ctop = rbox(3.34, 0.09, 0.76, 0.03, PAL.wood);
    ctop.position.set(-0.5, 0.9, -1.95); inner.add(ctop);
    put(inner, bCoffee(), -1.3, 0.95, -1.95, 0);
    const cups = new THREE.Group();
    for (let i = 0; i < 3; i++) {
      const c = cyl(0.055, 0.045, 0.09, PAL.white, 14);
      c.position.set(0, 0.05 + i * 0.09, 0); cups.add(c);
    }
    put(inner, cups, 0.2, 0.95, -1.95);
    const menu = rbox(1.1, 0.7, 0.06, 0.03, '#3E4A63');
    menu.position.set(-0.5, 1.85, -FD / 2 + 0.18); inner.add(menu);
    const menuTxt = plane(0.96, 0.56, new THREE.MeshStandardMaterial({
      map: signTexture('MENU', 'coffee · dessert', '#3E4A63', '#FFF3DC', 'menu'), roughness: 0.8,
    }));
    menuTxt.position.set(-0.5, 1.85, -FD / 2 + 0.22); menuTxt.userData.noShadow = true; inner.add(menuTxt);
    [[-1.5, -0.2], [0.9, 0.5]].forEach(([x, z]) => {
      put(inner, bTable(), x, 0.08, z);
      put(inner, bWoodChair(), x, 0.08, z + 0.62, Math.PI);
      put(inner, bWoodChair(), x, 0.08, z - 0.62, 0);
    });
    put(inner, bPlant(), 2.1, 0.08, -1.6, 0);
    put(inner, bPlant(), 2.0, 0.08, 1.7, 0.8);
    put(inner, bShelf(), -2.15, 0.08, -2.0, 0);
    const lamp = bLamp(); put(inner, lamp, 1.6, 0.08, 0.1, 0);
    if (lamp.userData.glow) glowRegistry.push.apply(glowRegistry, lamp.userData.glow);
    [-1.3, 0.6].forEach((x) => {
      const cord = cyl(0.012, 0.012, 0.55, '#3E4A63', 6);
      cord.position.set(x, WH - 0.28, -0.1); inner.add(cord);
      const sh = new THREE.Mesh(new THREE.ConeGeometry(0.24, 0.26, 20, 1, true),
        new THREE.MeshStandardMaterial({ color: PAL.butter2, roughness: 0.8, side: THREE.DoubleSide, emissive: new THREE.Color('#FFC55C'), emissiveIntensity: 0.5 }));
      sh.position.set(x, WH - 0.62, -0.1); inner.add(sh);
      const bulb = sph(0.07, glowMat('#FFE0A0', 1.7), 10);
      bulb.position.set(x, WH - 0.7, -0.1); bulb.userData.noShadow = true; inner.add(bulb);
      glowRegistry.push(bulb.material);
    });
    stringLights(inner, -2.3, 1.4, 2.3, 1.4, 2.35, 8, glowRegistry);
    const p = makePerson(PAL.cream2, PAL.navy, '#F3C9A8', '#4A3B2F');
    put(inner, p, -0.9, 0.08, -1.2, 0.4);
  } else if (kind === 'studio') {
    const bd = rbox(3.2, 2.2, 0.08, 0.02, '#F4EEE4');
    bd.position.set(0.2, 1.18, -2.1); inner.add(bd);
    [-1.4, 1.6].forEach((x) => {
      const pole = cyl(0.035, 0.035, 2.3, '#8E8880', 10);
      pole.position.set(x, 1.2, -2.16); inner.add(pole);
    });
    const bar = cyl(0.03, 0.03, 3.1, '#8E8880', 8);
    bar.rotation.z = Math.PI / 2; bar.position.set(0.1, 2.38, -2.16); inner.add(bar);
    [[-1.85, -0.6], [2.05, 0.2]].forEach(([x, z], i) => {
      const pole = cyl(0.028, 0.028, 1.9, '#6E6B7B', 10);
      pole.position.set(x, 0.98, z); inner.add(pole);
      const tri = new THREE.Group();
      for (let j = 0; j < 3; j++) {
        const l = cyl(0.022, 0.022, 0.6, '#6E6B7B', 8);
        l.position.set(Math.sin(j * 2.1) * 0.14, 0.12, Math.cos(j * 2.1) * 0.14);
        l.rotation.set(Math.cos(j * 2.1) * 0.35, 0, -Math.sin(j * 2.1) * 0.35);
        tri.add(l);
      }
      tri.position.set(x, 0.02, z); inner.add(tri);
      const box = rbox(0.62, 0.62, 0.12, 0.04, '#FDFBF6');
      box.position.set(x, 1.75, z); box.rotation.y = i ? -0.6 : 0.6; inner.add(box);
      const glow = plane(0.54, 0.54, glowMat('#FFF3DC', 0.9));
      glow.position.set(x + (i ? -0.17 : 0.17), 1.75, z + 0.08);
      glow.rotation.y = i ? -0.6 : 0.6; glow.userData.noShadow = true; inner.add(glow);
      glowRegistry.push(glow.material);
    });
    const camG = new THREE.Group();
    const cbody = rbox(0.26, 0.2, 0.3, 0.03, '#33313D');
    cbody.position.y = 0.94; camG.add(cbody);
    const lens = cyl(0.075, 0.075, 0.14, '#22212B', 16);
    lens.rotation.x = Math.PI / 2; lens.position.set(0, 0.94, 0.2); camG.add(lens);
    const lensG = cyl(0.06, 0.06, 0.02, '#5C6AA8', 16);
    lensG.rotation.x = Math.PI / 2; lensG.position.set(0, 0.94, 0.28); camG.add(lensG);
    const head = rbox(0.1, 0.06, 0.12, 0.02, '#33313D');
    head.position.set(0, 1.06, -0.06); camG.add(head);
    for (let i = 0; i < 3; i++) {
      const a = i * 2.1 + 0.5;
      const leg = cyl(0.018, 0.022, 1.0, '#4A4458', 8);
      leg.position.set(Math.sin(a) * 0.2, 0.5, Math.cos(a) * 0.2);
      leg.rotation.set(Math.cos(a) * 0.24, 0, -Math.sin(a) * 0.24);
      camG.add(leg);
    }
    shade(camG); put(inner, camG, 0.3, 0.08, 1.15, 0.2);
    put(inner, bDesk(), 1.35, 0.08, -0.5, -0.5);
    put(inner, bChair(), 1.0, 0.08, 0.35, -0.7);
    put(inner, bMonitor(), 1.5, 0.08, -1.3, -0.5);
    put(inner, bPlant(), -2.05, 0.08, 0.9, 0);
    put(inner, bRug(), 0.4, 0.1, 0.9, 0.1);
    stringLights(inner, -2.3, -2.35, 2.3, -2.35, 2.42, 10, glowRegistry);
    const p = makePerson(PAL.sky, '#3B3B44', '#F0C39E', '#2E2732');
    put(inner, p, -0.6, 0.08, 0.9, 2.4);
  } else if (kind === 'office') {
    put(inner, bRug(), 0.1, 0.09, 0.4, 0);
    [[-1.15, -1.5], [1.15, -1.5]].forEach(([x, z], i) => {
      put(inner, bDesk(), x, 0.08, z, 0);
      put(inner, bLaptop(), x - 0.2, 0.88, z + 0.05, 0.1);
      put(inner, bChair(), x, 0.08, z + 0.85, Math.PI);
      const mug = cyl(0.05, 0.045, 0.1, i ? PAL.mint : PAL.butter, 12);
      mug.position.set(x + 0.5, 0.85, z + 0.1); inner.add(mug);
    });
    const white = rbox(2.4, 1.1, 0.06, 0.03, '#FBFBF7');
    white.position.set(0.2, 1.7, -FD / 2 + 0.19); inner.add(white);
    const scribble = plane(2.2, 0.9, new THREE.MeshStandardMaterial({
      map: canvasTex('whiteboard', 256, 110, (x, w, h) => {
        x.fillStyle = '#FBFBF7'; x.fillRect(0, 0, w, h);
        x.strokeStyle = '#7C9BD6'; x.lineWidth = 2;
        for (let i = 0; i < 5; i++) { x.beginPath(); x.moveTo(20, 20 + i * 18); x.lineTo(90 + (i % 3) * 50, 20 + i * 18); x.stroke(); }
        x.strokeStyle = '#E88F7A';
        x.beginPath(); x.moveTo(w - 90, 18); x.lineTo(w - 20, 90); x.stroke();
        x.beginPath(); x.moveTo(w - 20, 18); x.lineTo(w - 90, 90); x.stroke();
      }), roughness: 0.9,
    }));
    scribble.position.set(0.2, 1.7, -FD / 2 + 0.23); scribble.userData.noShadow = true; inner.add(scribble);
    put(inner, bShelf(), -2.1, 0.08, -2.05, 0);
    put(inner, bPlant(), 2.15, 0.08, -1.9, 0);
    put(inner, bSpeaker(), 2.15, 0.08, 1.9, 0);
    const p = makePerson(PAL.mint, PAL.navy, '#F3C9A8', '#3A3040');
    put(inner, p, -1.15, 0.08, -0.75, Math.PI);
    stringLights(inner, -2.3, 1.6, 2.3, 1.6, 2.38, 8, glowRegistry);
  } else if (kind === 'mart') {
    /* 미니마트: 진열대 2열 + 냉장고 + 계산대 */
    const goods = ['#FF8163', '#FFCE5C', '#43CB9B', '#6FB6F5', '#B49BDC', '#F3A9B8'];
    [-1.35, 0.05].forEach((x, xi) => {
      for (let r = 0; r < 2; r++) {
        const grp = new THREE.Group();
        const body = rbox(1.15, 1.2, 0.42, 0.04, '#F4F2EC');
        body.position.y = 0.62; grp.add(body);
        for (let s = 0; s < 3; s++) {
          const board = rbox(1.08, 0.05, 0.46, 0.02, '#DAD5CB');
          board.position.y = 0.22 + s * 0.36; grp.add(board);
          for (let k = 0; k < 4; k++) {
            const box = rbox(0.17, 0.2, 0.28, 0.03, goods[(s * 4 + k + xi * 3) % goods.length]);
            box.position.set(-0.39 + k * 0.26, 0.35 + s * 0.36, 0.04); grp.add(box);
          }
        }
        shade(grp); put(inner, grp, x, 0.08, -0.35 + r * 1.2, 0);
      }
    });
    /* 냉장고 (유리문 너머 음료) */
    const fridge = new THREE.Group();
    const fbody = rbox(1.0, 1.85, 0.55, 0.06, '#E9EEF2');
    fbody.position.y = 0.98; fridge.add(fbody);
    const fglass = plane(0.82, 1.3, glowMat('#D9F1FF', 0.75));
    fglass.position.set(0, 1.12, 0.285); fglass.userData.noShadow = true; fridge.add(fglass);
    glowRegistry.push(fglass.material);
    [-0.28, 0, 0.28].forEach((bx, bi) => {
      for (let r = 0; r < 3; r++) {
        const can = cyl(0.06, 0.06, 0.16, goods[(r + bi) % 6], 10);
        can.position.set(bx, 0.62 + r * 0.4, 0.3); can.userData.noShadow = true; fridge.add(can);
      }
    });
    shade(fridge); put(inner, fridge, 1.95, 0.08, -1.95, 0);
    /* 계산대 */
    const counter = rbox(1.5, 0.8, 0.6, 0.06, '#E9D9C2');
    counter.position.set(1.25, 0.48, 1.65); inner.add(counter);
    const ctop = rbox(1.6, 0.08, 0.68, 0.03, PAL.wood);
    ctop.position.set(1.25, 0.9, 1.65); inner.add(ctop);
    const reg = rbox(0.42, 0.34, 0.34, 0.05, '#3E4A63');
    reg.position.set(1.05, 1.12, 1.6); inner.add(reg);
    const regScr = plane(0.3, 0.2, glowMat('#9FE3C8', 0.9));
    regScr.position.set(1.05, 1.14, 1.78); regScr.userData.noShadow = true; inner.add(regScr);
    glowRegistry.push(regScr.material);
    put(inner, bPlant(), -2.1, 0.08, -1.9, 0);
    stringLights(inner, -2.3, 1.9, 2.3, 1.9, 2.4, 9, glowRegistry);
    const clerk = makePerson(PAL.sky2, PAL.navy, '#F3C9A8', '#3A3040');
    put(inner, clerk, 0.2, 0.08, 1.6, -1.57);
  } else if (kind === 'terrace') {
    /* 테라스 하우스: 우드 데크 + 파라솔 테이블 + 화단 */
    const deck = rbox(FW - 0.5, 0.08, FD - 0.5, 0.03, '#D8B78C');
    deck.position.y = 0.14; inner.add(deck);
    for (let i = 0; i < 6; i++) {
      const seam = rbox(FW - 0.56, 0.012, 0.03, 0.006, '#B98F63');
      seam.position.set(0, 0.19, -2.1 + i * 0.84); seam.userData.noShadow = true; inner.add(seam);
    }
    put(inner, bTable(), -0.6, 0.18, 0.4, 0);
    put(inner, bWoodChair(), 0.25, 0.18, 0.4, -Math.PI / 2);
    put(inner, bWoodChair(), -1.45, 0.18, 0.4, Math.PI / 2);
    /* 파라솔 */
    const pole = cyl(0.045, 0.045, 2.0, PAL.wood3, 10);
    pole.position.set(-0.6, 1.16, 0.4); inner.add(pole);
    const canopy = new THREE.Mesh(new THREE.ConeGeometry(1.25, 0.62, 12, 1, true), new THREE.MeshStandardMaterial({
      color: new THREE.Color(PAL.coral), roughness: 0.85, side: THREE.DoubleSide,
    }));
    canopy.position.set(-0.6, 2.45, 0.4); inner.add(canopy);
    const cap = sph(0.07, PAL.butter, 12); cap.position.set(-0.6, 2.78, 0.4); inner.add(cap);
    /* 텃밭 화단 */
    const bed = rbox(1.6, 0.28, 0.62, 0.06, PAL.wood2);
    bed.position.set(-1.5, 0.32, -1.7); inner.add(bed);
    const soil = rbox(1.44, 0.08, 0.46, 0.03, '#7A5A44');
    soil.position.set(-1.5, 0.48, -1.7); inner.add(soil);
    for (let i = 0; i < 5; i++) {
      const fx = -2.05 + i * 0.28;
      const st = cyl(0.015, 0.015, 0.26, PAL.moss2, 6); st.position.set(fx, 0.6, -1.7); inner.add(st);
      const fl = sph(0.075, ['#FF8A65', '#FFCE5C', '#F3A9B8', '#B49BDC', '#FF8163'][i], 10);
      fl.position.set(fx, 0.76, -1.7); fl.userData.noShadow = true; inner.add(fl);
    }
    put(inner, bSofa(), 1.15, 0.18, -1.9, 0);
    put(inner, bPlant(), 2.1, 0.18, -0.5, 0);
    put(inner, bPlant(), -2.15, 0.18, 1.9, 0.6);
    const lamp = bLamp(); put(inner, lamp, 2.05, 0.18, 0.4, 0);
    if (lamp.userData.glow) glowRegistry.push.apply(glowRegistry, lamp.userData.glow);
    stringLights(inner, -2.3, -2.3, 2.3, -2.3, 2.38, 10, glowRegistry);
    stringLights(inner, -2.3, 1.95, 2.3, 1.95, 2.3, 8, glowRegistry);
    const cat = bCat(); put(inner, cat, 0.6, 0.18, -1.0, 0.6);
    if (cat.userData.tick) tickRegistry.push({ fn: cat.userData.tick, ph: 0.5 });
  } else if (kind === 'gallery') {
    /* 갤러리: 화이트 월 + 액자 3점 + 조각상 받침대 + 관람 벤치 */
    const wall = rbox(FW - 0.34, WH - 0.08, 0.08, 0.03, '#FBFBF7');
    wall.position.set(0, WH / 2, -FD / 2 + 0.22); inner.add(wall);
    [-1.55, 0, 1.55].forEach((fx, i) => {
      const fr = rbox(1.14, 0.86, 0.07, 0.02, i === 1 ? PAL.butter2 : PAL.wood3);
      fr.position.set(fx, 1.62, -FD / 2 + 0.3); inner.add(fr);
      const pic = plane(0.98, 0.7, new THREE.MeshStandardMaterial({ map: artTexture(), roughness: 0.9 }));
      pic.position.set(fx, 1.62, -FD / 2 + 0.34); pic.userData.noShadow = true; inner.add(pic);
      const spot = cyl(0.05, 0.11, 0.12, PAL.navy, 12); spot.position.set(fx, 2.42, -FD / 2 + 0.5); inner.add(spot);
      const beam = sph(0.06, glowMat('#FFE6B0', 1.3), 10); beam.position.set(fx, 2.36, -FD / 2 + 0.5);
      beam.userData.noShadow = true; inner.add(beam); glowRegistry.push(beam.material);
    });
    [[-1.55, 0.55, PAL.coral, 0.9], [0.05, 0.35, PAL.sky2, 1.02], [1.6, -0.55, PAL.mint2, 1.14]].forEach(([px, pz, col, ph], i) => {
      const ped = rbox(0.56, ph, 0.56, 0.05, '#F3EFE7');
      ped.position.set(px, 0.08 + ph / 2, pz); inner.add(ped);
      const topY = 0.08 + ph;
      if (i === 0) {
        const s1 = new THREE.Mesh(new THREE.TorusGeometry(0.2, 0.075, 10, 24), mat(col));
        s1.position.set(px, topY + 0.24, pz); s1.rotation.x = 0.5; inner.add(s1);
      } else if (i === 1) {
        const s2 = new THREE.Mesh(new THREE.ConeGeometry(0.2, 0.44, 16), mat(col));
        s2.position.set(px, topY + 0.22, pz); inner.add(s2);
        const s2b = sph(0.13, PAL.butter, 14); s2b.position.set(px, topY + 0.52, pz); inner.add(s2b);
      } else {
        const s3 = sph(0.22, col, 16); s3.scale.set(1, 1.25, 1); s3.position.set(px, topY + 0.26, pz); inner.add(s3);
      }
    });
    const seat = rbox(1.9, 0.14, 0.56, 0.06, PAL.mint);
    seat.position.set(-0.1, 0.52, 1.55); inner.add(seat);
    [-0.8, 0.6].forEach((dx) => {
      const l = rbox(0.14, 0.36, 0.5, 0.04, PAL.wood2); l.position.set(dx, 0.3, 1.55); inner.add(l);
    });
    put(inner, bRug(), 0, 0.09, 1.0, 0);
    put(inner, bPlant(), 2.1, 0.08, 1.9, 0);
    put(inner, bPlant(), -2.1, 0.08, 1.9, 0.8);
    stringLights(inner, -2.3, -2.2, 2.3, -2.2, 2.4, 9, glowRegistry);
    const fan = makePerson(PAL.cream2, PAL.navy, '#F3C9A8', '#4A3B2F');
    put(inner, fan, 0.85, 0.08, 0.6, -0.9);
  } else { /* pent */
    const glass = new THREE.MeshStandardMaterial({
      color: new THREE.Color('#DCEBF5'), transparent: true, opacity: 0.28,
      roughness: 0.08, metalness: 0.12, side: THREE.DoubleSide,
    });
    const gz = -1.5;
    const gWall = rbox(4.2, 2.0, 0.06, 0.02, glass);
    gWall.position.set(-0.5, 1.0, gz - 1.2); gWall.userData.noShadow = true; inner.add(gWall);
    const gSide = rbox(0.06, 2.0, 2.6, 0.02, glass);
    gSide.position.set(-2.55, 1.0, gz + 0.1); gSide.userData.noShadow = true; inner.add(gSide);
    const gSide2 = rbox(0.06, 2.0, 2.6, 0.02, glass);
    gSide2.position.set(1.55, 1.0, gz + 0.1); gSide2.userData.noShadow = true; inner.add(gSide2);
    const gTop = rbox(4.2, 0.06, 2.6, 0.02, glass);
    gTop.position.set(-0.5, 2.0, gz + 0.1); gTop.userData.noShadow = true; inner.add(gTop);
    [[-2.55, gz + 1.35], [1.55, gz + 1.35], [-2.55, gz - 1.15], [1.55, gz - 1.15]].forEach(([x, z]) => {
      const c = rbox(0.08, 2.0, 0.08, 0.02, '#F3F0EA');
      c.position.set(x, 1.0, z); inner.add(c);
    });
    put(inner, bSofa(), -0.6, 0.09, -2.2, 0);
    const lamp = bLamp(); put(inner, lamp, 1.1, 0.09, -2.5, 0);
    if (lamp.userData.glow) glowRegistry.push.apply(glowRegistry, lamp.userData.glow);
    put(inner, bArt(), -1.9, 1.25, gz - 1.14);
    put(inner, bPlant(), 1.2, 0.09, -1.0, 0);
    put(inner, bToy(), 0.5, 0.09, -1.3, 0.4);
    [[-2.3, 0.2], [2.3, 0.2], [-2.3, 2.2], [2.3, 2.2]].forEach(([x, z]) => {
      const p = rbox(0.13, 2.3, 0.13, 0.03, PAL.wood2);
      p.position.set(x, 1.15, z); inner.add(p);
    });
    for (let i = 0; i < 6; i++) {
      const s = rbox(4.9, 0.08, 0.14, 0.03, PAL.wood);
      s.position.set(0, 2.32, -0.1 + i * 0.45); inner.add(s);
    }
    const beamL = rbox(0.16, 0.16, 2.4, 0.03, PAL.wood2);
    beamL.position.set(-2.3, 2.24, 1.2); inner.add(beamL);
    const beamR = beamL.clone(); beamR.position.x = 2.3; inner.add(beamR);
    [[-1.4, 1.9, 0.4], [0.6, 2.3, -0.2]].forEach(([x, z, r]) => {
      const ch = new THREE.Group();
      const seat = rbox(0.7, 0.12, 0.62, 0.05, PAL.mint);
      seat.position.y = 0.34; ch.add(seat);
      const bk = rbox(0.7, 0.42, 0.1, 0.05, PAL.mint2);
      bk.position.set(0, 0.55, -0.3); bk.rotation.x = -0.25; ch.add(bk);
      for (let i = 0; i < 4; i++) {
        const l = cyl(0.03, 0.03, 0.3, PAL.wood3, 8);
        l.position.set((i % 2 ? 0.26 : -0.26), 0.16, (i < 2 ? 0.22 : -0.22)); ch.add(l);
      }
      shade(ch); put(inner, ch, x, 0.09, z, r);
    });
    const poolRim = rbox(2.0, 0.26, 1.2, 0.05, '#F0E7D8');
    poolRim.position.set(1.4, 0.21, 1.75); inner.add(poolRim);
    const water = rbox(1.8, 0.12, 1.0, 0.04, new THREE.MeshStandardMaterial({
      color: new THREE.Color('#7FD3E8'), roughness: 0.15, metalness: 0.25,
      transparent: true, opacity: 0.9, emissive: new THREE.Color('#2FA6C4'), emissiveIntensity: 0.25,
    }));
    water.position.set(1.4, 0.3, 1.75); inner.add(water);
    put(inner, bPlant(), -2.2, 0.09, 2.6, 0);
    put(inner, bTable(), -0.4, 0.09, 2.9, 0);
    stringLights(inner, -2.3, 0.2, 2.3, 0.2, 2.2, 9, glowRegistry);
    stringLights(inner, -2.3, 2.3, 2.3, 2.3, 2.2, 9, glowRegistry);
    const cat = bCat(); put(inner, cat, -1.6, 0.09, 2.2, 2.2);
    if (cat.userData.tick) tickRegistry.push({ fn: cat.userData.tick, ph: 1.4 });
  }

  /* 1층: 출입문 + 캐노피 + 간판 */
  if (lv === 1) {
    const canopy = rbox(2.3, 0.08, 0.85, 0.04, accent);
    canopy.position.set(0, WH - 0.22, FD / 2 + 0.36); struct.add(canopy);
    [-1.0, 1.0].forEach((x) => {
      const p = cyl(0.03, 0.03, WH - 0.36, '#E4D6C0', 8);
      p.position.set(x, (WH - 0.36) / 2 + 0.08, FD / 2 + 0.72); struct.add(p);
    });
    const door = rbox(0.9, 1.85, 0.1, 0.04, '#C79A6B');
    door.position.set(0, 1.0, FD / 2 - 0.02); struct.add(door);
    const knob = sph(0.05, '#EFC25C', 10);
    knob.position.set(0.3, 1.0, FD / 2 + 0.06); struct.add(knob);
    const step = rbox(1.6, 0.1, 0.5, 0.04, '#E4D6C0');
    step.position.set(0, 0.05, FD / 2 + 0.3); struct.add(step);

    if (spec) {
      const signBoard = rbox(2.7, 0.62, 0.1, 0.04, '#2C2A33');
      signBoard.position.set(0, 0.44, FD / 2 + 0.16); struct.add(signBoard);
      const face = plane(2.6, 0.56, new THREE.MeshStandardMaterial({
        map: signTexture(spec.sign, spec.name, '#2C2A33', '#FFF6E6', spec.sign),
        roughness: 0.72, emissive: new THREE.Color('#2C2A33'), emissiveIntensity: 0.12,
      }));
      face.position.set(0, 0.44, FD / 2 + 0.215); face.userData.noShadow = true; struct.add(face);
    }
  }

  struct.traverse((o) => { if (o.isMesh) { o.castShadow = !o.userData.noShadow; o.receiveShadow = true; } });
  noCast(inner);
  return g;
}

/* ────────────────────────── 7. 필드맵 ────────────────────────── */
const SLOT = 5.6;                         // 건물 배치 간격 (슬롯 1칸 = 5.6)
const GRID_N = 9;                         // 9×9 슬롯 그리드 (50.4×50.4)
const SLOT_MAX = (GRID_N - 1) / 2;        // 4 — 중심(0,0) 기준 가장자리 슬롯 인덱스
const GRID_HALF = GRID_N * SLOT / 2;      // 25.2 — 슬롯 그리드 절반
const ROAD_W = 1.2;                       // 테두리 도로 폭
const MARGIN = 2.4;                       // 잔디 가장자리 여백(도로 + 산책로)
const GRASS_W = GRID_N * SLOT + MARGIN * 2;   // 55.2 — 잔디 평면 폭
const BASE_W = GRASS_W + 0.8;             // 56.0 — 베이스 판 폭
const FIELD_HALF = GRASS_W / 2;           // 27.6 — 부지 절반
const ROAD_OFF = GRID_HALF + ROAD_W / 2;  // 25.8 — 테두리 도로 중심선
const GRASS_Y = 0.06;                     // 잔디 평면 높이 (아래 레이어와 0.04 간격)

/* 모든 건물을 위로 층층이 쌓을 수 있는 최대 층수 (1층부터 15층까지) */
const MAX_FLOORS = 15;
const BLD = {
  house: { id: 'house', name: '아지트', emoji: '🏠', desc: '1~15층 · 내 방', max: MAX_FLOORS, body: 'ajit', unlock: 0, accent: '#EE7B62', plinth: '#F3D9CC', sign: 'MY AJIT', seq: ['ajit', 'pent'] },
  cafe: { id: 'cafe', name: '카페', emoji: '☕', desc: '1~15층 · 작업실 카페', max: MAX_FLOORS, body: 'cafe', unlock: 3, accent: '#C98A3E', plinth: '#F0E0C6', sign: 'CAFE', seq: ['cafe', 'pent'] },
  studio: { id: 'studio', name: '스튜디오', emoji: '🎬', desc: '1~15층 · 촬영·작업', max: MAX_FLOORS, body: 'studio', unlock: 8, accent: '#5B6BD6', plinth: '#DFE2F7', sign: 'STUDIO', seq: ['studio', 'studio', 'pent'] },
  office: { id: 'office', name: '오피스 빌딩', emoji: '🏢', desc: '1~15층 · 사무실', max: MAX_FLOORS, body: 'office', unlock: 14, accent: '#22A87B', plinth: '#D8EEE3', sign: 'OFFICE', seq: ['office', 'office', 'office', 'pent'] },
  tower: { id: 'tower', name: '루프탑 타워', emoji: '🗼', desc: '1~15층 · 랜드마크', max: MAX_FLOORS, body: 'studio', unlock: 20, accent: '#7C6BF0', plinth: '#E4DEF9', sign: 'TOWER', seq: ['ajit', 'cafe', 'studio', 'pent'] },
  mart: { id: 'mart', name: '미니마트', emoji: '🏪', desc: '1~15층 · 편의점', max: MAX_FLOORS, body: 'mart', unlock: 4, accent: '#F2633F', plinth: '#FBE3D2', sign: 'MART', seq: ['mart', 'mart'] },
  terrace: { id: 'terrace', name: '테라스 하우스', emoji: '🏡', desc: '1~15층 · 마당 딸린 집', max: MAX_FLOORS, body: 'terrace', unlock: 10, accent: '#2FA897', plinth: '#DDF0EA', sign: 'TERRACE', seq: ['terrace', 'terrace'] },
  gallery: { id: 'gallery', name: '갤러리', emoji: '🏛️', desc: '1~15층 · 아케이드', max: MAX_FLOORS, body: 'gallery', unlock: 16, accent: '#8E7CC3', plinth: '#EDE6DA', sign: 'GALLERY', seq: ['gallery', 'gallery', 'gallery'] },
};
/* 공유 링크(#s=)의 건물 타입 인덱스 — 기존 5종은 절대 순서를 바꾸지 말고 새 타입은 뒤에만 추가 */
const BLD_ORDER = ['house', 'cafe', 'studio', 'office', 'tower', 'mart', 'terrace', 'gallery'];
/* 화면(독·해금 목록)에는 해금 점수 순으로 보여 준다 */
const BLD_UI = BLD_ORDER.slice().sort((a, b) => BLD[a].unlock - BLD[b].unlock);

/* 층별 모듈 종류 — 아래층은 원래 구성(seq) 그대로, 그 위는 body 모듈을 반복하고 꼭대기만 루프탑(pent) */
function floorKind(spec, i, total) {
  const seq = spec.seq || [spec.body];
  const capped = seq[seq.length - 1] === 'pent';
  if (total > 1 && i === total - 1 && capped) return 'pent';
  if (i < seq.length - 1) return seq[i];
  return spec.body || seq[0];
}
const KIND_LABEL = { ajit: '아지트', cafe: '카페', studio: '스튜디오', office: '사무실', mart: '마트', terrace: '테라스', gallery: '갤러리', pent: '루프탑' };
function topKindLabel(spec, total) {
  return KIND_LABEL[floorKind(spec, Math.max(0, total - 1), total)] || '층';
}

/* 필드에 놓는 1칸 소품 — 해금 없이 언제나 무료 */
const PROPS = {
  cherry: { id: 'cherry', name: '벚나무', emoji: '🌸', desc: '분홍 꽃나무' },
  road: { id: 'road', name: '도로 블록', emoji: '🛣️', desc: '차선 있는 아스팔트' },
  car: { id: 'car', name: '미니카', emoji: '🚗', desc: '주차칸 + 미니카' },
  bench: { id: 'bench', name: '벤치·가로등', emoji: '🪑', desc: '쉼터 세트' },
  garden: { id: 'garden', name: '꽃밭', emoji: '🌷', desc: '튤립 화단' },
};
const PROP_ORDER = ['cherry', 'road', 'car', 'bench', 'garden'];
const PROP_BUILD = { cherry: makePropCherry, road: makePropRoad, car: makePropCar, bench: makePropBench, garden: makePropGarden };

const BADGES = [
  { id: 'kmong', name: '크몽', emoji: '💼' },
  { id: 'kdp', name: '아마존 KDP', emoji: '📚' },
  { id: 'upaper', name: '유페이퍼', emoji: '📖' },
  { id: 'webtool', name: '웹툴', emoji: '🛠️' },
  { id: 'stock', name: '디지털 스톡', emoji: '🎨' },
];
const MAX_STEP = 5;

const LANDMARKS = [
  { id: 'fountain', name: '분수 광장', emoji: '⛲', unlock: 6, x: 0, z: 0 },
  { id: 'windmill', name: '미니 풍차', emoji: '🌬️', unlock: 13, x: -SLOT * SLOT_MAX, z: -SLOT * SLOT_MAX },
  { id: 'lighttree', name: '빛의 나무', emoji: '✨', unlock: 20, x: SLOT * SLOT_MAX, z: -SLOT * SLOT_MAX },
];

const field = {
  scene: null, group: null,
  buildings: [], props: [], seq: 1,
  badges: { kmong: 2, kdp: 2, upaper: 1, webtool: 1, stock: 1 },
  selected: null, pending: null, pendingProp: null,
  ghost: null, ghostOk: true,
  selBox: null,
  drag: null,
  sign: null, signTex: null, signData: '',
  autoRotate: false,
  cloudGroup: [],
  windmill: null, fountain: null, lighttree: null,
  plots: [],
};

function badgePoints() {
  let s = 0;
  BADGES.forEach((b) => { s += field.badges[b.id] || 0; });
  return s;
}

/* 공개 모드(기본)에서는 부업 파이프라인 없이 모든 건물·랜드마크가 처음부터 열려 있다.
   ?owner=1 로 들어오면 배지·해금·파이프라인 패널이 살아나는 원석님 전용 모드. */
const OWNER = (function () {
  try { return new URLSearchParams(location.search).get('owner') === '1'; }
  catch (e) { return /[?&]owner=1(&|$)/.test(location.search); }
})();
function typeUnlocked(id) { return !OWNER || badgePoints() >= BLD[id].unlock; }
function landmarkOn(lm) { return !OWNER || badgePoints() >= lm.unlock; }

/* '← 오피스' 링크는 원석님 전용 모드에서만 보인다. 공개 주소에서는 오피스로 가는 길이 없다. */
/* 공개 모드에서 만드는 공유 링크는 항상 독립 공개 사이트로 보낸다(오피스 주소가 새지 않게) */
const PUBLIC_SITE = 'https://brnrw56c5y-jpg.github.io/mini-city/';
function revealOfficeLink() {
  const a = document.getElementById('backOffice');
  if (!a) return;
  if (OWNER) { a.hidden = false; a.textContent = '← 오피스'; }
  else { a.hidden = true; a.removeAttribute('href'); }
}

/* ────────────────────────── 7.2 심시티 모드 (코인 · 인구 · 행복도) ────────────────────────── */
const CITY_COST = { house: 500, cafe: 700, mart: 900, studio: 1200, terrace: 1100, gallery: 1400, office: 2000, tower: 2600 };
const CITY_POP = { house: 6, terrace: 5, cafe: 3, mart: 2, studio: 2, gallery: 1, office: 10, tower: 8 };
const CITY_INC = { house: 12, terrace: 14, cafe: 30, mart: 34, studio: 24, gallery: 18, office: 46, tower: 40 };
const PROP_COST = { road: 50, cherry: 80, bench: 60, car: 100, garden: 90 };
const LANDMARK_HAPPY = { fountain: 8, windmill: 3, lighttree: 5 };
const CITY_START_COINS = 8000;
const GAME_HOUR_PER_SEC = 0.1;      // 실제 10초 = 게임 속 1시간
const COLLECT_CAP_HOURS = 8;        // 한 번에 모아 둘 수 있는 최대 (게임 8시간)
const city = { mode: 'free', coins: CITY_START_COINS, collectAt: Date.now() };

function fmtN(n) { return Math.round(n).toLocaleString('ko-KR'); }

function cityStats() {
  let pop = 0, income = 0, happy = 46, green = 0;
  field.buildings.forEach((b) => {
    const f = Math.max(1, b.floors || 1);
    pop += (CITY_POP[b.type] || 0) * f;
    income += (CITY_INC[b.type] || 0) * f;
    if (b.type === 'gallery') { happy += 4; green += 1; }
  });
  field.props.forEach((p) => {
    if (p.type === 'cherry') { happy += 3; green += 1; }
    else if (p.type === 'garden') { happy += 4; green += 1; }
    else if (p.type === 'bench') { happy += 2; green += 1; }
  });
  LANDMARKS.forEach((lm) => {
    if (!landmarkOn(lm)) return;
    happy += LANDMARK_HAPPY[lm.id] || 0;
    if (lm.id === 'fountain') green += 1;
  });
  /* 건물만 빼곡하고 녹지가 없으면 행복도가 내려간다 */
  if (field.buildings.length > green * 2 + 2) {
    happy -= Math.min(14, (field.buildings.length - (green * 2 + 2)) * 2);
  }
  happy = clamp(Math.round(happy), 5, 100);
  const mult = 0.55 + happy / 220;          // 행복도 100% → 수익 1.0배
  income = Math.round(income * mult);
  const level = pop >= 1200 ? 5 : pop >= 700 ? 4 : pop >= 350 ? 3 : pop >= 150 ? 2 : 1;
  return { pop, income, happy, level, mult };
}

function pendingIncome() {
  if (city.mode !== 'sim') return 0;
  const st = cityStats();
  if (!st.income) return 0;
  const hrs = Math.min(COLLECT_CAP_HOURS, Math.max(0, (Date.now() - city.collectAt) / 1000 * GAME_HOUR_PER_SEC));
  return st.income * hrs;
}

function syncCityHud() {
  if (!$('hudCoins')) return;
  const st = cityStats();
  const sim = city.mode === 'sim';
  $('hudCoins').textContent = sim ? fmtN(city.coins) : '∞';
  $('hudIncome').textContent = '+' + fmtN(st.income) + '/시';
  $('hudPop').textContent = fmtN(st.pop);
  $('hudHappy').textContent = st.happy + '%';
  $('hudLevel').textContent = 'Lv.' + st.level;
  const btn = $('btnEconomy');
  btn.textContent = sim ? '🏙️ 심시티 모드' : '🧪 자유 모드';
  btn.classList.toggle('on', sim);
  btn.setAttribute('aria-pressed', sim ? 'true' : 'false');
  const gain = Math.floor(pendingIncome());
  const cb = $('btnCollect');
  cb.textContent = sim ? (gain > 0 ? '🪙 수익 받기 +' + fmtN(gain) : '🪙 수익 받기') : '🪙 수익 받기 (무제한)';
  cb.classList.toggle('ready', sim && gain > 0);
}

function incomePopup(b, amount) {
  if (!b || mode !== 'field') return;
  const layer = $('coinLayer');
  if (!layer) return;
  const v = new THREE.Vector3(b.x, 0.26 + (b.floors || 1) * FLOOR_H + 0.5, b.z).project(camera);
  if (v.z > 1) return;
  const r = canvas.getBoundingClientRect(), s = stageEl.getBoundingClientRect();
  const el = document.createElement('div');
  el.className = 'coin-pop';
  el.textContent = '🪙 +' + fmtN(amount);
  el.style.left = ((v.x * 0.5 + 0.5) * r.width + (r.left - s.left)) + 'px';
  el.style.top = ((-v.y * 0.5 + 0.5) * r.height + (r.top - s.top)) + 'px';
  layer.appendChild(el);
  setTimeout(() => el.remove(), 1750);
}

function collectIncome() {
  if (city.mode !== 'sim') { toast('🧪 자유 모드예요 — 코인이 무제한이라 받을 게 없어요'); return; }
  const gain = Math.floor(pendingIncome());
  if (gain < 1) { toast('아직 모인 수익이 없어요 — 건물을 더 짓거나 잠시 기다려 주세요'); return; }
  city.coins += gain;
  city.collectAt = Date.now();
  syncCityHud();
  saveField();
  toast('🪙 +' + fmtN(gain) + ' 수익을 받았어요');
  field.buildings.slice(0, 3).forEach((b, i) => setTimeout(() => incomePopup(b, Math.max(1, Math.round(gain / 3))), i * 130));
}

function toggleEconomy() {
  city.mode = city.mode === 'sim' ? 'free' : 'sim';
  city.collectAt = Date.now();
  syncCityHud();
  syncFieldUI();
  saveField();
  toast(city.mode === 'sim'
    ? '🏙️ 심시티 모드 — 코인을 써서 짓고 🪙 수익 받기로 모아요'
    : '🧪 자유 모드 — 코인 상관없이 마음껏 짓고 층을 올릴 수 있어요');
}

function spendCoins(n) {
  if (city.mode !== 'sim' || !n) return true;
  if (city.coins < n) {
    toast('🪙 코인이 부족해요 — 필요 ' + fmtN(n) + ' · 보유 ' + fmtN(city.coins) + ' (🧪 자유 모드로 바꾸면 무료)');
    return false;
  }
  city.coins -= n;
  syncCityHud();
  return true;
}

function fieldHome() {
  let reach = FIELD_HALF, tall = 6, extent = 0;
  field.buildings.forEach((b) => {
    reach = Math.max(reach, Math.abs(b.x) + 2.9, Math.abs(b.z) + 2.9);
    tall = Math.max(tall, 0.26 + b.floors * FLOOR_H);
    extent = Math.max(extent, Math.abs(b.x) + 3, Math.abs(b.z) + 3);
  });
  /* 고층이면 건물이 모인 구역을 기준으로 잡아 탑이 더 크게 보이게 (바깥 잔디는 자연스럽게 잘림) */
  const fitReach = tall > 12 ? clamp(extent + 6, 20, FIELD_HALF) : FIELD_HALF;
  const fov = 34;
  const aspect = (camera && camera.aspect) || 1.4;
  const k = aspect < 1.15 ? clamp(1.15 / aspect, 1, 2.05) : 1;   // setCamera가 좁은 화면에서 거리를 늘리는 만큼
  const dir = new THREE.Vector3(0.545, tall > 12 ? 0.9 : 0.62, 0.68).normalize();
  /* 부지 네 모서리(바닥·꼭대기)를 기준으로 카메라 거리와 시선 높이를 함께 맞춘다 */
  const pts = [];
  [-1, 1].forEach((sx) => [-1, 1].forEach((sz) => {
    pts.push([sx * fitReach, 0, sz * fitReach], [sx * fitReach, tall, sz * fitReach]);
  }));
  const probe = new THREE.PerspectiveCamera(fov, aspect, 0.5, 2000);
  const scan = (tyv, dist) => {
    const t = new THREE.Vector3(0, tyv, 0);
    probe.position.copy(t.clone().add(dir.clone().multiplyScalar(dist)));
    probe.lookAt(t);
    probe.updateMatrixWorld();
    probe.updateProjectionMatrix();
    let worst = 0, minY = 9, maxY = -9;
    const bot = tall > 12 ? 0.78 : 0.6;      // 고층일 땐 부지 앞자리가 독 뒤로 살짝 가려도 더 당긴다
    pts.forEach((pp) => {
      const v = new THREE.Vector3(pp[0], pp[1], pp[2]).project(probe);
      minY = Math.min(minY, v.y); maxY = Math.max(maxY, v.y);
      worst = Math.max(worst, Math.abs(v.x) / 0.92, v.y > 0 ? v.y / 0.9 : -v.y / bot);
    });
    return { worst, mid: (minY + maxY) / 2 };
  };
  const fit = (tyv) => {
    let dist = Math.max(reach * 3.0 + 26, 70);
    for (let i = 0; i < 6; i++) {
      const w = scan(tyv, dist).worst;
      if (Math.abs(w - 1) < 0.02) break;
      dist = clamp(dist * Math.pow(w, 0.92), 60, 540);
    }
    return dist;
  };
  /* 시선 높이 — 낮은 영지는 살짝 내려다보고, 고층이면 더 위에서 부지까지 함께 당는다 */
  let ty = tall > 12 ? tall * 0.34 : clamp(tall * 0.42, 1.2, 5.4) - 8;
  let d = fit(ty) * 1.01;
  d = clamp(d, 60, 540);
  const target = new THREE.Vector3(0, ty, 0);
  const dd = d / k;                             // setCamera가 k배 늘리므로 되돌려 둔다
  return {
    pos: new THREE.Vector3(target.x + dir.x * dd, target.y + dir.y * dd, target.z + dir.z * dd),
    target,
    fov,
  };
}

function buildFieldScene() {
  const sc = new THREE.Scene();
  fieldScene = sc;
  field.group = new THREE.Group();
  sc.add(field.group);
  glowRegistry = [];
  winRegistry = [];
  tickRegistry = [];

  const hemi = new THREE.HemisphereLight(0xFFF8EC, 0xB9CBA6, 0.92);
  sc.add(hemi);
  const dir = new THREE.DirectionalLight(0xFFF6E6, 2.3);
  dir.position.set(26, 38, 22);
  dir.castShadow = true;
  dir.shadow.mapSize.set(2048, 2048);
  dir.shadow.bias = -0.0006;
  dir.shadow.normalBias = 0.07;
  const cam = dir.shadow.camera;
  /* 고층 타워(15층 ≈ 44m)까지 그림자가 잘리지 않도록 그림자 시야를 위로 넓힌다 */
  cam.left = -50; cam.right = 50; cam.top = 64; cam.bottom = -56; cam.near = 0.5; cam.far = 250;
  cam.updateProjectionMatrix();
  dir.target.position.set(0, 12, 0);
  sc.add(dir); sc.add(dir.target);
  const fill = new THREE.DirectionalLight(0xCFE2FF, 0.42);
  fill.position.set(-26, 16, -20); sc.add(fill);
  field.lights = { hemi, dir, fill };

  /* ── 바닥 레이어(Z-fighting 방지): 높이를 0.03~0.04 이상씩 확실히 분리 ──
     베이스 윗면 0.00 → 테두리 0.02 → 잔디 평면 0.06 → 도로 박스 0.09~0.18 → 부지 표시 0.10 → 선택/고스트 0.12↑ */
  const base = rbox(BASE_W, 1.2, BASE_W, 0.35, '#E6D8C0');
  base.position.y = -0.6; field.group.add(base);                       // 윗면 y = 0.00
  const baseRim = rbox(BASE_W - 0.5, 0.3, BASE_W - 0.5, 0.3, '#D3C3A8');
  baseRim.position.y = -0.13; field.group.add(baseRim);                 // 윗면 y = 0.02

  const grassMat = new THREE.MeshStandardMaterial({
    map: fieldGroundTexture(), roughness: 0.98, metalness: 0,
    polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1,
  });
  const grass = new THREE.Mesh(new THREE.PlaneGeometry(GRASS_W, GRASS_W), grassMat);
  grass.rotation.x = -Math.PI / 2; grass.position.y = GRASS_Y; grass.receiveShadow = true;
  field.group.add(grass);

  /* 테두리 도로 — 네 변이 겹치지 않게 길이를 맞춰 코너 z-fighting 방지 */
  const pathMat = mat('#EFE6D4', { roughness: 0.95 });
  const roadY = GRASS_Y + 0.03 + 0.045;   // 바닥 0.09 · 윗면 0.18
  [[0, ROAD_OFF, GRASS_W - 0.2, ROAD_W], [0, -ROAD_OFF, GRASS_W - 0.2, ROAD_W]].forEach(([x, z, w, d]) => {
    const p = rbox(w, 0.09, d, 0.06, pathMat);
    p.position.set(x, roadY, z); field.group.add(p);
  });
  [[ROAD_OFF, 0, ROAD_W, GRID_N * SLOT], [-ROAD_OFF, 0, ROAD_W, GRID_N * SLOT]].forEach(([x, z, w, d]) => {
    const p = rbox(w, 0.09, d, 0.06, pathMat);
    p.position.set(x, roadY, z); field.group.add(p);
  });

  /* 둘레 가로수 (바깥 잔디 여백) */
  const edgeT = GRID_HALF + 1.8;          // 27.0
  const treePos = [];
  [[1, 1], [1, -1], [-1, 1], [-1, -1]].forEach(([sx, sz]) => treePos.push([sx * edgeT, sz * edgeT, 2.5]));
  [15.5, -15.5].forEach((v) => {
    treePos.push([v, edgeT, 1.95], [v, -edgeT, 1.95], [edgeT, v, 1.95], [-edgeT, v, 1.95]);
  });
  treePos.forEach(([x, z, h], i) => {
    const t = makeTree(h, 0.95);
    t.position.set(x, GRASS_Y + 0.02, z); t.rotation.y = i * 1.1;
    field.group.add(t);
  });
  /* 벤치 — 앞뒤·양옆 산책로에서 필드 쪽을 바라보게 */
  [[-7.5, edgeT, Math.PI], [7.5, edgeT, Math.PI], [-7.5, -edgeT, 0], [7.5, -edgeT, 0],
   [edgeT, -7.5, -Math.PI / 2], [edgeT, 7.5, -Math.PI / 2], [-edgeT, 7.5, Math.PI / 2], [-edgeT, -7.5, Math.PI / 2]]
    .forEach(([x, z, ry]) => {
      const b = new THREE.Group();
      const seat = rbox(1.1, 0.08, 0.36, 0.03, PAL.wood); seat.position.y = 0.34; b.add(seat);
      const bk = rbox(1.1, 0.36, 0.08, 0.03, PAL.wood2); bk.position.set(0, 0.52, -0.17); b.add(bk);
      [-0.44, 0.44].forEach((dx) => {
        const l = rbox(0.07, 0.32, 0.32, 0.02, PAL.wood3); l.position.set(dx, 0.17, 0); b.add(l);
      });
      shade(b); b.position.set(x, GRASS_Y + 0.02, z); b.rotation.y = ry; field.group.add(b);
    });
  /* 가로등 */
  const lampPos = [];
  [0, -14.4, 14.4].forEach((v) => lampPos.push([v, ROAD_OFF], [v, -ROAD_OFF]));
  [-14.4, 14.4].forEach((v) => lampPos.push([ROAD_OFF, v], [-ROAD_OFF, v]));
  lampPos.forEach(([x, z]) => {
    const lp = new THREE.Group();
    const pole = cyl(0.06, 0.075, 2.1, PAL.navy, 12);
    pole.position.y = 1.05; lp.add(pole);
    const head = sph(0.18, glowMat('#FFE0A0', 1.1), 14);
    head.position.y = 2.2; lp.add(head);
    const cap = cyl(0.1, 0.2, 0.12, PAL.navy, 12);
    cap.position.y = 2.36; lp.add(cap);
    shade(lp); lp.position.set(x, roadY + 0.045, z); field.group.add(lp);
    glowRegistry.push(head.material);
  });

  /* 잠긴 부지 표시 — 잔디 위 0.04 (polygonOffset로 보강) */
  field.plots = [];
  LANDMARKS.forEach((lm) => {
    const p = plane(SLOT - 0.7, SLOT - 0.7, new THREE.MeshStandardMaterial({
      map: plotTexture(), transparent: true, roughness: 1, depthWrite: false,
      polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -1,
    }));
    p.rotation.x = -Math.PI / 2; p.position.set(lm.x, GRASS_Y + 0.04, lm.z);
    p.userData.noShadow = true; field.group.add(p);
    field.plots.push(p);
  });

  /* 랜드마크 3종 — LANDMARKS 좌표(중앙 광장·뒤쪽 두 모서리)에 배치 */
  field.fountain = makeFountain(); field.group.add(field.fountain);
  field.windmill = makeWindmill(); field.group.add(field.windmill);
  field.lighttree = makeLightTree(); field.group.add(field.lighttree);
  LANDMARKS.forEach((lm) => {
    const obj = field[lm.id];
    if (obj) obj.position.set(lm.x, GRASS_Y + 0.02, lm.z);
  });

  /* 구름 */
  field.cloudGroup = [];
  for (let i = 0; i < 4; i++) {
    const c = new THREE.Group();
    const m = mat('#FFFFFF', { roughness: 1, transparent: true, opacity: 0.86 });
    for (let j = 0; j < 4; j++) {
      const b = sph(rnd(0.4, 0.62), m, 14);
      b.position.set(j * 0.5 - 0.7, rnd(-0.1, 0.14), rnd(-0.2, 0.2));
      b.userData.noShadow = true; c.add(b);
    }
    c.userData.a = i * 1.6;
    c.userData.r = 38 + i * 4.4;
    c.userData.y = 27 + i * 3.4;
    c.userData.sp = 0.018 + i * 0.005;
    field.group.add(c);
    field.cloudGroup.push(c);
  }

  /* 내 영지 간판 */
  const sg = new THREE.Group();
  const post = rbox(0.14, 1.9, 0.14, 0.04, PAL.wood3);
  post.position.y = 0.95; sg.add(post);
  const board = rbox(3.0, 1.0, 0.12, 0.05, '#2C2A33');
  board.position.y = 1.9; sg.add(board);
  field.signTex = canvasTex('field-sign', 512, 170, (x, w, h) => {
    x.fillStyle = '#2C2A33'; x.fillRect(0, 0, w, h);
    x.fillStyle = '#FFF6E6';
    x.textAlign = 'center'; x.textBaseline = 'middle';
    x.font = '800 52px "Apple SD Gothic Neo","Pretendard","Noto Sans KR",sans-serif';
    x.fillText('MY FIELD', w / 2, 54);
    x.font = '700 30px "Apple SD Gothic Neo","Pretendard","Noto Sans KR",sans-serif';
    x.fillStyle = '#FFCE5C';
    x.fillText('건물 0채 · 0층', w / 2, 116);
  });
  const face = plane(2.9, 0.94, new THREE.MeshStandardMaterial({ map: field.signTex, roughness: 0.8 }));
  face.position.set(0, 1.9, 0.07); face.userData.noShadow = true; sg.add(face);
  shade(sg);
  sg.position.set(-12.5, GRASS_Y + 0.02, edgeT); field.group.add(sg);
  field.sign = sg;

  /* 선택 박스 — 잔디 위 0.095 (윗면 0.145) · polygonOffset */
  const selBox = new THREE.Group();
  const em = new THREE.MeshBasicMaterial({ color: 0xFF8163, transparent: true, opacity: 0.9, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 });
  [[0, -(SLOT / 2 - 0.3)], [0, SLOT / 2 - 0.3]].forEach(([x, z]) => {
    const m = new THREE.Mesh(new THREE.BoxGeometry(SLOT - 0.6, 0.05, 0.1), em);
    m.position.set(x, 0.13, z); selBox.add(m);
  });
  [[-(SLOT / 2 - 0.3), 0], [SLOT / 2 - 0.3, 0]].forEach(([x, z]) => {
    const m = new THREE.Mesh(new THREE.BoxGeometry(0.1, 0.05, SLOT - 0.6), em);
    m.position.set(x, 0.13, z); selBox.add(m);
  });
  selBox.visible = false;
  field.group.add(selBox);
  field.selBox = selBox;

  /* 배치 고스트 — 박스 바닥 0.10 (잔디 위 0.04) */
  const gh = new THREE.Group();
  const gm = new THREE.MeshStandardMaterial({ color: '#43CB9B', transparent: true, opacity: 0.3, depthWrite: false, roughness: 0.7 });
  const ghBox = new THREE.Mesh(new THREE.BoxGeometry(SLOT - 0.5, 2.4, SLOT - 0.5), gm);
  ghBox.position.y = 1.3; gh.add(ghBox);
  const ghEdge = new THREE.LineSegments(
    new THREE.EdgesGeometry(new THREE.BoxGeometry(SLOT - 0.5, 0.02, SLOT - 0.5)),
    new THREE.LineBasicMaterial({ color: 0x22A87B }));
  ghEdge.position.y = 0.16; gh.add(ghEdge);
  gh.visible = false;
  field.ghost = gh;
  field.ghostBox = ghBox;
  field.ghostMat = gm;
  field.group.add(gh);

  /* 저장된 건물 · 소품 복원 (v1 저장 데이터에는 props가 없어도 그대로 동작) */
  field.buildings.forEach((b) => { if (b.g) field.group.remove(b.g); });
  field.props.forEach((p) => { if (p.g) field.group.remove(p.g); });
  field.buildings = [];
  field.props = [];
  field.seq = 1;
  const saved = LS.get(KEY_FIELD, null);
  if (saved && Array.isArray(saved.buildings) && saved.buildings.length) {
    if (saved.badges) {
      BADGES.forEach((bg) => {
        const v = parseInt(saved.badges[bg.id], 10);
        field.badges[bg.id] = isNaN(v) ? 0 : clamp(v, 0, MAX_STEP);
      });
    }
    saved.buildings.forEach((row) => {
      if (!BLD[row.t]) return;
      createBuilding(row.t, row.f, row.x, row.z, row.rot, row.id);
    });
    (saved.props || []).forEach((row) => {
      if (!PROPS[row.t]) return;
      createProp(row.t, row.x, row.z, row.rot, row.id);
    });
    if (saved.city) {
      city.mode = saved.city.mode === 'sim' ? 'sim' : 'free';
      city.coins = typeof saved.city.coins === 'number' ? saved.city.coins : CITY_START_COINS;
      city.collectAt = typeof saved.city.collectAt === 'number' ? saved.city.collectAt : Date.now();
    }
  } else {
    createBuilding('house', 1, -SLOT, SLOT, 0);
    createBuilding('house', 2, -SLOT, 0, 0);
    if (typeUnlocked('cafe')) createBuilding('cafe', 1, SLOT, SLOT, 0);
  }

  refreshRoads();
  refreshLandmarks(true);
  applyFieldCam(true);
  syncFieldUI();
}

function makeFountain() {
  const g = new THREE.Group();
  const rim = cyl(2.2, 2.3, 0.34, '#E3D6C0', 40);
  rim.position.y = 0.17; g.add(rim);
  const water = cyl(2.0, 2.0, 0.12, new THREE.MeshStandardMaterial({
    color: new THREE.Color('#8FD6EA'), roughness: 0.12, metalness: 0.2,
    transparent: true, opacity: 0.92, emissive: new THREE.Color('#43AFCB'), emissiveIntensity: 0.2,
  }), 40);
  water.position.y = 0.3; g.add(water);
  const stem = cyl(0.22, 0.34, 1.1, '#E9DFCC', 20);
  stem.position.y = 0.85; g.add(stem);
  const bowl = cyl(0.85, 0.4, 0.24, '#EFE6D5', 28);
  bowl.position.y = 1.45; g.add(bowl);
  const topBall = sph(0.16, glowMat('#BFF1FF', 0.7), 14);
  topBall.position.y = 1.62; g.add(topBall);
  const drops = new THREE.Group();
  for (let i = 0; i < 10; i++) {
    const d = sph(0.05, glowMat('#CFEFFF', 0.8), 8);
    const a = i / 10 * Math.PI * 2;
    d.position.set(Math.cos(a) * 0.62, 1.62, Math.sin(a) * 0.62);
    d.userData.noShadow = true;
    drops.add(d);
    glowRegistry.push(d.material);
    tickRegistry.push({
      fn: (t) => { d.position.y = 1.62 - (Math.sin(t * 2 + i) * 0.5 + 0.5) * 0.9; },
    });
  }
  g.add(drops);
  shade(g);
  g.userData.lm = 'fountain';
  return g;
}

function makeWindmill() {
  const g = new THREE.Group();
  const base = cyl(1.5, 1.7, 0.4, '#E6DAC4', 30);
  base.position.y = 0.2; g.add(base);
  const tow = cyl(0.75, 1.25, 3.0, '#F6EFE3', 26);
  tow.position.y = 1.9; g.add(tow);
  const roof = new THREE.Mesh(new THREE.ConeGeometry(1.35, 1.1, 26), mat('#EE7B62'));
  roof.position.y = 3.85; g.add(roof);
  const hub = sph(0.2, PAL.navy, 12);
  hub.position.set(0, 3.0, 1.15); g.add(hub);
  const blades = new THREE.Group();
  blades.position.set(0, 3.0, 1.3);
  for (let i = 0; i < 4; i++) {
    const arm = rbox(0.22, 1.5, 0.08, 0.04, '#FFF8EC');
    arm.position.y = 0.85;
    const holder = new THREE.Group();
    holder.rotation.z = i * Math.PI / 2;
    holder.add(arm);
    blades.add(holder);
  }
  g.add(blades);
  const door = rbox(0.5, 0.9, 0.1, 0.05, PAL.wood2);
  door.position.set(0, 0.75, 1.16); g.add(door);
  shade(g);
  g.userData.lm = 'windmill';
  g.userData.tick = (t) => { blades.rotation.z = t * 0.5; };
  return g;
}

function makeLightTree() {
  const g = new THREE.Group();
  const base = cyl(1.1, 1.3, 0.3, '#E6DAC4', 26);
  base.position.y = 0.15; g.add(base);
  const trunk = cyl(0.16, 0.26, 1.8, '#8A5E3B', 12);
  trunk.position.y = 1.05; g.add(trunk);
  const glowCols = ['#FFCE5C', '#FF8A65', '#7CE3C1', '#8AB6F9', '#F3A9B8'];
  for (let i = 0; i < 26; i++) {
    const r = rnd(0.6, 1.35);
    const a = rnd(0, Math.PI * 2);
    const leaf = sph(rnd(0.14, 0.24), glowMat(glowCols[i % 5], rnd(0.7, 1.3)), 10);
    leaf.position.set(Math.cos(a) * r, 1.9 + rnd(-0.3, 1.5), Math.sin(a) * r);
    leaf.userData.noShadow = true;
    g.add(leaf);
    glowRegistry.push(leaf.material);
  }
  shade(g);
  g.userData.lm = 'lighttree';
  return g;
}

/* ── 필드 소품 빌더 (1칸 슬롯용 · 원점 = 칸 중심, 바닥면 y=0) ── */
function makePropCherry() {
  const g = new THREE.Group();
  const trunk = cyl(0.16, 0.24, 1.5, '#8A5E3B', 12); trunk.position.y = 0.75; g.add(trunk);
  const cols = ['#FFC2D4', '#FFB3C8', '#FFD6E2', '#FFE3EC'];
  for (let i = 0; i < 16; i++) {
    const b = sph(rnd(0.42, 0.6), cols[i % 4], 14);
    b.scale.set(1, 0.86, 1);
    const a = i * 2.399; const r = i === 0 ? 0 : rnd(0.3, 1.05);
    b.position.set(Math.cos(a) * r, 1.55 + rnd(0, 0.95), Math.sin(a) * r);
    g.add(b);
  }
  for (let i = 0; i < 12; i++) {
    const p = cyl(0.08, 0.08, 0.015, '#FFD6E2', 8);
    p.position.set(rnd(-1.5, 1.5), 0.03, rnd(-1.5, 1.5)); p.userData.noShadow = true; g.add(p);
  }
  return shade(g);
}

/* ── 도로 — 이웃 도로에 따라 직선·코너·T자·사거리로 이어진다 ── */
const ROAD_DIRS = { n: [0, -1], e: [1, 0], s: [0, 1], w: [-1, 0] };

function roadHasAt(x, z) {
  return field.props.some((p) => p.type === 'road' && Math.abs(p.x - x) < 0.1 && Math.abs(p.z - z) < 0.1);
}
function roadNb(x, z) {
  const at = (dx, dz) => roadHasAt(x + dx * SLOT, z + dz * SLOT);
  return { n: at(0, -1), e: at(1, 0), s: at(0, 1), w: at(-1, 0) };
}

function makePropRoad(nb) {
  const links = nb || { n: false, e: false, s: false, w: false };
  const g = new THREE.Group();
  const RW = 2.0;                       // 도로 폭 — 타일보다 좀게 잡아 도로처럼 보이게
  const L = SLOT / 2 + 0.02;            // 중심에서 이웃 타일 경계까지
  const top = 0.05;                     // 아스팔트 윗면 0.10
  const addStrip = (w, d, x, z, color) => {
    const m = rbox(w, 0.08, d, 0.02, color);
    m.position.set(x, top, z); g.add(m);
    return m;
  };
  const count = Object.keys(ROAD_DIRS).filter((k) => links[k]).length;
  if (!count) {
    /* 혼자 놓인 도로: 작은 도로 파편 */
    addStrip(RW, RW, 0, 0, '#717789');
    return shade(g);
  }
  /* 중심 조인트 + 연결된 방향으로만 도로 조각 */
  addStrip(RW, RW, 0, 0, '#717789');
  Object.keys(ROAD_DIRS).forEach((k) => {
    const [dx, dz] = ROAD_DIRS[k];
    if (!links[k]) return;
    addStrip(dx ? L : RW, dz ? L : RW, dx * (L / 2), dz * (L / 2), '#717789');
    /* 중앙선 점선 */
    for (let i = 0; i < 2; i++) {
      const t = 0.75 + i * 1.25;
      const dash = dx
        ? rbox(0.5, 0.02, 0.09, 0.01, '#FFF8EA')
        : rbox(0.09, 0.02, 0.5, 0.01, '#FFF8EA');
      dash.position.set(dx * t, 0.101, dz * t);
      dash.userData.noShadow = true; g.add(dash);
    }
    /* T자·사거리: 횡단보도 즐무니 */
    if (count >= 3) {
      for (let i = -1; i <= 1; i++) {
        const cw = dx
          ? rbox(0.2, 0.02, 0.3, 0.01, '#F2F4F8')
          : rbox(0.3, 0.02, 0.2, 0.01, '#F2F4F8');
        cw.position.set(
          dx * (L - 0.55) + (dx ? 0 : i * 0.6),
          0.102,
          dz * (L - 0.55) + (dx ? i * 0.6 : 0));
        cw.userData.noShadow = true; g.add(cw);
      }
    }
  });
  return shade(g);
}

/* ── 미니카 주행 (연결된 도로 위를 실제로 달린다) ── */
const traffic = { cars: [] };

function makeTrafficCar(color) {
  const car = new THREE.Group();
  const body = rbox(0.5, 0.2, 0.94, 0.09, color); body.position.y = 0.17; car.add(body);
  const cab = rbox(0.42, 0.15, 0.44, 0.07, '#EAF4FB', { roughness: 0.22, metalness: 0.1 });
  cab.position.set(0, 0.3, -0.05); car.add(cab);
  [[-0.26, 0.29], [0.26, 0.29], [-0.26, -0.29], [0.26, -0.29]].forEach(([x, z]) => {
    const w = cyl(0.09, 0.09, 0.07, '#33323B', 12);
    w.rotation.z = Math.PI / 2; w.position.set(x, 0.08, z); car.add(w);
  });
  [-0.15, 0.15].forEach((x) => {
    const hl = sph(0.045, glowMat('#FFF0B8', 1.1), 8);
    hl.position.set(x, 0.18, 0.47); hl.userData.noShadow = true; car.add(hl);
    glowRegistry.push(hl.material);
  });
  shade(car);
  return car;
}

function pickNextTile(car) {
  const to = car.to, from = car.from;
  const nb = roadNb(to.x, to.z);
  const opts = [];
  Object.keys(ROAD_DIRS).forEach((k) => {
    if (!nb[k]) return;
    const [dx, dz] = ROAD_DIRS[k];
    const nx = to.x + dx * SLOT, nz = to.z + dz * SLOT;
    if (Math.abs(nx - from.x) < 0.1 && Math.abs(nz - from.z) < 0.1) return;  // 바로 되돌아가기 제외
    opts.push({ x: nx, z: nz, dx, dz, straight: (dx === car.dx && dz === car.dz) });
  });
  let pick;
  if (opts.length) {
    const straight = opts.filter((o) => o.straight);
    pick = (straight.length && Math.random() < 0.7) ? straight[0] : opts[Math.floor(Math.random() * opts.length)];
  } else {
    pick = { x: from.x, z: from.z, dx: -car.dx, dz: -car.dz };   // 막다른 길: 되돌아간다
  }
  car.from = { x: to.x, z: to.z };
  car.to = { x: pick.x, z: pick.z };
  car.dx = pick.dx; car.dz = pick.dz;
}

function buildTraffic() {
  traffic.cars.forEach((c) => { field.group.remove(c.g); disposeObj(c.g); });
  traffic.cars = [];
  const tiles = field.props.filter((p) => p.type === 'road');
  if (!tiles.length) return;
  const colors = ['#FF8163', '#6FB6F5', '#FFCE5C'];
  const n = Math.min(3, tiles.length);
  for (let i = 0; i < n; i++) {
    const t = tiles[Math.floor(i * tiles.length / n)];
    const g = makeTrafficCar(colors[i % colors.length]);
    const car = { g, from: { x: t.x, z: t.z }, to: { x: t.x, z: t.z }, u: 0, dx: 0, dz: 1, speed: 2.5 + i * 0.4 };
    pickNextTile(car);
    car.u = 0;
    g.position.set(t.x, GRASS_Y + 0.11, t.z);
    field.group.add(g);
    traffic.cars.push(car);
  }
}

function tickTraffic(dt) {
  traffic.cars.forEach((c) => {
    const len = Math.hypot(c.to.x - c.from.x, c.to.z - c.from.z) || SLOT;
    c.u += (c.speed * dt) / len;
    let guard = 0;
    while (c.u >= 1 && guard++ < 4) { c.u -= 1; pickNextTile(c); }
    const x = lerp(c.from.x, c.to.x, c.u), z = lerp(c.from.z, c.to.z, c.u);
    const dirx = (c.to.x - c.from.x) / len, dirz = (c.to.z - c.from.z) / len;
    /* 오른쪽 차선으로 살짝 비켜서 주행 */
    c.g.position.set(x + dirz * 0.38, GRASS_Y + 0.11, z - dirx * 0.38);
    const want = Math.atan2(dirx, dirz);
    let diff = want - c.g.rotation.y;
    while (diff > Math.PI) diff -= Math.PI * 2;
    while (diff < -Math.PI) diff += Math.PI * 2;
    c.g.rotation.y += diff * Math.min(1, dt * 9);
  });
}

/* 도로 배치가 바뀌면 모든 도로 타일·차량을 다시 만든다 */
function refreshRoads() {
  field.props.forEach((p) => {
    if (p.type !== 'road') return;
    while (p.g.children.length) {
      const c = p.g.children.pop();
      disposeObj(c);
    }
    p.g.add(makePropRoad(roadNb(p.x, p.z)));
  });
  buildTraffic();
}


function makePropCar() {
  const g = new THREE.Group();
  const bay = rbox(SLOT - 0.5, 0.07, SLOT - 0.5, 0.03, '#D9DEE6');
  bay.position.y = 0.035; g.add(bay);                        // 윗면 0.07
  [-1, 1].forEach((s) => {
    const line = rbox(0.1, 0.02, SLOT - 1.4, 0.01, '#FFF8EA');
    line.position.set(s * (SLOT / 2 - 0.95), 0.10, 0); line.userData.noShadow = true; g.add(line);
  });
  const car = new THREE.Group();
  const body = rbox(1.25, 0.42, 2.25, 0.16, '#FF8163');
  body.position.y = 0.38; car.add(body);
  const cab = rbox(1.08, 0.4, 1.15, 0.16, '#FFA58C');
  cab.position.set(0, 0.72, -0.12); car.add(cab);
  const glass = rbox(1.12, 0.24, 1.02, 0.1, '#BFE3F7', { roughness: 0.25, metalness: 0.1 });
  glass.position.set(0, 0.74, -0.12); car.add(glass);
  [[-0.62, 0.72], [0.62, 0.72], [-0.62, -0.72], [0.62, -0.72]].forEach(([x, z]) => {
    const w = cyl(0.24, 0.24, 0.18, '#3B3B44', 18);
    w.rotation.z = Math.PI / 2; w.position.set(x, 0.24, z); car.add(w);
    const hub = cyl(0.1, 0.1, 0.2, '#E9E4DA', 12);
    hub.rotation.z = Math.PI / 2; hub.position.set(x, 0.24, z); car.add(hub);
  });
  [-0.36, 0.36].forEach((x) => {
    const hl = sph(0.09, glowMat('#FFF0B8', 1.2), 10);
    hl.position.set(x, 0.4, 1.1); hl.userData.noShadow = true; car.add(hl);
    glowRegistry.push(hl.material);
    const tl = sph(0.07, '#E0554A', 10);
    tl.position.set(x, 0.42, -1.1); tl.userData.noShadow = true; car.add(tl);
  });
  shade(car); put(g, car, 0, 0.07, 0.05, 0);
  return g;
}

function makePropBench() {
  const g = new THREE.Group();
  const seat = rbox(2.2, 0.1, 0.5, 0.04, PAL.wood); seat.position.set(-0.5, 0.42, 0); g.add(seat);
  const bk = rbox(2.2, 0.42, 0.09, 0.04, PAL.wood2); bk.position.set(-0.5, 0.68, -0.22); g.add(bk);
  [-1.35, 0.35].forEach((x) => {
    const leg = rbox(0.1, 0.42, 0.46, 0.03, PAL.wood3); leg.position.set(x, 0.21, 0); g.add(leg);
  });
  /* 가로등 */
  const base = cyl(0.2, 0.24, 0.12, PAL.navy, 16); base.position.set(1.55, 0.06, 0); g.add(base);
  const pole = cyl(0.055, 0.07, 2.2, PAL.navy, 12); pole.position.set(1.55, 1.2, 0); g.add(pole);
  const head = sph(0.22, glowMat('#FFE0A0', 1.1), 14); head.position.set(1.55, 2.42, 0); head.userData.noShadow = true; g.add(head);
  glowRegistry.push(head.material);
  const cap = cyl(0.12, 0.24, 0.14, PAL.navy, 12); cap.position.set(1.55, 2.6, 0); g.add(cap);
  /* 작은 화분 */
  const pot = cyl(0.16, 0.12, 0.22, PAL.terracotta, 14); pot.position.set(0.8, 0.11, 1.6); g.add(pot);
  const bush = sph(0.2, PAL.moss, 12); bush.scale.set(1, 0.9, 1); bush.position.set(0.8, 0.36, 1.6); g.add(bush);
  return shade(g);
}

function makePropGarden() {
  const g = new THREE.Group();
  const soil = rbox(SLOT - 1.0, 0.26, SLOT - 1.0, 0.18, '#D9B88F');
  soil.position.y = 0.13; g.add(soil);
  const dirt = rbox(SLOT - 1.25, 0.08, SLOT - 1.25, 0.16, '#7A5A44');
  dirt.position.y = 0.28; g.add(dirt);
  const cols = ['#FF8A65', '#FFCE5C', '#F3A9B8', '#B49BDC', '#FF8163', '#FFF3DC'];
  for (let i = 0; i < 14; i++) {
    const fx = -1.8 + (i % 5) * 0.9 + ((i / 5 | 0) % 2) * 0.3;
    const fz = -1.15 + Math.floor(i / 5) * 1.15;
    if (Math.abs(fx) > 2.1 || Math.abs(fz) > 2.1) continue;
    const st = cyl(0.03, 0.035, 0.42, PAL.moss2, 6); st.position.set(fx, 0.5, fz); g.add(st);
    const leaf = sph(0.12, PAL.moss, 10); leaf.scale.set(1.4, 0.4, 0.7); leaf.position.set(fx + 0.1, 0.42, fz); g.add(leaf);
    const fl = sph(0.12, cols[i % 6], 12); fl.scale.set(1, 0.9, 1); fl.position.set(fx, 0.78, fz); fl.userData.noShadow = true; g.add(fl);
  }
  return shade(g);
}

function refreshLandmarks(instant) {
  LANDMARKS.forEach((lm) => {
    const obj = field[lm.id];
    if (!obj) return;
    const on = landmarkOn(lm);
    if (on) {
      if (!obj.visible) {
        obj.visible = true;
        obj.scale.setScalar(0.1);
        tween(obj.scale, { x: 1, y: 1, z: 1 }, 800, 'outBack');
      }
    } else {
      obj.visible = false;
    }
  });
  field.plots.forEach((p, i) => { p.visible = !landmarkOn(LANDMARKS[i]); });
  field.group.children.forEach((o) => {
    if (o.userData && o.userData.lm) o.visible = landmarkOn(LANDMARKS.find((l) => l.id === o.userData.lm));
  });
}

function createBuilding(type, floors, x, z, rot, id) {
  const spec = BLD[type];
  if (!spec) return null;
  const b = {
    kind: 'bld',
    id: id || ('b' + (field.seq++)),
    type,
    floors: clamp(floors || 1, 1, spec.max),
    x: snapSlot(x), z: snapSlot(z),
    rot: rot || 0,
    g: null,
    dropAt: -1,
  };
  b.g = new THREE.Group();
  b.g.position.set(b.x, 0, b.z);
  b.g.rotation.y = b.rot;
  b.g.userData.buildingRef = b;
  field.group.add(b.g);
  rebuildBuildingGroup(b, null);
  field.buildings.push(b);
  refreshSign();
  syncFieldUI();
  return b;
}

/* 1칸 소품 배치 (건물과 같은 슬롯 규칙을 따른다) */
function createProp(type, x, z, rot, id) {
  const spec = PROPS[type];
  if (!spec) return null;
  const p = {
    kind: 'prop',
    id: id || ('p' + (field.seq++)),
    type,
    x: snapSlot(x), z: snapSlot(z),
    rot: rot || 0,
    g: null,
  };
  const g = new THREE.Group();
  g.position.set(p.x, GRASS_Y, p.z);
  g.rotation.y = p.rot;
  g.userData.propRef = p;
  const builder = PROP_BUILD[type];
  if (type === 'road') {
    /* 도로는 이웃과의 연결을 보고 타일을 다시 그린다 */
    p.g = g;
    field.group.add(g);
    field.props.push(p);
    refreshRoads();
    syncCityHud();
    syncFieldUI();
    return p;
  }
  if (builder) g.add(builder());
  p.g = g;
  field.group.add(g);
  field.props.push(p);
  syncCityHud();
  syncFieldUI();
  return p;
}

function rebuildBuildingGroup(b, dropFloorIndex) {
  const spec = BLD[b.type];
  const old = b.g;
  const ng = new THREE.Group();
  ng.position.copy(old.position);
  ng.rotation.copy(old.rotation);
  ng.userData.buildingRef = b;

  const plinth = rbox(SLOT - 0.45, 0.26, SLOT - 0.45, 0.1, spec.plinth);
  plinth.position.y = 0.13; ng.add(plinth);
  const plinthEdge = rbox(SLOT - 0.25, 0.08, SLOT - 0.25, 0.05, '#D9CBB2');
  plinthEdge.position.y = 0.06; ng.add(plinthEdge);   // 윗면 0.10 — 잔디(0.06) 위 0.04

  const floorsG = new THREE.Group();
  floorsG.position.y = 0.26;
  for (let i = 0; i < b.floors; i++) {
    const kind = floorKind(spec, i, b.floors);
    /* 6층 이상으로 높아지면 4층부터는 가구를 덜어 무게를 줄인다 (구조·창문은 그대로) */
    const simple = b.floors > 5 && i >= 3 && kind !== 'pent';
    const mod = makeFloorModule(kind, i + 1, spec, simple ? { simple: true } : null);
    mod.position.y = i * FLOOR_H;
    if (dropFloorIndex === i) mod.position.y = i * FLOOR_H + 9;
    floorsG.add(mod);
  }
  ng.add(floorsG);

  /* 옥상 테두리(파라펫) — 위에서 실내가 보이도록 얇게 */
  const topY = 0.26 + b.floors * FLOOR_H;
  [[0, -(FD / 2 + 0.06), FW + 0.34, 0.13], [0, FD / 2 + 0.06, FW + 0.34, 0.13],
   [-(FW / 2 + 0.06), 0, 0.13, FD + 0.34], [FW / 2 + 0.06, 0, 0.13, FD + 0.34]]
    .forEach(([x, z, w, d]) => {
      const soft = new THREE.Color(spec.accent).lerp(new THREE.Color('#FFFFFF'), 0.18);
      const m = rbox(w, 0.13, d, 0.04, soft);
      m.position.set(x, topY - 0.03, z); ng.add(m);
    });

  field.group.remove(old);
  disposeObj(old);
  field.group.add(ng);
  b.g = ng;

  if (dropFloorIndex !== null && dropFloorIndex >= 0) {
    const mod = floorsG.children[dropFloorIndex];
    if (mod) {
      tween(mod.position, { y: dropFloorIndex * FLOOR_H }, 780, 'outBack');
    }
  }
}

function snapSlot(v) {
  const s = Math.round(v / SLOT) * SLOT;
  return clamp(s, -SLOT * SLOT_MAX, SLOT * SLOT_MAX);
}
function slotKey(x, z) {
  return Math.round(x / SLOT) + ',' + Math.round(z / SLOT);
}
function isReservedSlot(x, z) {
  return LANDMARKS.some((lm) => Math.abs(lm.x - x) < 0.1 && Math.abs(lm.z - z) < 0.1);
}
function buildingAtSlot(x, z, ignore) {
  return field.buildings.find((b) => b !== ignore && Math.abs(b.x - x) < 0.1 && Math.abs(b.z - z) < 0.1);
}
function propAtSlot(x, z, ignore) {
  return field.props.find((p) => p !== ignore && Math.abs(p.x - x) < 0.1 && Math.abs(p.z - z) < 0.1);
}
function itemAtSlot(x, z, ignore) {
  return buildingAtSlot(x, z, ignore) || propAtSlot(x, z, ignore) || null;
}
function canPlace(x, z, ignore) {
  if (Math.abs(x) > SLOT * SLOT_MAX + 0.01 || Math.abs(z) > SLOT * SLOT_MAX + 0.01) return false;
  if (isReservedSlot(x, z)) return false;
  return !itemAtSlot(x, z, ignore);
}

function selectBuildingServer(b) {
  field.selected = b;
  if (!b) {
    field.selBox.visible = false;
    updateFieldSelbar();
    $('stageChip').textContent = '내 필드맵';
    return;
  }
  field.selBox.visible = true;
  field.selBox.position.set(b.x, 0, b.z);
  if (b.kind === 'prop') {
    const sp = PROPS[b.type];
    window.__clayDiag.sel = { kind: 'prop', type: b.type, id: b.id };
    $('stageChip').textContent = sp.emoji + ' ' + sp.name + ' · 소품';
  } else {
    window.__clayDiag.sel = { kind: 'bld', type: b.type, floors: b.floors, max: BLD[b.type] ? BLD[b.type].max : null, id: b.id };
    $('stageChip').textContent = BLD[b.type].emoji + ' ' + BLD[b.type].name + ' · ' + b.floors + '층';
  }
  updateFieldSelbar();
}

function updateFieldSelbar() {
  const bar = $('selbar');
  const b = field.selected;
  const show = !!(b && !field.pending && !field.pendingProp);
  bar.hidden = !show;
  if (!show) return;
  const isProp = b.kind === 'prop';
  $('selName').textContent = isProp ? PROPS[b.type].name : BLD[b.type].name;
  Array.from(bar.querySelectorAll('button[data-act]')).forEach((btn) => {
    const act = btn.dataset.act;
    btn.hidden = (act === 'dup') || (isProp && (act === 'down' || act === 'up' || act === 'enter'));
    if (isProp) { btn.disabled = false; return; }
    if (act === 'down') btn.disabled = b.floors <= 1;
    else if (act === 'up') btn.disabled = b.floors >= BLD[b.type].max;
    else btn.disabled = false;
  });
}

function changeBuildingFloors(b, dir) {
  if (!b || b.kind === 'prop') return;
  const spec = BLD[b.type];
  const next = clamp(b.floors + dir, 1, spec.max);
  if (next === b.floors) {
    toast(next >= spec.max ? (spec.name + '는 최대 ' + spec.max + '층이에요') : '더 줄일 수 없어요');
    return;
  }
  if (dir > 0 && !spendCoins(Math.round((CITY_COST[b.type] || 600) * 0.15))) return;
  b.floors = next;
  rebuildBuildingGroup(b, dir > 0 ? next - 1 : null);
  selectBuildingServer(b);
  saveField();
  refreshSign();
  if (dir > 0) {
    toast(spec.name + ' ' + next + '층 ' + topKindLabel(spec, next) + ' 완성!' + (next >= spec.max ? ' 🏙️ 최고층!' : ''));
    burst(b.x, b.z, spec.accent);
    field.popAt = Date.now() + 1200;
  } else {
    toast(spec.name + ' ' + next + '층으로 줄였어요');
  }
  refitIfNeeded();
}

/* 새 층이 화면 밖으로 나갈 만큼 높아졌을 때만 시점을 다시 잡는다 */
function refitIfNeeded() {
  if (mode !== 'field' || !camera) return;
  let topB = null, topY = 0;
  field.buildings.forEach((b) => {
    const y = 0.26 + b.floors * FLOOR_H;
    if (y > topY) { topY = y; topB = b; }
  });
  if (!topB) return;
  const v = new THREE.Vector3(topB.x, topY, topB.z).project(camera);
  if (!(Math.abs(v.x) > 0.9 || v.y > 0.82 || v.y < -1.1 || v.z > 1)) return;
  const h = fieldHome();
  setCamera(h.pos, h.target, h.fov, false);
}

function rotateBuilding(b, dir) {
  b.rot += dir * Math.PI / 2;
  tween(b.g.rotation, { y: b.rot }, 280, 'outCubic');
  saveField();
}

function removeBuilding(b) {
  if (!b) return;
  field.group.remove(b.g);
  disposeObj(b.g);
  if (b.kind === 'prop') {
    const i = field.props.indexOf(b);
    if (i >= 0) field.props.splice(i, 1);
    if (field.selected === b) selectBuildingServer(null);
    if (b.type === 'road') refreshRoads();
    saveField();
    syncFieldUI();
    toast(PROPS[b.type].name + ' 소품을 치웠어요');
    return;
  }
  const i = field.buildings.indexOf(b);
  if (i >= 0) field.buildings.splice(i, 1);
  if (field.selected === b) selectBuildingServer(null);
  saveField();
  refreshSign();
  syncFieldUI();
  toast(BLD[b.type].name + '을(를) 땅에서 치웠어요');
}

function burst(x, z, color) {
  const geo = new THREE.BoxGeometry(0.11, 0.11, 0.11);
  const cols = [color || '#FFD166', '#FFD166', '#FF8A65', '#7CE3C1', '#8AB6F9'];
  for (let i = 0; i < 14; i++) {
    const m = new THREE.Mesh(geo, mat(cols[i % 5], { emissive: new THREE.Color(cols[i % 5]), emissiveIntensity: 0.55 }));
    m.position.set(x + rnd(-1.4, 1.4), rnd(0.6, 2.6), z + rnd(-1.4, 1.4));
    m.userData.v = new THREE.Vector3(rnd(-1.6, 1.6), rnd(2.6, 5.0), rnd(-1.6, 1.6));
    m.userData.life = 1.4;
    field.group.add(m);
    field.bursts = field.bursts || [];
    field.bursts.push(m);
  }
}

function refreshSign() {
  if (!field.signTex) return;
  const total = field.buildings.reduce((s, b) => s + b.floors, 0);
  const text = '건물 ' + field.buildings.length + '채 · ' + total + '층';
  if (field.signData === text) return;
  field.signData = text;
  const c = field.signTex.image;
  const x = c.getContext('2d');
  const w = c.width, h = c.height;
  x.clearRect(0, 0, w, h);
  x.fillStyle = '#2C2A33'; x.fillRect(0, 0, w, h);
  x.fillStyle = '#FFF6E6';
  x.textAlign = 'center'; x.textBaseline = 'middle';
  x.font = '800 52px "Apple SD Gothic Neo","Pretendard","Noto Sans KR",sans-serif';
  x.fillText('MY FIELD', w / 2, 54);
  x.font = '700 30px "Apple SD Gothic Neo","Pretendard","Noto Sans KR",sans-serif';
  x.fillStyle = '#FFCE5C';
  x.fillText(text, w / 2, 116);
  field.signTex.needsUpdate = true;
}

/* ── 필드 저장 ── */
function saveField() {
  LS.set(KEY_FIELD, {
    v: 2,
    badges: field.badges,
    buildings: field.buildings.map((b) => ({
      id: b.id, t: b.type, f: b.floors, x: b.x, z: b.z, rot: +b.rot.toFixed(3),
    })),
    props: field.props.map((p) => ({
      id: p.id, t: p.type, x: p.x, z: p.z, rot: +p.rot.toFixed(3),
    })),
    city: { mode: city.mode, coins: Math.round(city.coins), collectAt: city.collectAt },
  });
  syncFieldUI();
}

/* ── 필드 UI ── */
function syncFieldUI() {
  const total = field.buildings.reduce((s, b) => s + b.floors, 0);
  $('fieldStat').textContent = field.buildings.length + '채 · ' + total + '층' + (field.props.length ? ' · 소품 ' + field.props.length : '');
  $('statB').textContent = field.buildings.length;
  $('statF').textContent = total;
  if ($('statP')) $('statP').textContent = badgePoints();

  if (OWNER) {
    const p = badgePoints();
    const maxP = BADGES.length * MAX_STEP;
    const pct = Math.round((p / maxP) * 100);
    $('growthBar').style.width = pct + '%';
    $('growthPct').textContent = pct + '%';
    const nextBld = BLD_UI.map((id) => BLD[id]).find((s) => badgePoints() < s.unlock);
    const nextLm = LANDMARKS.find((l) => !landmarkOn(l));
    $('growthNote').innerHTML = (nextBld || nextLm)
      ? '배지 <b>' + p + '점</b>' +
        (nextBld ? ' · <b>' + nextBld.name + '</b>까지 ' + (nextBld.unlock - p) + '점' : '') +
        (nextLm ? ' · <b>' + nextLm.name + '</b>까지 ' + (nextLm.unlock - p) + '점' : '')
      : '배지 <b>' + p + '점</b> — 모든 해금을 완료했어요!';

    if (!field.badgeBuilt) {
      const box = $('badges');
      BADGES.forEach((bd) => {
        const row = document.createElement('div');
        row.className = 'bdg';
        row.dataset.id = bd.id;
        row.innerHTML = '<span class="em">' + bd.emoji + '</span><span class="nm">' + bd.name + '</span>' +
          '<span class="pips"></span><span class="stp"><button type="button" data-b="-1" aria-label="줄이기">−</button>' +
          '<button type="button" data-b="1" aria-label="늘리기">+</button></span>';
        for (let i = 0; i < MAX_STEP; i++) row.querySelector('.pips').appendChild(document.createElement('i'));
        box.appendChild(row);
      });
      field.badgeBuilt = true;
    }
    Array.from($('badges').children).forEach((row) => {
      const v = field.badges[row.dataset.id] || 0;
      Array.from(row.querySelectorAll('.pips i')).forEach((pip, i) => pip.classList.toggle('f', i < v));
      row.querySelector('[data-b="-1"]').disabled = v <= 0;
      row.querySelector('[data-b="1"]').disabled = v >= MAX_STEP;
    });

    const list = $('unlockList');
    const items = BLD_UI.map((id) => {
      const s = BLD[id];
      return { emoji: s.emoji, name: s.name, desc: s.desc, need: s.unlock, on: typeUnlocked(id) };
    }).concat(LANDMARKS.map((l) => ({ emoji: l.emoji, name: l.name, desc: '보너스 랜드마크', need: l.unlock, on: landmarkOn(l) })));
    list.innerHTML = items.map((it) =>
      '<div class="unlock' + (it.on ? '' : ' locked') + '">' +
      '<span class="ue">' + it.emoji + '</span>' +
      '<span><b>' + it.name + '</b><span>' + it.desc + '</span></span>' +
      '<span class="st">' + (it.on ? '해금' : it.need + '점') + '</span></div>').join('');
    const onCount = items.filter((i) => i.on).length;
    $('unlockPct').textContent = onCount + ' / ' + items.length;
  }

  $('btnAutoRotate').setAttribute('aria-pressed', field.autoRotate ? 'true' : 'false');
  $('btnAutoRotate').textContent = field.autoRotate ? '⏸ 자동 회전' : '🔄 자동 회전';

  buildFieldDock();
  syncCityHud();
  window.__clayDiag.state = {
    mode, buildings: field.buildings.length, props: field.props.length, floors: total, badges: badgePoints(),
    owner: OWNER, city: cityStats(), coins: city.mode === 'sim' ? Math.round(city.coins) : null, economy: city.mode,
    cars: traffic.cars.length,
    items: room.items.length, light: room.light, raw: Object.assign({}, field.badges),
  };
}

function buildOwnerPanel() {
  if (!OWNER) return;
  const anchor = $('ownerCards');
  if (!anchor) return;
  const wrap = document.createElement('div');
  wrap.style.display = 'flex';
  wrap.style.flexDirection = 'column';
  wrap.style.gap = '10px';
  wrap.innerHTML =
    '<div class="card">' +
      '<div class="card-h"><h2>부업 파이프라인</h2><span class="muted" id="growthPct">0%</span></div>' +
      '<div class="bar"><i id="growthBar"></i></div>' +
      '<p class="note" id="growthNote">배지를 올리면 새 건물과 랜드마크가 열려요.</p>' +
      '<div class="badges" id="badges"></div>' +
    '</div>' +
    '<div class="card">' +
      '<div class="card-h"><h2>해금</h2><span class="muted" id="unlockPct">0 / 11</span></div>' +
      '<div class="unlocks" id="unlockList"></div>' +
    '</div>';
  anchor.parentNode.insertBefore(wrap, anchor);
  anchor.remove();
  /* '내 도시' 카드에 배지 점수 통계를 되살린다 */
  const grid = $('statGrid');
  if (grid) {
    grid.style.gridTemplateColumns = 'repeat(3,1fr)';
    const d = document.createElement('div');
    d.innerHTML = '<b id="statP">0</b><span>배지 점수</span>';
    grid.appendChild(d);
  }
}

function buildFieldDock() {
  if (mode !== 'field') return;
  const box = $('catalog');
  if (box.dataset.kind === 'field') { /* 갱신만 */ } else {
    box.dataset.kind = 'field';
    box.innerHTML = '';
    BLD_UI.forEach((id) => {
      const s = BLD[id];
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'cat-btn';
      btn.dataset.type = id;
      btn.innerHTML = '<span class="thumb">' + s.emoji + '</span><span class="nm">' + s.name + '</span>' +
        '<span class="re" data-re>' + s.unlock + '점</span>';
      btn.addEventListener('click', () => setPendingBld(id));
      box.appendChild(btn);
    });
    const sep = document.createElement('span');
    sep.className = 'dock-sep';
    sep.textContent = '소품';
    box.appendChild(sep);
    PROP_ORDER.forEach((id) => {
      const s = PROPS[id];
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'cat-btn prop';
      btn.dataset.prop = id;
      btn.innerHTML = '<span class="thumb">' + s.emoji + '</span><span class="nm">' + s.name + '</span>' +
        '<span class="re">무료</span>';
      btn.addEventListener('click', () => setPendingProp(id));
      box.appendChild(btn);
    });
  }
  Array.from(box.children).forEach((btn) => {
    if (btn.dataset.prop) {
      btn.classList.toggle('on', field.pendingProp === btn.dataset.prop);
      const rr = btn.querySelector('.re');
      if (rr) rr.textContent = city.mode === 'sim' ? fmtN(PROP_COST[btn.dataset.prop] || 0) + '🪙' : '무료';
      return;
    }
    const id = btn.dataset.type;
    if (!id || !BLD[id]) return;
    const on = typeUnlocked(id);
    btn.classList.toggle('locked', OWNER && !on);
    btn.classList.toggle('on', field.pending === id);
    const re = btn.querySelector('[data-re]');
    if (re) {
      if (OWNER) re.textContent = on ? '해금' : BLD[id].unlock + '점';
      else re.textContent = city.mode === 'sim' ? fmtN(CITY_COST[id]) + '🪙' : '무료';
    }
  });
}

function setPendingBld(id) {
  if (!typeUnlocked(id)) {
    toast(BLD[id].name + '는 배지 ' + BLD[id].unlock + '점부터 지을 수 있어요');
    return;
  }
  if (field.pending === id) { cancelPendingField(); return; }
  field.pendingProp = null;
  field.pending = id;
  showPlaceHint(BLD[id].emoji, BLD[id].name);
  ensureFieldGhost();
  syncFieldUI();
}

/* 소품은 해금 없이 항상 배치 가능 */
function setPendingProp(id) {
  if (!PROPS[id]) return;
  if (field.pendingProp === id) { cancelPendingField(); return; }
  field.pending = null;
  field.pendingProp = id;
  showPlaceHint(PROPS[id].emoji, PROPS[id].name);
  ensureFieldGhost();
  syncFieldUI();
}

function showPlaceHint(emoji, name) {
  selectBuildingServer(null);
  const hint = $('placeHint');
  hint.hidden = false;
  hint.innerHTML = emoji + ' ' + name + ' — 초록 칸을 눌러 놓으세요 · <b>Esc</b> 취소' +
    '<button id="cancelPlace" style="margin-left:8px;border:0;background:#FF8163;color:#fff;border-radius:999px;padding:3px 9px;font-size:11px;font-weight:800;cursor:pointer">취소</button>';
  const cb = $('cancelPlace');
  if (cb) cb.onclick = (e) => { e.stopPropagation(); cancelPendingField(); };
}

function cancelPendingField() {
  field.pending = null;
  field.pendingProp = null;
  if (field.ghost) field.ghost.visible = false;
  $('placeHint').hidden = true;
  Array.from($('catalog').children).forEach((b) => b.classList.remove('on'));
  updateFieldSelbar();
}

function ensureFieldGhost() {
  if (!field.ghost) return;
  const isProp = !!field.pendingProp;
  field.ghost.visible = !!(field.pending || field.pendingProp);
  if (field.ghostBox) {
    /* 소품은 건물보다 낮은 슬래브로 보여 준다 (윗면 0.14~0.86) */
    field.ghostBox.scale.y = isProp ? 0.3 : 1;
    field.ghostBox.position.y = isProp ? 0.5 : 1.3;
  }
}

function fieldPointerNDC(ev) {
  const r = canvas.getBoundingClientRect();
  pointer.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
}

function fieldSlotFromEvent(ev) {
  fieldPointerNDC(ev);
  raycaster.setFromCamera(pointer, camera);
  const planeY = new THREE.Plane(new THREE.Vector3(0, 1, 0), -0.08);
  const hit = new THREE.Vector3();
  const ok = raycaster.ray.intersectPlane(planeY, hit);
  if (!ok) return null;
  return { x: snapSlot(hit.x), z: snapSlot(hit.z) };
}

function pickBuildingAt(ev) {
  fieldPointerNDC(ev);
  raycaster.setFromCamera(pointer, camera);
  const objs = field.buildings.map((b) => b.g).concat(field.props.map((p) => p.g));
  const hits = raycaster.intersectObjects(objs, true);
  if (!hits.length) return null;
  let o = hits[0].object;
  while (o && !o.userData.buildingRef && !o.userData.propRef) o = o.parent;
  return o ? (o.userData.buildingRef || o.userData.propRef) : null;
}

function moveFieldGhost(ev) {
  if (!field.pending && !field.pendingProp) return;
  const slot = fieldSlotFromEvent(ev);
  if (!slot) { field.ghost.visible = false; return; }
  const ok = canPlace(slot.x, slot.z);
  field.ghostOk = ok;
  field.ghost.position.set(slot.x, 0, slot.z);
  field.ghost.visible = true;
  field.ghostMat.color.set(ok ? '#43CB9B' : '#E0554A');
  field.ghostMat.opacity = ok ? 0.3 : 0.22;
}

function placeBuildingAt(ev) {
  if (!field.pending && !field.pendingProp) return;
  const slot = fieldSlotFromEvent(ev);
  if (!slot) { toast('필드 안쪽을 눌러 주세요'); return; }
  if (!canPlace(slot.x, slot.z)) {
    toast(isReservedSlot(slot.x, slot.z) ? '랜드마크 자리예요' : '이미 건물·소품이 있는 칸이에요');
    return;
  }
  if (field.pendingProp) {
    const ptype = field.pendingProp;
    if (!spendCoins(PROP_COST[ptype] || 0)) return;
    const p = createProp(ptype, slot.x, slot.z, 0);
    burst(slot.x, slot.z, '#FFB7CC');
    toast(PROPS[ptype].name + ' 소품을 놓았어요 · R 회전 · Del 삭제');
    cancelPendingField();
    selectBuildingServer(p);
    saveField();
    return;
  }
  const type = field.pending;
  if (!spendCoins(CITY_COST[type] || 0)) return;
  const b = createBuilding(type, 1, slot.x, slot.z, 0);
  burst(slot.x, slot.z, BLD[type].accent);
  toast(BLD[type].name + '을(를) 세웠어요 · + 로 층을 올려 보세요');
  cancelPendingField();
  selectBuildingServer(b);
  saveField();
  syncCityHud();
}

/* 필드 포인터 */
function bindFieldPointer() {
  stageEl.addEventListener('pointerdown', (ev) => {
    if (mode !== 'field' || ev.button > 0) return;
    if (ev.target !== canvas) return;
    field.drag = { x: ev.clientX, y: ev.clientY, moved: false, b: null };
    if (field.pending || field.pendingProp) return;
    const b = pickBuildingAt(ev);
    if (b) {
      selectBuildingServer(b);
      field.drag.b = b;
      controls.enabled = false;
    }
  });

  stageEl.addEventListener('pointermove', (ev) => {
    if (mode !== 'field') return;
    if (field.pending || field.pendingProp) moveFieldGhost(ev);
    const d = field.drag;
    if (!d) return;
    if (Math.hypot(ev.clientX - d.x, ev.clientY - d.y) > 6) d.moved = true;
    if (d.b && d.moved) {
      const slot = fieldSlotFromEvent(ev);
      if (slot && canPlace(slot.x, slot.z, d.b)) {
        d.b.x = slot.x; d.b.z = slot.z;
        d.b.g.position.set(slot.x, d.b.g.position.y, slot.z);
        selectBuildingServer(d.b);
      }
    }
  });

  const endDrag = (ev) => {
    if (mode !== 'field') { field.drag = null; return; }
    controls.enabled = true;
    const d = field.drag;
    field.drag = null;
    if (!d) return;
    const dist = Math.hypot(ev.clientX - d.x, ev.clientY - d.y);
    if (dist < 7) {
      if (field.pending || field.pendingProp) placeBuildingAt(ev);
      else if (!d.b) selectBuildingServer(null);
    } else if (d.b && d.moved) {
      if (d.b.kind === 'prop' && d.b.type === 'road') refreshRoads();
      saveField();
      refreshSign();
    }
  };
  stageEl.addEventListener('pointerup', endDrag);
  stageEl.addEventListener('pointercancel', () => { controls.enabled = true; field.drag = null; });
  window.addEventListener('keydown', (ev) => {
    if (mode !== 'field') return;
    if (ev.key === 'Escape') { cancelPendingField(); selectBuildingServer(null); }
    const b = field.selected;
    if (!b) return;
    if (ev.key === '+' || ev.key === '=') changeBuildingFloors(b, 1);
    if (ev.key === '-' || ev.key === '_') changeBuildingFloors(b, -1);
    if (ev.key === 'r' || ev.key === 'R') rotateBuilding(b, ev.shiftKey ? -1 : 1);
    if (ev.key === 'Delete' || ev.key === 'Backspace') removeBuilding(b);
    if (ev.key === 'Enter') enterInterior(b);
  });
}

function tickField(dt, t) {
  if (!field.group) return;
  tickRegistry.forEach((tk, i) => { try { tk.fn(t + (tk.ph || 0)); } catch (e) { /* */ } });
  tickTraffic(dt);
  /* 심시티 모드: 5초마다 건물 위 동전 팝업 (프레임률과 무관하게 실제 시간 기준) */
  if (city.mode === 'sim' && field.buildings.length && mode === 'field') {
    const nowMs = Date.now();
    if (!field.popAt) field.popAt = nowMs + 5000;
    if (nowMs >= field.popAt) {
      field.popAt = nowMs + 5000;
      const cand = field.buildings.filter((b) => (CITY_INC[b.type] || 0) > 0);
      if (cand.length) {
        const b = cand[Math.floor(Math.random() * cand.length)];
        const per = (CITY_INC[b.type] || 0) * b.floors * cityStats().mult * 0.05;
        incomePopup(b, Math.max(1, Math.round(per)));
      }
    }
  }
  winRegistry.forEach((m, i) => { m.emissiveIntensity = 0.72 + Math.sin(t * 0.9 + i * 1.7) * 0.1; });
  glowRegistry.forEach((m, i) => {
    if (m.emissiveIntensity !== undefined) m.emissiveIntensity = 1.2 + Math.sin(t * 1.5 + i) * 0.18;
  });
  field.cloudGroup.forEach((c) => {
    c.userData.a += dt * c.userData.sp;
    c.position.set(Math.cos(c.userData.a) * c.userData.r, c.userData.y, Math.sin(c.userData.a) * c.userData.r);
    c.rotation.y = c.userData.a;
  });
  if (field.selBox && field.selBox.visible) {
    field.selBox.rotation.y = 0;
    field.selBox.children.forEach((m) => { m.material.opacity = 0.6 + Math.sin(t * 3) * 0.3; });
  }
  if (field.bursts) {
    for (let i = field.bursts.length - 1; i >= 0; i--) {
      const b = field.bursts[i];
      b.userData.life -= dt;
      b.userData.v.y -= 10 * dt;
      b.position.addScaledVector(b.userData.v, dt);
      b.rotation.x += dt * 5; b.rotation.z += dt * 4;
      b.scale.setScalar(Math.max(0.05, b.userData.life));
      if (b.userData.life <= 0) { field.group.remove(b); field.bursts.splice(i, 1); }
    }
  }
}

function applyFieldCam(instant) {
  controls.minDistance = 14;
  controls.maxDistance = 560;            // 고층 타워까지 담으려면 더 멀리서도 볼 수 있어야 한다
  controls.minPolarAngle = 0.16;         // 거의 위에서 내려다보는 수직 시점 허용 (고층 꼭대기 확인용)
  controls.maxPolarAngle = 1.38;
  controls.enablePan = true;             // 넓어진 부지: 두 손가락/우클릭으로 패닝
  controls.screenSpacePanning = false;   // 지면과 평행하게 이동
  controls.panSpeed = 0.9;
  controls.maxTargetRadius = FIELD_HALF + 8;   // 시선 중심이 부지 밖으로 너무 나가지 않게
  controls.autoRotate = field.autoRotate;
  const home = fieldHome();
  setCamera(home.pos, home.target, home.fov, !!instant);
}

/* ────────────────────────── 8. 방 꾸미기 ────────────────────────── */
const ROOM = { W: 8, D: 8, H: 3.3 };

const FLOOR_STYLES = [
  { id: 'wood', name: '원목', css: '#D9B183' },
  { id: 'walnut', name: '월넛', css: '#A9764C' },
  { id: 'carpet', name: '카펫', css: '#DDE4EA' },
  { id: 'concrete', name: '콘크리트', css: '#CCC8C2' },
  { id: 'marble', name: '대리석', css: '#F2EFE8' },
  { id: 'checker', name: '체커', css: '#D8C7AC' },
];
const WALL_COLORS = [
  { id: 'cream', css: '#F8EFE4', name: '크림' },
  { id: 'sky', css: '#E9F1F8', name: '하늘' },
  { id: 'mint', css: '#E6F3EA', name: '민트' },
  { id: 'rose', css: '#F8E7EB', name: '로즈' },
  { id: 'lavender', css: '#EEE9F7', name: '라벤더' },
  { id: 'sand', css: '#F1E5D2', name: '샌드' },
];
const LIGHTS = { day: { name: '낮' }, sunset: { name: '노을' }, neon: { name: '네온' } };

const room = {
  group: null,
  items: [],
  selected: null,
  pending: null,
  ghost: null,
  floorMesh: null,
  walls: [],
  light: 'day',
  floorStyle: 'wood',
  wallColor: '#F8EFE4',
  lights: {},
  winMat: null,
  drag: null,
  buildingId: 'free',
  buildingType: 'house',
};
let selRing = null;

function roomHome() {
  return { pos: new THREE.Vector3(5.9, 4.7, 6.6), target: new THREE.Vector3(0, 1.15, 0), fov: 42 };
}

function buildRoomScene() {
  const sc = new THREE.Scene();
  roomScene = sc;
  room.items = [];
  room.selected = null;
  room.pending = null;
  room.ghost = null;
  room.walls = [];

  const hemi = new THREE.HemisphereLight(0xFFFFFF, 0xE7DAC8, 1.0);
  sc.add(hemi);
  const amb = new THREE.AmbientLight(0xFFF3E4, 0.35);
  sc.add(amb);
  const dir = new THREE.DirectionalLight(0xFFF3DF, 2.1);
  dir.position.set(5.5, 9, 6.5);
  dir.castShadow = true;
  dir.shadow.mapSize.set(2048, 2048);
  dir.shadow.bias = -0.0007;
  dir.shadow.normalBias = 0.03;
  const scc = dir.shadow.camera;
  scc.left = -8; scc.right = 8; scc.top = 9; scc.bottom = -5; scc.near = 1; scc.far = 34;
  scc.updateProjectionMatrix();
  sc.add(dir); sc.add(dir.target);

  const point1 = new THREE.PointLight(0xFF5FA2, 0, 14, 2);
  point1.position.set(-2.6, 2.3, 2.2); sc.add(point1);
  const point2 = new THREE.PointLight(0x4FE3FF, 0, 14, 2);
  point2.position.set(2.8, 2.1, 1.4); sc.add(point2);

  room.lights = { hemi, amb, dir, point1, point2 };

  const g = new THREE.Group();
  sc.add(g);
  room.group = g;

  const baseSlab = new THREE.Mesh(new THREE.BoxGeometry(ROOM.W + 0.5, 0.34, ROOM.D + 0.5),
    new THREE.MeshStandardMaterial({ color: new THREE.Color('#EADFCB'), roughness: 0.95 }));
  baseSlab.position.y = -0.18; baseSlab.receiveShadow = true; g.add(baseSlab);

  const fmat = new THREE.MeshStandardMaterial({ map: floorTexture(room.floorStyle), roughness: 0.92 });
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(ROOM.W, ROOM.D), fmat);
  floor.rotation.x = -Math.PI / 2;
  floor.receiveShadow = true;
  floor.userData.isFloor = true;
  g.add(floor);
  room.floorMesh = floor;
  room.floorMat = fmat;

  const wmat = new THREE.MeshStandardMaterial({ color: new THREE.Color(room.wallColor), roughness: 0.95 });
  room.wallMat = wmat;
  const TH = 0.16, WH2 = ROOM.H;
  const winW = 2.8, winH = 1.7, winY = 0.95;
  const backZ = -ROOM.D / 2;

  function wallBox(w, h, d, x, y, z, wallName) {
    const m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), wmat);
    m.position.set(x, y, z);
    m.castShadow = false; m.receiveShadow = true;
    m.userData.isWall = true; m.userData.wallName = wallName;
    g.add(m); room.walls.push(m);
    return m;
  }
  const sideW = (ROOM.W - winW) / 2;
  wallBox(sideW, WH2, TH, -(winW / 2 + sideW / 2), WH2 / 2, backZ, 'back');
  wallBox(sideW, WH2, TH, (winW / 2 + sideW / 2), WH2 / 2, backZ, 'back');
  wallBox(winW, winY, TH, 0, winY / 2, backZ, 'back');
  wallBox(winW, WH2 - (winY + winH), TH, 0, (WH2 + winY + winH) / 2, backZ, 'back');
  wallBox(TH, WH2, ROOM.D, -ROOM.W / 2, WH2 / 2, 0, 'left');

  const bbMat = new THREE.MeshStandardMaterial({ color: new THREE.Color('#FFFFFF'), roughness: 0.9 });
  const bb1 = new THREE.Mesh(new THREE.BoxGeometry(ROOM.W, 0.12, 0.05), bbMat);
  bb1.position.set(0, 0.06, backZ + TH / 2 + 0.01); g.add(bb1);
  const bb2 = new THREE.Mesh(new THREE.BoxGeometry(0.05, 0.12, ROOM.D), bbMat);
  bb2.position.set(-ROOM.W / 2 + TH / 2 + 0.01, 0.06, 0); g.add(bb2);

  const winMat = new THREE.MeshStandardMaterial({
    color: new THREE.Color('#CBE7FA'), emissive: new THREE.Color('#BEDFF7'),
    emissiveIntensity: 0.35, roughness: 0.12, metalness: 0.1,
  });
  room.winMat = winMat;
  const pane = new THREE.Mesh(new THREE.PlaneGeometry(winW - 0.16, winH - 0.16), winMat);
  pane.position.set(0, winY + winH / 2, backZ + 0.02);
  pane.userData.noShadow = true; g.add(pane);
  const frameMat = new THREE.MeshStandardMaterial({ color: 0xFFFFFF, roughness: 0.7 });
  const fTop = new THREE.Mesh(new THREE.BoxGeometry(winW + 0.06, 0.1, 0.1), frameMat);
  fTop.position.set(0, winY + winH, backZ + TH / 2 + 0.02); g.add(fTop);
  const fBot = new THREE.Mesh(new THREE.BoxGeometry(winW + 0.14, 0.1, 0.26), frameMat);
  fBot.position.set(0, winY, backZ + TH / 2 + 0.08); g.add(fBot);
  [-winW / 2, 0, winW / 2].forEach((dx) => {
    const bar = new THREE.Mesh(new THREE.BoxGeometry(0.07, winH, 0.1), frameMat);
    bar.position.set(dx, winY + winH / 2, backZ + TH / 2 + 0.02); g.add(bar);
  });
  const fMid = new THREE.Mesh(new THREE.BoxGeometry(winW, 0.06, 0.1), frameMat);
  fMid.position.set(0, winY + winH * 0.62, backZ + TH / 2 + 0.02); g.add(fMid);
  [-1, 1].forEach((sx) => {
    const curtain = new THREE.Mesh(new THREE.BoxGeometry(0.42, winH + 0.5, 0.08),
      new THREE.MeshStandardMaterial({ color: new THREE.Color('#FBF1E4'), roughness: 0.98 }));
    curtain.position.set(sx * (winW / 2 + 0.12), winY + winH / 2 + 0.1, backZ + 0.2);
    curtain.rotation.y = sx * 0.06;
    curtain.castShadow = true; g.add(curtain);
  });

  const pend = new THREE.Group();
  const cord = new THREE.Mesh(new THREE.CylinderGeometry(0.012, 0.012, 0.75, 6),
    new THREE.MeshStandardMaterial({ color: 0x2C3549 }));
  cord.position.y = ROOM.H - 0.38; pend.add(cord);
  const pShade = new THREE.Mesh(new THREE.ConeGeometry(0.42, 0.4, 24, 1, true),
    new THREE.MeshStandardMaterial({ color: new THREE.Color('#F8D98A'), roughness: 0.85, side: THREE.DoubleSide }));
  pShade.position.y = ROOM.H - 0.94; pend.add(pShade);
  const pBulb = new THREE.Mesh(new THREE.SphereGeometry(0.11, 14, 10), glowMat('#FFE6B0', 1.2));
  pBulb.position.y = ROOM.H - 1.0; pBulb.userData.noShadow = true; pend.add(pBulb);
  const pLight = new THREE.PointLight(0xFFD79A, 0, 12, 2);
  pLight.position.y = ROOM.H - 1.05; pend.add(pLight);
  room.pendant = pLight;
  room.bulbMat = pBulb.material;
  shade(pend); g.add(pend);

  const rg = new THREE.RingGeometry(0.42, 0.52, 44);
  selRing = new THREE.Mesh(rg, new THREE.MeshBasicMaterial({
    color: 0xFF8163, transparent: true, opacity: 0.9, side: THREE.DoubleSide, depthWrite: false,
  }));
  selRing.rotation.x = -Math.PI / 2;
  selRing.userData.noShadow = true;
  selRing.visible = false;
  g.add(selRing);

  applyRoomLight(room.light, true);
  applyFloorStyle(room.floorStyle, true);
  applyWallColor(room.wallColor, true);

  controls.minDistance = 3.5;
  controls.maxDistance = 15;
  controls.minPolarAngle = 0.25;
  controls.maxPolarAngle = 1.45;
  controls.autoRotate = false;
  controls.enablePan = false;
  controls.maxTargetRadius = Infinity;
  const home = roomHome();
  setCamera(home.pos, home.target, home.fov, true);

  buildCatalogRoom();
  updateSelBar();
}

function applyFloorStyle(id, silent) {
  room.floorStyle = id;
  if (room.floorMat) {
    room.floorMat.map = floorTexture(id);
    room.floorMat.needsUpdate = true;
  }
  Array.from($('floorSwatches').children).forEach((b) => b.classList.toggle('on', b.dataset.floor === id));
  if (!silent) saveRoom();
}

function applyWallColor(css, silent) {
  room.wallColor = css;
  if (room.wallMat) {
    room.wallMat.color.set(css);
    room.wallMat.needsUpdate = true;
  }
  Array.from($('wallSwatches').children).forEach((b) => b.classList.toggle('on', b.dataset.wall === css));
  if (!silent) saveRoom();
}

function applyRoomLight(name, silent) {
  room.light = name;
  stageEl.dataset.light = name;
  const L = room.lights;
  if (L.hemi) {
    if (name === 'day') {
      L.hemi.color.set('#FFFFFF'); L.hemi.groundColor.set('#E7DAC8'); L.hemi.intensity = 1.05;
      L.amb.intensity = 0.32;
      L.dir.color.set('#FFF3DF'); L.dir.intensity = 2.15; L.dir.position.set(5.5, 9, 6.5);
      room.winMat.color.set('#CBE7FA'); room.winMat.emissive.set('#BEDFF7'); room.winMat.emissiveIntensity = 0.4;
      room.pendant.intensity = 0;
      room.bulbMat.emissiveIntensity = 0.5;
      L.point1.intensity = 0; L.point2.intensity = 0;
      renderer.toneMappingExposure = 1.03;
    } else if (name === 'sunset') {
      L.hemi.color.set('#FFD8B4'); L.hemi.groundColor.set('#B58C74'); L.hemi.intensity = 0.72;
      L.amb.intensity = 0.28;
      L.dir.color.set('#FF9E63'); L.dir.intensity = 2.2; L.dir.position.set(-6.5, 4.2, 4.5);
      room.winMat.color.set('#FFC48C'); room.winMat.emissive.set('#FFB06A'); room.winMat.emissiveIntensity = 1.15;
      room.pendant.intensity = 5.5;
      room.bulbMat.emissiveIntensity = 1.7;
      L.point1.intensity = 0; L.point2.intensity = 0;
      renderer.toneMappingExposure = 1.0;
    } else {
      L.hemi.color.set('#6E63C8'); L.hemi.groundColor.set('#1A1230'); L.hemi.intensity = 0.45;
      L.amb.intensity = 0.16;
      L.dir.color.set('#8D7BFF'); L.dir.intensity = 0.6; L.dir.position.set(2, 7, -5);
      room.winMat.color.set('#2B2D5A'); room.winMat.emissive.set('#3B3F86'); room.winMat.emissiveIntensity = 1.0;
      room.pendant.intensity = 9;
      room.bulbMat.emissiveIntensity = 2.2;
      L.point1.intensity = 16; L.point2.intensity = 16;
      renderer.toneMappingExposure = 0.98;
    }
  }
  Array.from($('lightBtns').children).forEach((b) => b.classList.toggle('on', b.dataset.light === name));
  $('lightNow').textContent = LIGHTS[name].name;
  room.items.forEach((it) => {
    const gl = it.g.userData.glow;
    if (gl) gl.forEach((m) => {
      if (m.emissiveIntensity !== undefined) m.emissiveIntensity = (name === 'day' ? 0.35 : name === 'sunset' ? 1.3 : 2.1);
    });
  });
  if (!silent) saveRoom();
}

function addItem(type, x, y, z, ry, wallName, silent) {
  const def = ITEMS[type];
  if (!def) return null;
  const g = def.build();
  g.position.set(x, y || 0, z || 0);
  g.rotation.y = ry || 0;
  g.traverse((o) => { if (o.isMesh && o.userData.surface) o.userData.isSurface = true; });
  const item = { id: (room.seq = (room.seq || 1) + 1), type, g, x, y: y || 0, z: z || 0, ry: ry || 0, wall: wallName || null };
  g.userData.itemRef = item;
  room.group.add(g);
  room.items.push(item);
  if (g.userData.glow) {
    g.userData.glow.forEach((m) => {
      if (m.emissiveIntensity !== undefined) m.emissiveIntensity = (room.light === 'day' ? 0.35 : room.light === 'sunset' ? 1.3 : 2.1);
    });
  }
  if (g.userData.tick) room.ticks = (room.ticks || []).concat([g.userData.tick]);
  if (!silent) saveRoom();
  return item;
}

function maxRadius(item) {
  const box = new THREE.Box3().setFromObject(item.g);
  const size = box.getSize(new THREE.Vector3());
  return Math.max(size.x, size.z) * 0.55;
}

function selectItem(item) {
  room.selected = item;
  if (!item) { if (selRing) selRing.visible = false; updateSelBar(); return; }
  const r = clamp(maxRadius(item), 0.28, 1.6);
  selRing.scale.setScalar(r / 0.47);
  selRing.visible = true;
  selRing.position.set(item.x, 0.025, item.z);
  updateSelBar();
}

function updateSelBar() {
  const bar = $('selbar');
  const it = room.selected;
  const show = !!(it && !room.pending);
  bar.hidden = !show;
  if (!show) return;
  $('selName').textContent = ITEMS[it.type].name;
  Array.from(bar.querySelectorAll('button[data-act]')).forEach((btn) => {
    const act = btn.dataset.act;
    btn.hidden = (act === 'down' || act === 'up' || act === 'enter');
    btn.disabled = false;
  });
}

function removeItem(item) {
  if (!item) return;
  room.group.remove(item.g);
  disposeObj(item.g);
  const i = room.items.indexOf(item);
  if (i >= 0) room.items.splice(i, 1);
  if (room.selected === item) selectItem(null);
  saveRoom();
}

function rotateItem(item, dir) {
  if (!item) return;
  item.ry += dir * Math.PI / 4;
  tween(item.g.rotation, { y: item.ry }, 220, 'outCubic');
  saveRoom();
}

function hitSnap(v) { return Math.round(v * 20) / 20; }

function pointerFromEvent(ev) {
  const r = canvas.getBoundingClientRect();
  pointer.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
}

function placeFromEvent(ev) {
  if (!room.pending) return;
  const def = ITEMS[room.pending];
  pointerFromEvent(ev);
  raycaster.setFromCamera(pointer, camera);
  const hits = raycaster.intersectObjects(room.group.children, true);
  let floorHit = null, wallHit = null, surfaceHit = null;
  for (const h of hits) {
    const o = h.object;
    if (!o.visible) continue;
    if (o.userData.isFloor && !floorHit) floorHit = h;
    else if (o.userData.isWall && !wallHit) wallHit = h;
    else if (o.userData.isSurface && !surfaceHit) surfaceHit = h;
    if (floorHit && wallHit && surfaceHit) break;
  }

  if (def.wall) {
    if (wallHit) {
      const wn = wallHit.object.userData.wallName;
      let px, py, pz, ry;
      if (wn === 'back') {
        px = clamp(hitSnap(wallHit.point.x), -ROOM.W / 2 + 0.65, ROOM.W / 2 - 0.65);
        py = clamp(wallHit.point.y, 0.9, ROOM.H - 0.45);
        pz = -ROOM.D / 2 + 0.11; ry = 0;
      } else {
        pz = clamp(hitSnap(wallHit.point.z), -ROOM.D / 2 + 0.65, ROOM.D / 2 - 0.65);
        py = clamp(wallHit.point.y, 0.9, ROOM.H - 0.45);
        px = -ROOM.W / 2 + 0.11; ry = Math.PI / 2;
      }
      const it = addItem(room.pending, px, py, pz, ry, wn);
      endPendingRoom();
      selectItem(it);
      toast(def.name + '을(를) 벽에 걸었어요');
      return;
    }
    if (floorHit) {
      const px = clamp(hitSnap(floorHit.point.x), -ROOM.W / 2 + 0.65, ROOM.W / 2 - 0.65);
      const it = addItem(room.pending, px, 1.85, -ROOM.D / 2 + 0.11, 0, 'back');
      endPendingRoom();
      selectItem(it);
      toast('뒷벽에 걸었어요. 끌어서 옮길 수 있어요');
      return;
    }
    toast('벽을 눌러 걸어 주세요');
    return;
  }

  if (surfaceHit && def.stack) {
    const it = addItem(room.pending, surfaceHit.point.x, surfaceHit.point.y + 0.005, surfaceHit.point.z, 0);
    endPendingRoom();
    selectItem(it);
    return;
  }
  if (!floorHit) { toast('방 안쪽 바닥을 눌러 주세요'); return; }
  const px = clamp(hitSnap(floorHit.point.x), -ROOM.W / 2 + 0.45, ROOM.W / 2 - 0.45);
  const pz = clamp(hitSnap(floorHit.point.z), -ROOM.D / 2 + 0.45, ROOM.D / 2 - 0.45);
  const it = addItem(room.pending, px, 0, pz, 0);
  endPendingRoom();
  selectItem(it);
}

function pickItemAt(ev) {
  pointerFromEvent(ev);
  raycaster.setFromCamera(pointer, camera);
  const objs = room.items.map((i) => i.g);
  const hits = raycaster.intersectObjects(objs, true);
  if (!hits.length) return null;
  let o = hits[0].object;
  while (o && !o.userData.itemRef) o = o.parent;
  return o ? o.userData.itemRef : null;
}

function ensureGhost() {
  if (!room.pending) { if (room.ghost) room.ghost.visible = false; return; }
  if (!room.ghost || room.ghostType !== room.pending) {
    if (room.ghost) { room.group.remove(room.ghost); disposeObj(room.ghost); }
    const g = ITEMS[room.pending].build();
    g.traverse((o) => {
      if (o.isMesh) {
        o.material = o.material.clone();
        o.material.transparent = true;
        o.material.opacity = 0.45;
        o.material.depthWrite = false;
        o.castShadow = false;
      }
    });
    room.ghost = g;
    room.ghostType = room.pending;
    room.group.add(g);
  }
  room.ghost.visible = true;
}

function moveGhost(ev) {
  if (!room.pending) return;
  ensureGhost();
  pointerFromEvent(ev);
  raycaster.setFromCamera(pointer, camera);
  const def = ITEMS[room.pending];
  if (def.wall) {
    const hits = raycaster.intersectObjects(room.walls, true);
    if (hits.length) {
      const h = hits[0], wn = h.object.userData.wallName;
      if (wn === 'back') {
        room.ghost.position.set(clamp(hitSnap(h.point.x), -3.3, 3.3), clamp(h.point.y, 0.9, ROOM.H - 0.45), -ROOM.D / 2 + 0.11);
        room.ghost.rotation.y = 0;
      } else {
        room.ghost.position.set(-ROOM.W / 2 + 0.11, clamp(h.point.y, 0.9, ROOM.H - 0.45), clamp(hitSnap(h.point.z), -3.3, 3.3));
        room.ghost.rotation.y = Math.PI / 2;
      }
      room.ghost.visible = true;
      return;
    }
    room.ghost.visible = false;
    return;
  }
  const hits = raycaster.intersectObjects(room.group.children, true);
  for (const h of hits) {
    if (h.object.userData.isFloor) {
      room.ghost.position.set(clamp(hitSnap(h.point.x), -3.6, 3.6), 0, clamp(hitSnap(h.point.z), -3.6, 3.6));
      room.ghost.visible = true;
      return;
    }
    if (h.object.userData.isSurface && def.stack) {
      room.ghost.position.set(h.point.x, h.point.y + 0.005, h.point.z);
      room.ghost.visible = true;
      return;
    }
    if (h.object.userData.isWall) break;
  }
  room.ghost.visible = false;
}

function setPendingItem(type) {
  if (room.pending === type) { cancelPendingRoom(); return; }
  room.pending = type;
  Array.from($('catalog').children).forEach((b) => b.classList.toggle('on', b.dataset.type === type));
  const def = ITEMS[type];
  const hint = $('placeHint');
  hint.hidden = false;
  hint.innerHTML = (def.wall ? '벽을 눌러 걸어 주세요' : '바닥을 눌러 놓으세요') +
    ' · <b>Esc</b> 취소<button id="cancelPlace" style="margin-left:8px;border:0;background:#FF8163;color:#fff;border-radius:999px;padding:3px 9px;font-size:11px;font-weight:800;cursor:pointer">취소</button>';
  const cb = $('cancelPlace');
  if (cb) cb.onclick = (e) => { e.stopPropagation(); cancelPendingRoom(); };
  selectItem(null);
  updateSelBar();
}

function endPendingRoom() {
  room.pending = null;
  if (room.ghost) room.ghost.visible = false;
  Array.from($('catalog').children).forEach((b) => b.classList.remove('on'));
  $('placeHint').hidden = true;
}

function cancelPendingRoom() {
  room.pending = null;
  if (room.ghost) room.ghost.visible = false;
  Array.from($('catalog').children).forEach((b) => b.classList.remove('on'));
  $('placeHint').hidden = true;
  updateSelBar();
}

function buildCatalogRoom() {
  const box = $('catalog');
  box.dataset.kind = 'room';
  box.innerHTML = '';
  CATALOG.forEach((id) => {
    const def = ITEMS[id];
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'cat-btn';
    b.dataset.type = id;
    b.title = def.name;
    b.innerHTML = '<span class="thumb">' + def.emoji + '</span><span class="nm">' + def.name + '</span>';
    b.addEventListener('click', () => setPendingItem(id));
    box.appendChild(b);
  });
}

function makeThumbs() {
  try {
    const tr = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true });
    tr.setSize(96, 76);
    tr.setPixelRatio(1.6);
    tr.toneMapping = THREE.ACESFilmicToneMapping;
    tr.outputColorSpace = THREE.SRGBColorSpace;
    const ts = new THREE.Scene();
    ts.add(new THREE.HemisphereLight(0xFFFFFF, 0xE7DAC8, 1.7));
    const dl = new THREE.DirectionalLight(0xFFFFFF, 2.0);
    dl.position.set(3, 5, 4);
    ts.add(dl);
    const cam = new THREE.PerspectiveCamera(30, 96 / 76, 0.1, 60);
    CATALOG.forEach((id) => {
      let g;
      try {
        g = ITEMS[id].build();
        ts.add(g);
        const box = new THREE.Box3().setFromObject(g);
        const size = box.getSize(new THREE.Vector3());
        const center = box.getCenter(new THREE.Vector3());
        const maxD = Math.max(size.x, size.y, size.z) || 1;
        const dist = maxD * 1.55 + 0.9;
        cam.position.set(center.x + dist * 0.55, center.y + dist * 0.42, center.z + dist * 0.75);
        cam.lookAt(center);
        tr.render(ts, cam);
        const url = tr.domElement.toDataURL('image/png');
        const thumb = document.querySelector('[data-type="' + id + '"] .thumb');
        if (thumb) thumb.innerHTML = '<img alt="" src="' + url + '">';
        ts.remove(g);
      } catch (e) { /* emoji 유지 */ }
    });
    tr.dispose();
    if (tr.forceContextLoss) tr.forceContextLoss();
  } catch (e) {
    console.warn('thumbnail render unavailable', e);
  }
}

/* ── 프리셋 ── */
const PRESETS = [
  {
    id: 'dev', name: '개발자 데스크룸', emoji: '💻', desc: '듀얼모니터 · 게이밍체어',
    floor: 'walnut', wall: '#E9F1F8', light: 'day',
    items: [
      ['desk', 0.4, -2.55, 0], ['chair', 0.4, -1.75, Math.PI], ['monitor', 0.4, -2.85, 0, 0.81],
      ['laptop', 1.05, -2.4, 0.25, 0.81], ['shelf', -3.1, -2.9, 0], ['plant', 3.05, -2.9, 0.4],
      ['rug', 0.1, 0.2, 0.1], ['lamp', -3.05, -0.9, 0], ['cat', 1.9, -1.5, -0.7],
      ['art', -2.55, 2.05, 'back'], ['speaker', 3.05, -2.0, 0], ['toy', -1.9, -1.9, 0.4],
    ],
  },
  {
    id: 'cozy', name: '아늑한 침실', emoji: '🛏️', desc: '노을 조명 · 러그 · 고양이',
    floor: 'wood', wall: '#F8EFE4', light: 'sunset',
    items: [
      ['bed', 1.35, -2.35, 0], ['rug', 0.2, 0.35, 0.12], ['lamp', -2.75, -2.9, 0],
      ['shelf', -3.15, -0.6, Math.PI / 2], ['table', -1.55, -1.5, 0], ['plant', 2.9, 0.4, 0],
      ['cat', -1.9, -0.35, 1.2], ['art', -1.2, 2.0, 'back'], ['clock', 2.5, 2.25, 'back'],
      ['toy', 1.5, -1.1, 0.4], ['woodchair', 2.7, 1.6, -0.8], ['speaker', -2.9, 1.6, 0],
    ],
  },
  {
    id: 'cafe', name: '미니 카페', emoji: '☕', desc: '체커 바닥 · 네온사인',
    floor: 'checker', wall: '#E6F3EA', light: 'neon',
    items: [
      ['table', -1.5, -0.8, 0], ['woodchair', -1.5, 0.05, Math.PI], ['woodchair', -2.35, -0.8, Math.PI / 2],
      ['table', 1.5, 0.4, 0], ['woodchair', 1.5, 1.25, Math.PI], ['coffee', -2.9, -3.2, 0],
      ['shelf', 0.2, -3.15, 0], ['plant', 3.1, -3.1, 0], ['neon', 0, 2.45, 'back'],
      ['clock', 2.4, 2.2, 'back'], ['speaker', 2.9, -2.2, 0], ['lamp', -3.0, 1.9, 0],
      ['rug', 0.2, -2.0, 0.0], ['cat', 0.9, 2.2, 1.4],
    ],
  },
];
const DEFAULT_PRESET_BY_TYPE = { house: 'cozy', cafe: 'cafe', studio: 'dev', office: 'dev', tower: 'cafe', mart: 'cafe', terrace: 'cozy', gallery: 'dev', free: 'dev' };

function clearRoomItems() {
  room.items.slice().forEach((it) => { room.group.remove(it.g); disposeObj(it.g); });
  room.items = [];
  room.ticks = [];
  selectItem(null);
}

function applyPreset(id, silent) {
  const p = PRESETS.find((x) => x.id === id);
  if (!p) return;
  clearRoomItems();
  applyFloorStyle(p.floor, true);
  applyWallColor(p.wall, true);
  p.items.forEach((row) => {
    const type = row[0];
    const def = ITEMS[type];
    if (!def) return;
    if (def.wall) {
      addItem(type, row[1], row[2] || 2.0, -ROOM.D / 2 + 0.11, 0, 'back', true);
    } else if (row.length >= 5) {
      addItem(type, row[1], row[4] || 0, row[2], row[3], null, true);
    } else {
      addItem(type, row[1], 0, row[2], row[3], null, true);
    }
  });
  applyRoomLight(p.light, true);
  if (!silent) { saveRoom(); toast(p.name + ' 프리셋을 불렀어요'); }
}

/* ── 방 저장 (건물별) ── */
function currentRoomLayout() {
  return {
    floor: room.floorStyle,
    wall: room.wallColor,
    light: room.light,
    items: room.items.map((i) => ({
      t: i.type, x: +i.x.toFixed(3), y: +i.y.toFixed(3), z: +i.z.toFixed(3),
      r: +i.ry.toFixed(3), w: i.wall || null,
    })),
  };
}
function saveRoom() {
  const map = LS.get(KEY_ROOMS, {}) || {};
  map[room.buildingId] = currentRoomLayout();
  LS.set(KEY_ROOMS, map);
  window.__clayDiag.state = {
    mode, buildings: field.buildings.length,
    floors: field.buildings.reduce((s, b) => s + b.floors, 0),
    badges: badgePoints(), items: room.items.length, light: room.light,
  };
}
function applyLayout(d) {
  clearRoomItems();
  if (!d) return;
  applyFloorStyle(d.floor || 'wood', true);
  applyWallColor(d.wall || '#F8EFE4', true);
  room.light = d.light || 'day';
  (d.items || []).forEach((row) => {
    addItem(row.t, row.x || 0, row.y || 0, row.z || 0, row.r || 0, row.w || null, true);
  });
  applyRoomLight(room.light, true);
}
function loadRoomFor(id, type, silent) {
  const map = LS.get(KEY_ROOMS, {}) || {};
  if (map[id]) {
    applyLayout(map[id]);
    if (!silent) toast('저장한 배치를 불러왔어요');
    return true;
  }
  applyPreset(DEFAULT_PRESET_BY_TYPE[type] || 'dev', true);
  return false;
}

function tickRoom(dt, t) {
  if (!room.group) return;
  (room.ticks || []).forEach((fn, i) => { try { fn(t + i); } catch (e) { /* */ } });
  if (selRing && selRing.visible) {
    selRing.material.opacity = 0.55 + Math.sin(t * 3) * 0.25;
    selRing.rotation.z = t * 0.4;
  }
  if (room.light === 'neon' && room.bulbMat) {
    room.bulbMat.emissiveIntensity = 2.0 + Math.sin(t * 6) * 0.25;
  }
}

/* 방 포인터 */
function bindRoomPointer() {
  stageEl.addEventListener('pointerdown', (ev) => {
    if (mode !== 'room' || ev.button > 0) return;
    if (ev.target !== canvas) return;
    room.drag = { x: ev.clientX, y: ev.clientY, moved: false, item: null };
    if (room.pending) return;
    const it = pickItemAt(ev);
    if (it) {
      selectItem(it);
      room.drag.item = it;
      controls.enabled = false;
    }
  });

  stageEl.addEventListener('pointermove', (ev) => {
    if (mode !== 'room') return;
    if (room.pending) moveGhost(ev);
    const d = room.drag;
    if (!d) return;
    if (Math.hypot(ev.clientX - d.x, ev.clientY - d.y) > 6) d.moved = true;
    if (d.item && d.moved) {
      const it = d.item;
      pointerFromEvent(ev);
      raycaster.setFromCamera(pointer, camera);
      if (it.wall) {
        const hits = raycaster.intersectObjects(room.walls, true);
        if (hits.length) {
          const h = hits[0], wn = h.object.userData.wallName;
          if (wn === 'back') {
            it.x = clamp(hitSnap(h.point.x), -3.3, 3.3);
            it.y = clamp(h.point.y, 0.9, ROOM.H - 0.45);
            it.z = -ROOM.D / 2 + 0.11; it.ry = 0; it.wall = 'back';
          } else {
            it.z = clamp(hitSnap(h.point.z), -3.3, 3.3);
            it.y = clamp(h.point.y, 0.9, ROOM.H - 0.45);
            it.x = -ROOM.W / 2 + 0.11; it.ry = Math.PI / 2; it.wall = 'left';
          }
          it.g.position.set(it.x, it.y, it.z);
          it.g.rotation.y = it.ry;
          selectItem(it);
        }
      } else {
        const hits = raycaster.intersectObjects(room.group.children, true);
        for (const h of hits) {
          if (h.object.userData.isFloor) {
            it.x = clamp(hitSnap(h.point.x), -3.6, 3.6);
            it.z = clamp(hitSnap(h.point.z), -3.6, 3.6);
            it.g.position.set(it.x, it.y, it.z);
            selectItem(it);
            break;
          }
        }
      }
    }
  });

  const endDrag = (ev) => {
    if (mode !== 'room') { room.drag = null; return; }
    controls.enabled = true;
    const d = room.drag;
    room.drag = null;
    if (!d) return;
    const dist = Math.hypot(ev.clientX - d.x, ev.clientY - d.y);
    if (dist < 7) {
      if (room.pending) placeFromEvent(ev);
      else if (!d.item) selectItem(null);
    } else if (d.item && d.moved) {
      saveRoom();
    }
  };
  stageEl.addEventListener('pointerup', endDrag);
  stageEl.addEventListener('pointercancel', () => { controls.enabled = true; room.drag = null; });

  window.addEventListener('keydown', (ev) => {
    if (mode !== 'room') return;
    if (ev.key === 'Escape') { cancelPendingRoom(); selectItem(null); }
    if (!room.selected) return;
    if (ev.key === 'r' || ev.key === 'R') rotateItem(room.selected, ev.shiftKey ? -1 : 1);
    if (ev.key === 'Delete' || ev.key === 'Backspace') removeItem(room.selected);
  });
}

/* ────────────────────────── 8.5 공유 링크 (#s=…) ────────────────────────── */
/* 서버 없이 배치 전체를 URL 해시에 담습니다. deflate-raw + base64url, 미지원 브라우저는 원문 base64. */
const SHARE_V = 1;
function q4(r) { return ((Math.round(r / (Math.PI / 2)) % 4) + 4) % 4; }

function b64urlFromBytes(bytes) {
  let s = '';
  const CH = 0x8000;
  for (let i = 0; i < bytes.length; i += CH) {
    s += String.fromCharCode.apply(null, bytes.subarray(i, i + CH));
  }
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
function bytesFromB64url(str) {
  const s = str.replace(/-/g, '+').replace(/_/g, '/');
  const pad = s.length % 4 ? '='.repeat(4 - (s.length % 4)) : '';
  const bin = atob(s + pad);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}
async function packStr(str) {
  const bytes = new TextEncoder().encode(str);
  if (typeof CompressionStream === 'undefined') return '0' + b64urlFromBytes(bytes);
  try {
    const cs = new CompressionStream('deflate-raw');
    const buf = await new Response(new Blob([bytes]).stream().pipeThrough(cs)).arrayBuffer();
    return '1' + b64urlFromBytes(new Uint8Array(buf));
  } catch (e) {
    return '0' + b64urlFromBytes(bytes);
  }
}
async function unpackStr(code) {
  const kind = code.charAt(0);
  const bytes = bytesFromB64url(code.slice(1));
  if (kind === '0') return new TextDecoder().decode(bytes);
  const ds = new DecompressionStream('deflate-raw');
  const buf = await new Response(new Blob([bytes]).stream().pipeThrough(ds)).arrayBuffer();
  return new TextDecoder().decode(buf);
}

function packPayload() {
  const msg = LS.get(KEY_ROOMS, {}) || {};
  const rmap = {};
  Object.keys(msg).forEach((id) => {
    const r = msg[id];
    if (!r || !Array.isArray(r.items)) return;
    rmap[id] = {
      f: Math.max(0, FLOOR_STYLES.findIndex((x) => x.id === r.floor)),
      w: Math.max(0, WALL_COLORS.findIndex((x) => x.css === r.wall)),
      l: Math.max(0, Object.keys(LIGHTS).indexOf(r.light)),
      i: r.items.map((it) => [
        Math.max(0, CATALOG.indexOf(it.t)),
        Math.round((it.x || 0) * 20), Math.round((it.y || 0) * 20), Math.round((it.z || 0) * 20),
        q4(it.r || 0), it.w === 'left' ? 1 : (it.w === 'back' ? 0 : -1),
      ]),
    };
  });
  return JSON.stringify({
    v: SHARE_V,
    /* 배지(부업 파이프라인)는 원석님 모드에서만 공유 코드에 실린다 */
    g: OWNER ? BADGES.map((b) => field.badges[b.id] || 0) : undefined,
    b: field.buildings.map((b) => [
      Math.max(0, BLD_ORDER.indexOf(b.type)), b.floors,
      Math.round(b.x / SLOT), Math.round(b.z / SLOT), q4(b.rot), b.id,
    ]),
    p: field.props.map((p) => [
      Math.max(0, PROP_ORDER.indexOf(p.type)),
      Math.round(p.x / SLOT), Math.round(p.z / SLOT), q4(p.rot), p.id,
    ]),
    r: rmap,
  });
}

function applyPayload(d) {
  if (!d || d.v !== SHARE_V || !Array.isArray(d.b)) return false;
  /* 배지 */
  if (Array.isArray(d.g)) {
    BADGES.forEach((b, i) => {
      const v = parseInt(d.g[i], 10);
      field.badges[b.id] = isNaN(v) ? 0 : clamp(v, 0, MAX_STEP);
    });
  }
  /* 건물 · 소품 초기화 후 재구성 (예전 링크에는 p가 없어도 그대로 동작) */
  field.buildings.slice().forEach((b) => { field.group.remove(b.g); disposeObj(b.g); });
  field.props.slice().forEach((p) => { field.group.remove(p.g); disposeObj(p.g); });
  field.buildings = [];
  field.props = [];
  field.seq = 1;
  d.b.forEach((row) => {
    const type = BLD_ORDER[row[0]];
    if (!type) return;
    const floors = clamp(parseInt(row[1], 10) || 1, 1, BLD[type].max);
    const x = clamp((parseInt(row[2], 10) || 0) * SLOT, -SLOT * SLOT_MAX, SLOT * SLOT_MAX);
    const z = clamp((parseInt(row[3], 10) || 0) * SLOT, -SLOT * SLOT_MAX, SLOT * SLOT_MAX);
    const rot = (parseInt(row[4], 10) || 0) * Math.PI / 2;
    const id = (typeof row[5] === 'string' && row[5].length < 12) ? row[5] : null;
    if (!canPlace(x, z) && !buildingAtSlot(x, z)) { /* 자리 충돌은 그대로 둠 */ }
    createBuilding(type, floors, x, z, rot, id);
  });
  (d.p || []).forEach((row) => {
    const type = PROP_ORDER[row[0]];
    if (!type) return;
    const x = clamp((parseInt(row[1], 10) || 0) * SLOT, -SLOT * SLOT_MAX, SLOT * SLOT_MAX);
    const z = clamp((parseInt(row[2], 10) || 0) * SLOT, -SLOT * SLOT_MAX, SLOT * SLOT_MAX);
    const rot = (parseInt(row[3], 10) || 0) * Math.PI / 2;
    const id = (typeof row[4] === 'string' && row[4].length < 12) ? row[4] : null;
    createProp(type, x, z, rot, id);
  });
  field.seq = field.buildings.length + field.props.length + 1;
  /* 실내 배치 */
  const rmap = {};
  Object.keys(d.r || {}).forEach((id) => {
    const r = d.r[id] || {};
    rmap[id] = {
      floor: (FLOOR_STYLES[r.f] || FLOOR_STYLES[0]).id,
      wall: (WALL_COLORS[r.w] || WALL_COLORS[0]).css,
      light: Object.keys(LIGHTS)[r.l || 0] || 'day',
      items: (r.i || []).map((a) => ({
        t: CATALOG[a[0]] || 'desk',
        x: (a[1] || 0) / 20, y: (a[2] || 0) / 20, z: (a[3] || 0) / 20,
        r: (a[4] || 0) * Math.PI / 2,
        w: a[5] === 1 ? 'left' : (a[5] === 0 ? 'back' : null),
      })),
    };
  });
  if (Object.keys(rmap).length) LS.set(KEY_ROOMS, rmap);
  refreshLandmarks(true);
  selectBuildingServer(null);
  refreshSign();
  syncFieldUI();
  saveField();
  return true;
}

async function shareNow() {
  try {
    saveRoom();
    saveField();
    const code = await packStr(packPayload());
    const isRoom = (mode === 'room');
    /* 공유 링크 주소: 원석님 모드면 이 페이지, 공개 모드면 독립 공개 사이트 */
    const baseUrl = OWNER ? (location.origin + location.pathname) : PUBLIC_SITE;
    let url = baseUrl + '#s=' + code;
    if (isRoom) url += '&m=room&b=' + encodeURIComponent(room.buildingId || 'free');
    let ok = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(url);
        ok = true;
      }
    } catch (e) { ok = false; }
    if (!ok) {
      const ta = document.createElement('textarea');
      ta.value = url;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.left = '-999px';
      document.body.appendChild(ta);
      ta.select();
      try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
      ta.remove();
    }
    if (!ok) {
      try {
        const base = location.pathname + (OWNER ? '?owner=1' : '');
        history.replaceState(null, '', base + '#s=' + code + (isRoom ? '&m=room&b=' + encodeURIComponent(room.buildingId || 'free') : ''));
      } catch (e) { /* */ }
    }
    window.__clayDiag.lastShare = { len: url.length, copied: ok, url: url };
    toast(ok ? ('공유 링크를 복사했어요 · ' + url.length + '자') : '주소창에 링크를 넣었어요 — 복사해서 보내세요');
  } catch (e) {
    toast('공유 링크를 만들지 못했어요');
  }
}

window.addEventListener('hashchange', () => { if (location.hash.indexOf('#s=') === 0) initFromHash(); });

async function initFromHash() {
  const raw = (location.hash || '').slice(1);
  if (!raw) return false;
  let code = null, md = null, bid = null;
  raw.split('&').forEach((part) => {
    const eq = part.indexOf('=');
    if (eq < 0) return;
    const k = part.slice(0, eq), v = part.slice(eq + 1);
    if (k === 's') code = v;
    else if (k === 'm') md = v;
    else if (k === 'b') { try { bid = decodeURIComponent(v); } catch (e) { bid = v; } }
  });
  if (!code) return false;
  try {
    const str = await unpackStr(code);
    const d = JSON.parse(str);
    if (!applyPayload(d)) return false;
    window.__clayDiag.shared = true;
    if (md === 'room') {
      room.buildingId = bid || 'free';
      const b = field.buildings.find((x) => x.id === room.buildingId);
      room.buildingType = b ? b.type : 'house';
      loadRoomFor(room.buildingId, room.buildingType, true);
      updateRoomTitle();
      setMode('room', { force: true });
    } else {
      loadRoomFor('free', 'house', true);
    }
    return true;
  } catch (e) {
    console.warn('[clay] share link decode failed', e);
    return false;
  }
}

window.__clayShare = { pack: packStr, unpack: unpackStr, payload: packPayload, apply: applyPayload };

/* ────────────────────────── 9. 모드 전환 · 스냅샷 ────────────────────────── */
const camStore = {};

function setMode(m, opts) {
  if (m === mode && !(opts && opts.force)) return;
  if (mode === 'room' && scene) saveRoom();
  camStore[mode] = { p: camera.position.clone(), t: controls.target.clone() };

  mode = m;
  stageEl.dataset.mode = m;
  $('modeField').classList.toggle('on', m === 'field');
  $('modeRoom').classList.toggle('on', m === 'room');
  $('modeField').setAttribute('aria-selected', m === 'field' ? 'true' : 'false');
  $('modeRoom').setAttribute('aria-selected', m === 'room' ? 'true' : 'false');
  $('pField').style.display = m === 'field' ? 'flex' : 'none';
  $('pRoom').style.display = m === 'room' ? 'flex' : 'none';
  $('cityHud').hidden = m !== 'field';
  $('coinLayer').hidden = m !== 'field';
  camTween = null;
  tweens.length = 0;

  if (m === 'field') {
    scene = fieldScene;
    stageEl.dataset.light = '';
    cancelPendingRoom();
    cancelPendingField();
    selectBuildingServer(null);
    applyFieldCam(true);
    const st = camStore.field;
    $('stageHint').textContent = '건물 클릭 = 선택 · 독에서 건물 추가';
    $('btnHome').textContent = '⟳';
    refreshSign();
    syncFieldUI();
    buildFieldDock();
  } else {
    scene = roomScene;
    cancelPendingField();
    cancelPendingRoom();
    selectBuildingServer(null);
    controls.minDistance = 3.5;
    controls.maxDistance = 15;
    controls.minPolarAngle = 0.25;
    controls.maxPolarAngle = 1.45;
    controls.autoRotate = false;
    controls.enablePan = false;
    controls.maxTargetRadius = Infinity;
    const home = roomHome();
    setCamera(home.pos, home.target, home.fov, true);
    $('stageHint').textContent = '가구 선택 → 클릭 배치 · 끌어서 이동';
    $('btnHome').textContent = '🏠';
    $('stageChip').textContent = room.buildingId === 'free' ? '🛋️ 자유 방' : '🛋️ ' + $('roomTitle').textContent;
    buildCatalogRoom();
    updateRoomTitle();
  }
  updateSelBar();
  if (window.__clayDiag && window.__clayDiag.state) {
    window.__clayDiag.state.mode = m;
  } else {
    window.__clayDiag.state = {
      mode: m, buildings: field.buildings.length,
      floors: field.buildings.reduce((s, b) => s + b.floors, 0),
      badges: badgePoints(), items: room.items.length, light: room.light,
    };
  }
}

function updateRoomTitle() {
  let name = '자유 방', emoji = '🛋️', sub = '바닥·벽·가구를 바꿔 보세요';
  if (room.buildingId !== 'free') {
    const b = field.buildings.find((x) => x.id === room.buildingId);
    if (b) {
      name = BLD[b.type].name + ' · 1층 실내';
      emoji = BLD[b.type].emoji;
      sub = b.floors + '층 건물 · 이 실내만 따로 저장돼요';
    }
  }
  $('roomTitle').textContent = name;
  $('roomEmoji').textContent = emoji;
  $('roomSub').textContent = sub;
}

function enterInterior(b) {
  if (!b || b.kind === 'prop') return;
  saveField();
  room.buildingId = b.id;
  room.buildingType = b.type;
  loadRoomFor(b.id, b.type, true);
  updateRoomTitle();
  setMode('room', { force: true });
  toast(BLD[b.type].name + ' 실내로 들어왔어요 — 꾸며 보세요');
}

function snapshot() {
  try {
    renderer.render(scene, camera);
    const url = renderer.domElement.toDataURL('image/png');
    const d = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    const name = 'clay-' + (mode === 'room' ? 'room' : 'field') + '-' +
      d.getFullYear() + pad(d.getMonth() + 1) + pad(d.getDate()) + '-' + pad(d.getHours()) + pad(d.getMinutes()) + '.png';
    const a = document.createElement('a');
    a.href = url; a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    toast('PNG로 저장했어요');
  } catch (e) {
    toast('이 브라우저에서는 저장이 막혀 있어요');
  }
}

/* ────────────────────────── 10. UI 배선 ────────────────────────── */
const selActHandler = (e) => {
  const b = e.target.closest('button[data-act]');
  if (!b || b.disabled) return;
  const act = b.dataset.act;
  if (mode === 'field') {
    const bl = field.selected;
    if (!bl) return;
    if (act === 'up') changeBuildingFloors(bl, 1);
    if (act === 'down') changeBuildingFloors(bl, -1);
    if (act === 'rot-l') rotateBuilding(bl, -1);
    if (act === 'rot-r') rotateBuilding(bl, 1);
    if (act === 'enter') enterInterior(bl);
    if (act === 'del') removeBuilding(bl);
  } else {
    const it = room.selected;
    if (!it) return;
    if (act === 'rot-l') rotateItem(it, -1);
    if (act === 'rot-r') rotateItem(it, 1);
    if (act === 'dup') {
      const copy = addItem(it.type, it.x + 0.45, it.y, it.z + 0.45, it.ry, it.wall);
      selectItem(copy);
      toast('복제했어요');
    }
    if (act === 'del') removeItem(it);
  }
};

function wireUI() {
  $('modeField').addEventListener('click', () => setMode('field'));
  $('modeRoom').addEventListener('click', () => {
    if (mode === 'room') return;
    room.buildingId = room.buildingId || 'free';
    if (!room.buildingId) room.buildingId = 'free';
    loadRoomFor(room.buildingId, room.buildingType, true);
    updateRoomTitle();
    setMode('room', { force: true });
  });
  $('btnBackField').addEventListener('click', () => setMode('field'));
  $('btnHome').addEventListener('click', () => {
    if (mode === 'field') {
      const h = fieldHome(); setCamera(h.pos, h.target, h.fov, false);
    } else {
      const h = roomHome(); setCamera(h.pos, h.target, h.fov, false);
    }
  });
  $('selbar').addEventListener('click', selActHandler);
  $('btnCollect').addEventListener('click', collectIncome);
  $('btnEconomy').addEventListener('click', toggleEconomy);

  if ($('badges')) $('badges').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-b]');
    if (!btn) return;
    const id = btn.closest('.bdg').dataset.id;
    const d = parseInt(btn.dataset.b, 10);
    const before = badgePoints();
    field.badges[id] = clamp((field.badges[id] || 0) + d, 0, MAX_STEP);
    const after = badgePoints();
    syncFieldUI();
    saveField();
    refreshLandmarks();
    if (after > before) {
      const newly = BLD_UI.map((i) => BLD[i]).filter((s) => before < s.unlock && after >= s.unlock);
      const lm = LANDMARKS.filter((l) => before < l.unlock && after >= l.unlock);
      newly.forEach((s) => toast(s.emoji + ' ' + s.name + ' 해금! 이제 지을 수 있어요'));
      lm.forEach((l) => {
        toast(l.emoji + ' ' + l.name + ' 랜드마크가 나타났어요!');
        const obj = field[l.id];
        if (obj) burst(obj.position.x, obj.position.z, '#FFCE5C');
      });
    }
  });

  $('btnAutoRotate').addEventListener('click', () => {
    field.autoRotate = !field.autoRotate;
    if (mode === 'field') controls.autoRotate = field.autoRotate;
    syncFieldUI();
  });
  $('btnResetField').addEventListener('click', () => {
    field.buildings.slice().forEach((b) => { field.group.remove(b.g); disposeObj(b.g); });
    field.props.slice().forEach((p) => { field.group.remove(p.g); disposeObj(p.g); });
    field.buildings = [];
    field.props = [];
    field.seq = 1;
    field.badges = { kmong: 2, kdp: 2, upaper: 1, webtool: 1, stock: 1 };
    city.coins = CITY_START_COINS;
    city.collectAt = Date.now();
    createBuilding('house', 1, -SLOT, SLOT, 0);
    createBuilding('house', 2, -SLOT, 0, 0);
    if (typeUnlocked('cafe')) createBuilding('cafe', 1, SLOT, SLOT, 0);
    refreshRoads();
    refreshLandmarks(true);
    selectBuildingServer(null);
    saveField();
    refreshSign();
    toast('필드맵을 처음 상태로 되돌렸어요');
  });

  /* 방 패널 */
  const fs = $('floorSwatches');
  FLOOR_STYLES.forEach((f) => {
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'sw'; b.dataset.floor = f.id;
    b.style.background = f.css; b.title = f.name;
    b.innerHTML = '<span class="lb">' + f.name + '</span>';
    b.addEventListener('click', () => applyFloorStyle(f.id));
    fs.appendChild(b);
  });
  const ws = $('wallSwatches');
  WALL_COLORS.forEach((w) => {
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'sw'; b.dataset.wall = w.css;
    b.style.background = w.css; b.title = w.name;
    b.addEventListener('click', () => applyWallColor(w.css));
    ws.appendChild(b);
  });
  Array.from($('lightBtns').children).forEach((b) => {
    b.addEventListener('click', () => applyRoomLight(b.dataset.light));
  });
  const pbox = $('presets');
  PRESETS.forEach((p) => {
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'preset';
    b.innerHTML = '<span class="pe">' + p.emoji + '</span><span><b>' + p.name + '</b><span>' + p.desc + '</span></span>';
    b.addEventListener('click', () => applyPreset(p.id));
    pbox.appendChild(b);
  });
  $('btnShareField').addEventListener('click', shareNow);
  $('btnShareRoom').addEventListener('click', shareNow);
  $('btnShot').addEventListener('click', snapshot);
  $('btnSave').addEventListener('click', () => { saveRoom(); toast('이 브라우저에 저장했어요'); });
  $('btnLoad').addEventListener('click', () => {
    const map = LS.get(KEY_ROOMS, {}) || {};
    if (map[room.buildingId]) { applyLayout(map[room.buildingId]); toast('저장한 배치를 불러왔어요'); }
    else toast('저장된 배치가 없어요');
  });
  $('btnClear').addEventListener('click', () => {
    clearRoomItems();
    saveRoom();
    toast('방을 비웠어요. 가구를 골라 채워 보세요');
  });
}

/* ────────────────────────── 11. 루프 · 리사이즈 · 부팅 ────────────────────────── */
function resize() {
  const r = stageEl.getBoundingClientRect();
  const w = Math.max(1, Math.round(r.width));
  const h = Math.max(1, Math.round(r.height));
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
}

let running = true;
function loop() {
  requestAnimationFrame(loop);
  if (!running) return;
  const dt = Math.min(clock.getDelta(), 0.05);
  const t = clock.elapsedTime;
  stepTweens(dt);
  updateCameraTween(dt);
  if (controls) controls.update();
  if (scene) {
    if (mode === 'field') tickField(dt, t);
    else tickRoom(dt, t);
    renderer.render(scene, camera);
  }
}

function boot() {
  try {
    initRenderer();
  } catch (e) {
    $('loading').classList.add('hide');
    $('fallback').hidden = false;
    return;
  }
  resize();
  window.addEventListener('resize', resize);
  if (window.ResizeObserver) new ResizeObserver(resize).observe(stageEl);
  document.addEventListener('visibilitychange', () => { running = !document.hidden; });

  wireUI();
  bindFieldPointer();
  bindRoomPointer();
  buildOwnerPanel();
  revealOfficeLink();
  setInterval(syncCityHud, 1200);

  buildFieldScene();
  buildRoomScene();
  room.buildingId = 'free';
  applyPreset('dev', true);
  updateRoomTitle();

  scene = fieldScene;
  stageEl.dataset.mode = 'field';
  applyFieldCam(true);
  syncFieldUI();
  refreshSign();
  initFromHash().then((ok) => {
    if (!ok) return;
    refreshSign();
    if (mode === 'field') {
      applyFieldCam(true);
      syncFieldUI();
    }
    toast('공유된 필드맵을 불러왔어요');
  });

  setTimeout(() => {
    $('loading').classList.add('hide');
    setTimeout(() => { $('loading').style.display = 'none'; }, 450);
  }, 280);

  window.__clayCamSet = (px, py, pz, tx, ty, tz, fov) => setCamera({ x: px, y: py, z: pz }, { x: tx, y: ty, z: tz }, fov || 34, true);
  window.__clayCam = () => ({ p: camera.position.toArray().map((v) => +v.toFixed(2)), t: controls.target.toArray().map((v) => +v.toFixed(2)), fov: camera.fov, aspect: +camera.aspect.toFixed(2) });
  /* 자동 검증·스크린샷용 콘솔 API (칸 번지수는 -4~4 슬롯 단위) */
  window.__clayBuild = (type, gx, gz, floors) => {
    const b = createBuilding(type, floors || 1, (gx || 0) * SLOT, (gz || 0) * SLOT, 0);
    saveField(); refreshSign(); syncCityHud(); return b ? b.id : null;
  };
  window.__clayProp = (type, gx, gz) => {
    const p = createProp(type, (gx || 0) * SLOT, (gz || 0) * SLOT, 0);
    saveField(); syncCityHud(); return p ? p.id : null;
  };
  window.__clayClearField = () => {
    field.buildings.slice().forEach((b) => { field.group.remove(b.g); disposeObj(b.g); });
    field.props.slice().forEach((p) => { field.group.remove(p.g); disposeObj(p.g); });
    field.buildings = []; field.props = []; field.seq = 1;
    refreshRoads(); selectBuildingServer(null); saveField(); refreshSign();
  };
  window.__clayScreen = (x, y, z) => {
    const v = new THREE.Vector3(x, y || 0, z || 0).project(camera);
    const r = canvas.getBoundingClientRect();
    return { x: r.left + (v.x * 0.5 + 0.5) * r.width, y: r.top + (-v.y * 0.5 + 0.5) * r.height, behind: v.z > 1 };
  };
  window.__claySlot = (gx, gz) => window.__clayScreen((gx || 0) * SLOT, 0, (gz || 0) * SLOT);
  window.__clayDbg = () => ({
    popAt: field.popAt, mode, sim: city.mode, buildings: field.buildings.length,
    layer: !!$('coinLayer'), pops: document.querySelectorAll('.coin-pop').length,
  });
  window.__clayDiag.ready = true;
  requestAnimationFrame(loop);
}

boot();
