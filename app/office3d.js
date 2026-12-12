/*!
 * Wonseok Office — 3D 자율 캐릭터 오피스
 * Three.js r128 · 단일 페이지 오피스 대시보드의 오피스 탭을 담당한다.
 * 공개 저장소용: 손익·잔고·계좌·키·터널 등 민감정보를 담지 않는다.
 */
(function () {
  "use strict";

  var T = window.THREE;
  var stage = document.getElementById("office3d");
  var canvas = document.getElementById("officeCanvas");
  if (!T || !stage || !canvas) return;

  var COL = {
    floor: 0xF7E5D0, floorRim: 0xEAC8B2, wall: 0xFCF1E6, wallTrim: 0xEAD3C1,
    wood: 0xD09A64, woodDark: 0xAA7748, white: 0xFFFFFF, desk: 0xFCF4E8,
    mint: 0xB9E3CB, lilac: 0xCFC2EE, peach: 0xF5C6A6, rose: 0xF5BFD2,
    sky: 0xB8D5F2, butter: 0xF9D68A, cream: 0xFBF5EA,
    ink: 0x33405A, inkSoft: 0x5A6880, green: 0x5FBF8F, gold: 0xEFC15E,
    coral: 0xEF9C8C, navy: 0x1B2B45,
    pot: 0xD98F6C, leaf: 0x76BE7C, leaf2: 0x5AA86A
  };

  var renderer, scene, camera, clock, raycaster;
  var wrap, bubbleLayer, liveEl, tipEl, hoverStamp = 0;
  var clickables = [], chars = [], bubbles = [], blockers = [];
  var selectedRing = null, selectedKey = null;
  var pointer = { down: false, moved: false, x: 0, y: 0, sx: 0, sy: 0 };
  var cam = { az: Math.PI * 0.25, el: 0.57, zoom: 1.0, target: new T.Vector3(0, 0.5, 0) };
  var grid = null;
  var botRows = [
    { label: "NH 아침픽", mode: "LIVE", running: true }, { label: "업비트 4시간 스윙", mode: "LIVE", running: true },
    { label: "NH 스윙", mode: "DRY", running: true }, { label: "아침픽 모의", mode: "DRY", running: true },
    { label: "ETF 단타", mode: "DRY", running: true }, { label: "리드-래그 스캘퍼", mode: "DRY", running: true },
    { label: "미장 RSI2", mode: "DRY", running: false }, { label: "안전자산 로테이션", mode: "DRY", running: false }
  ];
  var botMeta = { fetched: false, live: 4, dry: 37, total: 41, running: 41, at: "" };
  var tickTex = null, tickCtx = null, tickOffset = 0, tickCanvas = null, tradeGlow = null;
  var liveTeam = {}, teamAsOf = "";
  var pulseMats = [], screenTex = [], lastNow = 0, paused = false, visible = true;

  /* ══════════════════════════════════════════════════════════
     기본 유틸
     ══════════════════════════════════════════════════════════ */
  function rnd(a, b) { return a + Math.random() * (b - a); }
  function pick(arr) { return arr[Math.floor(Math.random() * arr.length)]; }
  function lerp(a, b, t) { return a + (b - a) * t; }
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
  function ease(t) { return t * t * (3 - 2 * t); }

  function mat(color, opts) {
    var o = { color: color, roughness: 0.86, metalness: 0.02 };
    if (opts) for (var k in opts) o[k] = opts[k];
    return new T.MeshStandardMaterial(o);
  }
  var M = {};
  function m(key, color, opts) { if (!M[key]) M[key] = mat(color, opts); return M[key]; }

  function mesh(geo, material, x, y, z) {
    var ms = new T.Mesh(geo, material);
    if (x !== undefined) ms.position.set(x, y, z);
    ms.castShadow = true; ms.receiveShadow = true;
    return ms;
  }
  function box(w, h, d, material, x, y, z) {
    return mesh(new T.BoxGeometry(w, h, d), material, x, y, z);
  }

  function rrShape(w, h, r) {
    var s = new T.Shape(), x = -w / 2, y = -h / 2;
    r = Math.min(r, Math.min(w, h) / 2);
    s.moveTo(x + r, y);
    s.lineTo(x + w - r, y); s.quadraticCurveTo(x + w, y, x + w, y + r);
    s.lineTo(x + w, y + h - r); s.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
    s.lineTo(x + r, y + h); s.quadraticCurveTo(x, y + h, x, y + h - r);
    s.lineTo(x, y + r); s.quadraticCurveTo(x, y, x + r, y);
    return s;
  }
  // XZ 바닥판: w(x) × t(두께) × d(z)
  function slab(w, t, d, r, material) {
    var g = new T.ExtrudeGeometry(rrShape(w, d, r), {
      depth: t, bevelEnabled: true, bevelSegments: 2,
      bevelSize: Math.min(0.03, t * 0.3), bevelThickness: Math.min(0.03, t * 0.3), curveSegments: 6
    });
    g.center(); g.rotateX(-Math.PI / 2);
    return mesh(g, material);
  }
  // XY 패널: w × h × t
  function panel(w, h, t, r, material) {
    var g = new T.ExtrudeGeometry(rrShape(w, h, r), {
      depth: t, bevelEnabled: true, bevelSegments: 2,
      bevelSize: Math.min(0.02, t * 0.3), bevelThickness: Math.min(0.02, t * 0.3), curveSegments: 6
    });
    g.center();
    return mesh(g, material);
  }
  function cylinder(rt, rb, h, seg, material, x, y, z) {
    return mesh(new T.CylinderGeometry(rt, rb, h, seg), material, x, y, z);
  }
  function sphere(r, material, x, y, z, sx, sy, sz) {
    var sp = mesh(new T.SphereGeometry(r, 20, 16), material, x, y, z);
    sp.scale.set(sx || 1, sy || 1, sz || 1);
    return sp;
  }

  var shadowTex = null;
  function shadowPlane(w, d, op) {
    if (!shadowTex) {
      shadowTex = canvasTex(128, 128, function (c, cw, ch) {
        var gr = c.createRadialGradient(cw / 2, ch / 2, 5, cw / 2, ch / 2, cw / 2);
        gr.addColorStop(0, "rgba(74,56,40,0.55)");
        gr.addColorStop(0.55, "rgba(74,56,40,0.26)");
        gr.addColorStop(1, "rgba(74,56,40,0)");
        c.fillStyle = gr; c.fillRect(0, 0, cw, ch);
      });
    }
    var m2 = new T.Mesh(new T.PlaneGeometry(w, d), new T.MeshBasicMaterial({
      map: shadowTex, transparent: true, opacity: op || 1, depthWrite: false
    }));
    m2.rotation.x = -Math.PI / 2; m2.position.y = 0.086;
    m2.castShadow = false; m2.receiveShadow = false;
    return m2;
  }

  function deskProps(g, w) {
    var mugMat = mat(pick([0xFFFFFF, 0xF4C9AC, 0xCFE3D5, 0xE7D9F2]));
    g.add(cylinder(0.055, 0.048, 0.1, 12, mugMat, w * 0.31, 0.815, 0.16));
    var note = panel(0.3, 0.02, 0.22, 0.02, mat(0xFFFFFF));
    note.position.set(-w * 0.24, 0.8, 0.2); note.rotation.y = 0.22; g.add(note);
    g.add(box(0.06, 0.09, 0.06, mat(pick([0xE8A0A0, 0x8FB8D8, 0xE5C479])), -w * 0.36, 0.83, -0.16));
    var cup = cylinder(0.045, 0.045, 0.11, 10, mat(0x8C9AAF), w * 0.42, 0.84, -0.2);
    g.add(cup);
    g.add(cylinder(0.012, 0.012, 0.16, 6, mat(0xD9A05E), w * 0.42, 0.94, -0.2));
    g.add(sphere(0.1, mat(COL.leaf), w * 0.42, 1.04, -0.2, 1, 0.9, 1));
    if (Math.random() < 0.5) {
      g.add(box(0.2, 0.035, 0.26, mat(pick([0xE9D9C4, 0xD8E6F2, 0xF2DDE4])), -w * 0.05, 0.81, 0.24));
    }
  }

  /* 캔버스 텍스처 */
  function canvasTex(w, h, draw, opts) {
    var c = document.createElement("canvas");
    c.width = w; c.height = h;
    draw(c.getContext("2d"), w, h);
    var t = new T.CanvasTexture(c);
    t.anisotropy = 4;
    t.encoding = T.LinearEncoding;
    if (opts && opts.repeat) { t.wrapS = t.wrapT = T.RepeatWrapping; }
    return t;
  }
  function font(size, weight) {
    return (weight || 700) + " " + size + 'px "Apple SD Gothic Neo","Pretendard","Noto Sans KR","Malgun Gothic",system-ui,sans-serif';
  }

  /* 아이콘 드로잉 (픽셀 좌표) */
  function drawIcon(g, kind, cx, cy, s, color) {
    g.save(); g.translate(cx, cy); g.strokeStyle = color; g.fillStyle = color;
    g.lineWidth = Math.max(2, s * 0.09); g.lineCap = "round"; g.lineJoin = "round";
    if (kind === "dev") {
      g.strokeRect(-s * 0.45, -s * 0.32, s * 0.9, s * 0.6);
      g.beginPath(); g.moveTo(-s * 0.22, -s * 0.02); g.lineTo(-s * 0.06, s * 0.12); g.lineTo(-s * 0.22, s * 0.26);
      g.moveTo(s * 0.08, s * 0.02); g.lineTo(s * 0.24, -s * 0.12); g.stroke();
    } else if (kind === "security") {
      g.beginPath(); g.moveTo(0, -s * 0.44); g.lineTo(s * 0.38, -s * 0.26); g.lineTo(s * 0.34, s * 0.1);
      g.quadraticCurveTo(s * 0.3, s * 0.36, 0, s * 0.46); g.quadraticCurveTo(-s * 0.3, s * 0.36, -s * 0.34, s * 0.1);
      g.lineTo(-s * 0.38, -s * 0.26); g.closePath(); g.stroke();
      g.beginPath(); g.moveTo(-s * 0.14, 0); g.lineTo(-s * 0.02, s * 0.13); g.lineTo(s * 0.18, -s * 0.14); g.stroke();
    } else if (kind === "research") {
      g.beginPath(); g.moveTo(-s * 0.4, s * 0.34); g.lineTo(s * 0.4, s * 0.34); g.stroke();
      g.lineWidth = s * 0.15;
      g.beginPath(); g.moveTo(-s * 0.24, s * 0.28); g.lineTo(-s * 0.24, s * 0.02);
      g.moveTo(0, s * 0.28); g.lineTo(0, -s * 0.16); g.moveTo(s * 0.24, s * 0.28); g.lineTo(s * 0.24, -s * 0.32); g.stroke();
    } else if (kind === "trading") {
      g.lineWidth = Math.max(2, s * 0.08);
      [[-0.28, -0.05, 0.22], [0, 0.12, 0.34], [0.28, -0.2, 0.26]].forEach(function (c) {
        g.beginPath(); g.moveTo(c[0] * s, (c[1] - c[2] / 2) * s); g.lineTo(c[0] * s, (c[1] + c[2] / 2) * s); g.stroke();
        g.fillRect((c[0] - 0.055) * s, (c[1] - c[2] * 0.32) * s, s * 0.11, s * c[2] * 0.64);
      });
    } else if (kind === "content") {
      g.strokeRect(-s * 0.34, -s * 0.34, s * 0.42, s * 0.68);
      g.strokeRect(s * -0.02, -s * 0.28, s * 0.34, s * 0.6);
      g.beginPath(); g.moveTo(-s * 0.24, -s * 0.12); g.lineTo(-s * 0.06, -s * 0.12);
      g.moveTo(-s * 0.24, 0); g.lineTo(-s * 0.06, 0); g.moveTo(s * 0.06, -s * 0.06); g.lineTo(s * 0.22, -s * 0.06);
      g.moveTo(s * 0.06, s * 0.08); g.lineTo(s * 0.22, s * 0.08); g.stroke();
    } else if (kind === "lounge") {
      g.beginPath(); g.moveTo(-s * 0.34, -s * 0.1); g.lineTo(s * 0.24, -s * 0.1);
      g.bezierCurveTo(s * 0.34, s * 0.1, s * 0.3, s * 0.3, s * 0.18, s * 0.3);
      g.lineTo(-s * 0.24, s * 0.3); g.bezierCurveTo(-s * 0.38, s * 0.3, -s * 0.4, s * 0.06, -s * 0.34, -s * 0.1);
      g.stroke();
      g.beginPath(); g.moveTo(-s * 0.34, -s * 0.04); g.quadraticCurveTo(-s * 0.46, -s * 0.1, -s * 0.44, -s * 0.2);
      g.moveTo(s * 0.04, -s * 0.12); g.quadraticCurveTo(s * 0.1, -s * 0.34, 0, -s * 0.34); g.stroke();
    }
    g.restore();
  }

  /* ══════════════════════════════════════════════════════════
     씬 · 카메라 · 조명
     ══════════════════════════════════════════════════════════ */
  function init() {
    wrap = stage.querySelector(".office-canvas-wrap") || stage;
    bubbleLayer = document.getElementById("officeBubbles");
    liveEl = document.getElementById("officeLive");
    tipEl = document.getElementById("officeTip");

    try {
      renderer = new T.WebGLRenderer({ canvas: canvas, antialias: true, alpha: true, powerPreference: "high-performance" });
    } catch (e) {
      stage.classList.add("is-fallback");
      return;
    }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, window.innerWidth > 1100 ? 1.5 : 2));
    renderer.outputEncoding = T.LinearEncoding;
    renderer.toneMapping = T.NoToneMapping;
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = T.PCFSoftShadowMap;

    scene = new T.Scene();
    clock = new T.Clock();
    raycaster = new T.Raycaster();

    camera = new T.OrthographicCamera(-20, 20, 14, -14, 0.1, 220);
    placeCamera();

    var hemi = new T.HemisphereLight(0xFFF6EC, 0xD9C4B4, 0.22);
    scene.add(hemi);
    var amb = new T.AmbientLight(0xFFF3E6, 0.1);
    scene.add(amb);
    var sun = new T.DirectionalLight(0xFFF8EC, 0.72);
    sun.position.set(14, 26, 18);
    sun.castShadow = true;
    sun.shadow.mapSize.set(1024, 1024);
    var sc = sun.shadow.camera;
    sc.left = -20; sc.right = 20; sc.top = 20; sc.bottom = -20; sc.near = 1; sc.far = 70;
    sun.shadow.bias = -0.0006;
    sun.shadow.radius = 2.2;
    scene.add(sun);
    var fill = new T.DirectionalLight(0xD9ECFF, 0.1);
    fill.position.set(-16, 12, -8);
    scene.add(fill);

    buildRoom();
    buildZones();
    buildFurniture();
    buildCrew();
    buildGrid();
    bindEvents();
    resize();
    setInterval(updateLiveLine, 900);
    loadBotStatus();
    kickoff();
    animate();
  }

  function placeCamera() {
    var r = 70;
    camera.position.set(
      cam.target.x + r * Math.cos(cam.el) * Math.sin(cam.az),
      cam.target.y + r * Math.sin(cam.el),
      cam.target.z + r * Math.cos(cam.el) * Math.cos(cam.az)
    );
    camera.lookAt(cam.target);
    camera.updateMatrixWorld();
  }

  function fitCamera() {
    if (!wrap.clientWidth || !wrap.clientHeight) return;
    var pts = [], xs = [-13.55, 13.55], ys = [0, 3.45], zs = [-10.55, 10.55];
    for (var i = 0; i < 2; i++) for (var j = 0; j < 2; j++) for (var k = 0; k < 2; k++) {
      pts.push(new T.Vector3(xs[i], ys[j], zs[k]));
    }
    var inv = new T.Matrix4().copy(camera.matrixWorld).invert();
    var v = new T.Vector3(), mx = 0, my = 0;
    pts.forEach(function (p) {
      v.copy(p).applyMatrix4(inv);
      mx = Math.max(mx, Math.abs(v.x)); my = Math.max(my, Math.abs(v.y));
    });
    mx *= 1.01; my *= 1.035;
    var aspect = wrap.clientWidth / wrap.clientHeight;
    var halfW = mx, halfH = my;
    if (halfW / halfH < aspect) halfW = halfH * aspect; else halfH = halfW / aspect;
    camera.left = -halfW; camera.right = halfW; camera.top = halfH; camera.bottom = -halfH;
    camera.zoom = cam.zoom;
    camera.updateProjectionMatrix();
  }

  function resize() {
    if (!renderer) return;
    var w = wrap.clientWidth, h = wrap.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h, false);
    placeCamera();
    fitCamera();
  }

  /* ══════════════════════════════════════════════════════════
     방 · 벽 · 창문
     ══════════════════════════════════════════════════════════ */
  function buildRoom() {
    // 받침 슬래브
    var base = slab(27.4, 0.62, 21.4, 0.9, mat(COL.floorRim));
    base.position.set(0, -0.38, 0); base.castShadow = true; base.receiveShadow = true;
    scene.add(base);
    var floor = slab(26.2, 0.16, 20.2, 0.7, mat(COL.floor));
    floor.position.set(0, -0.02, 0); floor.receiveShadow = true;
    scene.add(floor);

    // 바닥 결 (밝은 오크 플랭크)
    var floorTex = canvasTex(512, 512, function (c, w, h) {
      c.fillStyle = "#F6E6D1"; c.fillRect(0, 0, w, h);
      var tones = ["#F7E8D4", "#F4E2CB", "#F8EBD9", "#F2DFC7", "#F6E5CF"];
      for (var row = 0; row < h; row += 42) {
        c.fillStyle = tones[(row / 42) % tones.length];
        c.fillRect(0, row, w, 40);
        c.strokeStyle = "rgba(196,166,136,.35)"; c.lineWidth = 2;
        c.beginPath(); c.moveTo(0, row + 41); c.lineTo(w, row + 41); c.stroke();
        for (var seg = (row % 84 ? 0 : 120); seg < w; seg += 220) {
          c.beginPath(); c.moveTo(seg, row); c.lineTo(seg, row + 40); c.stroke();
        }
        c.fillStyle = "rgba(255,255,255,.16)";
        c.fillRect(0, row + 4, w, 2);
      }
    }, { repeat: true });
    floorTex.wrapS = floorTex.wrapT = T.RepeatWrapping;
    floorTex.repeat.set(9, 7);
    var floorTop = new T.Mesh(new T.PlaneGeometry(25.9, 19.9), new T.MeshStandardMaterial({
      map: floorTex, roughness: 0.95, metalness: 0
    }));
    floorTop.rotation.x = -Math.PI / 2; floorTop.position.y = 0.062;
    floorTop.receiveShadow = true;
    scene.add(floorTop);

    // 바닥 타일 결 (은은한 선)
    var lineMat = new T.LineBasicMaterial({ color: 0xEADBCF, transparent: true, opacity: 0.5 });
    for (var x = -12; x <= 12; x += 3) {
      var g = new T.BufferGeometry().setFromPoints([new T.Vector3(x, 0.075, -9.9), new T.Vector3(x, 0.075, 9.9)]);
      scene.add(new T.Line(g, lineMat));
    }
    for (var z = -9; z <= 9; z += 3) {
      var g2 = new T.BufferGeometry().setFromPoints([new T.Vector3(-12.9, 0.075, z), new T.Vector3(12.9, 0.075, z)]);
      scene.add(new T.Line(g2, lineMat));
    }

    buildNorthWall();
    buildWestWall();

    // 남쪽 가장자리 화단 · 난간
    var edge = box(26, 0.34, 0.5, mat(0xF3DCCD), 0, 0.17, 10.0);
    scene.add(edge);
    for (var px = -12; px <= 12; px += 3) {
      var pot = cylinder(0.26, 0.3, 0.34, 10, mat(COL.pot), px, 0.42, 10.0);
      scene.add(pot);
      scene.add(sphere(0.26, mat(COL.leaf2), px, 0.72, 10.0, 1, 0.8, 1));
    }

    buildWallClock(-13.0, 2.35, -5.2);
    buildWallSign();
  }

  function windowFrame(cx, cy, w, h, wallZ) {
    var g = new T.Group();
    var frame = mat(0xFFFDFA, { roughness: 0.7 });
    var glass = new T.MeshStandardMaterial({
      color: 0xCDEBFA, roughness: 0.25, metalness: 0.05, transparent: true, opacity: 0.72,
      emissive: 0xBFE4F8, emissiveIntensity: 0.25
    });
    // 유리
    var pane = box(w - 0.16, h - 0.16, 0.05, glass, 0, 0, 0);
    pane.castShadow = false; pane.receiveShadow = false;
    g.add(pane);
    // 프레임
    g.add(box(w, 0.09, 0.16, frame, 0, h / 2, 0.03));
    g.add(box(w, 0.09, 0.16, frame, 0, -h / 2, 0.03));
    g.add(box(0.09, h, 0.16, frame, -w / 2, 0, 0.03));
    g.add(box(0.09, h, 0.16, frame, w / 2, 0, 0.03));
    g.add(box(0.06, h, 0.1, frame, 0, 0, 0.04));
    g.add(box(w, 0.05, 0.1, frame, 0, 0.12, 0.04));
    // 창밖 풍경 (구름)
    var view = canvasTex(256, 160, function (c, cw, chh) {
      var gr = c.createLinearGradient(0, 0, 0, chh);
      gr.addColorStop(0, "#BFE3F8"); gr.addColorStop(0.55, "#DDF1FC"); gr.addColorStop(1, "#F4FBFF");
      c.fillStyle = gr; c.fillRect(0, 0, cw, chh);
      c.fillStyle = "rgba(255,255,255,.88)";
      [[52, 52, 26], [78, 46, 20], [100, 58, 24], [186, 34, 18], [206, 40, 14]].forEach(function (cl) {
        c.beginPath(); c.arc(cl[0], cl[1], cl[2], 0, Math.PI * 2); c.fill();
      });
      c.fillStyle = "rgba(255,255,255,.5)"; c.fillRect(0, chh - 26, cw, 26);
    });
    var sky = new T.Mesh(new T.PlaneGeometry(w - 0.2, h - 0.2), new T.MeshBasicMaterial({ map: view }));
    sky.position.set(0, 0, -0.05);
    g.add(sky);
    g.position.set(cx, cy, wallZ);
    return g;
  }

  function buildNorthWall() {
    var wallMat = mat(COL.wall);
    var z = -10.15;
    // 하단 · 상단 띠
    scene.add(box(26.6, 0.95, 0.28, wallMat, 0, 0.47, z));
    scene.add(box(26.6, 1.1, 0.28, wallMat, 0, 2.95, z));
    // 기둥
    var cols = [-13.3, -10.1, -6.6, -3.1, 0.4, 1.6, 4.4, 7.6, 10.2, 13.3];
    cols.forEach(function (x) { scene.add(box(0.26, 3.5, 0.3, wallMat, x, 1.75, z)); });
    // 창문 (팀 뒤 벽)
    var wins = [
      [-11.7, 2.0, 2.9], [-8.35, 2.0, 2.9], [-4.85, 2.0, 2.7],
      [-1.55, 2.0, 2.6], [2.9, 2.0, 2.4], [6.0, 2.0, 2.8], [9.0, 2.0, 2.6],
      [11.75, 2.0, 2.2]
    ];
    wins.forEach(function (w) { scene.add(windowFrame(w[0], 1.92, w[2], 1.62, z + 0.16)); });
    // 걸레받이
    scene.add(box(26.6, 0.12, 0.34, mat(COL.wallTrim), 0, 0.06, z + 0.02));
    // 전구 줄 (따뜻한 조명)
    var pts = [];
    for (var i = 0; i <= 28; i++) {
      var x = -13 + i * (26 / 28);
      pts.push(new T.Vector3(x, 3.05 + Math.sin(i * 0.9) * 0.06, z + 0.2));
    }
    var curve = new T.CatmullRomCurve3(pts);
    var cable = new T.Mesh(new T.TubeGeometry(curve, 80, 0.012, 5, false), mat(0x6E6157));
    scene.add(cable);
    for (var j = 1; j < 28; j += 2) {
      var p = pts[j];
      var bulb = sphere(0.058, new T.MeshStandardMaterial({
        color: 0xFFE9B8, emissive: 0xFFD37A, emissiveIntensity: 1.5, roughness: 0.4
      }), p.x, p.y - 0.11, p.z);
      bulb.castShadow = false;
      scene.add(bulb);
    }
  }

  function buildWestWall() {
    var wallMat = mat(COL.wall);
    var x = -13.2;
    scene.add(box(0.28, 0.95, 14.9, wallMat, x, 0.47, -2.7));
    scene.add(box(0.28, 1.1, 14.9, wallMat, x, 2.95, -2.7));
    [-10.1, -5.8, -1.4, 3.0, 4.6].forEach(function (z) { scene.add(box(0.3, 3.5, 0.26, wallMat, x, 1.75, z)); });
    // 서쪽 창 2개 + 액자
    scene.add(windowFrameRot(-8.0, 2.0, 2.8, 1.6, x + 0.16));
    scene.add(windowFrameRot(-3.4, 2.0, 2.4, 1.6, x + 0.16));
    // 액자
    var art = canvasTex(256, 320, function (c, w, h) {
      c.fillStyle = "#FBF2E6"; c.fillRect(0, 0, w, h);
      c.fillStyle = "#CFE4D4"; c.beginPath(); c.arc(w * 0.62, h * 0.34, 46, 0, Math.PI * 2); c.fill();
      c.fillStyle = "#F2C3A8"; c.beginPath(); c.arc(w * 0.4, h * 0.58, 62, 0, Math.PI * 2); c.fill();
      c.fillStyle = "#B9D6E8"; c.fillRect(28, h * 0.7, w - 56, 18);
      c.fillStyle = "#9AA7B4"; c.font = font(18, 700); c.textAlign = "center";
      c.fillText("GOOD DAY", w / 2, h - 26);
    });
    var frame = box(0.1, 1.35, 1.05, mat(0xFFFDFA), x + 0.2, 2.05, 1.15);
    frame.rotation.y = Math.PI / 2; scene.add(frame);
    var artPlane = new T.Mesh(new T.PlaneGeometry(0.92, 1.2), new T.MeshBasicMaterial({ map: art }));
    artPlane.position.set(x + 0.27, 2.05, 1.15); artPlane.rotation.y = Math.PI / 2;
    scene.add(artPlane);
    scene.add(box(0.34, 0.12, 14.9, mat(COL.wallTrim), x + 0.02, 0.06, -2.7));
  }

  function windowFrameRot(cx, cy, w, h, wallX) {
    var g = windowFrame(0, 0, w, h, 0);
    var holder = new T.Group();
    holder.add(g);
    holder.position.set(wallX, cy, cx);
    holder.rotation.y = Math.PI / 2;
    return holder;
  }

  function buildWallClock(x, y, z) {
    var g = new T.Group();
    var body = cylinder(0.36, 0.36, 0.08, 26, mat(0xFFFDF9), 0, 0, 0);
    body.rotation.z = Math.PI / 2;
    g.add(body);
    var rim = mesh(new T.TorusGeometry(0.36, 0.035, 8, 26), mat(COL.woodDark), 0, 0, 0.05);
    rim.rotation.y = Math.PI / 2; g.add(rim);
    var face = new T.Mesh(new T.CircleGeometry(0.32, 26), new T.MeshBasicMaterial({ color: 0xFFFCF6 }));
    face.position.set(0.05, 0, 0); face.rotation.y = Math.PI / 2; g.add(face);
    var hh = box(0.012, 0.02, 0.16, mat(0x44506A), 0.07, 0.05, 0);
    var mm = box(0.012, 0.016, 0.24, mat(0x44506A), 0.075, 0, 0.03);
    mm.rotation.x = -0.6;
    g.add(hh); g.add(mm);
    g.position.set(x, y, z);
    g.rotation.y = Math.PI / 2;
    scene.add(g);
  }

  function buildWallSign() {
    var tex = canvasTex(1024, 180, function (c, w, h) {
      c.clearRect(0, 0, w, h);
      c.fillStyle = "#415064"; c.font = font(74, 800); c.textAlign = "center"; c.textBaseline = "middle";
      c.fillText("WONSEOK  OFFICE", w / 2, h / 2 - 6);
      c.fillStyle = "#8B98A8"; c.font = font(32, 600);
      c.fillText("AI 비서실 · 24h 오피스", w / 2, h / 2 + 58);
    });
    var p = new T.Mesh(new T.PlaneGeometry(4.6, 0.82), new T.MeshBasicMaterial({ map: tex, transparent: true }));
    p.position.set(0, 3.32, -9.99);
    scene.add(p);
  }

  /* ══════════════════════════════════════════════════════════
     구역 바닥 · 사인
     ══════════════════════════════════════════════════════════ */
  var ZONES = [
    { id: "dev", part: "hq", name: "개발팀", icon: "dev", color: COL.mint, edge: 0x96CCA9, sign: 0x4E9C79, rect: [-12.5, -9.45, -5.3, -4.55], signPos: [-8.9, 3.02, -6.9] },
    { id: "security", part: "queue", name: "보안·검증팀", icon: "security", color: COL.lilac, edge: 0xB0A0DC, sign: 0x8168B7, rect: [-4.85, -9.45, 0.45, -4.55], signPos: [-2.2, 3.12, -6.9] },
    { id: "research", part: "gemini", name: "리서치팀", icon: "research", color: COL.peach, edge: 0xE5A87F, sign: 0xC47A4E, rect: [0.95, -9.45, 8.9, -4.55], signPos: [3.2, 2.96, -6.9] },
    { id: "content", part: "kmong", name: "부업·콘텐츠팀", icon: "content", color: COL.rose, edge: 0xE69BB6, sign: 0xB35C86, rect: [-12.5, -2.45, -7.3, 3.6], signPos: [-9.9, 2.9, 0.5] },
    { id: "trading", part: "trading", name: "매매·관제팀", icon: "trading", color: COL.sky, edge: 0x94BCD9, sign: 0x3F76A8, rect: [3.3, -3.25, 12.45, 2.55], signPos: [7.9, 3.2, 1.9] },
    { id: "lounge", part: "lounge", name: "휴게실", icon: "lounge", color: COL.butter, edge: 0xE9BE61, sign: 0xBA8A38, rect: [-6.7, 3.15, 0.75, 8.8], signPos: [-3.0, 3.35, 5.9] }
  ];

  function buildZones() {
    ZONES.forEach(function (z) {
      var r = z.rect, w = r[2] - r[0], d = r[3] - r[1];
      var outer = slab(w + 0.28, 0.055, d + 0.28, 0.35, mat(z.edge));
      outer.position.set((r[0] + r[2]) / 2, 0.035, (r[1] + r[3]) / 2);
      outer.receiveShadow = true; outer.castShadow = false;
      scene.add(outer);
      var inner = slab(w, 0.06, d, 0.3, mat(z.color));
      inner.position.set((r[0] + r[2]) / 2, 0.048, (r[1] + r[3]) / 2);
      inner.receiveShadow = true; inner.castShadow = false;
      inner.userData.part = z.part; inner.userData.zone = z.id;
      scene.add(inner);
      clickables.push(inner);
      addZoneSign(z);
    });
    buildMeetingArea();
  }

  function addZoneSign(z) {
    var tex = canvasTex(640, 150, function (c, w, h) {
      c.clearRect(0, 0, w, h);
      var g = c.createLinearGradient(0, 0, 0, h);
      g.addColorStop(0, "#FFFFFF"); g.addColorStop(1, "#F4F7F4");
      c.fillStyle = g;
      c.beginPath();
      if (c.roundRect) { c.roundRect(4, 4, w - 8, h - 8, 68); c.fill(); }
      else c.fillRect(4, 4, w - 8, h - 8);
      c.strokeStyle = "#E4E9E6"; c.lineWidth = 4; c.stroke();
      c.fillStyle = rgbCss(z.sign);
      c.beginPath(); c.arc(74, h / 2, 40, 0, Math.PI * 2); c.fill();
      drawIcon(c, z.icon, 74, h / 2, 40, "#FFFFFF");
      c.fillStyle = "#2E3A4C"; c.font = font(58, 800); c.textAlign = "left"; c.textBaseline = "middle";
      c.fillText(z.name, 132, h / 2 + 2);
    });
    var sp = new T.Sprite(new T.SpriteMaterial({ map: tex, transparent: true, depthWrite: false }));
    var scale = z.id === "content" ? 2.5 : 2.2;
    sp.scale.set(scale, scale * 150 / 640, 1);
    sp.position.set(z.signPos[0], z.signPos[1], z.signPos[2]);
    sp.renderOrder = 5;
    scene.add(sp);
  }

  function rgbCss(n) { return "#" + n.toString(16).padStart(6, "0"); }

  function buildMeetingArea() {
    // 가운데 회의 테이블
    var g = new T.Group();
    g.add(shadowPlane(3.3, 3.3, 0.85));
    var rugTex = canvasTex(512, 512, function (c, w, h) {
      c.fillStyle = "#F6EDE1"; c.fillRect(0, 0, w, h);
      c.strokeStyle = "#E7D6C4"; c.lineWidth = 18;
      c.beginPath(); c.arc(w / 2, h / 2, w * 0.38, 0, Math.PI * 2); c.stroke();
      c.lineWidth = 6;
      c.beginPath(); c.arc(w / 2, h / 2, w * 0.27, 0, Math.PI * 2); c.stroke();
    });
    var rug = new T.Mesh(new T.CircleGeometry(3.2, 40), new T.MeshStandardMaterial({ map: rugTex, roughness: 1 }));
    rug.rotation.x = -Math.PI / 2; rug.position.set(-2.35, 0.078, -0.35); rug.receiveShadow = true;
    scene.add(rug);

    var top = cylinder(1.42, 1.42, 0.1, 36, mat(COL.wood), 0, 0.76, 0);
    var edge = cylinder(1.46, 1.46, 0.04, 36, mat(0xC08A57), 0, 0.8, 0);
    var leg = cylinder(0.18, 0.26, 0.72, 14, mat(0x8C6A4B), 0, 0.38, 0);
    g.add(top); g.add(edge); g.add(leg);
    g.position.set(-2.35, 0, -0.35);
    scene.add(g);
    blockers.push([-3.9, -1.9, -0.8, 1.2]);

    // 회의 테이블 위 소품
    var lab = new T.Mesh(new T.PlaneGeometry(1.1, 0.7), new T.MeshBasicMaterial({
      map: canvasTex(256, 160, function (c, w, h) {
        c.fillStyle = "#FFFFFF"; c.fillRect(0, 0, w, h);
        c.strokeStyle = "#D7DEE6"; c.strokeRect(10, 10, w - 20, h - 20);
        c.fillStyle = "#B9C4D2"; c.fillRect(24, 30, 70, 8); c.fillRect(24, 48, 120, 8);
        c.fillStyle = "#DCE6F1"; c.fillRect(24, 70, 90, 40);
        c.fillStyle = "#CFE3D5"; c.fillRect(130, 70, 90, 40);
      })
    }));
    lab.rotation.x = -Math.PI / 2; lab.rotation.z = 0.4; lab.position.set(-2.5, 0.82, -0.5);
    scene.add(lab);
    var mug = cylinder(0.075, 0.065, 0.12, 14, mat(0xF2F5F8), -1.55, 0.88, 0.1);
    scene.add(mug);
    var pot = cylinder(0.11, 0.14, 0.16, 14, mat(COL.pot), -3.05, 0.87, -0.75);
    scene.add(pot);
    scene.add(sphere(0.14, mat(COL.leaf), -3.05, 0.99, -0.75, 1, 0.8, 1));

    // 의자 5개
    for (var i = 0; i < 5; i++) {
      var a = i / 5 * Math.PI * 2 + 0.35;
      var cx = -2.35 + Math.sin(a) * 2.05, cz = -0.35 + Math.cos(a) * 2.05;
      var ch = simpleChair(cx, cz, Math.atan2(-Math.sin(a), -Math.cos(a)), [0xEAD9C7, 0xD9E6DC, 0xF3D9DF, 0xE1DCF3, 0xD8E7F2][i]);
      scene.add(ch);
    }

    // 이동식 화이트보드 (회의용)
    var wb = whiteboard(-4.75, 2.25, 2.4, 1.35, -Math.PI / 2);
    scene.add(wb);
    blockers.push([-5.0, 1.05, -4.45, 3.45]);

    // 회의실 사인
    var tex = canvasTex(520, 120, function (c, w, h) {
      c.clearRect(0, 0, w, h);
      c.fillStyle = "#FFFFFF"; c.beginPath();
      if (c.roundRect) { c.roundRect(4, 4, w - 8, h - 8, 54); c.fill(); } else c.fillRect(4, 4, w - 8, h - 8);
      c.strokeStyle = "#E5E9EF"; c.lineWidth = 4; c.stroke();
      c.fillStyle = "#6B7C92"; c.font = font(52, 800); c.textAlign = "center"; c.textBaseline = "middle";
      c.fillText("회의 테이블", w / 2, h / 2 + 2);
    });
    var sp = new T.Sprite(new T.SpriteMaterial({ map: tex, transparent: true, depthWrite: false }));
    sp.scale.set(2.0, 2.0 * 120 / 520, 1);
    sp.position.set(-2.35, 2.36, -0.35);
    scene.add(sp);
  }

  /* ══════════════════════════════════════════════════════════
     가구
     ══════════════════════════════════════════════════════════ */
  function simpleChair(x, z, yaw, color) {
    var g = new T.Group();
    g.add(slab(0.5, 0.07, 0.5, 0.12, mat(0xFFFDFA)).translateY(0.44));
    var seat = slab(0.46, 0.09, 0.46, 0.13, mat(color));
    seat.position.y = 0.45; g.add(seat);
    var back = panel(0.46, 0.52, 0.09, 0.12, mat(color));
    back.position.set(0, 0.73, -0.21); g.add(back);
    for (var i = 0; i < 4; i++) {
      var sx = i < 2 ? -0.2 : 0.2, sz = i % 2 ? -0.2 : 0.2;
      g.add(cylinder(0.022, 0.022, 0.44, 6, mat(0x8A7A6C), sx, 0.22, sz));
    }
    g.position.set(x, 0, z); g.rotation.y = yaw;
    return g;
  }

  function desk(x, z, w, d, yaw, color) {
    var g = new T.Group();
    g.add(shadowPlane(w + 0.5, d + 0.5, 0.9));
    var top = slab(w, 0.07, d, 0.1, mat(color || COL.desk));
    top.position.y = 0.75; g.add(top);
    var trim = box(w - 0.1, 0.03, d - 0.1, mat(0xEBD9C8), 0, 0.705, 0);
    g.add(trim);
    [[-w / 2 + 0.14, -d / 2 + 0.14], [w / 2 - 0.14, -d / 2 + 0.14], [-w / 2 + 0.14, d / 2 - 0.14], [w / 2 - 0.14, d / 2 - 0.14]].forEach(function (p) {
      g.add(cylinder(0.035, 0.045, 0.72, 8, mat(COL.woodDark), p[0], 0.36, p[1]));
    });
    g.position.set(x, 0, z); g.rotation.y = yaw || 0;
    return g;
  }

  var texCache = {};
  function monitorTexture(kind, seed) {
    var ck = kind + ":" + (seed % 3);
    if (texCache[ck]) return texCache[ck];
    var made = buildMonitorTexture(kind, seed);
    if (kind === "code") made.__code = true;
    texCache[ck] = made;
    return made;
  }
  function buildMonitorTexture(kind, seed) {
    if (kind === "code") {
      var t = canvasTex(512, 512, function (c, w, h) {
        c.fillStyle = "#101B2A"; c.fillRect(0, 0, w, h);
        c.fillStyle = "#15263B"; c.fillRect(0, 0, w, 38);
        ["#F06B6B", "#F2C15A", "#74C69D"].forEach(function (col, i) {
          c.beginPath(); c.arc(18 + i * 18, 19, 6, 0, Math.PI * 2); c.fillStyle = col; c.fill();
        });
        var cols = ["#7FD4F0", "#C7F0A8", "#F3C6E2", "#FFD98E", "#9FB7FF"];
        for (var i = 0; i < 34; i++) {
          var y = 62 + i * 13;
          if (y > h - 8) break;
          var indent = (i % 5 === 0) ? 0 : (i % 3) * 14 + 14;
          var segs = 1 + (i % 4);
          var x = 22 + indent;
          for (var s = 0; s < segs; s++) {
            var len = 30 + ((i * 37 + s * 53 + seed * 11) % 120);
            c.fillStyle = cols[(i + s) % cols.length];
            c.globalAlpha = 0.85;
            c.fillRect(x, y, len, 5);
            x += len + 10;
          }
        }
        c.globalAlpha = 1;
        c.fillStyle = "#6B86A8"; c.font = "600 15px ui-monospace,Menlo,monospace";
        c.fillText("office3d.js — running", 18, h - 10);
      }, { repeat: true });
      return t;
    }
    if (kind === "chart") {
      return canvasTex(512, 320, function (c, w, h) {
        c.fillStyle = "#F7FAFC"; c.fillRect(0, 0, w, h);
        c.strokeStyle = "#E4EAF1"; c.lineWidth = 1;
        for (var x = 0; x < w; x += 42) { c.beginPath(); c.moveTo(x, 0); c.lineTo(x, h); c.stroke(); }
        for (var y = 0; y < h; y += 36) { c.beginPath(); c.moveTo(0, y); c.lineTo(w, y); c.stroke(); }
        function line(color, amp, base, phase) {
          c.strokeStyle = color; c.lineWidth = 4; c.beginPath();
          for (var i = 0; i <= 40; i++) {
            var px = i / 40 * w;
            var py = base + Math.sin(i * 0.42 + phase) * amp + Math.sin(i * 0.17 + phase * 2) * amp * 0.5;
            i ? c.lineTo(px, py) : c.moveTo(px, py);
          }
          c.stroke();
        }
        line("#5FBF8F", 26, h * 0.62, 0.4);
        line("#7FA9E8", 18, h * 0.4, 1.7);
        line("#EFB26B", 12, h * 0.78, 2.6);
        c.fillStyle = "#55657A"; c.font = font(20, 800);
        c.fillText("RESEARCH BOARD", 22, 34);
        c.fillStyle = "#93A1B3"; c.font = font(14, 600);
        c.fillText("주간 자료 · 시장 · 리서치", 22, 56);
      });
    }
    if (kind === "security") {
      return canvasTex(512, 320, function (c, w, h) {
        c.fillStyle = "#F8F7FC"; c.fillRect(0, 0, w, h);
        c.fillStyle = "#7A63B8"; c.fillRect(0, 0, w, 46);
        c.fillStyle = "#FFFFFF"; c.font = font(22, 800); c.fillText("SECURITY CHECK", 20, 31);
        drawIcon(c, "security", 66, 118, 54, "#7A63B8");
        var rows = ["안전장치 3중 검수", "손절·한도 fail-closed", "키·계좌 로그 마스킹", "배포 전 테스트 통과"];
        rows.forEach(function (txt, i) {
          var y = 92 + i * 48;
          c.strokeStyle = "#D9D5EA"; c.lineWidth = 2; c.strokeRect(120, y - 20, 350, 36);
          c.fillStyle = "#5FBF8F"; c.font = font(20, 800); c.fillText("✓", 132, y + 5);
          c.fillStyle = "#4A5568"; c.font = font(18, 600); c.fillText(txt, 162, y + 5);
        });
        c.fillStyle = "#5FBF8F"; c.fillRect(120, 288, 118, 6);
        c.fillStyle = "#8B93A6"; c.font = font(14, 600); c.fillText("PASS  ·  ALL CHECKS", 252, 298);
      });
    }
    return canvasTex(512, 320, function (c, w, h) {
      c.fillStyle = "#FFF8EC"; c.fillRect(0, 0, w, h);
    });
  }

  function monitor(x, z, yaw, y, size, tex) {
    var g = new T.Group();
    var dark = mat(0x2B3344);
    g.add(cylinder(0.16, 0.2, 0.025, 16, dark, 0, 0.012, 0));
    g.add(cylinder(0.026, 0.03, 0.26, 8, dark, 0, 0.15, 0));
    var frame = panel(size * 1.62, size * 1.02, 0.045, 0.06, mat(0x303A4D));
    frame.position.set(0, 0.18 + size * 0.5, 0); g.add(frame);
    var screen = new T.Mesh(new T.PlaneGeometry(size * 1.5, size * 0.9), new T.MeshBasicMaterial({ map: tex }));
    screen.position.set(0, 0.18 + size * 0.5, 0.028); g.add(screen);
    // 뒷면 포인트 (카메라 쪽에서 보는 모니터 등)
    var backDot = new T.Mesh(new T.CircleGeometry(0.028, 10), new T.MeshBasicMaterial({ color: 0x8FB7D8 }));
    backDot.position.set(0, 0.18 + size * 0.5, -0.026); backDot.rotation.y = Math.PI; g.add(backDot);
    g.position.set(x, y || 0.78, z); g.rotation.y = yaw || 0;
    if (screenTex.indexOf(tex) === -1) screenTex.push(tex);
    return g;
  }

  function dualMonitors(x, z, yaw, tex) {
    var g = new T.Group();
    var m1 = monitor(-0.44, 0, 0, 0, 0.42, tex);
    var m2 = monitor(0.44, 0, 0.24, 0, 0.42, tex);
    g.add(m1); g.add(m2);
    g.position.set(x, 0.78, z); g.rotation.y = yaw || 0;
    return g;
  }

  function laptop(x, z, yaw, tex) {
    var g = new T.Group();
    var base = slab(0.42, 0.03, 0.3, 0.03, mat(0xDDE3EA));
    base.position.y = 0.015; g.add(base);
    var lid = panel(0.42, 0.28, 0.025, 0.03, mat(0xDDE3EA));
    lid.position.set(0, 0.14, -0.15); lid.rotation.x = -0.28; g.add(lid);
    var sc = new T.Mesh(new T.PlaneGeometry(0.37, 0.23), new T.MeshBasicMaterial({ map: tex }));
    sc.position.set(0, 0.145, -0.128); sc.rotation.x = -0.28; g.add(sc);
    g.position.set(x, 0.79, z); g.rotation.y = yaw || 0;
    return g;
  }

  function plant(x, z, s) {
    s = s || 1;
    var g = new T.Group();
    g.add(shadowPlane(0.8 * s, 0.8 * s, 0.7));
    g.add(cylinder(0.26 * s, 0.32 * s, 0.38 * s, 12, mat(COL.pot), 0, 0.19 * s, 0));
    g.add(cylinder(0.27 * s, 0.27 * s, 0.05 * s, 12, mat(0xC47F5F), 0, 0.38 * s, 0));
    var l1 = sphere(0.3 * s, mat(COL.leaf), 0, 0.62 * s, 0, 1, 0.9, 1);
    var l2 = sphere(0.22 * s, mat(COL.leaf2), 0.16 * s, 0.78 * s, 0.05 * s, 1, 0.9, 1);
    var l3 = sphere(0.2 * s, mat(COL.leaf), -0.16 * s, 0.8 * s, -0.04 * s, 1, 0.9, 1);
    g.add(l1); g.add(l2); g.add(l3);
    g.position.set(x, 0, z);
    return g;
  }

  function plantTall(x, z, s) {
    s = s || 1;
    var g = new T.Group();
    g.add(shadowPlane(0.9 * s, 0.9 * s, 0.75));
    g.add(cylinder(0.24 * s, 0.3 * s, 0.36 * s, 12, mat(0xE8E2D8), 0, 0.18 * s, 0));
    g.add(cylinder(0.04 * s, 0.05 * s, 0.9 * s, 8, mat(0x8C6A4B), 0, 0.7 * s, 0));
    for (var i = 0; i < 5; i++) {
      var a = i / 5 * Math.PI * 2;
      var leaf = sphere(0.22 * s, mat(i % 2 ? COL.leaf : COL.leaf2), Math.sin(a) * 0.25 * s, (1.0 + i * 0.06) * s, Math.cos(a) * 0.25 * s, 1.2, 0.55, 0.9);
      leaf.rotation.z = 0.5; leaf.rotation.y = a;
      g.add(leaf);
    }
    g.position.set(x, 0, z);
    return g;
  }

  function bookshelf(x, z, yaw, w, h) {
    var g = new T.Group();
    g.add(shadowPlane(w + 0.25, 0.6, 0.8));
    var wood = mat(COL.wood);
    g.add(box(w, h, 0.34, wood, 0, h / 2, 0));
    g.add(box(w - 0.1, h - 0.12, 0.3, mat(0xF7EEE3), 0, h / 2, 0.03));
    for (var s = 1; s < 4; s++) g.add(box(w - 0.1, 0.05, 0.32, wood, 0, s * h / 4, 0.04));
    var colors = [0xE58B7E, 0x7FB9A5, 0x8FA8D4, 0xE9C46A, 0xD89CC0, 0x9BC4A8, 0xC9A0E0];
    for (var i = 0; i < 4; i++) {
      var rowY = 0.14 + i * h / 4;
      var x0 = -w / 2 + 0.12;
      var n = 0;
      while (x0 < w / 2 - 0.16 && n < 14) {
        var bw = rnd(0.05, 0.1), bh = rnd(h / 4 - 0.16, h / 4 - 0.05);
        var bk = box(bw, bh, 0.2, mat(pick(colors)), x0 + bw / 2, rowY + bh / 2, 0.14);
        bk.rotation.z = Math.random() < 0.12 ? 0.16 : 0;
        g.add(bk); x0 += bw + 0.015; n++;
      }
    }
    g.position.set(x, 0, z); g.rotation.y = yaw || 0;
    return g;
  }

  function serverRack(x, z, yaw) {
    var g = new T.Group();
    g.add(shadowPlane(1.25, 1.0, 0.9));
    g.add(box(0.9, 1.7, 0.7, mat(0x3A4557), 0, 0.85, 0));
    g.add(box(0.82, 0.06, 0.62, mat(0x2B3444), 0, 1.72, 0));
    var ledMat = new T.MeshBasicMaterial({ color: 0x7CF2B0 });
    for (var i = 0; i < 8; i++) {
      var y = 0.28 + i * 0.16;
      g.add(box(0.66, 0.09, 0.02, mat(0x4B586D), 0, y, 0.355));
      var led = box(0.035, 0.035, 0.02, ledMat.clone(), -0.26, y, 0.37);
      led.userData.pulse = rnd(0.6, 2.2);
      pulseMats.push(led);
      g.add(led);
      g.add(box(0.16, 0.02, 0.02, mat(0x7386A0), 0.08, y, 0.37));
    }
    var glow = new T.PointLight(0x7CF2B0, 0.5, 3.2, 2);
    glow.position.set(0, 0.8, 0.6); g.add(glow);
    g.position.set(x, 0, z); g.rotation.y = yaw || 0;
    return g;
  }

  function whiteboard(x, z, w, h, yaw) {
    var g = new T.Group();
    g.add(shadowPlane(w + 0.3, 0.7, 0.7));
    var frame = box(w + 0.08, h + 0.08, 0.07, mat(0xE5E9EE), 0, h / 2, 0);
    g.add(frame);
    var tex = canvasTex(512, 400, function (c, cw, ch) {
      c.fillStyle = "#FFFFFF"; c.fillRect(0, 0, cw, ch);
      c.strokeStyle = "#DCE2EA"; c.lineWidth = 2; c.strokeRect(10, 10, cw - 20, ch - 20);
      c.fillStyle = "#B9C6D6"; c.font = font(22, 800); c.fillText("NEXT SPRINT", 26, 44);
      var notes = [["#FFF3B0", 30, 78, 110, 78], ["#CFE8FF", 158, 66, 120, 66], ["#FFD6DE", 300, 84, 100, 84], ["#D7F5DE", 70, 190, 130, 72], ["#E8DAFF", 226, 200, 112, 68]];
      notes.forEach(function (n) {
        c.fillStyle = n[0]; c.fillRect(n[1], n[2], n[3], n[4]);
        c.fillStyle = "rgba(80,90,110,.35)"; c.fillRect(n[1] + 10, n[2] + 16, n[3] - 30, 5); c.fillRect(n[1] + 10, n[2] + 28, n[3] - 50, 5);
      });
      c.strokeStyle = "#8FB8E8"; c.lineWidth = 8; c.beginPath();
      c.moveTo(40, 330); c.bezierCurveTo(150, 280, 240, 360, 340, 300); c.stroke();
    });
    var board = new T.Mesh(new T.PlaneGeometry(w, h), new T.MeshBasicMaterial({ map: tex }));
    board.position.set(0, h / 2, 0.042); g.add(board);
    var board2 = new T.Mesh(new T.PlaneGeometry(w, h), new T.MeshBasicMaterial({ map: tex }));
    board2.position.set(0, h / 2, -0.042); board2.rotation.y = Math.PI; g.add(board2);
    // 다리
    g.add(cylinder(0.02, 0.02, 0.8, 6, mat(0xB9C1CC), -w / 2 + 0.1, 0.4, 0));
    g.add(cylinder(0.02, 0.02, 0.8, 6, mat(0xB9C1CC), w / 2 - 0.1, 0.4, 0));
    g.add(box(w, 0.05, 0.24, mat(0xB9C1CC), 0, 0.06, 0));
    g.position.set(x, 0.75, z);
    g.rotation.y = yaw || 0;
    g.castShadow = true;
    return g;
  }

  function sofa(x, z, yaw) {
    var g = new T.Group();
    g.add(shadowPlane(2.7, 1.25, 0.95));
    var body = mat(0xE89088);
    var cushion = mat(0xF4B4AA);
    g.add(slab(2.25, 0.3, 0.9, 0.14, body).translateY(0.34));
    for (var i = 0; i < 3; i++) {
      var c = slab(0.56, 0.16, 0.78, 0.12, cushion);
      c.position.set(-0.6 + i * 0.6, 0.49, 0.02); c.rotation.x = -0.03; g.add(c);
    }
    var back = panel(2.25, 0.62, 0.24, 0.14, body);
    back.position.set(0, 0.72, -0.34); back.rotation.x = 0.08; g.add(back);
    [-1.15, 1.15].forEach(function (ax) {
      var arm = slab(0.24, 0.32, 0.9, 0.12, body);
      arm.position.set(ax, 0.59, 0); g.add(arm);
    });
    // 쿠션 2개
    var p1 = panel(0.36, 0.34, 0.12, 0.1, mat(0xFBE3C8));
    p1.position.set(-0.5, 0.68, -0.18); p1.rotation.z = 0.22; p1.rotation.x = 0.2; g.add(p1);
    var p2 = panel(0.32, 0.3, 0.12, 0.1, mat(0xCFE3D5));
    p2.position.set(0.55, 0.66, -0.16); p2.rotation.z = -0.16; p2.rotation.x = 0.2; g.add(p2);
    for (var l = 0; l < 4; l++) {
      g.add(cylinder(0.035, 0.035, 0.2, 6, mat(0x9C7A62), l < 2 ? -0.75 : 0.75, 0.1, l % 2 ? -0.34 : 0.34));
    }
    g.position.set(x, 0, z); g.rotation.y = yaw || 0;
    return g;
  }

  function armchair(x, z, yaw) {
    var g = new T.Group();
    g.add(shadowPlane(1.1, 1.1, 0.9));
    var body = mat(0x7FB8A4);
    g.add(slab(0.8, 0.3, 0.8, 0.14, body).translateY(0.33));
    g.add(slab(0.62, 0.16, 0.62, 0.12, mat(0xBFE0D2)).translateY(0.48));
    var back = panel(0.8, 0.6, 0.2, 0.14, body);
    back.position.set(0, 0.72, -0.3); g.add(back);
    [-0.42, 0.42].forEach(function (ax) {
      g.add(slab(0.16, 0.3, 0.8, 0.1, body).translateX(ax).translateY(0.55));
    });
    for (var l = 0; l < 4; l++) g.add(cylinder(0.03, 0.03, 0.2, 6, mat(0x8C6E58), l < 2 ? -0.3 : 0.3, 0.1, l % 2 ? -0.3 : 0.3));
    g.position.set(x, 0, z); g.rotation.y = yaw || 0;
    return g;
  }

  function coffeeTable(x, z, r) {
    var g = new T.Group();
    g.add(shadowPlane(r * 2.5, r * 2.5, 0.85));
    g.add(cylinder(r, r, 0.09, 30, mat(0xE9D9C6), 0, 0.45, 0));
    g.add(cylinder(r * 0.92, r * 0.92, 0.03, 30, mat(0xF7EFE3), 0, 0.5, 0));
    g.add(cylinder(0.07, 0.12, 0.42, 10, mat(0xA57B55), 0, 0.22, 0));
    g.add(cylinder(0.3, 0.34, 0.05, 18, mat(0xA57B55), 0, 0.03, 0));
    var cup = cylinder(0.06, 0.05, 0.1, 12, mat(0xFFFFFF), 0.22, 0.57, 0.08);
    g.add(cup);
    var cup2 = cylinder(0.06, 0.05, 0.1, 12, mat(0xF6D9C8), -0.18, 0.56, -0.14);
    g.add(cup2);
    var mag = panel(0.3, 0.04, 0.22, 0.02, mat(0x8FB4D6));
    mag.position.set(-0.05, 0.53, 0.18); mag.rotation.y = 0.4; g.add(mag);
    g.position.set(x, 0, z);
    return g;
  }

  function coffeeBar(x, z, w, yaw) {
    var g = new T.Group();
    g.add(shadowPlane(w + 0.4, 1.15, 0.95));
    g.add(slab(w, 0.08, 0.8, 0.08, mat(COL.wood)).translateY(0.93));
    g.add(box(w - 0.1, 0.86, 0.68, mat(0xF3E7D8), 0, 0.44, 0));
    g.add(box(w - 0.02, 0.06, 0.74, mat(0xD9C4AD), 0, 0.05, 0));
    // 백스플래시 + 메뉴
    g.add(box(w, 1.05, 0.08, mat(0xEADDD0), 0, 1.48, -0.34));
    var menu = canvasTex(512, 256, function (c, cw, ch) {
      c.fillStyle = "#33465C"; c.fillRect(0, 0, cw, ch);
      drawIcon(c, "lounge", 92, 66, 30, "#F7E9C9");
      c.fillStyle = "#F7E9C9"; c.font = font(44, 800); c.textAlign = "center";
      c.fillText("BREAK ROOM", cw / 2 + 30, 70);
      c.strokeStyle = "#8AA0B8"; c.lineWidth = 2; c.beginPath(); c.moveTo(70, 96); c.lineTo(cw - 70, 96); c.stroke();
      c.fillStyle = "#D7E3EF"; c.font = font(26, 600);
      c.fillText("COFFEE  ·  TEA  ·  WATER", cw / 2, 148);
      c.fillStyle = "#F2C66D"; c.font = font(22, 700);
      c.fillText("잠깐 쉬고 다시 집중", cw / 2, 196);
      c.fillStyle = "#9DAFBF"; c.font = font(18, 600);
      c.fillText("오피스 휴게실", cw / 2, 228);
    });
    var menuMesh = new T.Mesh(new T.PlaneGeometry(1.7, 0.85), new T.MeshBasicMaterial({ map: menu }));
    menuMesh.position.set(0, 1.62, -0.29); g.add(menuMesh);
    // 커피머신
    var cm = new T.Group();
    cm.add(box(0.62, 0.72, 0.46, mat(0x39465A), 0, 0.36, 0));
    cm.add(box(0.58, 0.2, 0.44, mat(0x222C3B), 0, 0.76, 0));
    cm.add(box(0.24, 0.08, 0.03, mat(0x8FE3B7), 0, 0.5, 0.235));
    cm.add(box(0.66, 0.05, 0.34, mat(0xB9C4D2), 0, 0.04, 0.05));
    var nozzle = cylinder(0.03, 0.03, 0.12, 8, mat(0xCBD4DF), 0, 0.33, 0.22);
    cm.add(nozzle);
    var miniCup = cylinder(0.06, 0.05, 0.09, 12, mat(0xFFFFFF), 0, 0.1, 0.2);
    cm.add(miniCup);
    cm.position.set(-w / 2 + 0.55, 0.97, 0);
    g.add(cm);
    // 유리컵 진열
    for (var i = 0; i < 4; i++) {
      var cup = cylinder(0.05, 0.04, 0.1, 10, mat(0xEAF4FA), 0.18 + i * 0.14, 1.02, -0.18);
      cup.material.transparent = true; cup.material.opacity = 0.85;
      g.add(cup);
    }
    // 케이크/스낵 접시
    g.add(cylinder(0.16, 0.16, 0.03, 18, mat(0xFFFFFF), w / 2 - 0.5, 1.0, 0.05));
    g.add(cylinder(0.09, 0.09, 0.1, 14, mat(0xEFC9A2), w / 2 - 0.5, 1.06, 0.05));
    g.position.set(x, 0, z); g.rotation.y = yaw || 0;
    return g;
  }

  function waterDispenser(x, z, yaw) {
    var g = new T.Group();
    g.add(shadowPlane(0.7, 0.65, 0.8));
    g.add(box(0.42, 0.95, 0.38, mat(0xEDF2F6), 0, 0.48, 0));
    g.add(cylinder(0.17, 0.17, 0.42, 16, new T.MeshStandardMaterial({
      color: 0x9FD3F0, roughness: 0.2, transparent: true, opacity: 0.85
    }), 0, 1.16, 0));
    g.add(box(0.1, 0.12, 0.04, mat(0x7B8CA0), 0, 0.7, 0.2));
    g.add(box(0.18, 0.04, 0.1, mat(0xC8D3DE), 0, 0.55, 0.22));
    g.position.set(x, 0, z); g.rotation.y = yaw || 0;
    return g;
  }

  function pendant(x, y, z, color) {
    var g = new T.Group();
    g.add(cylinder(0.008, 0.008, 4.4 - y, 5, mat(0x6B5B4E), 0, (4.4 - y) / 2 + y, 0));
    var shade = mesh(new T.ConeGeometry(0.32, 0.26, 20, 1, true), mat(color || 0xF3D9B8), 0, y, 0);
    shade.material.side = T.DoubleSide;
    g.add(shade);
    var bulb = sphere(0.1, new T.MeshStandardMaterial({ color: 0xFFF1C8, emissive: 0xFFD98A, emissiveIntensity: 1.6 }), 0, y - 0.08, 0);
    bulb.castShadow = false; g.add(bulb);
    g.position.set(x, 0, z);
    return g;
  }

  function cat(x, z, yaw) {
    var g = new T.Group();
    g.add(shadowPlane(0.85, 0.55, 0.6));
    var fur = mat(0xF0B26F);
    var body = sphere(0.26, fur, 0, 0.2, 0, 1.35, 0.8, 0.9);
    g.add(body);
    var head = sphere(0.17, fur, 0.3, 0.3, 0, 1, 0.95, 1);
    g.add(head);
    var ear1 = mesh(new T.ConeGeometry(0.07, 0.12, 8), fur, 0.36, 0.43, -0.08);
    var ear2 = mesh(new T.ConeGeometry(0.07, 0.12, 8), fur, 0.36, 0.43, 0.08);
    g.add(ear1); g.add(ear2);
    var eye = new T.Mesh(new T.CircleGeometry(0.012, 8), new T.MeshBasicMaterial({ color: 0x3B2E26 }));
    eye.position.set(0.46, 0.31, 0.06); eye.rotation.y = Math.PI / 2; g.add(eye);
    var tail = new T.Mesh(new T.TorusGeometry(0.16, 0.035, 6, 14, Math.PI * 1.1), fur);
    tail.position.set(-0.3, 0.14, 0.1); tail.rotation.x = Math.PI / 2; g.add(tail);
    g.position.set(x, 0, z); g.rotation.y = yaw || 0;
    return g;
  }

  function buildFurniture() {
    /* ── 개발팀 ─────────────────────────── */
    var d1 = desk(-10.6, -5.45, 3.1, 0.92, 0, COL.desk); scene.add(d1);
    scene.add(dualMonitors(-10.1, -5.5, Math.PI - 0.16, monitorTexture("code", 1)));
    scene.add(laptop(-9.25, -5.4, 0.32, monitorTexture("code", 2)));
    scene.add(simpleChair(-10.6, -6.25, 0, 0xCBE3D5));
    scene.add(simpleChair(-8.8, -6.25, 0, 0xE7D8C8));
    blockers.push([-12.2, -5.95, -9.0, -4.95]);
    scene.add(desk(-7.6, -8.35, 2.2, 0.9, 0, 0xF4E9DC));
    scene.add(dualMonitors(-7.6, -8.4, 0, monitorTexture("code", 3)));
    scene.add(serverRack(-6.45, -8.65, 0));
    blockers.push([-6.9, -8.9, -6.0, -8.4]);
    scene.add(bookshelf(-12.0, -8.2, Math.PI / 2, 2.5, 1.7));
    blockers.push([-12.35, -9.5, -11.65, -6.9]);
    scene.add(plant(-12.55, -4.9, 0.9));
    scene.add(plantTall(-5.55, -8.9, 1.0));
    // AI 코드 허브 홀로그램
    buildCodeHub(-6.9, -7.15);
    // 코드 스크린 (벽)
    var codeBig = new T.Mesh(new T.PlaneGeometry(3.0, 1.5), new T.MeshBasicMaterial({ map: monitorTexture("code", 4) }));
    codeBig.position.set(-9.3, 2.3, -9.96); scene.add(codeBig);
    screenTex.push(codeBig.material.map);

    /* ── 보안·검증팀 ─────────────────────── */
    scene.add(desk(-2.2, -5.4, 4.2, 0.92, 0, 0xF6EFE7));
    scene.add(dualMonitors(-2.98, -5.45, Math.PI - 0.16, monitorTexture("security", 0)));
    scene.add(monitor(-1.95, -5.45, Math.PI, 0.78, 0.34, monitorTexture("security", 1)));
    scene.add(laptop(-0.75, -5.4, -0.25, monitorTexture("code", 5)));
    scene.add(simpleChair(-3.35, -6.2, 0, 0xDCD3F0));
    scene.add(simpleChair(-2.1, -6.2, 0, 0xDCD3F0));
    scene.add(simpleChair(-0.75, -6.2, 0, 0xDCD3F0));
    blockers.push([-4.4, -5.9, -0.05, -4.95]);
    var secBoard = new T.Mesh(new T.PlaneGeometry(3.1, 1.55), new T.MeshBasicMaterial({ map: monitorTexture("security", 2) }));
    secBoard.position.set(-2.2, 2.3, -9.96); scene.add(secBoard);
    screenTex.push(secBoard.material.map);
    scene.add(serverRack(0.05, -8.6, -0.15));
    blockers.push([-0.42, -9.0, 0.5, -8.25]);
    scene.add(plant(-4.55, -8.95, 0.8));
    scene.add(plant(0.3, -4.95, 0.7));
    // 검증 방패 엠블럼
    var shield = new T.Mesh(new T.PlaneGeometry(0.75, 0.9), new T.MeshBasicMaterial({
      map: canvasTex(200, 240, function (c, w, h) {
        c.clearRect(0, 0, w, h);
        drawIcon(c, "security", w / 2, h / 2, 96, "#8B72C4");
      }), transparent: true
    }));
    shield.position.set(1.1, 2.55, -9.96); scene.add(shield);

    /* ── 리서치팀 ────────────────────────── */
    scene.add(desk(3.75, -5.6, 4.1, 1.0, 0, 0xF9EFE4));
    scene.add(laptop(2.75, -5.55, 0.2, monitorTexture("chart", 0)));
    scene.add(laptop(4.85, -5.55, -0.3, monitorTexture("chart", 1)));
    scene.add(monitor(3.8, -5.75, Math.PI, 0.78, 0.36, monitorTexture("chart", 2)));
    scene.add(simpleChair(2.75, -6.45, 0, 0xF2D6C3));
    scene.add(simpleChair(4.85, -6.45, 0, 0xF2D6C3));
    blockers.push([1.65, -6.15, 5.85, -5.08]);
    var chartBig = new T.Mesh(new T.PlaneGeometry(3.4, 1.65), new T.MeshBasicMaterial({ map: monitorTexture("chart", 3) }));
    chartBig.position.set(3.8, 2.3, -9.96); scene.add(chartBig);
    screenTex.push(chartBig.material.map);
    scene.add(bookshelf(1.3, -8.6, 0, 2.0, 1.45));
    blockers.push([0.3, -8.9, 2.3, -8.3]);
    // 폴리 자리 (리서치 데스크)
    scene.add(desk(5.65, -6.85, 1.7, 0.8, 0, 0xF9EFE4));
    scene.add(monitor(5.65, -6.9, Math.PI, 0.78, 0.36, monitorTexture("chart", 4)));
    scene.add(laptop(4.95, -6.8, 0.5, monitorTexture("chart", 5)));
    scene.add(simpleChair(5.65, -7.6, 0, 0xF2D6C3));
    blockers.push([4.75, -7.3, 6.5, -6.4]);
    // 자료 보드 (핀보드)
    var pinTex = canvasTex(420, 300, function (c, cw, ch) {
      c.fillStyle = "#FBF7EF"; c.fillRect(0, 0, cw, ch);
      c.strokeStyle = "#E9DCC8"; c.lineWidth = 10; c.strokeRect(5, 5, cw - 10, ch - 10);
      var notes = [["#F7D98E", 24, 30, 96, 64], ["#BFDDF5", 136, 24, 100, 58], ["#CFEBD8", 252, 36, 108, 62],
                   ["#F3C4D4", 40, 122, 120, 70], ["#DCCFF2", 178, 114, 96, 74], ["#F6E3B8", 290, 118, 96, 64],
                   ["#D7ECF7", 58, 216, 130, 56], ["#E3F1D9", 208, 214, 138, 58]];
      notes.forEach(function (n) {
        c.save(); c.translate(n[1] + n[3] / 2, n[2] + n[4] / 2); c.rotate((Math.random() - 0.5) * 0.08);
        c.fillStyle = n[0]; c.fillRect(-n[3] / 2, -n[4] / 2, n[3], n[4]);
        c.fillStyle = "rgba(90,100,120,.35)"; c.fillRect(-n[3] / 2 + 10, -n[4] / 2 + 16, n[3] - 28, 5);
        c.fillRect(-n[3] / 2 + 10, -n[4] / 2 + 28, n[3] - 46, 4);
        c.restore();
      });
      c.fillStyle = "#C7B9A6"; c.font = font(15, 700); c.fillText("RESEARCH MAP", 20, 290);
    });
    var pin = new T.Group();
    pin.add(box(2.0, 1.45, 0.08, mat(0xF4EADA), 0, 1.5, 0));
    var pinFace = new T.Mesh(new T.PlaneGeometry(1.86, 1.3), new T.MeshBasicMaterial({ map: pinTex }));
    pinFace.position.set(0, 1.5, 0.045); pin.add(pinFace);
    pin.add(cylinder(0.025, 0.03, 0.8, 6, mat(0xB9A78F), -0.7, 0.4, 0));
    pin.add(cylinder(0.025, 0.03, 0.8, 6, mat(0xB9A78F), 0.7, 0.4, 0));
    pin.position.set(1.55, 0, -6.9); pin.rotation.y = 0.25;
    scene.add(pin);
    scene.add(shadowPlane(2.2, 0.6, 0.6).translateX(1.55).translateZ(-6.9));
    blockers.push([0.55, -7.25, 2.55, -6.55]);
    // 지구본
    var globe = new T.Group();
    globe.add(cylinder(0.07, 0.09, 0.05, 12, mat(0x8A6A4E), 0, 0.02, 0));
    globe.add(cylinder(0.012, 0.012, 0.12, 6, mat(0x8A6A4E), 0, 0.1, 0));
    globe.add(sphere(0.15, mat(0x9FCFE8), 0, 0.26, 0));
    globe.add(mesh(new T.TorusGeometry(0.155, 0.008, 5, 20), mat(0xE3C88D), 0, 0.26, 0).rotateX(Math.PI / 2));
    globe.position.set(5.9, 0.8, -8.2); scene.add(globe);
    scene.add(plant(6.35, -4.9, 0.7));
    // 뮤즈 자리 (리서치팀 · 전략 리서치 데스크)
    scene.add(desk(7.55, -5.9, 1.9, 0.85, 0, 0xF7EEE6));
    scene.add(monitor(8.3, -6.25, Math.PI - 0.18, 0.78, 0.36, monitorTexture("chart", 9)));
    scene.add(laptop(6.95, -6.05, 0.45, monitorTexture("code", 9)));
    scene.add(box(0.24, 0.03, 0.3, mat(0xEDE6FA), 8.15, 0.79, -5.55));
    scene.add(cylinder(0.055, 0.048, 0.1, 12, mat(0xE4DDF6), 8.2, 0.815, -6.2));
    scene.add(simpleChair(7.55, -6.75, 0, 0xE7DCF3));
    blockers.push([6.55, -6.3, 8.55, -5.42]);
    // 전략 보드 (뮤즈 옆 아이디어 판)
    var stratTex = canvasTex(420, 300, function (c, cw, ch) {
      c.fillStyle = "#FBF9FF"; c.fillRect(0, 0, cw, ch);
      c.strokeStyle = "#E4DCF4"; c.lineWidth = 10; c.strokeRect(5, 5, cw - 10, ch - 10);
      c.fillStyle = "#6E5AA8"; c.font = font(26, 800); c.fillText("STRATEGY MAP", 22, 44);
      var notes = [["#E7DEF8", 24, 66, 108, 66], ["#D8F0E4", 146, 62, 96, 58], ["#FBEBC7", 256, 70, 116, 62],
                   ["#F6DDE8", 34, 152, 122, 70], ["#DDECF8", 176, 146, 104, 64], ["#E9F3D8", 292, 150, 92, 70]];
      notes.forEach(function (n) {
        c.fillStyle = n[0]; c.fillRect(n[1], n[2], n[3], n[4]);
        c.fillStyle = "rgba(94,82,132,.32)";
        c.fillRect(n[1] + 10, n[2] + 14, n[3] - 26, 5);
        c.fillRect(n[1] + 10, n[2] + 26, n[3] - 46, 4);
      });
      c.fillStyle = "#B3A7CD"; c.font = font(15, 700); c.fillText("부업 · 수익화 · 교차검증", 22, 284);
    });
    var strat = new T.Group();
    strat.add(box(1.5, 1.15, 0.07, mat(0xEFEAF9), 0, 1.2, 0));
    var stratFace = new T.Mesh(new T.PlaneGeometry(1.38, 1.02), new T.MeshBasicMaterial({ map: stratTex }));
    stratFace.position.set(0, 1.2, 0.04); strat.add(stratFace);
    strat.add(cylinder(0.022, 0.028, 0.64, 6, mat(0xC0B4D2), -0.55, 0.32, 0));
    strat.add(cylinder(0.022, 0.028, 0.64, 6, mat(0xC0B4D2), 0.55, 0.32, 0));
    strat.position.set(8.45, 0, -7.75); strat.rotation.y = -0.3;
    scene.add(strat);
    blockers.push([7.65, -8.05, 9.25, -7.45]);
    scene.add(plant(8.55, -4.95, 0.62));

    /* ── 부업·콘텐츠팀 ───────────────────── */
    scene.add(desk(-10.2, 2.75, 3.2, 0.95, 0, 0xFBF0E8));
    scene.add(dualMonitors(-9.82, 2.7, Math.PI - 0.16, monitorTexture("chart", 5)));
    scene.add(laptop(-8.9, 2.72, 0.3, monitorTexture("code", 6)));
    scene.add(simpleChair(-10.2, 1.95, 0, 0xF0CFD8));
    blockers.push([-11.85, 2.25, -8.45, 3.28]);
    scene.add(bookshelf(-12.05, -0.7, Math.PI / 2, 2.8, 1.85));
    blockers.push([-12.4, -2.2, -11.7, 0.85]);
    // 인쇄·포장 코너
    var printer = new T.Group();
    printer.add(box(0.62, 0.45, 0.52, mat(0xE8ECF1), 0, 0.24, 0));
    printer.add(box(0.5, 0.08, 0.4, mat(0xCBD3DC), 0, 0.5, 0));
    printer.add(box(0.2, 0.03, 0.3, mat(0xFFFFFF), 0.08, 0.55, 0.05));
    printer.add(box(0.1, 0.03, 0.03, mat(0x6DD3A0), -0.2, 0.34, 0.27));
    printer.position.set(-11.9, 0, 1.35); scene.add(printer);
    blockers.push([-12.3, 1.0, -11.5, 1.7]);
    // 택배 상자
    var bx1 = box(0.46, 0.34, 0.4, mat(0xD8B48A), -11.85, 0.17, 2.5); scene.add(bx1);
    var bx2 = box(0.34, 0.26, 0.32, mat(0xE3C7A2), -11.2, 0.13, 2.55); scene.add(bx2);
    // 콘텐츠 존 안쪽 스튜디오 선반 · 소품
    scene.add(bookshelf(-8.05, -1.35, 0, 1.8, 1.5));
    blockers.push([-8.95, -1.65, -7.15, -1.05]);
    var sampleTable = desk(-8.5, 1.65, 1.7, 0.75, 0, 0xF6E7DA);
    scene.add(sampleTable);
    scene.add(laptop(-8.7, 1.6, 0.6, monitorTexture("chart", 8)));
    blockers.push([-9.35, 1.25, -7.65, 2.05]);
    // 낮은 진열장 (KDP·유페이퍼 책)
    var disp = new T.Group();
    disp.add(box(1.8, 0.12, 0.42, mat(0xE9D6C3), 0, 0.5, 0));
    disp.add(box(1.7, 0.5, 0.36, mat(0xFAF3E8), 0, 0.25, 0));
    for (var bi = 0; bi < 6; bi++) {
      disp.add(box(0.16, 0.26, 0.05, mat([0xE6A1B2, 0x9CC3DE, 0xE7CE8B, 0xA8D3B5, 0xC9B3E0, 0xF0B49C][bi]), -0.65 + bi * 0.24, 0.62, 0));
      disp.children[disp.children.length - 1].rotation.x = -0.25;
    }
    disp.position.set(-7.85, 0, 2.85); disp.rotation.y = -0.35;
    scene.add(disp);
    blockers.push([-8.7, 2.45, -7.1, 3.25]);
    // 콘텐츠 보드
    var conBoard = new T.Mesh(new T.PlaneGeometry(2.6, 1.4), new T.MeshBasicMaterial({
      map: canvasTex(512, 300, function (c, w, h) {
        c.fillStyle = "#FFF7F2"; c.fillRect(0, 0, w, h);
        c.strokeStyle = "#F0D9E4"; c.lineWidth = 8; c.strokeRect(6, 6, w - 12, h - 12);
        c.fillStyle = "#8C5A76"; c.font = font(28, 800); c.fillText("CONTENT STUDIO", 24, 44);
        var covers = [["#F6C9D3", 26, 70, 92, 124], ["#CFE4F7", 134, 70, 92, 124], ["#D9F0D9", 242, 70, 92, 124], ["#F7E6B8", 350, 70, 92, 124]];
        covers.forEach(function (k, i) {
          c.fillStyle = k[0]; c.fillRect(k[1], k[2], k[3], k[4]);
          c.fillStyle = "rgba(80,70,90,.4)"; c.fillRect(k[1] + 10, k[2] + 14, k[3] - 20, 7);
          c.fillRect(k[1] + 10, k[2] + 28, k[3] - 40, 5);
          c.fillStyle = "#FFFFFF"; c.fillRect(k[1] + 10, k[2] + k[4] - 24, k[3] - 20, 12);
        });
        c.fillStyle = "#B08A9E"; c.font = font(18, 600);
        c.fillText("KDP · 크몽 · 유페이퍼 · 스톡", 26, 224);
        c.fillStyle = "#8DB9A5"; c.fillRect(26, 240, 210, 6);
      })
    }));
    conBoard.position.set(-13.06, 2.35, 2.0); conBoard.rotation.y = Math.PI / 2; scene.add(conBoard);

    /* ── 매매·관제팀 ─────────────────────── */
    buildTicker(8.0, -3.02);
    scene.add(desk(6.9, 1.75, 5.2, 0.95, 0, 0xEAF1F8));
    scene.add(dualMonitors(5.72, 1.7, Math.PI - 0.16, monitorTexture("chart", 6)));
    scene.add(monitor(7.34, 1.7, Math.PI - 0.16, 0.78, 0.36, monitorTexture("chart", 7)));
    scene.add(dualMonitors(8.92, 1.7, Math.PI - 0.16, monitorTexture("code", 7)));
    scene.add(simpleChair(5.4, 0.95, 0, 0xD3E4F2));
    scene.add(simpleChair(7.0, 0.95, 0, 0xD3E4F2));
    scene.add(simpleChair(8.6, 0.95, 0, 0xD3E4F2));
    blockers.push([4.25, 1.25, 9.55, 2.25]);
    // 쓰론 자리
    scene.add(desk(11.0, 1.75, 2.0, 0.9, 0, 0xE9F0F7));
    scene.add(dualMonitors(11.32, 1.7, Math.PI - 0.16, monitorTexture("chart", 8)));
    scene.add(simpleChair(11.0, 0.95, 0, 0xE2D8C4));
    blockers.push([9.95, 1.25, 12.05, 2.2]);
    // 시세 홀로그램 테이블
    buildMarketHolo(11.2, -1.0);
    scene.add(plant(12.15, 2.3, 0.8));
    scene.add(plant(3.7, -2.7, 0.75));
    // LED 스트립
    var led = box(4.9, 0.04, 0.03, new T.MeshBasicMaterial({ color: 0x6FE3B0 }), 6.9, 0.73, 1.27);
    scene.add(led);
    pulseMats.push(led);

    // 복도 러너
    var runnerTex = canvasTex(256, 512, function (c, w, h) {
      c.fillStyle = "#EFE1D2"; c.fillRect(0, 0, w, h);
      c.strokeStyle = "#E4D2BE"; c.lineWidth = 10; c.strokeRect(6, 6, w - 12, h - 12);
      c.strokeStyle = "#EADCC9"; c.lineWidth = 2;
      for (var y = 30; y < h; y += 34) { c.beginPath(); c.moveTo(18, y); c.lineTo(w - 18, y); c.stroke(); }
    });
    var runner = new T.Mesh(new T.PlaneGeometry(0.95, 7.4), new T.MeshStandardMaterial({ map: runnerTex, roughness: 1 }));
    runner.rotation.x = -Math.PI / 2; runner.position.set(-5.02, 0.085, -1.1); runner.receiveShadow = true;
    scene.add(runner);
    var runner2 = new T.Mesh(new T.PlaneGeometry(8.4, 0.85), new T.MeshStandardMaterial({ map: runnerTex, roughness: 1 }));
    runner2.rotation.x = -Math.PI / 2; runner2.rotation.z = Math.PI / 2;
    runner2.position.set(-1.1, 0.086, -3.9); runner2.receiveShadow = true;
    scene.add(runner2);

    // 리딩 라운지 (앞쪽 오른편)
    var readRugTex = canvasTex(512, 420, function (c, w, h) {
      c.fillStyle = "#DDE8F1"; c.fillRect(0, 0, w, h);
      c.strokeStyle = "#C4D7E6"; c.lineWidth = 16; c.strokeRect(10, 10, w - 20, h - 20);
      c.strokeStyle = "#CEDEEA"; c.lineWidth = 8;
      for (var y2 = 50; y2 < h - 30; y2 += 46) { c.beginPath(); c.moveTo(30, y2); c.lineTo(w - 30, y2); c.stroke(); }
      c.fillStyle = "rgba(255,255,255,.45)"; c.beginPath(); c.arc(w / 2, h / 2, 110, 0, Math.PI * 2); c.fill();
    });
    var readRug = new T.Mesh(new T.PlaneGeometry(4.4, 3.4), new T.MeshStandardMaterial({ map: readRugTex, roughness: 1 }));
    readRug.rotation.x = -Math.PI / 2; readRug.position.set(7.7, 0.087, 6.3); readRug.receiveShadow = true;
    scene.add(readRug);
    scene.add(armchair(5.9, 5.6, -0.35));
    scene.add(armchair(5.9, 7.0, 0.35));
    blockers.push([5.3, 5.1, 6.5, 6.1]);
    blockers.push([5.3, 6.5, 6.5, 7.5]);
    scene.add(coffeeTable(7.0, 6.3, 0.6));
    blockers.push([6.4, 5.7, 7.6, 6.9]);
    var readLamp = new T.Group();
    readLamp.add(cylinder(0.2, 0.24, 0.05, 14, mat(0x8C7A68), 0, 0.02, 0));
    readLamp.add(cylinder(0.018, 0.018, 1.6, 8, mat(0x8C7A68), 0, 0.8, 0));
    var rshade = mesh(new T.ConeGeometry(0.26, 0.28, 18, 1, true), mat(0xDCE8F1), 0, 1.66, 0);
    rshade.material.side = T.DoubleSide; readLamp.add(rshade);
    var rbulb = sphere(0.08, new T.MeshStandardMaterial({ color: 0xFFF6DA, emissive: 0xFFE0A0, emissiveIntensity: 1.2 }), 0, 1.6, 0);
    rbulb.castShadow = false; readLamp.add(rbulb);
    readLamp.position.set(9.7, 0, 7.6); scene.add(readLamp);
    scene.add(plantTall(11.6, 8.7, 1.05));
    scene.add(plant(9.9, 4.7, 0.75));
    scene.add(plant(10.8, 9.0, 0.7));
    // 조용한 작업 코너 (오른쪽 앞)
    var quietRugTex = canvasTex(256, 220, function (c, w, h) {
      c.fillStyle = "#F1E2E7"; c.fillRect(0, 0, w, h);
      c.strokeStyle = "#E3CBD4"; c.lineWidth = 10; c.strokeRect(6, 6, w - 12, h - 12);
      c.strokeStyle = "#EAD7DE"; c.lineWidth = 5;
      for (var qx = 30; qx < w - 20; qx += 40) { c.beginPath(); c.moveTo(qx, 18); c.lineTo(qx, h - 18); c.stroke(); }
    });
    var quietRug = new T.Mesh(new T.PlaneGeometry(3.2, 2.7), new T.MeshStandardMaterial({ map: quietRugTex, roughness: 1 }));
    quietRug.rotation.x = -Math.PI / 2; quietRug.position.set(10.3, 0.087, 7.0); quietRug.receiveShadow = true;
    scene.add(quietRug);
    scene.add(desk(10.5, 8.0, 2.0, 0.8, 0, 0xF8F1E7));
    scene.add(simpleChair(10.5, 7.25, 0, 0xE2D8EC));
    scene.add(laptop(10.2, 7.95, 0.25, monitorTexture("code", 8)));
    blockers.push([9.45, 7.55, 11.55, 8.45]);
    scene.add(bookshelf(12.15, 6.0, -Math.PI / 2, 2.2, 1.6));
    blockers.push([11.7, 4.85, 12.45, 7.15]);
    scene.add(plantTall(12.1, 9.0, 1.0));
    scene.add(plant(9.2, 8.4, 0.7));

    // 창가 벤치
    var bench2 = new T.Group();
    bench2.add(slab(2.4, 0.14, 0.55, 0.12, mat(0xE7D2BE)).translateY(0.42));
    bench2.add(slab(2.4, 0.42, 0.1, 0.08, mat(0xDCC3AB)).translateY(0.66).translateZ(-0.22));
    [[-1.0, 0.18], [1.0, 0.18], [-1.0, -0.18], [1.0, -0.18]].forEach(function (bp) {
      bench2.add(cylinder(0.03, 0.035, 0.4, 6, mat(0x8C6A4B), bp[0], 0.2, bp[1]));
    });
    bench2.position.set(4.6, 0, 9.2);
    scene.add(bench2);
    scene.add(shadowPlane(2.8, 0.9, 0.7).translateX(4.6).translateZ(9.2).translateY(0.086));
    blockers.push([3.3, 8.9, 5.9, 9.55]);
    scene.add(cylinder(0.22, 0.26, 0.12, 14, mat(0xE7D2BE), 3.9, 0.06, 9.2));

    // 입구 웰컴 코너
    var matTex = canvasTex(256, 128, function (c, w, h) {
      c.fillStyle = "#E9D9C4"; c.fillRect(0, 0, w, h);
      c.strokeStyle = "#D6C0A4"; c.lineWidth = 6; c.strokeRect(8, 8, w - 16, h - 16);
      c.fillStyle = "#A98D6E"; c.font = font(30, 800); c.textAlign = "center";
      c.fillText("WELCOME", w / 2, 62);
      c.fillStyle = "#BCA585"; c.font = font(16, 700);
      c.fillText("AI OFFICE", w / 2, 88);
    });
    var mat2 = new T.Mesh(new T.PlaneGeometry(2.4, 1.2), new T.MeshStandardMaterial({ map: matTex, roughness: 1 }));
    mat2.rotation.x = -Math.PI / 2; mat2.position.set(0.2, 0.09, 8.9); mat2.receiveShadow = true;
    scene.add(mat2);
    // 벤치
    var bench = new T.Group();
    bench.add(slab(2.0, 0.12, 0.55, 0.12, mat(0xD9A877)).translateY(0.42));
    bench.add(slab(2.0, 0.5, 0.1, 0.08, mat(0xC98F5C)).translateY(0.66).translateZ(-0.22));
    [[-0.85, 0.18], [0.85, 0.18], [-0.85, -0.18], [0.85, -0.18]].forEach(function (bp) {
      bench.add(cylinder(0.03, 0.035, 0.4, 6, mat(0x8C6A4B), bp[0], 0.2, bp[1]));
    });
    bench.position.set(-8.2, 0, 9.15);
    scene.add(bench);
    scene.add(shadowPlane(2.4, 0.9, 0.7).translateX(-8.2).translateZ(9.15).translateY(0.086));
    blockers.push([-9.2, 8.85, -7.2, 9.5]);
    scene.add(plant(-6.9, 9.15, 0.9));
    scene.add(plant(1.9, 9.15, 0.8));

    // 포인트 가구
    var stool = cylinder(0.24, 0.28, 0.38, 14, mat(0xE9B7A6), 1.35, 0.2, 2.15);
    scene.add(stool);
    scene.add(cylinder(0.2, 0.24, 0.34, 12, mat(0xC9DCCB), 1.9, 0.18, 2.5));
    scene.add(plant(2.6, 2.35, 0.7));

    /* ── 가양 퀵샵 스튜디오 ─────────────── */
    buildGayangZone(-9.95, 6.35);

    /* ── 휴게실 ──────────────────────────── */
    buildLounge();
  }

  function buildCodeHub(x, z) {
    var g = new T.Group();
    g.add(shadowPlane(1.9, 1.9, 0.9));
    g.add(cylinder(0.7, 0.8, 0.16, 24, mat(0xE6EEF7), 0, 0.08, 0));
    g.add(cylinder(0.16, 0.22, 0.9, 12, mat(0x8FA5BC), 0, 0.55, 0));
    var core = mesh(new T.IcosahedronGeometry(0.28, 0), new T.MeshStandardMaterial({
      color: 0x7FF0C4, emissive: 0x45D69A, emissiveIntensity: 0.9, roughness: 0.3, metalness: 0.2
    }), 0, 1.15, 0);
    core.userData.spin = true;
    g.add(core);
    var ring = mesh(new T.TorusGeometry(0.42, 0.02, 6, 30), new T.MeshBasicMaterial({ color: 0x8CE7C4, transparent: true, opacity: 0.7 }), 0, 1.15, 0);
    ring.rotation.x = Math.PI / 2.4; ring.userData.spin = true;
    g.add(ring);
    var holo = new T.Mesh(new T.PlaneGeometry(1.5, 0.9), new T.MeshBasicMaterial({
      map: monitorTexture("code", 9), transparent: true, opacity: 0.8, side: T.DoubleSide
    }));
    holo.position.set(0.05, 1.72, 0); holo.rotation.y = -0.35;
    holo.userData.float = true;
    g.add(holo);
    g.position.set(x, 0, z);
    scene.add(g);
    blockers.push([x - 0.75, z - 0.75, x + 0.75, z + 0.75]);
    hubCore = core; hubHolo = holo;
  }

  var hubCore = null, hubHolo = null;

  function buildMarketHolo(x, z) {
    var g = new T.Group();
    g.add(shadowPlane(1.8, 1.8, 0.85));
    g.add(cylinder(0.72, 0.8, 0.1, 24, mat(0x30405A), 0, 0.05, 0));
    g.add(cylinder(0.58, 0.58, 0.03, 24, new T.MeshBasicMaterial({ color: 0x5FA9D8, transparent: true, opacity: 0.5 }), 0, 0.11, 0));
    // 캔들 차트 홀로그램
    var bars = [0.5, 0.9, 0.7, 1.2, 1.0, 1.5, 1.3, 1.7, 1.45, 1.9, 1.6, 2.0];
    bars.forEach(function (h, i) {
      var up = i % 3 !== 1;
      var bar = box(0.09, h * 0.33, 0.09, new T.MeshBasicMaterial({
        color: up ? 0x63E0A5 : 0xF08C8C, transparent: true, opacity: 0.75
      }), -0.55 + i * 0.1, 0.12 + h * 0.165, 0);
      bar.castShadow = false;
      g.add(bar);
    });
    g.position.set(x, 0, z);
    scene.add(g);
    blockers.push([x - 0.85, z - 0.85, x + 0.85, z + 0.85]);
  }

  function buildGayangCorner(x, z) {
    var g = new T.Group();
    g.add(shadowPlane(1.5, 1.5, 0.8));
    g.add(cylinder(0.55, 0.6, 0.05, 24, mat(0xDCE6EF), 0, 0.75, 0));
    g.add(cylinder(0.08, 0.1, 0.75, 10, mat(0xA9B6C4), 0, 0.38, 0));
    // 미니 카 (브랜드 없는 클레이카)
    var car = new T.Group();
    car.add(slab(0.62, 0.16, 0.3, 0.08, mat(0x7EA7C9)).translateY(0.1));
    var cab = slab(0.32, 0.13, 0.27, 0.07, mat(0xBBD8EC));
    cab.position.set(-0.04, 0.22, 0); car.add(cab);
    [[-0.2, -0.13], [0.2, -0.13], [-0.2, 0.13], [0.2, 0.13]].forEach(function (p) {
      var wheel = mesh(new T.CylinderGeometry(0.055, 0.055, 0.04, 12), mat(0x37404E), p[0], 0.06, p[1]);
      wheel.rotation.x = Math.PI / 2; car.add(wheel);
    });
    car.position.y = 0.8; car.rotation.y = 0.5;
    car.userData.spin = true;
    g.add(car);
    var sign = new T.Sprite(new T.SpriteMaterial({
      map: canvasTex(360, 96, function (c, w, h) {
        c.fillStyle = "rgba(255,255,255,.95)";
        c.beginPath(); if (c.roundRect) { c.roundRect(2, 2, w - 4, h - 4, 40); c.fill(); } else c.fillRect(2, 2, w - 4, h - 4);
        c.fillStyle = "#4C7597"; c.font = font(40, 800); c.textAlign = "center"; c.textBaseline = "middle";
        c.fillText("가양 퀵샵", w / 2, h / 2 + 1);
      }), transparent: true, depthWrite: false
    }));
    sign.scale.set(1.5, 0.4, 1); sign.position.set(0, 1.55, 0);
    g.add(sign);
    g.position.set(x, 0, z);
    scene.add(g);
    blockers.push([x - 0.65, z - 0.65, x + 0.65, z + 0.65]);
  }

  function buildTicker(x, z) {
    var g = new T.Group();
    g.add(shadowPlane(6.9, 0.9, 0.9));
    var boardW = 6.4, boardH = 2.05;
    g.add(box(boardW + 0.18, boardH + 0.18, 0.16, mat(0x1B2638), 0, 1.35, 0));
    tickCanvas = document.createElement("canvas");
    tickCanvas.width = 1024; tickCanvas.height = 256;
    tickCtx = tickCanvas.getContext("2d");
    tickTex = new T.CanvasTexture(tickCanvas);
    tickTex.encoding = T.LinearEncoding;
    tickTex.anisotropy = 4;
    tickTex.generateMipmaps = false;
    tickTex.minFilter = T.LinearFilter;
    drawTicker();
    var screen = new T.Mesh(new T.PlaneGeometry(boardW, boardH), new T.MeshBasicMaterial({ map: tickTex }));
    screen.position.set(0, 1.35, 0.09); g.add(screen);
    // 상단 LIVE 램프
    for (var i = 0; i < 3; i++) {
      var lamp = box(0.16, 0.05, 0.03, new T.MeshBasicMaterial({ color: 0x74E6A8 }), -0.4 + i * 0.4, 2.42, 0.1);
      lamp.userData.pulse = 0.6 + i * 0.7;
      pulseMats.push(lamp);
      g.add(lamp);
    }
    g.position.set(x, 0, z);
    scene.add(g);
    blockers.push([x - 3.3, z - 0.3, x + 3.3, z + 0.3]);
    tradeGlow = new T.PointLight(0x6FE3B0, 0.3, 8, 2);
    tradeGlow.position.set(x, 2.2, z + 1.6);
    scene.add(tradeGlow);
  }

  function drawTicker() {
    if (!tickCtx) return;
    var c = tickCtx, w = tickCanvas.width, h = tickCanvas.height;
    c.fillStyle = "#0F1B2B"; c.fillRect(0, 0, w, h);
    // 그리드
    c.strokeStyle = "rgba(120,170,220,.12)"; c.lineWidth = 1;
    for (var y = 0; y < h; y += 32) { c.beginPath(); c.moveTo(0, y); c.lineTo(w, y); c.stroke(); }
    c.fillStyle = "#7FE0B2"; c.font = "800 22px ui-monospace,Menlo,monospace";
    c.fillText("WONSEOK OFFICE · TRADING OPS", 18, 30);
    c.fillStyle = "#4E6885"; c.font = "600 15px ui-monospace,monospace";
    c.fillText("PUBLIC DASHBOARD · NO P&L", 18, 51);
    c.strokeStyle = "#26405C"; c.beginPath(); c.moveTo(0, 62); c.lineTo(w, 62); c.stroke();
    var rows = botRows.slice(0, 8);
    var colW = w / 4;
    rows.forEach(function (r, i) {
      var cx = (i % 4) * colW + 16, cy = 86 + Math.floor(i / 4) * 84;
      c.fillStyle = !r.running ? "#56697E" : (r.mode === "LIVE" ? "#6FE6A8" : "#7FA9CF");
      c.beginPath(); c.arc(cx + 6, cy + 8, 5, 0, Math.PI * 2); c.fill();
      c.fillStyle = "#E6EFF8"; c.font = font(17, 700);
      c.fillText(r.label, cx + 18, cy + 14);
      c.fillStyle = r.mode === "LIVE" ? "#6FE6A8" : "#6F8BA8"; c.font = "700 13px ui-monospace,monospace";
      c.fillText(r.mode, cx + 18, cy + 34);
      c.fillStyle = r.running ? "#5D7B97" : "#4B5A6A"; c.font = "600 12px ui-monospace,monospace";
      c.fillText(r.running ? "RUNNING" : "STOP", cx + 66, cy + 34);
      c.strokeStyle = r.mode === "LIVE" ? "rgba(111,230,168,.8)" : "rgba(127,169,207,.55)";
      c.lineWidth = 2; c.beginPath();
      for (var k = 0; k < 18; k++) {
        var px = cx + 4 + k * 9;
        var py = cy + 58 - (Math.sin(k * 0.8 + i) * 0.5 + 0.5) * 14;
        k ? c.lineTo(px, py) : c.moveTo(px, py);
      }
      c.stroke();
    });
    // 하단 마퀴
    c.fillStyle = "#16273A"; c.fillRect(0, h - 34, w, 34);
    c.save(); c.beginPath(); c.rect(0, h - 34, w, 34); c.clip();
    c.fillStyle = "#8FB6D6"; c.font = "600 16px ui-monospace,monospace";
    var msg = "  KOSPI —   ·   NASDAQ —   ·   BTC —   ·   자동매매 관제 " + botMeta.total + "종   ·   실전 " + botMeta.live + " · 모의 " + botMeta.dry + "   ·   손익·잔고는 공개하지 않습니다   ·   ";
    c.fillText(msg + msg, 12 - (tickOffset % 900), h - 12);
    c.restore();
    tickOffset += 1.1;
    tickTex.needsUpdate = true;
  }

  function buildGayangZone(cx, cz) {
    var r = [-12.45, 4.15, -7.45, 8.6];
    var w = r[2] - r[0], d = r[3] - r[1];
    var outer = slab(w + 0.28, 0.055, d + 0.28, 0.32, mat(0xB9CCDC));
    outer.position.set((r[0] + r[2]) / 2, 0.036, (r[1] + r[3]) / 2);
    outer.receiveShadow = true; scene.add(outer);
    var inner = slab(w, 0.06, d, 0.28, mat(0xD9E5EF));
    inner.position.set((r[0] + r[2]) / 2, 0.049, (r[1] + r[3]) / 2);
    inner.receiveShadow = true; inner.castShadow = false;
    inner.userData.part = "gayang"; inner.userData.zone = "gayang";
    scene.add(inner); clickables.push(inner);

    // 사인
    var tex = canvasTex(640, 150, function (c, cw, ch) {
      c.clearRect(0, 0, cw, ch);
      c.fillStyle = "#FFFFFF"; c.beginPath();
      if (c.roundRect) { c.roundRect(4, 4, cw - 8, ch - 8, 68); c.fill(); } else c.fillRect(4, 4, cw - 8, ch - 8);
      c.strokeStyle = "#E1E8EF"; c.lineWidth = 4; c.stroke();
      c.fillStyle = "#5A7E9E"; c.beginPath(); c.arc(74, ch / 2, 40, 0, Math.PI * 2); c.fill();
      // 자동차 아이콘
      c.fillStyle = "#FFFFFF";
      c.fillRect(52, 66, 46, 12);
      c.beginPath(); c.moveTo(60, 66); c.lineTo(66, 52); c.lineTo(88, 52); c.lineTo(94, 66); c.closePath(); c.fill();
      c.beginPath(); c.arc(62, 80, 5, 0, Math.PI * 2); c.fill();
      c.beginPath(); c.arc(88, 80, 5, 0, Math.PI * 2); c.fill();
      c.fillStyle = "#2E3A4C"; c.font = font(54, 800); c.textAlign = "left"; c.textBaseline = "middle";
      c.fillText("가양 퀵샵", 132, ch / 2 - 6);
      c.fillStyle = "#8A9AAC"; c.font = font(25, 700);
      c.fillText("상품화 스튜디오", 134, ch / 2 + 34);
    });
    var sp = new T.Sprite(new T.SpriteMaterial({ map: tex, transparent: true, depthWrite: false }));
    sp.scale.set(2.9, 2.9 * 150 / 640, 1);
    sp.position.set(cx + 0.2, 2.95, cz - 0.4);
    scene.add(sp);

    // 회전 플랫폼 + 차
    var disc = cylinder(1.35, 1.42, 0.12, 32, mat(0xEFF5FA), cx, 0.11, cz - 0.45);
    scene.add(disc);
    var ring = mesh(new T.TorusGeometry(1.35, 0.035, 6, 40), mat(0x8FB6D2), cx, 0.18, cz - 0.45);
    ring.rotation.x = Math.PI / 2; scene.add(ring);
    var car = new T.Group();
    var bodyMat = mat(0x7FA8C9);
    var body = slab(1.55, 0.34, 0.72, 0.16, bodyMat); body.position.y = 0.34; car.add(body);
    var hood = slab(0.62, 0.2, 0.66, 0.12, mat(0x9CC0DB)); hood.position.set(-0.52, 0.5, 0); car.add(hood);
    var cabin = slab(0.72, 0.3, 0.62, 0.14, mat(0xD7EAF6)); cabin.position.set(0.12, 0.58, 0); car.add(cabin);
    var glass = slab(0.6, 0.18, 0.5, 0.1, mat(0x9FC9E4)); glass.position.set(0.12, 0.62, 0); car.add(glass);
    [[-0.46, -0.34], [0.46, -0.34], [-0.46, 0.34], [0.46, 0.34]].forEach(function (p2) {
      var wheel = mesh(new T.CylinderGeometry(0.17, 0.17, 0.1, 16), mat(0x3A4353), p2[0], 0.19, p2[1]);
      wheel.rotation.x = Math.PI / 2; car.add(wheel);
      var hub = mesh(new T.CylinderGeometry(0.07, 0.07, 0.11, 10), mat(0xC8D3DE), p2[0], 0.19, p2[1]);
      hub.rotation.x = Math.PI / 2; car.add(hub);
    });
    var head = box(0.06, 0.1, 0.18, new T.MeshBasicMaterial({ color: 0xFFF0C2 }), -0.79, 0.4, -0.22);
    car.add(head);
    var head2 = head.clone(); head2.position.z = 0.22; car.add(head2);
    car.position.set(cx, 0.17, cz - 0.45);
    car.rotation.y = 0.55;
    car.userData.spin = true;
    scene.add(car);
    blockers.push([cx - 1.75, cz - 2.0, cx + 1.75, cz + 1.1]);

    // 상품화 데스크
    var deskG = desk(cx - 1.1, cz + 1.75, 2.1, 0.8, 0, 0xF7F1E7);
    scene.add(deskG);
    scene.add(simpleChair(cx - 1.1, cz + 1.05, 0, 0xB9CCDC));
    blockers.push([cx - 2.25, cz + 1.25, cx + 0.05, cz + 2.2]);
    // 서류 보드
    var board = new T.Group();
    board.add(box(0.7, 0.5, 0.04, mat(0xFFFFFF), 0, 1.05, 0));
    board.add(box(0.72, 0.04, 0.06, mat(0x8FA6BA), 0, 0.78, 0));
    board.add(box(0.04, 0.78, 0.04, mat(0x8FA6BA), 0, 0.4, 0));
    board.position.set(cx + 2.05, 0, cz - 1.55); board.rotation.y = -0.9;
    scene.add(board);
    blockers.push([cx + 1.7, cz - 1.9, cx + 2.4, cz - 1.2]);

    // 공구 카트
    var cart = new T.Group();
    cart.add(box(0.7, 0.62, 0.5, mat(0xD46A5E), 0, 0.42, 0));
    cart.add(box(0.72, 0.05, 0.52, mat(0xB94E44), 0, 0.75, 0));
    for (var i = 0; i < 3; i++) cart.add(box(0.58, 0.03, 0.02, mat(0xF0E0D8), 0, 0.3 + i * 0.16, 0.26));
    [[-0.28, -0.18], [0.28, -0.18], [-0.28, 0.18], [0.28, 0.18]].forEach(function (p3) {
      var wl = mesh(new T.CylinderGeometry(0.05, 0.05, 0.05, 10), mat(0x3C4552), p3[0], 0.06, p3[1]);
      wl.rotation.x = Math.PI / 2; cart.add(wl);
    });
    cart.position.set(cx + 2.1, 0, cz - 0.9);
    scene.add(cart);
    blockers.push([cx + 1.7, cz - 1.3, cx + 2.5, cz - 0.5]);

    // 타이어 스택
    for (var t2 = 0; t2 < 3; t2++) {
      var tire = mesh(new T.TorusGeometry(0.32, 0.13, 10, 22), mat(0x3A3F48), cx - 2.35, 0.16 + t2 * 0.24, cz - 1.35);
      tire.rotation.x = Math.PI / 2; scene.add(tire);
    }
    blockers.push([cx - 2.75, cz - 1.75, cx - 1.95, cz - 0.95]);

    // 라바콘
    [[-1.9, 1.55], [1.55, 1.3]].forEach(function (p4) {
      var cone = mesh(new T.ConeGeometry(0.14, 0.3, 12), mat(0xE98A5E), cx + p4[0], 0.18, cz + p4[1]);
      scene.add(cone);
      scene.add(cylinder(0.18, 0.18, 0.04, 12, mat(0xE98A5E), cx + p4[0], 0.04, cz + p4[1]));
    });

    // 촬영 조명
    var lamp = new T.Group();
    lamp.add(cylinder(0.03, 0.03, 1.5, 8, mat(0x8C99AA), 0, 0.75, 0));
    lamp.add(box(0.34, 0.26, 0.18, mat(0x39465A), 0.1, 1.55, 0));
    lamp.add(box(0.3, 0.22, 0.02, new T.MeshBasicMaterial({ color: 0xFFF3CC }), 0.1, 1.55, 0.1));
    lamp.position.set(cx + 2.25, 0, cz + 0.4); lamp.rotation.y = -2.2;
    scene.add(lamp);
  }

  function buildLounge() {
    // 러그
    var rugTex = canvasTex(512, 420, function (c, w, h) {
      c.fillStyle = "#F2D2BC"; c.fillRect(0, 0, w, h);
      c.strokeStyle = "#DFA98C"; c.lineWidth = 16; c.strokeRect(10, 10, w - 20, h - 20);
      c.strokeStyle = "#E8BFA6"; c.lineWidth = 10;
      for (var x = 60; x < w - 40; x += 70) { c.beginPath(); c.moveTo(x, 30); c.lineTo(x - 24, h - 30); c.stroke(); }
      c.fillStyle = "rgba(255,248,240,.55)"; c.beginPath(); c.arc(w / 2, h / 2, 96, 0, Math.PI * 2); c.fill();
      c.strokeStyle = "#D79E80"; c.lineWidth = 4; c.beginPath(); c.arc(w / 2, h / 2, 120, 0, Math.PI * 2); c.stroke();
    });
    var rug = new T.Mesh(new T.PlaneGeometry(5.2, 4.1), new T.MeshStandardMaterial({ map: rugTex, roughness: 1 }));
    rug.rotation.x = -Math.PI / 2; rug.position.set(-3.0, 0.085, 6.25); rug.receiveShadow = true;
    scene.add(rug);
    // 낮은 파티션 + 사인
    var part = box(6.4, 1.05, 0.12, mat(0xF6E3C4), -3.0, 0.52, 3.35);
    scene.add(part);

    // 소파 · 암체어 · 테이블
    scene.add(sofa(-5.95, 6.3, Math.PI / 2));
    blockers.push([-6.5, 5.15, -5.15, 7.45]);
    scene.add(armchair(-0.75, 7.35, -Math.PI / 3.1));
    blockers.push([-1.35, 6.85, -0.15, 7.85]);
    scene.add(coffeeTable(-3.15, 6.3, 0.78));
    blockers.push([-3.9, 5.55, -2.4, 7.05]);

    // 커피 바
    var bar = coffeeBar(-3.4, 4.05, 3.6, 0);
    scene.add(bar);
    blockers.push([-5.2, 3.6, -1.6, 4.5]);
    scene.add(waterDispenser(0.1, 4.1, -0.15));
    blockers.push([-0.15, 3.85, 0.35, 4.35]);

    // 펜던트 · 소품
    scene.add(pendant(-3.15, 2.35, 6.3, 0xF2D3AA));
    scene.add(pendant(-4.8, 2.5, 5.0, 0xF5E0BE));
    scene.add(plantTall(-6.35, 8.3, 1.2));
    scene.add(plant(0.3, 8.35, 0.85));
    scene.add(cat(-4.45, 7.55, 0.9));
    // 스낵 선반
    scene.add(bookshelf(-6.25, 3.85, Math.PI / 2, 1.25, 1.35));
    // 플로어 램프
    var fl = new T.Group();
    fl.add(cylinder(0.22, 0.26, 0.05, 14, mat(0x8C7A68), 0, 0.02, 0));
    fl.add(cylinder(0.02, 0.02, 1.5, 8, mat(0x8C7A68), 0, 0.75, 0));
    var shade = mesh(new T.ConeGeometry(0.3, 0.3, 18, 1, true), mat(0xF3D9B8), 0, 1.55, 0);
    shade.material.side = T.DoubleSide; fl.add(shade);
    var bulb2 = sphere(0.09, new T.MeshStandardMaterial({ color: 0xFFF4D2, emissive: 0xFFD98A, emissiveIntensity: 1.4 }), 0, 1.48, 0);
    bulb2.castShadow = false; fl.add(bulb2);
    var warm = new T.PointLight(0xFFD9A0, 0.35, 4.2, 2); warm.position.set(0, 1.45, 0); fl.add(warm);
    fl.position.set(-6.35, 0, 5.05); scene.add(fl);
    blockers.push([-6.6, 4.8, -6.1, 5.3]);
    // 푸프
    var pouf = cylinder(0.34, 0.38, 0.34, 16, mat(0xE7A9A1), -1.5, 0.17, 5.45);
    scene.add(pouf);
    scene.add(shadowPlane(0.9, 0.9, 0.5).translateX(-1.5).translateZ(5.45).translateY(0.086));
    // 바 스툴 2개
    [-4.5, -2.5].forEach(function (sx) {
      var st = new T.Group();
      st.add(cylinder(0.2, 0.24, 0.07, 14, mat(0xD9A94B), 0, 0.52, 0));
      st.add(cylinder(0.035, 0.045, 0.52, 8, mat(0x8C7A68), 0, 0.26, 0));
      st.add(cylinder(0.16, 0.18, 0.04, 12, mat(0x8C7A68), 0, 0.02, 0));
      st.position.set(sx, 0, 4.75); scene.add(st);
    });

    // 휴게실 소파 좌석 정의는 에이전트가 사용
  }

  /* ══════════════════════════════════════════════════════════
     캐릭터 — 동물 피규어 모티브 12종
     뼈대(다리·팔·머리 그룹)는 기존 애니메이션과 그대로 맞물리게 두고,
     색·귀·꼬리·부리·코·액세서리로 멀리서도 누구인지 보이게 만든다.
     ══════════════════════════════════════════════════════════ */
  function taegukTex() {
    return canvasTex(128, 128, function (c, w, h) {
      var cx = w / 2, cy = h / 2, r = w * 0.45;
      c.clearRect(0, 0, w, h);
      c.save();
      c.beginPath(); c.arc(cx, cy, r, 0, Math.PI * 2); c.clip();
      c.fillStyle = "#2F6FD0"; c.fillRect(0, 0, w, h);
      c.fillStyle = "#D8483F";
      c.beginPath(); c.arc(cx, cy, r, Math.PI, Math.PI * 2); c.fill();
      c.fillStyle = "#2F6FD0";
      c.beginPath(); c.arc(cx - r / 2, cy, r / 2, 0, Math.PI * 2); c.fill();
      c.fillStyle = "#D8483F";
      c.beginPath(); c.arc(cx + r / 2, cy, r / 2, 0, Math.PI * 2); c.fill();
      c.fillStyle = "#2F6FD0";
      c.beginPath(); c.arc(cx - r / 2, cy, r * 0.17, 0, Math.PI * 2); c.fill();
      c.fillStyle = "#D8483F";
      c.beginPath(); c.arc(cx + r / 2, cy, r * 0.17, 0, Math.PI * 2); c.fill();
      c.restore();
      c.strokeStyle = "#FFFFFF"; c.lineWidth = 4;
      c.beginPath(); c.arc(cx, cy, r - 2, 0, Math.PI * 2); c.stroke();
    });
  }

  function coinTex() {
    return canvasTex(128, 128, function (c, w, h) {
      var cx = w / 2, cy = h / 2;
      c.clearRect(0, 0, w, h);
      c.fillStyle = "#F4C860";
      c.beginPath(); c.arc(cx, cy, w * 0.46, 0, Math.PI * 2); c.fill();
      c.strokeStyle = "#B8771F"; c.lineWidth = 7;
      c.beginPath(); c.arc(cx, cy, w * 0.37, 0, Math.PI * 2); c.stroke();
      c.fillStyle = "#8A5212";
      c.font = "700 58px system-ui,sans-serif";
      c.textAlign = "center"; c.textBaseline = "middle";
      c.fillText("\u20A9", cx, cy + 3);
    });
  }

  function starShape(r) {
    var sh = new T.Shape();
    for (var k = 0; k < 10; k++) {
      var a = -Math.PI / 2 + k * Math.PI / 5;
      var rr = k % 2 ? r * 0.46 : r;
      var px = Math.cos(a) * rr, py = Math.sin(a) * rr;
      if (k) sh.lineTo(px, py); else sh.moveTo(px, py);
    }
    sh.closePath();
    return sh;
  }
  function starMesh(r, material) {
    var geo = new T.ExtrudeGeometry(starShape(r), { depth: r * 0.3, bevelEnabled: false, curveSegments: 2 });
    geo.center();
    var ms = new T.Mesh(geo, material);
    ms.castShadow = true;
    return ms;
  }

  var CREW = [
    { key: "hq", name: "피클", role: "팀장 · 실행·배포", look: "pickle", color: 0x77C98C, belly: 0xEAF7D6, accent: 0x3F8F5D, deco: 0x63B4F0, eye: 0x2C4438, sc: 1.0, zone: "dev", seat: [-10.6, -6.3], yaw: 0, work: "💻 코딩 중", part: "hq" },
    { key: "queue", name: "큐", role: "코드·보안 검증", look: "cat", color: 0x36486E, belly: 0xDFE5F3, accent: 0x8F7FD0, deco: 0xF0B8C8, eye: 0x1C2233, sc: 1.0, zone: "security", seat: [-3.35, -6.25], yaw: 0, work: "🛡️ 검증 중", part: "queue" },
    { key: "instinct", name: "인스팅트", role: "시스템 설계", look: "fox", color: 0xEE8A5C, belly: 0xFCEEDD, accent: 0xC4562F, deco: 0x8A5A3C, eye: 0x33241C, sc: 1.0, zone: "security", seat: [-2.1, -6.25], yaw: 0, work: "🧠 설계 중", part: "instinct" },
    { key: "hark", name: "하크", role: "퀀트 감사", look: "owl", color: 0x3B4569, belly: 0xF4E6CE, accent: 0x8E9BC8, deco: 0xEBA24E, eye: 0x1B2032, sc: 0.97, zone: "security", seat: [-0.75, -6.25], yaw: 0, work: "🔍 감사 중", part: "hark" },
    { key: "gemini", name: "제미나이", role: "전략·리서치", look: "bunny", color: 0xD8C6F2, belly: 0xBFE4F8, accent: 0x8E6CC4, deco: 0xF7E7A4, eye: 0x3A2F4A, sc: 1.0, zone: "research", seat: [2.75, -6.5], yaw: 0, work: "✨ 분석 중", part: "gemini" },
    { key: "bui", name: "부이", role: "자료 조사", look: "bear", color: 0xF2E3C9, belly: 0xCBEBD9, accent: 0x8C6A4A, deco: 0x6FBF9A, eye: 0x3B2E22, sc: 1.05, zone: "research", seat: [4.85, -6.5], yaw: 0, work: "📚 리서치 중", part: "bui" },
    { key: "poly", name: "폴리", role: "이슈·팩트체크", look: "chick", color: 0xF7D75E, belly: 0xFDF2BE, accent: 0xF09B3C, deco: 0x7FC46A, eye: 0x2C2418, sc: 0.92, zone: "research", seat: [5.65, -7.6], yaw: 0, work: "🐤 팩트체크 중", part: "poly" },
    { key: "muse", name: "뮤즈", role: "부업·수익화 리서치 · 전략 교차검증", look: "alpaca", color: 0xB9E3D2, belly: 0xF7F2FF, accent: 0x9B85D6, deco: 0xF2C46B, eye: 0x2F3A4C, sc: 0.98, zone: "research", seat: [7.55, -6.75], yaw: 0, work: "🔎 교차검증 중", part: "muse" },
    { key: "kiring", name: "키링", role: "문서·콘텐츠", look: "puppy", color: 0xF3B4C6, belly: 0xFDEBF0, accent: 0xD97C9B, deco: 0x8E6BD6, eye: 0x3A2A30, sc: 1.0, zone: "content", seat: [-10.2, 2.0], yaw: 0, work: "📝 정리 중", part: "kiring" },
    { key: "throne", name: "쓰론", role: "투자 분석", look: "penguin", color: 0x343B4A, belly: 0xFFFFFF, accent: 0xE8B44C, deco: 0xC9463F, eye: 0x141824, sc: 1.02, zone: "trading", seat: [11.0, 0.95], yaw: 0, work: "👑 공시 분석", part: "throne" },
    { key: "bot_kr", name: "국장봇", role: "국내 자동매매", look: "cube", bot: true, color: 0xEFF3F8, belly: 0xD7E1EC, accent: 0x3F7FB5, deco: 0xC9463F, eye: 0x3FC8FF, sc: 0.95, zone: "trading", seat: [5.4, 0.95], yaw: 0, work: "📈 시세 감시", part: "trading" },
    { key: "bot_us", name: "미장봇", role: "미장 관제", look: "capsule", bot: true, color: 0xF2F7FD, belly: 0xD8E6F5, accent: 0x3E6FA8, deco: 0xE8B44C, eye: 0x7CE0FF, sc: 0.95, zone: "trading", seat: [7.0, 0.95], yaw: 0, work: "🌙 미장 관제", part: "trading" },
    { key: "bot_coin", name: "코인봇", role: "코인 관제", look: "coin", bot: true, color: 0xE9B44E, belly: 0xFFD98A, accent: 0xB8771F, deco: 0xFFE6A8, eye: 0x8FF3FF, sc: 0.94, zone: "trading", seat: [8.6, 0.95], yaw: 0, work: "🪙 코인 감시", part: "trading" }
  ];

  function makeCritter(cfg) {
    var g = new T.Group();
    var rig = new T.Group(); g.add(rig);
    var s = cfg.sc || 1;
    var isBot = !!cfg.bot;

    function pm(c, o) { return m(cfg.key + ":" + c, c, o); }
    var furMat = pm(cfg.color);
    var bellyMat = pm(cfg.belly || 0xFFF4E8);
    var accMat = pm(cfg.accent);
    var decoMat = pm(cfg.deco || 0xF2C566);
    var darkMat = pm(0x2E2A33);
    var whiteMat = pm(0xFDFDFD);
    var eyeW = pm(0xFFFFFF);
    var eyeD = pm(cfg.eye || 0x2E2A33);
    var metalMat = pm(0xB9C4D2);
    var blushMat = new T.MeshBasicMaterial({ color: 0xF79FAC, transparent: true, opacity: 0.72 });

    function ball(r, material, x, y, z, sx, sy, sz) {
      var sp = new T.Mesh(new T.SphereGeometry(r, 14, 11), material);
      sp.position.set(x || 0, y || 0, z || 0);
      sp.scale.set(sx || 1, sy || 1, sz || 1);
      sp.castShadow = true; sp.receiveShadow = true;
      return sp;
    }
    function cone(r, h, material, x, y, z, seg) {
      var cn = new T.Mesh(new T.ConeGeometry(r, h, seg || 10), material);
      cn.position.set(x || 0, y || 0, z || 0);
      cn.castShadow = true; cn.receiveShadow = true;
      return cn;
    }
    function ringMesh(r, tube, material, x, y, z) {
      var rg = new T.Mesh(new T.TorusGeometry(r, tube, 7, 20), material);
      rg.position.set(x || 0, y || 0, z || 0);
      rg.castShadow = true;
      return rg;
    }

    /* ── 다리 ─────────────────────────────── */
    var legs = [];
    [-0.15, 0.15].forEach(function (lx) {
      var lg = new T.Group();
      lg.position.set(lx * s, 0.3, 0);
      var legMat = isBot ? metalMat : accMat;
      lg.add(cylinder(0.068 * s, 0.076 * s, 0.3, 8, legMat, 0, -0.15, 0));
      if (cfg.look === "penguin" || cfg.look === "chick") {
        lg.add(ball(0.1 * s, pm(0xF0A03C), 0, -0.29, 0.045, 1.05, 0.48, 1.35));
      } else if (isBot) {
        lg.add(ball(0.09 * s, metalMat, 0, -0.29, 0.03, 1, 0.68, 1.25));
      } else {
        lg.add(ball(0.085 * s, legMat, 0, -0.3, 0.04, 1, 0.7, 1.3));
      }
      rig.add(lg); legs.push(lg);
    });

    /* ── 몸통 ─────────────────────────────── */
    var upper = new T.Group(); rig.add(upper);
    upper.position.y = 0.3;

    /* ── 팔 ───────────────────────────────── */
    var arms = [];
    [-1, 1].forEach(function (side) {
      var ar = new T.Group();
      var ax = (cfg.look === "bear" ? 0.35 : 0.33) * s;
      ar.position.set(side * ax, 0.56 * s, 0);
      ar.rotation.z = side * 0.12;
      var armMat = isBot ? metalMat : furMat;
      if (cfg.look === "penguin" || cfg.look === "chick" || cfg.look === "owl") {
        var wingMat = cfg.look === "owl" ? pm(0x2B3450) : armMat;
        var wing = ball(0.1 * s, wingMat, 0, -0.16, 0, 0.5, 1.5, 1.05);
        wing.rotation.z = side * -0.12;
        ar.add(wing);
        ar.add(ball(0.05 * s, wingMat, 0, -0.33, 0.02, 0.8, 1, 1.2));
      } else {
        ar.add(cylinder(0.06 * s, 0.056 * s, 0.3, 8, armMat, 0, -0.15, 0));
        ar.add(ball(0.075 * s, isBot ? pm(0xA9B6C6) : bellyMat, 0, -0.31, 0));
      }
      upper.add(ar); arms.push(ar);
    });

    /* ── 머리 그룹 ────────────────────────── */
    var headG = new T.Group();
    headG.position.y = 0.7 * s;
    upper.add(headG);

    function eyes(hy, hz, r, spread, opt) {
      opt = opt || {};
      [-1, 1].forEach(function (sd) {
        headG.add(ball(r, opt.white || eyeW, sd * spread, hy, hz, 1, 1.14, 0.55));
        headG.add(ball(r * 0.62, opt.dark || eyeD, sd * spread, hy - r * 0.03, hz + r * 0.3, 1, 1.05, 0.62));
        headG.add(ball(r * 0.2, whiteMat, sd * spread + r * 0.24, hy + r * 0.3, hz + r * 0.52));
      });
    }
    function beadEyes(hy, hz, r, spread) {
      [-1, 1].forEach(function (sd) {
        headG.add(ball(r, eyeD, sd * spread, hy, hz));
        headG.add(ball(r * 0.34, whiteMat, sd * spread + r * 0.3, hy + r * 0.34, hz + r * 0.6));
      });
    }
    function blush(x, y, z, r) {
      var m2 = new T.Mesh(new T.CircleGeometry(r, 12), blushMat);
      m2.position.set(x, y, z);
      headG.add(m2);
    }
    function smile(y, z, r, col) {
      var sm = new T.Mesh(new T.TorusGeometry(r, r * 0.18, 5, 12, Math.PI), pm(col || 0x6B5560));
      sm.rotation.z = Math.PI;
      sm.position.set(0, y, z);
      headG.add(sm);
    }
    function beakFwd(len, r, y, z, col) {
      var bk = cone(r, len, pm(col || 0xF2A03C), 0, y, z, 9);
      bk.rotation.x = Math.PI / 2;
      headG.add(bk);
    }

    /* ── 종류별 몸통·얼굴 ─────────────────── */

    if (cfg.look === "pickle") {
      /* 초록 피클 크리터 — 양옆 큰 깃털 귀 + 파란 입술 + 새싹 */
      upper.add(ball(0.33 * s, furMat, 0, 0.34, 0, 1, 1.05, 0.96));
      upper.add(ball(0.24 * s, bellyMat, 0, 0.31, 0.14, 0.95, 1.02, 0.55));
      headG.add(ball(0.3 * s, furMat, 0, 0.2 * s, 0));
      [-1, 1].forEach(function (sd) {
        var ear = ball(0.17 * s, pm(0x69BE80), sd * 0.26 * s, 0.3 * s, -0.01, 0.5, 1.4, 0.34);
        ear.rotation.z = sd * -0.55;
        ear.rotation.x = -0.16;
        ear.userData.sway = sd * 1.2;
        ear.userData.swayBase = sd * -0.55;
        headG.add(ear);
      });
      eyes(0.245 * s, 0.292 * s, 0.085 * s, 0.115 * s);
      var lip = new T.Mesh(new T.SphereGeometry(0.085 * s, 12, 9), new T.MeshBasicMaterial({ color: 0x6FB8F2 }));
      lip.position.set(0, 0.12 * s, 0.305 * s);
      lip.scale.set(1.35, 0.55, 0.4);
      headG.add(lip);
      blush(-0.2 * s, 0.175 * s, 0.295 * s, 0.05 * s);
      blush(0.2 * s, 0.175 * s, 0.295 * s, 0.05 * s);
      headG.add(cylinder(0.014 * s, 0.014 * s, 0.14 * s, 6, pm(0x4F9A5E), 0, 0.52 * s, 0));
      var lf1 = ball(0.085 * s, pm(0x77C98C), 0.07 * s, 0.58 * s, 0, 1.35, 0.45, 0.8);
      lf1.rotation.z = -0.5; headG.add(lf1);
      var lf2 = ball(0.07 * s, pm(0x5AA86A), -0.06 * s, 0.55 * s, 0.01, 1.25, 0.42, 0.7);
      lf2.rotation.z = 0.55; headG.add(lf2);

    } else if (cfg.look === "cat") {
      /* 네이비 후드 고양이 — 뾰족 귀 + 방패 배지 + 수염 + 꼬리 */
      upper.add(ball(0.36 * s, pm(0x27324C), 0, 0.33, -0.07, 1.12, 1.14, 1.02));
      upper.add(ball(0.3 * s, furMat, 0, 0.36, 0.04, 1, 1.02, 0.94));
      upper.add(ball(0.19 * s, bellyMat, 0, 0.34, 0.18, 0.85, 0.95, 0.45));
      var shield = panel(0.15 * s, 0.17 * s, 0.03, 0.045, pm(cfg.accent));
      shield.position.set(0, 0.4 * s, 0.265 * s);
      upper.add(shield);
      var ck1 = box(0.022 * s, 0.058 * s, 0.014, whiteMat, -0.016 * s, 0.395 * s, 0.283 * s);
      ck1.rotation.z = -0.62; upper.add(ck1);
      var ck2 = box(0.022 * s, 0.1 * s, 0.014, whiteMat, 0.02 * s, 0.396 * s, 0.283 * s);
      ck2.rotation.z = 0.5; upper.add(ck2);
      var tail = ball(0.1 * s, pm(0x27324C), 0, 0.3 * s, -0.36 * s, 1, 1, 1.7);
      tail.rotation.x = -0.55; upper.add(tail);
      headG.add(ball(0.34 * s, pm(0x27324C), 0, 0.22 * s, -0.07, 1.06, 1.08, 1.0));
      headG.add(ball(0.285 * s, furMat, 0, 0.2 * s, 0.03 * s));
      [-1, 1].forEach(function (sd) {
        var eOut = cone(0.11 * s, 0.28 * s, pm(0x27324C), sd * 0.17 * s, 0.54 * s, -0.02 * s, 4);
        eOut.rotation.z = sd * -0.2; eOut.rotation.y = Math.PI / 4; headG.add(eOut);
        var eIn = cone(0.06 * s, 0.15 * s, pm(0xF0B8C8), sd * 0.17 * s, 0.52 * s, 0.02 * s, 4);
        eIn.rotation.z = sd * -0.2; eIn.rotation.y = Math.PI / 4; headG.add(eIn);
      });
      eyes(0.245 * s, 0.305 * s, 0.08 * s, 0.11 * s);
      headG.add(ball(0.032 * s, pm(0xF0B8C8), 0, 0.17 * s, 0.335 * s, 1.3, 0.9, 0.8));
      smile(0.12 * s, 0.325 * s, 0.03 * s);
      [-1, 1].forEach(function (sd) {
        [-0.035, 0.01, 0.055].forEach(function (dy) {
          var wh = box(0.11 * s, 0.006 * s, 0.006 * s, whiteMat, sd * 0.235 * s, (0.17 + dy) * s, 0.3 * s);
          wh.rotation.z = sd * (0.1 - dy * 1.6);
          headG.add(wh);
        });
      });

    } else if (cfg.look === "fox") {
      /* 주황·코랄 여우 — 큰 귀 + 흰 꼬리 + 반테 안경 */
      upper.add(ball(0.31 * s, furMat, 0, 0.34, 0, 1, 1.05, 0.95));
      upper.add(ball(0.2 * s, bellyMat, 0, 0.32, 0.16, 0.9, 1.0, 0.5));
      var tailG = new T.Group();
      tailG.position.set(0, 0.26 * s, -0.24 * s);
      var tl = ball(0.13 * s, furMat, 0, 0.14 * s, -0.14 * s, 1.0, 1.1, 1.9);
      tl.rotation.x = 0.6; tailG.add(tl);
      tailG.add(ball(0.095 * s, pm(0xFCEEDD), 0, 0.3 * s, -0.34 * s, 1, 1, 1.05));
      upper.add(tailG);
      headG.add(ball(0.29 * s, furMat, 0, 0.2 * s, 0));
      headG.add(ball(0.15 * s, bellyMat, 0, 0.13 * s, 0.21 * s, 1.2, 0.8, 0.9));
      headG.add(ball(0.045 * s, darkMat, 0, 0.175 * s, 0.345 * s, 1.2, 0.9, 0.9));
      smile(0.085 * s, 0.335 * s, 0.028 * s);
      eyes(0.28 * s, 0.285 * s, 0.075 * s, 0.115 * s);
      [-1, 1].forEach(function (sd) {
        var e = cone(0.13 * s, 0.32 * s, furMat, sd * 0.18 * s, 0.47 * s, 0, 10);
        e.rotation.z = sd * -0.22; headG.add(e);
        var ei = cone(0.07 * s, 0.18 * s, pm(0xF6C9A8), sd * 0.18 * s, 0.46 * s, 0.055 * s, 9);
        ei.rotation.z = sd * -0.22; headG.add(ei);
        var tip = cone(0.055 * s, 0.1 * s, pm(0x5C3A28), sd * 0.24 * s, 0.62 * s, 0, 9);
        tip.rotation.z = sd * -0.22; headG.add(tip);
      });
      var gl = ringMesh(0.095 * s, 0.011 * s, pm(0x8A5A3C), 0.115 * s, 0.285 * s, 0.305 * s);
      headG.add(gl);
      var garm = box(0.15 * s, 0.014 * s, 0.014 * s, pm(0x8A5A3C), 0.23 * s, 0.295 * s, 0.2 * s);
      garm.rotation.y = -0.55; headG.add(garm);
      blush(-0.2 * s, 0.16 * s, 0.285 * s, 0.05 * s);
      blush(0.2 * s, 0.16 * s, 0.285 * s, 0.05 * s);

    } else if (cfg.look === "owl") {
      /* 짙은 남색 올빼미 — 얼굴 원판 + 귀 깃 + 헤드셋 */
      upper.add(ball(0.33 * s, furMat, 0, 0.34, 0, 1, 1.12, 0.95));
      var fr, fc;
      for (fr = 0; fr < 3; fr++) {
        for (fc = 0; fc < 3; fc++) {
          upper.add(ball(0.06 * s, pm(0xF4E6CE), (fc - 1) * 0.095 * s, (0.24 + fr * 0.085) * s, (0.235 - fr * 0.02) * s, 1.25, 0.68, 0.5));
        }
      }
      headG.add(ball(0.3 * s, furMat, 0, 0.2 * s, 0));
      [-1, 1].forEach(function (sd) {
        headG.add(ball(0.135 * s, pm(0xF4E6CE), sd * 0.13 * s, 0.22 * s, 0.245 * s, 1, 1, 0.45));
      });
      eyes(0.22 * s, 0.302 * s, 0.072 * s, 0.13 * s, { white: pm(0xFDF7EC) });
      beakFwd(0.12 * s, 0.055 * s, 0.125 * s, 0.325 * s, 0xEBA24E);
      [-1, 1].forEach(function (sd) {
        var tf = cone(0.055 * s, 0.2 * s, furMat, sd * 0.245 * s, 0.5 * s, -0.02 * s, 8);
        tf.rotation.z = sd * -0.5; headG.add(tf);
      });
      var band = new T.Mesh(new T.TorusGeometry(0.3 * s, 0.022 * s, 7, 22, Math.PI), pm(0x7E8AB8));
      band.position.set(0, 0.2 * s, 0);
      headG.add(band);
      [-1, 1].forEach(function (sd) {
        var cup = cylinder(0.072 * s, 0.072 * s, 0.05 * s, 12, pm(0x7E8AB8), sd * 0.3 * s, 0.2 * s, 0);
        cup.rotation.z = Math.PI / 2; headG.add(cup);
        var cupIn = cylinder(0.045 * s, 0.045 * s, 0.02 * s, 10, pm(cfg.accent), sd * 0.33 * s, 0.2 * s, 0);
        cupIn.rotation.z = Math.PI / 2; headG.add(cupIn);
      });
      var boom = box(0.018 * s, 0.018 * s, 0.15 * s, pm(0x7E8AB8), 0.25 * s, 0.11 * s, 0.16 * s);
      boom.rotation.x = -0.45; headG.add(boom);
      headG.add(ball(0.032 * s, pm(0x7E8AB8), 0.25 * s, 0.08 * s, 0.235 * s));

    } else if (cfg.look === "bunny") {
      /* 라벤더·스카이 토끼 — 아주 긴 귀 + 별 머리핀 + 솜꼬리 */
      upper.add(ball(0.31 * s, furMat, 0, 0.34, 0, 1, 1.05, 0.95));
      upper.add(ball(0.21 * s, bellyMat, 0, 0.33, 0.15, 0.9, 1.0, 0.5));
      upper.add(ball(0.11 * s, pm(0xFDF6FF), 0, 0.28 * s, -0.31 * s, 1, 1, 1.1));
      headG.add(ball(0.29 * s, furMat, 0, 0.2 * s, 0));
      [-1, 1].forEach(function (sd) {
        var ear = ball(0.08 * s, furMat, sd * 0.12 * s, 0.52 * s, -0.01, 0.9, 3.0, 0.6);
        ear.rotation.z = sd * 0.16; ear.rotation.x = -0.1;
        ear.userData.sway = sd * 2.1; ear.userData.swayBase = sd * 0.16;
        headG.add(ear);
        var inner = ball(0.05 * s, pm(0xF7C6DE), sd * 0.12 * s, 0.54 * s, 0.038 * s, 0.85, 2.7, 0.45);
        inner.rotation.z = sd * 0.16; inner.rotation.x = -0.1;
        headG.add(inner);
      });
      eyes(0.245 * s, 0.292 * s, 0.08 * s, 0.11 * s);
      headG.add(ball(0.032 * s, pm(0xE88FA8), 0, 0.15 * s, 0.305 * s, 1.2, 0.85, 0.8));
      smile(0.1 * s, 0.305 * s, 0.026 * s);
      var st = starMesh(0.085 * s, pm(cfg.deco));
      st.position.set(0.2 * s, 0.36 * s, 0.16 * s);
      st.rotation.z = -0.3; st.rotation.x = -0.2;
      headG.add(st);
      blush(-0.2 * s, 0.16 * s, 0.285 * s, 0.05 * s);
      blush(0.2 * s, 0.16 * s, 0.285 * s, 0.05 * s);

    } else if (cfg.look === "bear") {
      /* 크림·민트 곰돌이 — 둥근 귀 + 큰 동글이 안경 + 메모패드 */
      upper.add(ball(0.34 * s, furMat, 0, 0.34, 0, 1, 1.03, 0.95));
      upper.add(ball(0.22 * s, bellyMat, 0, 0.32, 0.15, 0.9, 0.95, 0.5));
      headG.add(ball(0.31 * s, furMat, 0, 0.2 * s, 0));
      [-1, 1].forEach(function (sd) {
        headG.add(ball(0.11 * s, furMat, sd * 0.235 * s, 0.42 * s, -0.02, 1, 1, 0.8));
        headG.add(ball(0.06 * s, pm(cfg.deco), sd * 0.235 * s, 0.43 * s, 0.035, 1, 1, 0.6));
      });
      headG.add(ball(0.16 * s, pm(0xFFF8EC), 0, 0.13 * s, 0.235 * s, 1.1, 0.8, 0.75));
      headG.add(ball(0.05 * s, darkMat, 0, 0.18 * s, 0.35 * s, 1.3, 1, 0.9));
      smile(0.085 * s, 0.335 * s, 0.038 * s);
      eyes(0.265 * s, 0.305 * s, 0.072 * s, 0.12 * s);
      [-1, 1].forEach(function (sd) {
        headG.add(ringMesh(0.1 * s, 0.012 * s, pm(0x8C6A4A), sd * 0.12 * s, 0.265 * s, 0.322 * s));
      });
      headG.add(box(0.05 * s, 0.013 * s, 0.013 * s, pm(0x8C6A4A), 0, 0.27 * s, 0.322 * s));
      var padB = box(0.15 * s, 0.19 * s, 0.025 * s, whiteMat, 0.03 * s, -0.36 * s, 0.05 * s);
      padB.rotation.x = -0.25; arms[1].add(padB);
      var ln;
      for (ln = 0; ln < 3; ln++) {
        var line = box(0.1 * s, 0.011 * s, 0.01 * s, pm(0xC9B8A2), 0.03 * s, (-0.42 + ln * 0.045) * s, 0.07 * s);
        arms[1].add(line);
      }

    } else if (cfg.look === "alpaca") {
      /* 민트 알파카 — 긴 목 + 복슬 머리 + 라벤더 목도리 + 별 배지 */
      upper.add(ball(0.33 * s, furMat, 0, 0.33, 0, 1, 1.02, 0.95));
      upper.add(ball(0.22 * s, bellyMat, 0, 0.31, 0.15, 0.92, 0.96, 0.5));
      upper.add(cylinder(0.115 * s, 0.17 * s, 0.34 * s, 12, furMat, 0, 0.55 * s, 0.02 * s));
      var scarf = new T.Mesh(new T.TorusGeometry(0.148 * s, 0.05 * s, 8, 18), pm(cfg.accent));
      scarf.position.set(0, 0.62 * s, 0.02 * s);
      scarf.rotation.x = Math.PI / 2;
      upper.add(scarf);
      var scarfTail = ball(0.055 * s, pm(cfg.accent), 0.13 * s, 0.5 * s, 0.15 * s, 0.75, 1.55, 0.5);
      scarfTail.rotation.z = 0.32; upper.add(scarfTail);
      var museStar = starMesh(0.062 * s, pm(cfg.deco));
      museStar.position.set(-0.17 * s, 0.37 * s, 0.26 * s); museStar.rotation.z = 0.2;
      upper.add(museStar);
      headG.position.y = 0.86 * s;
      headG.add(ball(0.27 * s, furMat, 0, 0.17 * s, 0.01 * s, 1, 1.02, 0.98));
      [[-0.1, 0.3, 0.05, 0.11], [0.09, 0.31, 0.04, 0.1], [0, 0.36, 0.02, 0.12],
       [-0.15, 0.26, -0.06, 0.08], [0.15, 0.25, -0.05, 0.08]].forEach(function (f) {
        headG.add(ball(f[3] * s, pm(0xDCF3E8), f[0] * s, f[1] * s, f[2] * s, 1.1, 0.85, 1.0));
      });
      /* 복슬 양털 모자 */
      [[0, 0.395, 0.0, 0.145], [-0.125, 0.355, 0.035, 0.115], [0.125, 0.355, 0.035, 0.115],
       [-0.09, 0.375, -0.1, 0.105], [0.095, 0.37, -0.095, 0.105], [0, 0.345, 0.135, 0.095],
       [0, 0.36, -0.155, 0.09]].forEach(function (f) {
        headG.add(ball(f[3] * s, pm(0xE8F8F0), f[0] * s, f[1] * s, f[2] * s, 1.05, 0.9, 1.0));
      });
      [-1, 1].forEach(function (sd) {
        var ear2 = ball(0.052 * s, furMat, sd * 0.175 * s, 0.42 * s, -0.02, 0.8, 2.7, 0.6);
        ear2.rotation.z = sd * -0.26;
        ear2.userData.sway = sd * 1.8; ear2.userData.swayBase = sd * -0.26;
        headG.add(ear2);
        var earIn = ball(0.03 * s, pm(0xF2BFD6), sd * 0.175 * s, 0.43 * s, 0.0, 0.72, 2.2, 0.45);
        earIn.rotation.z = sd * -0.26; headG.add(earIn);
      });
      headG.add(ball(0.115 * s, pm(0xFBF3E6), 0, 0.1 * s, 0.2 * s, 1.1, 0.78, 0.85));
      headG.add(ball(0.032 * s, pm(0xE7A9BC), 0, 0.135 * s, 0.3 * s, 1.25, 0.8, 0.7));
      headG.add(ball(0.026 * s, pm(0x9C818D), 0, 0.068 * s, 0.3 * s, 1.5, 0.5, 0.45));
      eyes(0.225 * s, 0.24 * s, 0.078 * s, 0.108 * s);
      blush(-0.185 * s, 0.155 * s, 0.235 * s, 0.045 * s);
      blush(0.185 * s, 0.155 * s, 0.235 * s, 0.045 * s);
      var museNote = box(0.13 * s, 0.16 * s, 0.022, whiteMat, 0.02 * s, -0.34 * s, 0.07 * s);
      museNote.rotation.x = -0.3; arms[1].add(museNote);
      var mn;
      for (mn = 0; mn < 3; mn++) {
        arms[1].add(box(0.085 * s, 0.01 * s, 0.008, pm(0xC8B6E0), 0.02 * s, (-0.4 + mn * 0.042) * s, 0.083 * s));
      }

    } else if (cfg.look === "chick") {
      /* 노란 병아리/오리 — 오렌지 부리 + 머리 새싹 + 꼬리 깃 */
      upper.add(ball(0.35 * s, furMat, 0, 0.33, 0, 1, 1.02, 0.98));
      upper.add(ball(0.25 * s, bellyMat, 0, 0.3, 0.15, 0.95, 0.95, 0.5));
      [-0.09, 0, 0.09].forEach(function (tx) {
        var f = cone(0.05 * s, 0.17 * s, pm(cfg.accent), tx * s, 0.42 * s, -0.31 * s, 8);
        f.rotation.x = -1.05; upper.add(f);
      });
      headG.add(ball(0.3 * s, furMat, 0, 0.18 * s, 0));
      beadEyes(0.24 * s, 0.29 * s, 0.05 * s, 0.115 * s);
      headG.add(ball(0.105 * s, pm(0xF09B3C), 0, 0.15 * s, 0.315 * s, 1.15, 0.42, 0.75));
      headG.add(ball(0.09 * s, pm(0xE08A2C), 0, 0.115 * s, 0.31 * s, 1.1, 0.32, 0.7));
      headG.add(cylinder(0.012 * s, 0.012 * s, 0.1 * s, 6, pm(0x5AA86A), 0, 0.46 * s, 0));
      var lf = ball(0.07 * s, pm(cfg.deco), 0.05 * s, 0.52 * s, 0, 1.4, 0.42, 0.7);
      lf.rotation.z = -0.5; headG.add(lf);
      var lf2 = ball(0.055 * s, pm(0x66B85A), -0.05 * s, 0.5 * s, 0, 1.3, 0.4, 0.65);
      lf2.rotation.z = 0.5; headG.add(lf2);
      blush(-0.19 * s, 0.185 * s, 0.288 * s, 0.045 * s);
      blush(0.19 * s, 0.185 * s, 0.288 * s, 0.045 * s);

    } else if (cfg.look === "puppy") {
      /* 파스텔 핑크 강아지 — 처진 귀 + 베레모 + 붓 */
      upper.add(ball(0.32 * s, furMat, 0, 0.34, 0, 1, 1.04, 0.95));
      upper.add(ball(0.2 * s, bellyMat, 0, 0.32, 0.16, 0.9, 0.95, 0.5));
      headG.add(ball(0.3 * s, furMat, 0, 0.2 * s, 0));
      [-1, 1].forEach(function (sd) {
        var ear = ball(0.11 * s, pm(cfg.accent), sd * 0.28 * s, 0.23 * s, -0.01, 0.72, 1.95, 0.6);
        ear.rotation.z = sd * 0.28;
        ear.userData.sway = sd * 2.6; ear.userData.swayBase = sd * 0.28;
        headG.add(ear);
      });
      headG.add(ball(0.15 * s, pm(0xFFF4F6), 0, 0.12 * s, 0.235 * s, 1.1, 0.8, 0.8));
      headG.add(ball(0.05 * s, darkMat, 0, 0.175 * s, 0.35 * s, 1.2, 0.9, 0.9));
      headG.add(ball(0.05 * s, pm(0xEE8FA6), 0, 0.065 * s, 0.315 * s, 1, 1.1, 0.45));
      eyes(0.255 * s, 0.3 * s, 0.075 * s, 0.115 * s);
      var beret = ball(0.24 * s, pm(0xB7577E), 0.02 * s, 0.43 * s, -0.03, 1.15, 0.5, 1.05);
      beret.rotation.z = -0.2; headG.add(beret);
      headG.add(cylinder(0.022 * s, 0.022 * s, 0.055 * s, 6, pm(0xB7577E), 0.04 * s, 0.52 * s, -0.03));
      var tailG2 = new T.Group();
      tailG2.position.set(0, 0.3 * s, -0.29 * s);
      tailG2.userData.spin = true;
      var tball = ball(0.07 * s, furMat, 0, 0.02 * s, -0.09, 1, 1, 1.5);
      tailG2.add(tball);
      upper.add(tailG2);
      var brush = new T.Group();
      brush.position.set(0.02 * s, -0.35 * s, 0.06 * s);
      brush.rotation.x = -0.45;
      brush.add(cylinder(0.016 * s, 0.013 * s, 0.26 * s, 6, pm(0xB98752), 0, 0.02 * s, 0));
      brush.add(ball(0.034 * s, pm(cfg.deco), 0, 0.17 * s, 0, 1, 1.5, 1));
      arms[1].add(brush);

    } else if (cfg.look === "penguin") {
      /* 차콜·골드 펭귄 — 흰 얼굴 + 미니 왕관 + 빨간 넥타이 */
      upper.add(ball(0.3 * s, furMat, 0, 0.34, 0, 1, 1.12, 0.95));
      upper.add(ball(0.23 * s, pm(0xFFFFFF), 0, 0.33, 0.13, 0.95, 1.08, 0.62));
      upper.add(ball(0.045 * s, pm(cfg.deco), 0, 0.47 * s, 0.255 * s, 1, 0.9, 0.7));
      var tie = cone(0.062 * s, 0.17 * s, pm(cfg.deco), 0, 0.37 * s, 0.27 * s, 3);
      tie.rotation.z = Math.PI; tie.rotation.y = Math.PI / 6;
      upper.add(tie);
      headG.add(ball(0.29 * s, furMat, 0, 0.2 * s, 0));
      headG.add(ball(0.16 * s, pm(0xFFFFFF), -0.07 * s, 0.2 * s, 0.205 * s, 1, 1.05, 0.55));
      headG.add(ball(0.16 * s, pm(0xFFFFFF), 0.07 * s, 0.2 * s, 0.205 * s, 1, 1.05, 0.55));
      eyes(0.235 * s, 0.3 * s, 0.058 * s, 0.095 * s);
      beakFwd(0.13 * s, 0.055 * s, 0.145 * s, 0.325 * s, 0xE8902E);
      headG.add(cylinder(0.145 * s, 0.155 * s, 0.075 * s, 14, pm(cfg.accent), 0, 0.5 * s, 0));
      var ck;
      for (ck = 0; ck < 5; ck++) {
        var ca = ck / 5 * Math.PI * 2;
        headG.add(cone(0.035 * s, 0.095 * s, pm(cfg.accent), Math.sin(ca) * 0.135 * s, 0.58 * s, Math.cos(ca) * 0.135 * s, 6));
      }
      headG.add(ball(0.025 * s, pm(0xD8483F), 0, 0.47 * s, 0.155 * s));
      blush(-0.19 * s, 0.19 * s, 0.29 * s, 0.04 * s);
      blush(0.19 * s, 0.19 * s, 0.29 * s, 0.04 * s);

    } else if (cfg.look === "cube") {
      /* 국장봇 — 미니 큐브 로봇 + 태극 배지 + 스프링 안테나 */
      var bd = slab(0.5 * s, 0.38 * s, 0.4 * s, 0.12, furMat);
      bd.position.y = 0.36; upper.add(bd);
      upper.add(box(0.26 * s, 0.05 * s, 0.02, pm(cfg.accent), 0, 0.29 * s, 0.245 * s));
      var badge = new T.Mesh(new T.CircleGeometry(0.075 * s, 20), new T.MeshBasicMaterial({ map: taegukTex(), transparent: true }));
      badge.position.set(0, 0.42 * s, 0.248 * s);
      upper.add(badge);
      [-1, 1].forEach(function (sd) {
        upper.add(ball(0.075 * s, pm(cfg.accent), sd * 0.28 * s, 0.5 * s, 0, 1, 0.8, 1));
      });
      var hd = slab(0.46 * s, 0.34 * s, 0.38 * s, 0.1, furMat);
      hd.position.y = 0.24 * s; headG.add(hd);
      var face = new T.Mesh(new T.PlaneGeometry(0.34 * s, 0.23 * s), new T.MeshBasicMaterial({
        map: canvasTex(192, 130, function (c, w, h) {
          c.fillStyle = "#111E2E"; c.fillRect(0, 0, w, h);
          c.fillStyle = rgbCss(cfg.eye);
          c.beginPath(); c.arc(w * 0.29, h * 0.4, 13, 0, Math.PI * 2); c.fill();
          c.beginPath(); c.arc(w * 0.71, h * 0.4, 13, 0, Math.PI * 2); c.fill();
          c.fillStyle = "#FFFFFF";
          c.beginPath(); c.arc(w * 0.29 + 4, h * 0.4 - 4, 4.5, 0, Math.PI * 2); c.fill();
          c.beginPath(); c.arc(w * 0.71 + 4, h * 0.4 - 4, 4.5, 0, Math.PI * 2); c.fill();
          c.strokeStyle = rgbCss(cfg.eye); c.lineWidth = 5; c.lineCap = "round";
          c.beginPath(); c.arc(w * 0.5, h * 0.6, 15, 0.2 * Math.PI, 0.8 * Math.PI); c.stroke();
        })
      }));
      face.position.set(0, 0.24 * s, 0.234 * s);
      headG.add(face);
      [-1, 1].forEach(function (sd) {
        headG.add(box(0.055 * s, 0.13 * s, 0.13 * s, pm(cfg.accent), sd * 0.245 * s, 0.24 * s, 0));
      });
      for (var seg = 0; seg < 3; seg++) {
        var sp = cylinder(0.009 * s, 0.009 * s, 0.055 * s, 5, metalMat, (seg % 2 ? 0.018 : -0.018) * s, (0.46 + seg * 0.045) * s, 0);
        sp.rotation.z = (seg % 2 ? -0.55 : 0.55);
        headG.add(sp);
      }
      headG.add(ball(0.035 * s, new T.MeshBasicMaterial({ color: cfg.eye }), 0, 0.62 * s, 0));

    } else if (cfg.look === "capsule") {
      /* 미장봇 — 캡슐형 블루/화이트 로봇 + 별 문양 + 쌍안테나 */
      upper.add(cylinder(0.23 * s, 0.23 * s, 0.3 * s, 18, furMat, 0, 0.32 * s, 0));
      upper.add(ball(0.23 * s, furMat, 0, 0.47 * s, 0, 1, 0.78, 1));
      upper.add(ball(0.23 * s, furMat, 0, 0.19 * s, 0, 1, 0.78, 1));
      upper.add(cylinder(0.235 * s, 0.235 * s, 0.055 * s, 18, pm(cfg.accent), 0, 0.3 * s, 0));
      var sts = starMesh(0.08 * s, pm(cfg.deco));
      sts.position.set(0, 0.38 * s, 0.235 * s);
      upper.add(sts);
      headG.add(ball(0.245 * s, furMat, 0, 0.2 * s, 0));
      // 곡면 바이저 (머리에 붙는 스크린)
      headG.add(ball(0.19 * s, pm(0x152B44), 0, 0.205 * s, 0.115 * s, 1.0, 0.7, 0.75));
      [-1, 1].forEach(function (sd) {
        headG.add(ball(0.036 * s, new T.MeshBasicMaterial({ color: cfg.eye }), sd * 0.068 * s, 0.228 * s, 0.245 * s));
        headG.add(ball(0.014 * s, new T.MeshBasicMaterial({ color: 0xFFFFFF }), sd * 0.068 * s - 0.012 * s, 0.238 * s, 0.262 * s));
      });
      var csm = new T.Mesh(new T.TorusGeometry(0.032 * s, 0.008 * s, 5, 10, Math.PI), new T.MeshBasicMaterial({ color: cfg.eye }));
      csm.rotation.z = Math.PI; csm.position.set(0, 0.175 * s, 0.252 * s);
      headG.add(csm);
      [-1, 1].forEach(function (sd) {
        var rod = cylinder(0.01 * s, 0.01 * s, 0.22 * s, 6, metalMat, sd * 0.13 * s, 0.42 * s, 0);
        rod.rotation.z = sd * -0.38; headG.add(rod);
        var tipB = ball(0.036 * s, new T.MeshBasicMaterial({ color: sd < 0 ? cfg.accent : cfg.deco }), sd * 0.21 * s, 0.53 * s, 0);
        headG.add(tipB);
      });

    } else if (cfg.look === "coin") {
      /* 코인봇 — 둥근 골드 로봇 + 동전 엠블럼 + 헤일로 링 + LED 눈 */
      upper.add(ball(0.31 * s, furMat, 0, 0.34, 0, 1, 1.02, 0.97));
      var coinC = new T.Mesh(new T.CylinderGeometry(0.095 * s, 0.095 * s, 0.02 * s, 18), new T.MeshBasicMaterial({ map: coinTex() }));
      coinC.position.set(0, 0.36 * s, 0.29 * s);
      coinC.rotation.x = Math.PI / 2;
      upper.add(coinC);
      upper.add(box(0.22 * s, 0.03 * s, 0.02, pm(cfg.accent), 0, 0.24 * s, 0.24 * s));
      headG.add(ball(0.27 * s, furMat, 0, 0.2 * s, 0));
      headG.add(ball(0.2 * s, pm(0x2B2A33), 0, 0.22 * s, 0.13 * s, 1.03, 0.92, 0.6));
      [-1, 1].forEach(function (sd) {
        var led = new T.Mesh(new T.CircleGeometry(0.058 * s, 16), new T.MeshBasicMaterial({ color: cfg.eye }));
        led.position.set(sd * 0.085 * s, 0.245 * s, 0.272 * s);
        headG.add(led);
        var led2 = new T.Mesh(new T.CircleGeometry(0.024 * s, 12), new T.MeshBasicMaterial({ color: 0xFFFFFF }));
        led2.position.set(sd * 0.085 * s - 0.018 * s, 0.262 * s, 0.276 * s);
        headG.add(led2);
      });
      var ms = new T.Mesh(new T.TorusGeometry(0.035 * s, 0.009 * s, 5, 10, Math.PI), new T.MeshBasicMaterial({ color: cfg.eye }));
      ms.rotation.z = Math.PI; ms.position.set(0, 0.17 * s, 0.27 * s);
      headG.add(ms);
      [-1, 1].forEach(function (sd) {
        var bolt = cylinder(0.045 * s, 0.045 * s, 0.05 * s, 8, pm(cfg.accent), sd * 0.27 * s, 0.22 * s, 0);
        bolt.rotation.z = Math.PI / 2; headG.add(bolt);
      });
      var halo = new T.Mesh(new T.TorusGeometry(0.2 * s, 0.021 * s, 7, 24), new T.MeshBasicMaterial({ color: 0xFFE08A }));
      halo.position.set(0, 0.56 * s, 0);
      halo.rotation.x = Math.PI / 2 - 0.32;
      halo.userData.spin = true;
      headG.add(halo);
    }

    /* 크기 */
    g.scale.multiplyScalar(1.14);
    g.userData.height = 1.55;
    g.traverse(function (o) {
      if (o.isMesh) { o.castShadow = true; o.receiveShadow = true; }
    });

    // 클릭 판정용 투명 박스
    var hit = new T.Mesh(new T.BoxGeometry(0.95, 1.5, 0.95), new T.MeshBasicMaterial({ transparent: true, opacity: 0, depthWrite: false }));
    hit.position.y = 0.75; hit.userData.part = cfg.part; hit.userData.char = cfg.key;
    g.add(hit);
    clickables.push(hit);

    return { root: g, rig: rig, upper: upper, head: headG, legs: legs, arms: arms, headY: 1.55 };
  }

  function buildCrew() {
    CREW.forEach(function (cfg) {
      var c = makeCritter(cfg);
      c.root.position.set(cfg.seat[0], 0, cfg.seat[1]);
      c.root.rotation.y = cfg.yaw;
      scene.add(c.root);
      // 발밑 접지 그림자
      var blob = new T.Mesh(new T.CircleGeometry(0.34, 20), new T.MeshBasicMaterial({
        color: 0x6B5A4C, transparent: true, opacity: 0.16, depthWrite: false
      }));
      blob.rotation.x = -Math.PI / 2; blob.scale.set(1.15, 1, 0.9);
      blob.position.set(cfg.seat[0], 0.085, cfg.seat[1]);
      scene.add(blob);

      var agent = {
        cfg: cfg, mesh: c, root: c.root, upper: c.upper, head: c.head, legs: c.legs, arms: c.arms,
        x: cfg.seat[0], z: cfg.seat[1], yaw: cfg.yaw,
        state: "work", intent: null, timer: rnd(1, 8), t: rnd(0, 10),
        path: [], pathI: 0, speed: rnd(1.15, 1.45), sit: 1, sitTarget: 1,
        stand: { x: cfg.seat[0], z: cfg.seat[1] }, seatSit: { x: cfg.seat[0], z: cfg.seat[1] },
        phase: rnd(0, 6.28), bubble: null, bubbleText: cfg.work, restKind: null,
        talkPhase: rnd(0, 6), lookTarget: null, lookT: 0, walking: 0, blob: blob
      };
      // 의자에 앉은 자세
      agent.root.position.y = 0.12;
      c.legs.forEach(function (l) { l.rotation.x = -1.45; });
      c.upper.position.y = 0.3;
      chars.push(agent);
      addBubble(agent);
    });
  }

  /* ══════════════════════════════════════════════════════════
     말풍선
     ══════════════════════════════════════════════════════════ */
  function addBubble(agent) {
    var d = document.createElement("div");
    d.className = "obub";
    d.innerHTML = '<i class="obub-name">' + agent.cfg.name + '</i><span class="obub-state"></span>';
    d.querySelector(".obub-state").textContent = agent.cfg.work;
    bubbleLayer.appendChild(d);
    agent.bubble = d;
    agent.bubbleText = agent.cfg.work;
    bubbles.push({ agent: agent, el: d });
  }

  function workBubble(a) {
    var m = liveTeam[a.cfg.key];
    if (m && m.task) {
      var t = String(m.task).split(" · ")[0].trim();
      if (t.length > 15) t = t.slice(0, 15) + "…";
      var em = m.state === "working" ? "🛠" : (m.state === "done" ? "✅" : "⏳");
      return em + " " + t;
    }
    return a.cfg.work;
  }

  function setBubble(agent, text, kind) {
    if (agent.bubbleText === text) return;
    agent.bubbleText = text;
    var el = agent.bubble;
    el.classList.remove("is-pop");
    void el.offsetWidth;
    el.classList.add("is-pop");
    el.querySelector(".obub-state").textContent = text;
    el.className = "obub is-pop" + (kind ? " obub--" + kind : "");
  }

  function updateBubbles() {
    var w = wrap.clientWidth, h = wrap.clientHeight;
    var v = new T.Vector3();
    var small = w < 620;
    var list = [];
    bubbles.forEach(function (b) {
      var a = b.agent;
      v.set(a.root.position.x, a.root.position.y + 1.86, a.root.position.z);
      v.project(camera);
      var x = (v.x * 0.5 + 0.5) * w, y = (-v.y * 0.5 + 0.5) * h;
      var vis = v.z < 1 && x > -50 && x < w + 50 && y > -20 && y < h + 20;
      list.push({ b: b, a: a, x: x, y: y, vis: vis, pri: a.state === "work" ? 1 : 0 });
    });
    list.sort(function (p, q) { return p.pri - q.pri || p.y - q.y; });
    var placed = [], shown = 0, cap = small ? 5 : 99;
    var bw = small ? 44 : 54, bh = small ? 22 : 25;
    list.forEach(function (it) {
      var el = it.b.el;
      var vis = it.vis && shown < cap;
      if (vis) {
        var x1 = it.x - bw / 2, x2 = it.x + bw / 2, y1 = it.y - bh, y2 = it.y + 4;
        for (var i = 0; i < placed.length; i++) {
          var r = placed[i];
          if (x1 < r.x2 && x2 > r.x1 && y1 < r.y2 && y2 > r.y1) { vis = false; break; }
        }
      }
      el.style.display = vis ? "block" : "none";
      if (!vis) return;
      shown++;
      placed.push({ x1: it.x - bw / 2, x2: it.x + bw / 2, y1: it.y - bh, y2: it.y + 4 });
      el.style.transform = "translate(-50%,-100%) translate(" + it.x.toFixed(1) + "px," + it.y.toFixed(1) + "px)";
    });
  }

  /* ══════════════════════════════════════════════════════════
     길찾기 (A*)
     ══════════════════════════════════════════════════════════ */
  function buildGrid() {
    var cell = 0.4;
    var minX = -13, minZ = -10;
    var gw = Math.ceil(26 / cell), gh = Math.ceil(20 / cell);
    var blocked = new Uint8Array(gw * gh);
    var pad = 0.3;
    for (var i = 0; i < gw; i++) {
      for (var j = 0; j < gh; j++) {
        var x = minX + (i + 0.5) * cell, z = minZ + (j + 0.5) * cell;
        for (var b = 0; b < blockers.length; b++) {
          var r = blockers[b];
          if (x > r[0] - pad && x < r[2] + pad && z > r[1] - pad && z < r[3] + pad) { blocked[j * gw + i] = 1; break; }
        }
      }
    }
    grid = { cell: cell, minX: minX, minZ: minZ, gw: gw, gh: gh, blocked: blocked };
  }

  function walkable(x, z) {
    if (!grid) return true;
    var i = Math.floor((x - grid.minX) / grid.cell), j = Math.floor((z - grid.minZ) / grid.cell);
    if (i < 0 || j < 0 || i >= grid.gw || j >= grid.gh) return false;
    return !grid.blocked[j * grid.gw + i];
  }

  function los(ax, az, bx, bz) {
    var dx = bx - ax, dz = bz - az, d = Math.sqrt(dx * dx + dz * dz), n = Math.ceil(d / 0.2);
    for (var i = 1; i < n; i++) {
      if (!walkable(ax + dx * i / n, az + dz * i / n)) return false;
    }
    return true;
  }

  function nearestFree(i, j) {
    for (var r = 1; r < 6; r++) {
      for (var dx = -r; dx <= r; dx++) for (var dz = -r; dz <= r; dz++) {
        if (Math.max(Math.abs(dx), Math.abs(dz)) !== r) continue;
        var ii = i + dx, jj = j + dz;
        if (ii >= 0 && jj >= 0 && ii < grid.gw && jj < grid.gh && !grid.blocked[jj * grid.gw + ii]) return [ii, jj];
      }
    }
    return [i, j];
  }

  function findPath(sx, sz, tx, tz) {
    if (!grid) return [{ x: tx, z: tz }];
    var c = grid.cell;
    var si = clamp(Math.floor((sx - grid.minX) / c), 0, grid.gw - 1);
    var sj = clamp(Math.floor((sz - grid.minZ) / c), 0, grid.gh - 1);
    var ti = clamp(Math.floor((tx - grid.minX) / c), 0, grid.gw - 1);
    var tj = clamp(Math.floor((tz - grid.minZ) / c), 0, grid.gh - 1);
    if (grid.blocked[sj * grid.gw + si]) {
      var ns = nearestFree(si, sj); si = ns[0]; sj = ns[1];
    }
    var endFree = !grid.blocked[tj * grid.gw + ti];
    if (!endFree) {
      var nt = nearestFree(ti, tj); ti = nt[0]; tj = nt[1];
    }
    var n = grid.gw * grid.gh;
    var open = [sj * grid.gw + si];
    var gScore = new Float32Array(n); gScore.fill(1e9);
    var fScore = new Float32Array(n); fScore.fill(1e9);
    var came = new Int32Array(n); came.fill(-1);
    var closed = new Uint8Array(n);
    var start = sj * grid.gw + si, goal = tj * grid.gw + ti;
    gScore[start] = 0;
    fScore[start] = Math.abs(si - ti) + Math.abs(sj - tj);
    var guard = 0;
    while (open.length && guard++ < 6000) {
      var best = 0;
      for (var k = 1; k < open.length; k++) if (fScore[open[k]] < fScore[open[best]]) best = k;
      var cur = open.splice(best, 1)[0];
      if (cur === goal) break;
      closed[cur] = 1;
      var ci = cur % grid.gw, cj = Math.floor(cur / grid.gw);
      for (var d = 0; d < 8; d++) {
        var ddx = [1, -1, 0, 0, 1, 1, -1, -1][d], ddz = [0, 0, 1, -1, 1, -1, 1, -1][d];
        var ni = ci + ddx, nj = cj + ddz;
        if (ni < 0 || nj < 0 || ni >= grid.gw || nj >= grid.gh) continue;
        var idx = nj * grid.gw + ni;
        if (grid.blocked[idx] || closed[idx]) continue;
        if (ddx && ddz && (grid.blocked[cj * grid.gw + ni] || grid.blocked[nj * grid.gw + ci])) continue;
        var cost = (ddx && ddz) ? 1.414 : 1;
        var tentative = gScore[cur] + cost;
        if (tentative < gScore[idx]) {
          gScore[idx] = tentative;
          fScore[idx] = tentative + Math.abs(ni - ti) + Math.abs(nj - tj);
          came[idx] = cur;
          if (open.indexOf(idx) === -1) open.push(idx);
        }
      }
    }
    if (came[goal] === -1 && goal !== start) return [{ x: tx, z: tz }];
    var pts = [];
    var node = goal;
    while (node !== -1) {
      var gi = node % grid.gw, gj = Math.floor(node / grid.gw);
      pts.push({ x: grid.minX + (gi + 0.5) * c, z: grid.minZ + (gj + 0.5) * c });
      if (node === start) break;
      node = came[node];
    }
    pts.reverse();
    if (endFree) pts.push({ x: tx, z: tz });
    // 시야 기반 단순화
    var out = [];
    var cx = sx, cz = sz, i2 = 0;
    while (i2 < pts.length) {
      var far = i2;
      for (var j2 = pts.length - 1; j2 > i2; j2--) {
        if (los(cx, cz, pts[j2].x, pts[j2].z)) { far = j2; break; }
      }
      out.push(pts[far]);
      cx = pts[far].x; cz = pts[far].z;
      i2 = far + 1;
    }
    return out;
  }

  /* ══════════════════════════════════════════════════════════
     자율 행동
     ══════════════════════════════════════════════════════════ */
  var LOUNGE = {
    sofa: [[-5.62, 5.72], [-5.62, 6.32], [-5.62, 6.92]],
    sofaStand: [[-4.72, 5.72], [-4.72, 6.32], [-4.72, 6.92]],
    chair: [-0.95, 7.35],
    chairStand: [-1.7, 7.2],
    coffee: [[-4.35, 4.95], [-3.1, 4.95], [-2.15, 4.95]]
  };
  var meetingSeats = [];
  (function () {
    for (var i = 0; i < 5; i++) {
      var a = i / 5 * Math.PI * 2 + 0.35;
      meetingSeats.push({ sit: [-2.35 + Math.sin(a) * 1.78, -0.35 + Math.cos(a) * 1.78], stand: [-2.35 + Math.sin(a) * 2.55, -0.35 + Math.cos(a) * 2.55], yaw: Math.atan2(-Math.sin(a), -Math.cos(a)) });
    }
  })();

  function loungeCount() { return chars.filter(function (a) { return a.state !== "work" && a.intent && (a.intent.kind === "sofa" || a.intent.kind === "chair"); }).length; }
  function coffeeCount() { return chars.filter(function (a) { return a.state !== "work" && a.intent && a.intent.kind === "coffee"; }).length; }
  function meetCount() { return chars.filter(function (a) { return a.state !== "work" && a.intent && (a.intent.kind === "meet" || a.intent.kind === "visit"); }).length; }

  // 같은 자리·줄을 다른 캐릭터가 쓰고 있는지
  function spotTaken(x, z) {
    return chars.some(function (a) {
      if (a.state === "work" || a.state === "stretch") return false;
      if (Math.hypot(a.x - x, a.z - z) < 0.62) return true;
      if (a.intent) {
        if (a.intent.sit && Math.hypot(a.intent.sit[0] - x, a.intent.sit[1] - z) < 0.55) return true;
        if (a.intent.stand && Math.hypot(a.intent.stand[0] - x, a.intent.stand[1] - z) < 0.45) return true;
      }
      return false;
    });
  }

  function goTo(agent, intent) {
    var yawTo = Math.atan2(intent.stand[0] - agent.x, intent.stand[1] - agent.z);
    var startX = agent.x, startZ = agent.z;
    // 앉아 있었다면 먼저 일어나기
    agent.sitTarget = 0;
    agent.state = "walk";
    agent.intent = intent;
    agent.walking = 0;
    agent.path = findPath(startX, startZ, intent.stand[0], intent.stand[1]);
    agent.pathI = 0;
    agent.yawTarget = yawTo;
    setBubble(agent, "🚶 이동 중", "move");
  }

  function maybeBreak(agent) {
    var r = Math.random();
    var freeSofa = LOUNGE.sofa.filter(function (s) { return !spotTaken(s[0], s[1]); });
    var freeChair = !spotTaken(LOUNGE.chair[0], LOUNGE.chair[1]);
    var freeMeeting = meetingSeats.filter(function (s) { return !spotTaken(s.sit[0], s.sit[1]); });
    var freeCoffee = LOUNGE.coffee.filter(function (s) { return !spotTaken(s[0], s[1]); });

    if (r < 0.5 && loungeCount() < 2 && (freeSofa.length || freeChair)) {
      if (Math.random() < 0.62 && freeSofa.length) {
        var idx = Math.floor(Math.random() * freeSofa.length);
        goTo(agent, { kind: "sofa", stand: LOUNGE.sofaStand[LOUNGE.sofa.indexOf(freeSofa[idx])], sit: freeSofa[idx], yaw: Math.PI / 2, rest: rnd(22, 38), label: "☕ 소파에서 휴식" });
      } else if (freeChair) {
        goTo(agent, { kind: "chair", stand: LOUNGE.chairStand, sit: LOUNGE.chair, yaw: -Math.PI / 2.2, rest: rnd(18, 32), label: "☕ 휴식 중" });
      }
      return;
    }
    if (r < 0.68 && coffeeCount() < 2 && freeCoffee.length) {
      var c = pick(freeCoffee);
      goTo(agent, { kind: "coffee", stand: c, sit: null, yaw: Math.PI, rest: rnd(12, 20), label: "☕ 커피 한 모금" });
      return;
    }
    if (r < 0.8 && meetCount() < 2 && freeMeeting.length) {
      var m = pick(freeMeeting);
      goTo(agent, { kind: "meet", stand: m.stand, sit: m.sit, yaw: m.yaw, rest: rnd(20, 34), label: "🤝 회의 중" });
      return;
    }
    if (r < 0.9) {
      // 다른 팀 잠깐 방문
      var others = chars.filter(function (a) { return a.cfg.key !== agent.cfg.key && a.cfg.zone !== agent.cfg.zone; });
      var target = pick(others);
      if (target && meetCount() < 3) {
        var ox = target.cfg.seat[0] + 1.0, oz = target.cfg.seat[1] + 0.2;
        if (walkable(ox, oz)) {
          goTo(agent, {
            kind: "visit", stand: [ox, oz], sit: null, yaw: Math.atan2(target.cfg.seat[0] - ox, target.cfg.seat[1] - oz),
            rest: rnd(9, 15), label: "💬 이야기 중", target: target
          });
          target.lookTarget = agent; target.lookT = 9;
          return;
        }
      }
    }
    // 스트레칭 (자리에서 잠깐 일어나 기지개)
    agent.state = "stretch";
    agent.timer = rnd(3.4, 5.2);
    setBubble(agent, "🙆 스트레칭", "rest");
  }

  function goHome(agent) {
    agent.sitTarget = 0;
    var intent = {
      kind: "home", stand: [agent.cfg.seat[0], agent.cfg.seat[1]],
      sit: [agent.cfg.seat[0], agent.cfg.seat[1]], yaw: agent.cfg.yaw,
      rest: 0, label: workBubble(agent), home: true
    };
    agent.state = "walk";
    agent.intent = intent;
    agent.path = findPath(agent.x, agent.z, intent.stand[0], intent.stand[1]);
    agent.pathI = 0;
    agent.yawTarget = Math.atan2(intent.stand[0] - agent.x, intent.stand[1] - agent.z);
    agent.walking = 0;
    setBubble(agent, "💻 자리로 복귀", "move");
  }

  function arrive(agent) {
    var it = agent.intent;
    if (it.home) {
      agent.state = "work";
      agent.timer = rnd(16, 34);
      agent.sitTarget = 1;
      agent.yawTarget = it.yaw;
      setBubble(agent, workBubble(agent), "");
      return;
    }
    agent.state = "rest";
    agent.timer = it.rest;
    agent.restKind = it.kind;
    if (it.sit) { agent.seatSit = { x: it.sit[0], z: it.sit[1] }; agent.sitTarget = 1; }
    else { agent.sitTarget = 0; }
    agent.yawTarget = it.yaw;
    setBubble(agent, it.label, it.kind === "home" ? "" : "rest");
  }

  function updateAgent(a, dt) {
    a.t += dt;
    if (a.lookT > 0) { a.lookT -= dt; if (a.lookT <= 0) a.lookTarget = null; }

    if (a.state === "work") {
      a.timer -= dt;
      if (a.sitTarget === 1 && a.yaw !== a.cfg.yaw) a.yawTarget = a.cfg.yaw;
      if (a.timer <= 0) {
        a.timer = rnd(14, 34);
        maybeBreak(a);
      }
      // 타이핑
      var tp = Math.sin(a.t * 9 + a.phase) * 0.14;
      a.arms[0].rotation.x = -0.95 + tp;
      a.arms[1].rotation.x = -0.95 - tp;
      a.arms[0].rotation.z = 0.12;
      a.arms[1].rotation.z = -0.12;
      a.head.rotation.x = 0.06 + Math.sin(a.t * 1.4) * 0.02;
      a.head.rotation.y = Math.sin(a.t * 0.5 + a.phase) * 0.13;
      if (a.lookTarget) {
        var dx = a.lookTarget.root.position.x - a.root.position.x;
        var dz = a.lookTarget.root.position.z - a.root.position.z;
        a.head.rotation.y = clamp(Math.atan2(dx, dz) * 0.4, -0.5, 0.5);
      }
    } else if (a.state === "walk") {
      follow(a, dt);
    } else if (a.state === "rest") {
      a.timer -= dt;
      if (a.restKind === "sofa" || a.restKind === "chair" || a.restKind === "home" || a.restKind === "meet") {
        a.arms[0].rotation.x = -0.5 + Math.sin(a.t * 1.2) * 0.05;
        a.arms[1].rotation.x = -0.5 - Math.sin(a.t * 1.2) * 0.05;
        a.arms[0].rotation.z = 0.1; a.arms[1].rotation.z = -0.1;
        if (a.restKind === "meet") {
          var mate = null;
          for (var mi = 0; mi < chars.length; mi++) {
            var o = chars[mi];
            if (o !== a && o.state === "rest" && o.restKind === "meet") { mate = o; break; }
          }
          a.head.rotation.x = 0.05 + Math.sin(a.t * 3.2) * 0.14;
          if (mate) {
            var ang = Math.atan2(mate.x - a.x, mate.z - a.z) - a.root.rotation.y;
            ang = Math.atan2(Math.sin(ang), Math.cos(ang));
            a.head.rotation.y = clamp(ang, -0.8, 0.8) * 0.8;
          } else {
            a.head.rotation.y = Math.sin(a.t * 0.8) * 0.25;
          }
          if (Math.random() < 0.004) a.arms[1].rotation.x = -1.4;
        } else {
          a.head.rotation.x = 0.08 + Math.sin(a.t * 0.9) * 0.03;
          a.head.rotation.y = Math.sin(a.t * 0.4 + a.phase) * 0.2;
        }
      } else if (a.restKind === "coffee") {
        a.arms[0].rotation.x = -0.3;
        a.arms[1].rotation.x = -1.55 + Math.sin(a.t * 1.3) * 0.25;
        a.head.rotation.x = 0.16;
        a.head.rotation.y = Math.sin(a.t * 0.5) * 0.22;
      } else if (a.restKind === "visit") {
        a.arms[0].rotation.x = -0.4 + Math.sin(a.t * 2.2) * 0.18;
        a.arms[1].rotation.x = -0.6;
        a.head.rotation.y = 0;
        a.head.rotation.x = 0.03;
      }
      if (a.timer <= 0) goHome(a);
    } else if (a.state === "stretch") {
      a.timer -= dt;
      a.sitTarget = 0;
      a.arms[0].rotation.x = -2.5; a.arms[1].rotation.x = -2.5;
      a.arms[0].rotation.z = 0.4; a.arms[1].rotation.z = -0.4;
      a.head.rotation.x = -0.16;
      a.root.rotation.y = lerpAngle(a.root.rotation.y, 0, 0.05);
      if (a.timer <= 0) {
        a.state = "work"; a.timer = rnd(16, 30); a.sitTarget = 1;
        setBubble(a, workBubble(a), "");
      }
    }

    // 앉기 보간
    a.sit = lerp(a.sit, a.sitTarget, Math.min(1, dt * 6));
    a.root.position.y = 0.12 * a.sit;
    a.legs.forEach(function (l) { l.rotation.x = -1.45 * a.sit; });

    // 걷기 애니메이션
    if (a.state === "walk") {
      a.walking += dt;
      var sw = Math.sin(a.walking * 9);
      a.legs[0].rotation.x = sw * 0.55;
      a.legs[1].rotation.x = -sw * 0.55;
      a.arms[0].rotation.x = -sw * 0.5;
      a.arms[1].rotation.x = sw * 0.5;
      a.upper.position.y = 0.3 + Math.abs(Math.sin(a.walking * 9)) * 0.025;
      a.head.rotation.x = 0;
    } else {
      a.upper.position.y = 0.3 + Math.sin(a.t * 1.6 + a.phase) * 0.008;
    }

    // 방향 보간
    if (a.yawTarget !== undefined) {
      a.root.rotation.y = lerpAngle(a.root.rotation.y, a.yawTarget, Math.min(1, dt * 7));
    }

    // 위치 반영
    a.root.position.x = a.x; a.root.position.z = a.z;
    if (a.blob) { a.blob.position.x = a.x; a.blob.position.z = a.z; }
  }

  function follow(a, dt) {
    if (!a.path || a.pathI >= a.path.length) {
      // 도착
      if (a.intent && a.intent.sit) {
        // 좌석으로 미끄러져 앉기
        var sx = a.intent.sit[0], sz = a.intent.sit[1];
        var d2 = Math.hypot(sx - a.x, sz - a.z);
        if (d2 > 0.05) {
          var step = Math.min(d2, a.speed * dt * 1.3);
          a.x += (sx - a.x) / d2 * step;
          a.z += (sz - a.z) / d2 * step;
          a.yawTarget = Math.atan2(sx - a.x, sz - a.z);
          return;
        }
      }
      arrive(a);
      return;
    }
    var p = a.path[a.pathI];
    var dx = p.x - a.x, dz = p.z - a.z;
    var d = Math.hypot(dx, dz);
    if (d < 0.12) { a.pathI++; return; }
    var step2 = Math.min(d, a.speed * dt);
    a.x += dx / d * step2;
    a.z += dz / d * step2;
    a.yawTarget = Math.atan2(dx, dz);
  }

  function lerpAngle(a, b, t) {
    var d = ((b - a + Math.PI) % (Math.PI * 2) + Math.PI * 2) % (Math.PI * 2) - Math.PI;
    return a + d * t;
  }

  function kickoff() {
    // 시작부터 휴게실·회의에 사람이 보이도록
    setTimeout(function () { if (chars[5]) maybeForce(chars[5], "sofa"); }, 4200);
    setTimeout(function () { if (chars[2]) maybeForce(chars[2], "coffee"); }, 7600);
    setTimeout(function () { if (chars[6]) maybeForce(chars[6], "sofa"); }, 15500);
    setTimeout(function () { if (chars[4]) maybeForce(chars[4], "meet"); }, 21000);
  }

  function maybeForce(a, kind) {
    if (a.state !== "work") return;
    if (kind === "sofa") {
      var free = LOUNGE.sofa.filter(function (s) { return !spotTaken(s[0], s[1]); });
      if (free.length && loungeCount() < 2) {
        var i = LOUNGE.sofa.indexOf(free[0]);
        goTo(a, { kind: "sofa", stand: LOUNGE.sofaStand[i], sit: free[0], yaw: Math.PI / 2, rest: rnd(24, 36), label: "☕ 소파에서 휴식" });
      }
    } else if (kind === "coffee") {
      if (coffeeCount() < 2) goTo(a, { kind: "coffee", stand: LOUNGE.coffee[0], sit: null, yaw: Math.PI, rest: rnd(14, 22), label: "☕ 커피 한 모금" });
    } else if (kind === "meet") {
      var freeM = meetingSeats.filter(function (s) { return !spotTaken(s.sit[0], s.sit[1]); });
      if (freeM.length) {
        var m = freeM[0];
        goTo(a, { kind: "meet", stand: m.stand, sit: m.sit, yaw: m.yaw, rest: rnd(24, 34), label: "🤝 회의 중" });
      }
    }
  }

  /* ══════════════════════════════════════════════════════════
     봇 상태 · 활성 효과
     ══════════════════════════════════════════════════════════ */
  function loadBotStatus() {
    fetch("data/bot_status.json", { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d || !d.bots) return;
        botMeta.fetched = true;
        botMeta.live = d.summary ? d.summary.live_count : d.bots.filter(function (b) { return b.mode === "LIVE"; }).length;
        botMeta.dry = d.summary ? d.summary.dry_count : d.bots.filter(function (b) { return b.mode === "DRY"; }).length;
        botMeta.total = d.summary ? (d.summary.total || d.bots.length) : d.bots.length;
        botMeta.running = d.bots.filter(function (b) { return b.running; }).length;
        botMeta.at = d.generated_label || "";
        botRows = d.bots.map(function (b) { return { label: b.label, mode: b.mode, running: !!b.running }; });
        if (d.team && d.team.members) {
          liveTeam = {};
          d.team.members.forEach(function (m) { liveTeam[m.id] = m; });
          teamAsOf = d.team.as_of || "";
          var asEl = document.getElementById("teamAsOf");
          if (asEl && teamAsOf) asEl.textContent = teamAsOf + " 기준";
          chars.forEach(function (a) {
            if (a.state === "work") setBubble(a, workBubble(a), "");
          });
        }
        drawTicker();
        updateLiveLine();
        if (liveEl) liveEl.setAttribute("data-bots", "관제 " + botMeta.running + "종 · 실전 " + botMeta.live);
      })
      .catch(function () { });
  }

  /* ══════════════════════════════════════════════════════════
     이벤트 · 렌더
     ══════════════════════════════════════════════════════════ */
  function bindEvents() {
    if (window.ResizeObserver) {
      new ResizeObserver(function () { resize(); }).observe(wrap);
    } else {
      window.addEventListener("resize", resize);
    }
    window.addEventListener("resize", resize);

    canvas.addEventListener("pointerdown", function (e) {
      pointer.down = true; pointer.moved = false;
      pointer.x = e.clientX; pointer.y = e.clientY;
      pointer.sx = e.clientX; pointer.sy = e.clientY;
      canvas.setPointerCapture && canvas.setPointerCapture(e.pointerId);
    });
    canvas.addEventListener("pointermove", function (e) {
      if (!pointer.down) return;
      var dx = e.clientX - pointer.x, dy = e.clientY - pointer.y;
      if (Math.abs(e.clientX - pointer.sx) + Math.abs(e.clientY - pointer.sy) > 4) pointer.moved = true;
      if (pointer.moved) {
        cam.az = clamp(cam.az + dx * 0.005, Math.PI * 0.25 - 0.45, Math.PI * 0.25 + 0.55);
        cam.el = clamp(cam.el + dy * 0.004, 0.34, 0.95);
        pointer.x = e.clientX; pointer.y = e.clientY;
        placeCamera(); fitCamera();
      }
    });
    canvas.addEventListener("pointermove", function (e) {
      if (!pointer.down) hoverAt(e.clientX, e.clientY);
    });
    canvas.addEventListener("pointerleave", function () {
      if (tipEl) tipEl.classList.remove("is-on");
      canvas.style.cursor = "grab";
    });
    canvas.addEventListener("pointerup", function (e) {
      pointer.down = false;
      if (!pointer.moved) pickAt(e.clientX, e.clientY);
    });
    canvas.addEventListener("pointercancel", function () { pointer.down = false; });
    canvas.addEventListener("wheel", function (e) {
      e.preventDefault();
      cam.zoom = clamp(cam.zoom * (e.deltaY > 0 ? 0.94 : 1.06), 0.8, 1.9);
      fitCamera();
    }, { passive: false });

    // 터치 핀치
    var touches = {};
    canvas.addEventListener("touchstart", function (e) {
      if (e.touches.length === 2) {
        touches.d = Math.hypot(e.touches[0].clientX - e.touches[1].clientX, e.touches[0].clientY - e.touches[1].clientY);
      }
    }, { passive: true });
    canvas.addEventListener("touchmove", function (e) {
      if (e.touches.length === 2 && touches.d) {
        e.preventDefault();
        var d = Math.hypot(e.touches[0].clientX - e.touches[1].clientX, e.touches[0].clientY - e.touches[1].clientY);
        cam.zoom = clamp(cam.zoom * (d / touches.d), 0.8, 2.0);
        touches.d = d;
        fitCamera();
      }
    }, { passive: false });
    canvas.addEventListener("touchend", function () { touches.d = 0; }, { passive: true });

    var reset = document.getElementById("camReset");
    if (reset) reset.addEventListener("click", function () {
      cam.az = Math.PI * 0.25; cam.el = 0.60; cam.zoom = 1; placeCamera(); fitCamera();
    });
    var pause = document.getElementById("actPause");
    if (pause) pause.addEventListener("click", function () {
      paused = !paused;
      pause.classList.toggle("is-on", paused);
      pause.textContent = paused ? "▶ 자동 행동" : "⏸ 자동 행동";
    });

    // 팀/구역 버튼 → 상세
    Array.prototype.forEach.call(document.querySelectorAll(".zone-btn"), function (b) {
      b.addEventListener("click", function () {
        var part = b.getAttribute("data-part");
        if (window.officeShowDetail) window.officeShowDetail(part);
        var mapCard = document.querySelector(".map-card");
        if (mapCard && mapCard.classList.contains("is-big")) {
          var ev = new KeyboardEvent("keydown", { key: "Escape" });
          document.dispatchEvent(ev);
        }
        if (window.innerWidth < 940) {
          var d = document.getElementById("partDetail");
          if (d) try { d.scrollIntoView({ behavior: "smooth", block: "center" }); } catch (err) { }
        }
      });
    });

    document.addEventListener("visibilitychange", function () {
      lastNow = 0;
    });
  }

  function pickAt(cx, cy) {
    var hits = castAt(cx, cy);
    if (!hits.length) return;
    var part = hits[0].object.userData.part;
    if (!part) return;
    if (window.officeShowDetail) window.officeShowDetail(part);
    var ch = hits[0].object.userData.char;
    if (ch) highlightChar(ch);
  }

  function castAt(cx, cy) {
    var r = canvas.getBoundingClientRect();
    var nx = ((cx - r.left) / r.width) * 2 - 1;
    var ny = -((cy - r.top) / r.height) * 2 + 1;
    raycaster.setFromCamera({ x: nx, y: ny }, camera);
    return raycaster.intersectObjects(clickables, false);
  }

  function hoverAt(cx, cy) {
    var now = performance.now();
    if (now - hoverStamp < 110) return;
    hoverStamp = now;
    var hits = castAt(cx, cy);
    var ch = hits.length && hits[0].object.userData.char;
    if (ch) {
      var cfg = null;
      for (var i = 0; i < chars.length; i++) if (chars[i].cfg.key === ch) cfg = chars[i].cfg;
      if (cfg && tipEl) {
        tipEl.innerHTML = "<b>" + cfg.name + "</b><span>" + (cfg.role || "") + "</span>";
        var r2 = canvas.getBoundingClientRect();
        tipEl.style.left = (cx - r2.left) + "px";
        tipEl.style.top = (cy - r2.top - 10) + "px";
        tipEl.classList.add("is-on");
      }
      canvas.style.cursor = "pointer";
    } else {
      if (tipEl) tipEl.classList.remove("is-on");
      canvas.style.cursor = "grab";
    }
  }

  function highlightChar(key) {
    selectedKey = key;
    var a = chars.filter(function (c) { return c.cfg.key === key; })[0];
    if (!a) return;
    if (!selectedRing) {
      selectedRing = mesh(new T.RingGeometry(0.34, 0.46, 30), new T.MeshBasicMaterial({
        color: 0x5FBF8F, transparent: true, opacity: 0.75, side: T.DoubleSide
      }), 0, 0.09, 0);
      selectedRing.rotation.x = -Math.PI / 2;
      selectedRing.castShadow = false; selectedRing.receiveShadow = false;
      scene.add(selectedRing);
    }
    selectedRing.visible = true;
    selectedRing.userData.follow = key;
    selectedRing.position.set(a.root.position.x, 0.1, a.root.position.z);
  }

  function animate() {
    requestAnimationFrame(animate);
    var now = performance.now();
    var dt = lastNow ? Math.min((now - lastNow) / 1000, 0.06) : 0.016;
    lastNow = now;

    var view = document.getElementById("view-office");
    visible = !document.hidden && (!view || view.classList.contains("is-active"));
    if (!visible) return;

    if (!paused) {
      chars.forEach(function (a) { updateAgent(a, dt); });
      // 활성 효과
      var pulse = 0.5 + Math.sin(now * 0.003) * 0.5;
      pulseMats.forEach(function (m2) {
        if (m2.material && m2.material.color) {
          m2.material.color.setRGB(0.35 + pulse * 0.35, 0.85 + pulse * 0.15, 0.55 + pulse * 0.2);
        }
      });
      if (tradeGlow) tradeGlow.intensity = botMeta.running ? (0.14 + pulse * 0.22) : 0.05;
      if (hubCore) {
        hubCore.rotation.y += dt * 0.6;
        hubCore.material.emissiveIntensity = 0.7 + Math.sin(now * 0.002) * 0.3;
        hubHolo.position.y = 1.72 + Math.sin(now * 0.0012) * 0.04;
      }
      chars.forEach(function (a) {
        a.root.traverse(function (o) {
          if (o.userData.spin) o.rotation.y += dt * 0.8;
          if (o.userData.sway !== undefined && o.userData.swayBase !== undefined) {
            o.rotation.z = o.userData.swayBase + Math.sin(now * 0.0016 + o.userData.sway) * 0.08;
          }
        });
      });
      tickAcc += dt;
      if (tickAcc > 0.12) { tickAcc = 0; drawTicker(); }
      screenTex.forEach(function (t2) {
        if (t2.__code) { t2.offset.y -= dt * 0.035; }
      });

      // 말풍선 상태 갱신
      chars.forEach(function (a) {
        if (a.state === "walk") setBubble(a, a.intent && a.intent.home ? "💻 자리로 복귀" : "🚶 이동 중", "move");
      });
    }

    if (selectedRing) {
      var sel = chars.filter(function (c) { return c.cfg.key === selectedRing.userData.follow; })[0];
      if (sel) {
        selectedRing.position.x = sel.root.position.x;
        selectedRing.position.z = sel.root.position.z;
        selectedRing.rotation.z = now * 0.001;
      }
    }

    updateBubbles();
    renderer.render(scene, camera);
  }
  var tickAcc = 0, liveAcc = 0;

  function updateLiveLine() {
    var lounge = chars.filter(function (a) { return a.state === "rest" && (a.restKind === "sofa" || a.restKind === "chair"); }).length;
    var coffee = chars.filter(function (a) { return a.state === "rest" && a.restKind === "coffee"; }).length;
    var meet = chars.filter(function (a) { return a.state === "rest" && a.restKind === "meet"; }).length;
    var working = chars.filter(function (a) { return a.state === "work" || a.state === "stretch"; }).length;
    if (liveEl) {
      liveEl.innerHTML = '<span class="ol-dot"></span>지금 ' + chars.length + '명 · <b>💻 작업 ' + working + '</b>' +
        ' · <b>☕ 휴게실 ' + lounge + (coffee ? " · 커피 " + coffee : "") + '</b>' +
        (meet ? ' · <b>🤝 회의 ' + meet + '</b>' : '') +
        (botMeta.fetched ? ' <span class="ol-sep"></span>봇 관제 ' + botMeta.running + '종' : '') +
        (teamAsOf ? ' <span class="team-asof">팀 현황 ' + teamAsOf.slice(5, 16) + ' 기준</span>' : '');
    }
  }

  window.Office3D = {
    state: function () {
      return chars.map(function (a) {
        return { k: a.cfg.key, s: a.state, intent: a.intent && a.intent.kind, x: +a.x.toFixed(2), z: +a.z.toFixed(2), rest: +a.timer.toFixed(1) };
      });
    },
    pause: function (on) { paused = !!on; },
    simulate: function (sec, step) {
      step = step || 0.05;
      for (var t = 0; t < sec; t += step) {
        chars.forEach(function (a) { updateAgent(a, step); });
      }
      return this.state();
    },
    reset: function () { cam.az = Math.PI * 0.25; cam.el = 0.57; cam.zoom = 1.0; placeCamera(); fitCamera(); },
    pos: function (key) {
      var a = chars.filter(function (c) { return c.cfg.key === key; })[0];
      if (!a) return null;
      var v = new T.Vector3(a.root.position.x, a.root.position.y + 0.8, a.root.position.z);
      v.project(camera);
      return [ (v.x * 0.5 + 0.5) * wrap.clientWidth, (-v.y * 0.5 + 0.5) * wrap.clientHeight ];
    },
  };

  init();
})();
