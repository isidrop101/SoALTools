"use strict";
// `level` mode: a field area as a 3-D scene (view `area`, hash #area/a101b[/record]).  Read-only.
//
// Presentation only: every byte is decoded by tools/gamedata/mldarea.py through viewer/levelapi.py
// (/api/level/areas | area?id= | geom?id=) -- the placed objects of field/a<area>.mld (name, objId, pos / rot / scale,
// model + collision chunk offsets), each joined to the M%05d label of field/me<area>.sct that its objId names, and the
// rest-pose geometry of the NJCM models placed by each record's matrix.  Textures come from /api/texture.
//
// Loaded BEFORE app.js, which merges LEVELVIEWS into VIEWS/MODES.  Uses its globals ($, el, link, KEY, DATA, GRID ...)
// only inside functions, i.e. after app.js ran.

const LV = {
  list: null,          // /api/level/areas
  id: "",              // the area open in the scene
  doc: null,           // /api/level/area
  geom: null,          // /api/level/geom
  scene: null,         // the WebGL scene object (see lvScene)
  sel: null,           // picked record index
  // marker toggles (also filter the record table) and mesh toggles, by kind
  markers: new Set(["chest", "motscpt", "touch", "ladder", "npc", "house", "moonfish"]),
  meshes: new Set(),   // kinds whose geometry is hidden
  opt: { tex: true, unlit: false, top: true, huge: false, mesh: true, boxes: true, col: false, catch: false },
  col: null,           // /api/level/collision (loaded when the walk mesh is first switched on)
  q: "", scriptOnly: false,
  cut: null,           // section plane: scenery above this y is not drawn (null = off)
  fly: false,          // camera mode: false = orbit, true = free fly (remembered per viewer, localStorage)
  flySpeed: 1,         // fly speed multiplier on the area's size per second (wheel / slider)
  sort: { col: "", dir: 1 },   // record table sort
  tab: "records",     // records | yield
  groups: {},          // names/guide.tsv group -> areas
  navMode: "zones",      // area list ordering: raw | zones | play (remembered per viewer)
  zdata: null,         // /api/level/zones (zones + playthrough, tables/zones.json)
  zmap: {},            // area id -> zone name
  zopen: new Set(),    // zones expanded ("!name" = collapsed on purpose) in the Zones list (remembered)
  navEntry: 0,         // playthrough entry last clicked (so the same area under another entry is not lit)
};
// per-viewer conveniences only: every access can throw (private window, blocked site data) and the page works without
const lvStore = {
  get(k) { try { return localStorage.getItem("soa.lv." + k); } catch (e) { return null; } },
  set(k, v) { try { localStorage.setItem("soa.lv." + k, String(v)); } catch (e) { /* not remembered */ } },
};
LV.fly = lvStore.get("fly") === "1";
{ const m = lvStore.get("navmode"); if (m === "raw" || m === "zones" || m === "play") LV.navMode = m; }
{ try { LV.zopen = new Set(JSON.parse(lvStore.get("zopen") || "[]") || []); } catch (e) { LV.zopen = new Set(); } }
{ const v = parseFloat(lvStore.get("flyspeed")); if (v > 0.01 && v < 100) LV.flySpeed = v; }
const LV_FLY_KEYS = new Set(["KeyW", "KeyA", "KeyS", "KeyD", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
                             "KeyQ", "KeyE", "KeyC", "Space", "ShiftLeft", "ShiftRight"]);

const LV_COLORS = {
  chest: "#e8b83c", motscpt: "#5aa9e6", touch: "#d05fd0", ladder: "#6cc070", npc: "#f08a4b", house: "#3fc1b0",
  moonfish: "#7fe3ee", wall: "#9aa4b2", ground: "#b08c64", kmap: "#d0d0d0", effect: "#e05f5f", ship: "#b08ad8",
  world: "#7f8fd0", other: "#aaaaaa",
};
const LV_KIND_HELP = {
  chest: "treasure: a chest (params[8] = chest number)", motscpt: "motion-script object: door, switch, lift",
  touch: "goscript: invisible touch / A-button zone (scale = its size)", ladder: "hasigo: ladder end",
  npc: "man: NPC / actor", house: "building entrance (house, housein, hload)", moonfish: "moonfish pickup",
  wall: "wall, walluv, wallmot: scenery (static, scrolling UV, moving)", ground: "walk cell: collision only, no model",
  kmap: "camera / map region", effect: "eff_*: effect emitter", ship: "sb_*: ship-battle parts",
  world: "fld*: world-map controller", other: "unclassified name",
};
const LV_KINDS = ["chest", "motscpt", "touch", "ladder", "npc", "house", "moonfish", "wall", "ground", "kmap",
                  "effect", "ship", "world", "other"];
const lvEnc = encodeURIComponent;
const lvF = (v, n = 1) => (Math.abs(v) < 1e-9 ? 0 : v).toFixed(n);

async function lvGet(path) {
  const r = await fetch(path, { cache: "no-store" });
  const j = await r.json().catch(() => ({ ok: false, error: `${path}: ${r.status}` }));
  if (j.ok === false && j.error) throw new Error(j.error);
  return j;
}

// --------------------------------------------------------------------------- tiny column-major matrix kit
const m4 = {
  ident: () => new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]),
  mul(a, b) {            // a * b
    const o = new Float32Array(16);
    for (let c = 0; c < 4; c++)
      for (let r = 0; r < 4; r++)
        o[c * 4 + r] = a[r] * b[c * 4] + a[4 + r] * b[c * 4 + 1] + a[8 + r] * b[c * 4 + 2] + a[12 + r] * b[c * 4 + 3];
    return o;
  },
  persp(fov, asp, n, f) {
    const t = 1 / Math.tan(fov / 2);
    return new Float32Array([t / asp, 0, 0, 0, 0, t, 0, 0, 0, 0, (f + n) / (n - f), -1, 0, 0, 2 * f * n / (n - f), 0]);
  },
  look(eye, at, up) {
    const z = norm3(sub3(eye, at)), x = norm3(cross3(up, z)), y = cross3(z, x);
    return new Float32Array([x[0], y[0], z[0], 0, x[1], y[1], z[1], 0, x[2], y[2], z[2], 0,
                             -dot3(x, eye), -dot3(y, eye), -dot3(z, eye), 1]);
  },
  fromRec(m) {           // the server's row-major 3x4 -> column-major 4x4
    return new Float32Array([m[0], m[4], m[8], 0, m[1], m[5], m[9], 0, m[2], m[6], m[10], 0, m[3], m[7], m[11], 1]);
  },
  apply(a, p) {
    return [a[0] * p[0] + a[4] * p[1] + a[8] * p[2] + a[12], a[1] * p[0] + a[5] * p[1] + a[9] * p[2] + a[13],
            a[2] * p[0] + a[6] * p[1] + a[10] * p[2] + a[14], a[3] * p[0] + a[7] * p[1] + a[11] * p[2] + a[15]];
  },
};
const sub3 = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const dot3 = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross3 = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const norm3 = (a) => { const l = Math.hypot(a[0], a[1], a[2]) || 1; return [a[0] / l, a[1] / l, a[2] / l]; };

// --------------------------------------------------------------------------- WebGL scene
const LV_VERT = `
  attribute vec3 aPos; attribute vec3 aNrm; attribute vec2 aUV;
  uniform mat4 uVP; uniform mat4 uModel;
  varying vec3 vN; varying vec2 vUV; varying float vY;
  void main() {
    vN = (uModel * vec4(aNrm, 0.0)).xyz;
    vUV = aUV;
    vec4 w = uModel * vec4(aPos, 1.0);
    vY = w.y;
    gl_Position = uVP * w;
  }`;
const LV_FRAG = `
  precision mediump float;
  varying vec3 vN; varying vec2 vUV; varying float vY;
  uniform sampler2D uTex; uniform float uHasTex; uniform float uUnlit; uniform vec4 uColor; uniform float uFlat; uniform float uCut;
  void main() {
    if (uFlat > 1.5) {
      vec3 cn = normalize(vN);
      float k = 0.55 + 0.45 * abs(dot(cn, normalize(vec3(0.4, 0.8, 0.5))));
      gl_FragColor = vec4(uColor.rgb * k, uColor.a);
      return;
    }
    if (uFlat > 0.5) { gl_FragColor = uColor; return; }
    if (vY > uCut) discard;
    vec3 n = normalize(vN);
    float key = max(dot(n, normalize(vec3(0.4, 0.8, 0.5))), 0.0) * 0.6 + max(dot(-n, normalize(vec3(0.4, 0.8, 0.5))), 0.0) * 0.25;
    if (uHasTex > 0.5) {
      vec4 t = texture2D(uTex, vUV);
      if (t.a < 0.35) discard;
      gl_FragColor = vec4(t.rgb * mix(0.45 + 0.8 * key, 1.0, uUnlit), 1.0);
    } else {
      gl_FragColor = vec4(vec3(0.55, 0.58, 0.64) * mix(0.4 + 0.9 * key, 1.0, uUnlit), 1.0);
    }
  }`;

function lvShader(gl, src, kind) {
  const s = gl.createShader(kind);
  gl.shaderSource(s, src);
  gl.compileShader(s);
  if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
  return s;
}

function lvHsl(h, sat, l) {
  const f = (n) => { const k = (n + h / 30) % 12, a = sat * Math.min(l, 1 - l); return l - a * Math.max(-1, Math.min(k - 3, 9 - k, 1)); };
  return [f(0), f(8), f(4)];
}
const hexColor = (h) => [parseInt(h.slice(1, 3), 16) / 255, parseInt(h.slice(3, 5), 16) / 255, parseInt(h.slice(5, 7), 16) / 255];

// A unit octahedron (the marker) and a unit cube's 12 edges (a touch zone's box; the game's goscript model is a
// unit cube scaled by the record).  Positions only; the shader needs a normal and UV, so they ride along as zeros.
const LV_OCT = new Float32Array([
  1, 0, 0, -1, 0, 0, 0, 1, 0, 0, -1, 0, 0, 0, 1, 0, 0, -1]);
const LV_OCT_IDX = [0, 2, 4, 2, 1, 4, 1, 3, 4, 3, 0, 4, 2, 0, 5, 1, 2, 5, 3, 1, 5, 0, 3, 5];
const LV_BOX = new Float32Array([
  -.5, -.5, -.5, .5, -.5, -.5, .5, .5, -.5, -.5, .5, -.5, -.5, -.5, .5, .5, -.5, .5, .5, .5, .5, -.5, .5, .5]);
const LV_BOX_IDX = [0, 1, 1, 2, 2, 3, 3, 0, 4, 5, 5, 6, 6, 7, 7, 4, 0, 4, 1, 5, 2, 6, 3, 7];

function lvScene(host) {
  const canvas = el("canvas", "meshview lvcanvas");
  host.append(canvas);
  const gl = canvas.getContext("webgl", { antialias: true, alpha: false });
  if (!gl) { host.append(el("div", "warn", "WebGL unavailable")); return null; }
  const u32 = gl.getExtension("OES_element_index_uint");
  const prog = gl.createProgram();
  gl.attachShader(prog, lvShader(gl, LV_VERT, gl.VERTEX_SHADER));
  gl.attachShader(prog, lvShader(gl, LV_FRAG, gl.FRAGMENT_SHADER));
  gl.linkProgram(prog);
  gl.useProgram(prog);
  const A = { pos: gl.getAttribLocation(prog, "aPos"), nrm: gl.getAttribLocation(prog, "aNrm"),
              uv: gl.getAttribLocation(prog, "aUV") };
  const U = {};
  for (const n of ["uVP", "uModel", "uTex", "uHasTex", "uUnlit", "uColor", "uFlat", "uCut"]) U[n] = gl.getUniformLocation(prog, n);
  const white = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, white);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array([255, 255, 255, 255]));

  const S = { canvas, gl, meshes: new Map(), texes: new Map(), dirty: true, cam: { yaw: 0.8, pitch: 0.55, dist: 400, at: [0, 0, 0] },
              hover: -1, screen: [], alive: true, area: LV.id,
              mode: LV.fly ? "fly" : "orbit", fly: { pos: [0, 0, 0] }, over: false, held: new Set() };
  canvas.tabIndex = 0;
  canvas.style.outline = "none";
  // One camera, two parametrisations of the same yaw / pitch: orbit looks at cam.at from cam.dist away; fly stands at
  // fly.pos and looks along the same direction, so switching either way keeps the picture.
  const backDir = () => { const cp = Math.cos(S.cam.pitch); return [cp * Math.sin(S.cam.yaw), Math.sin(S.cam.pitch), cp * Math.cos(S.cam.yaw)]; };
  const orbitEye = () => { const b = backDir(), c = S.cam; return [c.at[0] + c.dist * b[0], c.at[1] + c.dist * b[1], c.at[2] + c.dist * b[2]]; };
  S.setFly = S.setMode = function (fly) {
    const to = fly ? "fly" : "orbit";
    if (to === S.mode) return;
    if (fly) S.fly.pos = orbitEye();
    else { const b = backDir(); S.cam.at = [S.fly.pos[0] - S.cam.dist * b[0], S.fly.pos[1] - S.cam.dist * b[1], S.fly.pos[2] - S.cam.dist * b[2]]; }
    S.mode = to;
    S.held.clear();
    S.dirty = true;
  };
  const syncFly = () => { if (S.mode === "fly") S.fly.pos = orbitEye(); };
  const buf = (data, target = gl.ARRAY_BUFFER) => {
    const b = gl.createBuffer();
    gl.bindBuffer(target, b);
    gl.bufferData(target, data, gl.STATIC_DRAW);
    return b;
  };
  const oct = { pb: buf(LV_OCT), ib: buf(new Uint16Array(LV_OCT_IDX), gl.ELEMENT_ARRAY_BUFFER), n: LV_OCT_IDX.length };
  const box = { pb: buf(LV_BOX), ib: buf(new Uint16Array(LV_BOX_IDX), gl.ELEMENT_ARRAY_BUFFER), n: LV_BOX_IDX.length };
  const zeros = buf(new Float32Array(24));
  const zeros2 = buf(new Float32Array(16));

  function texture(off) {
    if (S.texes.has(off)) return S.texes.get(off);
    const t = { gl: gl.createTexture(), ready: false };
    S.texes.set(off, t);
    const img = new Image();
    img.onload = () => {
      gl.bindTexture(gl.TEXTURE_2D, t.gl);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, img);
      const pot = (n) => (n & (n - 1)) === 0;
      if (pot(img.width) && pot(img.height)) {
        gl.generateMipmap(gl.TEXTURE_2D);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
      } else {
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      }
      t.ready = true;
      S.dirty = true;
    };
    img.src = `/api/texture?path=${lvEnc(`field/${S.area}.mld`)}&off=${off}&v=22`;
    return t;
  }

  function mesh(off) {                         // upload one baked NJCM, once
    if (S.meshes.has(off)) return S.meshes.get(off);
    const m = LV.geom.meshes[off];
    let out = null;
    if (m && m.pos.length) {
      const n = m.pos.length / 3;
      const big = n > 65535;
      if (big && !u32) { S.meshes.set(off, null); return null; }
      let lo = [1e9, 1e9, 1e9], hi = [-1e9, -1e9, -1e9];
      for (let i = 0; i < n; i++)
        for (let k = 0; k < 3; k++) { lo[k] = Math.min(lo[k], m.pos[i * 3 + k]); hi[k] = Math.max(hi[k], m.pos[i * 3 + k]); }
      out = { pb: buf(new Float32Array(m.pos)), nb: buf(new Float32Array(m.nrm)), tb: buf(new Float32Array(m.uv)),
              groups: m.groups.map((g) => ({ ib: buf(big ? new Uint32Array(g.idx) : new Uint16Array(g.idx), gl.ELEMENT_ARRAY_BUFFER),
                                             n: g.idx.length, tex: g.tex, type: big ? gl.UNSIGNED_INT : gl.UNSIGNED_SHORT })),
              lo, hi, diag: Math.hypot(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) };
    }
    S.meshes.set(off, out);
    return out;
  }

  // ---- the walk mesh: one flat-shaded triangle soup per record, coloured by walk node
  S.colGL = null;
  function colMeshes() {
    if (S.colGL || !LV.col) return S.colGL;
    S.colGL = LV.col.records.map((c) => {
      const n = c.tris.length / 9, nrm = new Float32Array(c.tris.length);
      for (let t = 0; t < n; t++) {
        const o = t * 9, e1 = [c.tris[o + 3] - c.tris[o], c.tris[o + 4] - c.tris[o + 1], c.tris[o + 5] - c.tris[o + 2]],
              e2 = [c.tris[o + 6] - c.tris[o], c.tris[o + 7] - c.tris[o + 1], c.tris[o + 8] - c.tris[o + 2]];
        const nn = norm3(cross3(e1, e2));
        for (let v = 0; v < 3; v++) nrm.set(nn, o + v * 3);
      }
      const hue = ((c.node ?? 0) * 137.5) % 360;
      const col = c.kind === "ground" || c.kind === "kmap" ? lvHsl(hue, 0.55, 0.6) : hexColor(LV_COLORS[c.kind] || "#aaaaaa");
      return { rec: c.rec, huge: c.huge, col, n: n * 3, pb: buf(new Float32Array(c.tris)), nb: buf(nrm) };
    });
    return S.colGL;
  }
  S.colReset = () => { S.colGL = null; S.dirty = true; };

  const recMat = new Map();
  for (const r of LV.geom.records) recMat.set(r.index, m4.fromRec(r.m));
  const recs = LV.doc.records;

  // ---- framing: the extent of the scenery that is not a sky dome, and of the markers that are not at the origin
  S.frame = function () {
    let lo = [1e9, 1e9, 1e9], hi = [-1e9, -1e9, -1e9], any = false;
    const grow = (p) => { any = true; for (let k = 0; k < 3; k++) { lo[k] = Math.min(lo[k], p[k]); hi[k] = Math.max(hi[k], p[k]); } };
    for (const r of recs) {
      if (r.kind === "ground" || r.kind === "kmap" || r.kind === "effect" || r.kind === "npc") continue;
      const org = !r.pos[0] && !r.pos[1] && !r.pos[2];
      for (const off of r.models) {
        const mm = mesh(off);
        if (!mm) continue;
        const M = recMat.get(r.index);
        const sc = Math.max(...r.scale.map(Math.abs));
        if (mm.diag * sc > 1200) continue;
        for (const x of [mm.lo[0], mm.hi[0]]) for (const y of [mm.lo[1], mm.hi[1]]) for (const z of [mm.lo[2], mm.hi[2]]) grow(m4.apply(M, [x, y, z]));
      }
      if (!org && Math.abs(r.pos[0]) < 1500 && Math.abs(r.pos[2]) < 1500) grow(r.pos);
    }
    if (!any) { lo = [-100, -100, -100]; hi = [100, 100, 100]; }
    const c = [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2];
    const rad = Math.max(1, Math.hypot(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) / 2);
    S.ylo = lo[1]; S.yhi = hi[1];
    S.cam.at = c;
    S.cam.dist = rad * 2.1;
    S.radius = rad;
    // debug / screenshot hook: ?lvcam=yawDeg,pitchDeg,zoom[,x,y,z] (zoom 1 = the framed distance)
    const q = new URLSearchParams(location.search).get("lvcam");
    if (q) {
      const v = q.split(",").map(Number);
      S.cam.yaw = (v[0] || 0) * Math.PI / 180; S.cam.pitch = (v[1] || 0) * Math.PI / 180;
      S.cam.dist *= v[2] || 1;
      if (v.length >= 6) S.cam.at = [v[3], v[4], v[5]];
    }
    syncFly();
    S.dirty = true;
  };

  function setSize() {
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(10, Math.round(canvas.clientWidth * dpr)), h = Math.max(10, Math.round(canvas.clientHeight * dpr));
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; S.dirty = true; }
  }

  function bindGeom(g) {
    gl.bindBuffer(gl.ARRAY_BUFFER, g.pb);
    gl.enableVertexAttribArray(A.pos);
    gl.vertexAttribPointer(A.pos, 3, gl.FLOAT, false, 0, 0);
  }

  S.draw = function () {
    S.dirty = false;
    setSize();
    const cam = S.cam, w = canvas.width, h = canvas.height;
    gl.viewport(0, 0, w, h);
    const dark = pageIsDark();
    const bg = stageColour(host).slice(0, 3);
    gl.clearColor(bg[0], bg[1], bg[2], 1);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.DEPTH_TEST);
    const fly = S.mode === "fly", back = backDir();
    const eye = fly ? S.fly.pos.slice() : orbitEye();
    const target = fly ? [eye[0] - back[0], eye[1] - back[1], eye[2] - back[2]] : cam.at;
    // fly: the near plane is a hair off the eye so a room's walls can be walked up to; orbit keeps the distance-scaled one
    const near = fly ? Math.min(1, Math.max(0.05, S.radius * 0.0005)) : Math.max(0.05, cam.dist * 0.01);
    const proj = m4.persp(0.9, w / h, near, cam.dist * 80 + 20000);
    const view = m4.look(eye, target, [0, 1, 0]);
    const vp = m4.mul(proj, view);
    S.vp = vp; S.eye = eye;
    gl.uniformMatrix4fv(U.uVP, false, vp);
    gl.uniform1f(U.uUnlit, LV.opt.unlit ? 1 : 0);
    gl.uniform1f(U.uCut, LV.cut == null ? 1e9 : LV.cut);
    gl.uniform1i(U.uTex, 0);
    gl.activeTexture(gl.TEXTURE0);

    // ---- scenery
    if (LV.opt.mesh) {
      gl.uniform1f(U.uFlat, 0);
      for (const r of recs) {
        if (!r.models.length || LV.meshes.has(r.kind)) continue;
        const M = recMat.get(r.index);
        const sc = Math.max(...r.scale.map(Math.abs));
        for (const off of r.models) {
          const mm = mesh(off);
          if (!mm) continue;
          if (!LV.opt.huge && mm.diag * sc > 1200) continue;
          gl.uniformMatrix4fv(U.uModel, false, M);
          gl.bindBuffer(gl.ARRAY_BUFFER, mm.pb);
          gl.enableVertexAttribArray(A.pos); gl.vertexAttribPointer(A.pos, 3, gl.FLOAT, false, 0, 0);
          gl.bindBuffer(gl.ARRAY_BUFFER, mm.nb);
          gl.enableVertexAttribArray(A.nrm); gl.vertexAttribPointer(A.nrm, 3, gl.FLOAT, false, 0, 0);
          gl.bindBuffer(gl.ARRAY_BUFFER, mm.tb);
          gl.enableVertexAttribArray(A.uv); gl.vertexAttribPointer(A.uv, 2, gl.FLOAT, false, 0, 0);
          for (const g of mm.groups) {
            const t = LV.opt.tex && g.tex != null ? texture(g.tex) : null;
            const has = t && t.ready;
            gl.bindTexture(gl.TEXTURE_2D, has ? t.gl : white);
            gl.uniform1f(U.uHasTex, has ? 1 : 0);
            gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, g.ib);
            gl.drawElements(gl.TRIANGLES, g.n, g.type, 0);
          }
        }
      }
    }

    // ---- the walk mesh / collision: translucent, no depth write, so the scenery shows through
    if (LV.opt.col) {
      const cm = colMeshes();
      if (cm) {
        gl.uniform1f(U.uFlat, 2);
        gl.uniform1f(U.uHasTex, 0);
        gl.uniformMatrix4fv(U.uModel, false, m4.ident());
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
        gl.depthMask(false);
        gl.bindBuffer(gl.ARRAY_BUFFER, zeros2); gl.disableVertexAttribArray(A.uv);
        gl.vertexAttrib2f(A.uv, 0, 0);
        for (const c of cm) {
          if (c.huge && !LV.opt.catch) continue;
          const sel = c.rec === LV.sel;
          gl.uniform4f(U.uColor, c.col[0], c.col[1], c.col[2], sel ? 0.8 : 0.32);
          gl.bindBuffer(gl.ARRAY_BUFFER, c.pb);
          gl.enableVertexAttribArray(A.pos); gl.vertexAttribPointer(A.pos, 3, gl.FLOAT, false, 0, 0);
          gl.bindBuffer(gl.ARRAY_BUFFER, c.nb);
          gl.enableVertexAttribArray(A.nrm); gl.vertexAttribPointer(A.nrm, 3, gl.FLOAT, false, 0, 0);
          gl.drawArrays(gl.TRIANGLES, 0, c.n);
        }
        gl.depthMask(true);
        gl.disable(gl.BLEND);
        gl.enableVertexAttribArray(A.uv);
      }
    }

    // ---- markers and zone boxes: flat colour, on top of the scenery when asked
    gl.uniform1f(U.uFlat, 1);
    gl.uniform1f(U.uHasTex, 0);
    gl.bindBuffer(gl.ARRAY_BUFFER, zeros); gl.enableVertexAttribArray(A.nrm); gl.vertexAttribPointer(A.nrm, 3, gl.FLOAT, false, 0, 0);
    gl.bindBuffer(gl.ARRAY_BUFFER, zeros2); gl.enableVertexAttribArray(A.uv); gl.vertexAttribPointer(A.uv, 2, gl.FLOAT, false, 0, 0);
    if (LV.opt.top) gl.disable(gl.DEPTH_TEST);
    S.screen = [];
    const T = (x, y, z, s) => new Float32Array([s, 0, 0, 0, 0, s, 0, 0, 0, 0, s, 0, x, y, z, 1]);
    const order = recs.filter((r) => LV.markers.has(r.kind));
    for (const r of order) {
      const col = hexColor(LV_COLORS[r.kind] || "#aaa");
      const isSel = r.index === LV.sel, isHov = r.index === S.hover;
      const p = r.pos;
      const d = Math.hypot(p[0] - eye[0], p[1] - eye[1], p[2] - eye[2]);
      const size = Math.max(0.4, d * 0.011) * (isSel ? 1.7 : isHov ? 1.35 : 1);
      if (LV.opt.boxes && r.kind === "touch") {
        gl.bindBuffer(gl.ARRAY_BUFFER, box.pb);
        gl.enableVertexAttribArray(A.pos); gl.vertexAttribPointer(A.pos, 3, gl.FLOAT, false, 0, 0);
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, box.ib);
        gl.uniformMatrix4fv(U.uModel, false, recMat.get(r.index));
        gl.uniform4f(U.uColor, ...(isSel ? [1, 1, 1] : col), 1);
        gl.drawElements(gl.LINES, box.n, gl.UNSIGNED_SHORT, 0);
      }
      bindGeom(oct);
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, oct.ib);
      if (isSel) {
        gl.uniformMatrix4fv(U.uModel, false, T(p[0], p[1], p[2], size * 1.35));
        gl.uniform4f(U.uColor, 1, 1, 1, 1);
        gl.drawElements(gl.TRIANGLES, oct.n, gl.UNSIGNED_SHORT, 0);
      }
      gl.uniformMatrix4fv(U.uModel, false, T(p[0], p[1], p[2], size));
      gl.uniform4f(U.uColor, col[0], col[1], col[2], 1);
      gl.drawElements(gl.TRIANGLES, oct.n, gl.UNSIGNED_SHORT, 0);
      const c = m4.apply(vp, p);
      if (c[3] > 0) S.screen.push({ i: r.index, x: (c[0] / c[3] * 0.5 + 0.5) * canvas.clientWidth, y: (1 - (c[1] / c[3] * 0.5 + 0.5)) * canvas.clientHeight });
    }
    gl.enable(gl.DEPTH_TEST);
  };

  function pick(x, y, rad = 14) {
    let best = -1, bd = rad * rad;
    for (const s of S.screen) {
      const d = (s.x - x) ** 2 + (s.y - y) ** 2;
      if (d < bd) { bd = d; best = s.i; }
    }
    return best;
  }

  // ---- orbit / pan / zoom
  let drag = null;
  canvas.addEventListener("pointerdown", (e) => {
    canvas.setPointerCapture(e.pointerId);
    drag = { x: e.clientX, y: e.clientY, x0: e.clientX, y0: e.clientY, moved: false,
             pan: S.mode !== "fly" && (e.shiftKey || e.button === 2 || e.button === 1) };      // fly: every drag looks
    e.preventDefault();
    canvas.focus({ preventScroll: true });          // the keys follow the view you last clicked
  });
  canvas.addEventListener("pointerenter", () => { S.over = true; });
  canvas.addEventListener("contextmenu", (e) => e.preventDefault());
  canvas.addEventListener("pointermove", (e) => {
    const rect = canvas.getBoundingClientRect();
    if (!drag) {
      const h = pick(e.clientX - rect.left, e.clientY - rect.top, 12);
      if (h !== S.hover) { S.hover = h; S.dirty = true; lvTip(h, e.clientX - rect.left, e.clientY - rect.top); }
      else if (h >= 0) lvTip(h, e.clientX - rect.left, e.clientY - rect.top);
      return;
    }
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (Math.hypot(e.clientX - drag.x0, e.clientY - drag.y0) > 4) drag.moved = true;
    drag.x = e.clientX; drag.y = e.clientY;
    const cam = S.cam;
    if (drag.pan) {
      const k = cam.dist * 0.0016, cy = Math.cos(cam.yaw), sy = Math.sin(cam.yaw);
      cam.at[0] += (-cy * dx + sy * Math.sin(cam.pitch) * dy) * k;
      cam.at[2] += (sy * dx + cy * Math.sin(cam.pitch) * dy) * k;
      cam.at[1] += Math.cos(cam.pitch) * dy * k;
    } else {
      const k = S.mode === "fly" ? 0.005 : 0.008;
      cam.yaw -= dx * k;
      cam.pitch = Math.max(-1.5, Math.min(1.5, cam.pitch + dy * k));
    }
    S.dirty = true;
  });
  canvas.addEventListener("pointerup", (e) => {
    if (drag && !drag.moved && e.button === 0 && !drag.pan) {
      const rect = canvas.getBoundingClientRect();
      const i = pick(e.clientX - rect.left, e.clientY - rect.top);
      if (i >= 0) lvSelect(i);
    }
    drag = null;
  });
  canvas.addEventListener("pointerleave", () => { S.over = false; if (S.hover !== -1) { S.hover = -1; S.dirty = true; lvTip(-1); } });
  canvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    if (S.mode === "fly") { S.setSpeed(LV.flySpeed * Math.exp(-e.deltaY * 0.0015)); return; }
    S.cam.dist = Math.max(S.radius * 0.03, Math.min(S.radius * 60, S.cam.dist * Math.exp(e.deltaY * 0.0012)));
    S.dirty = true;
  }, { passive: false });
  S.setSpeed = function (v) {
    LV.flySpeed = Math.max(0.02, Math.min(20, v));
    lvStore.set("flyspeed", LV.flySpeed.toFixed(3));
    if (LV.onSpeed) LV.onSpeed();
  };
  canvas.addEventListener("dblclick", () => S.frame());

  S.focus = function (i) {
    const r = recs[i];
    if (!r) return;
    S.cam.at = r.pos.slice();
    S.cam.dist = Math.max(S.radius * 0.25, 40);
    syncFly();                                      // fly: stand off the target, looking at it
    S.dirty = true;
  };

  // ---- fly keys.  Physical key positions (e.code), so WASD is ZQSD on an AZERTY board.  Only while the pointer is over
  // the view or it has focus, and never while a text / range input (the filters) has the keyboard.
  const typing = (t) => !!t && (t.isContentEditable || (t !== canvas && ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName)));
  const onKeyDown = (e) => {
    if (!S.alive || !canvas.isConnected) return;
    if (e.ctrlKey || e.metaKey || e.altKey || typing(e.target)) return;
    if (!S.over && document.activeElement !== canvas) return;
    if (e.code === "KeyF") { if (!e.repeat && LV.setFly) LV.setFly(S.mode !== "fly"); e.preventDefault(); return; }
    if (S.mode !== "fly" || !LV_FLY_KEYS.has(e.code)) return;
    S.held.add(e.code);
    e.preventDefault();
    S.dirty = true;
  };
  const onKeyUp = (e) => { S.held.delete(e.code); };
  const onBlur = () => { S.held.clear(); };
  document.addEventListener("keydown", onKeyDown);
  document.addEventListener("keyup", onKeyUp);
  window.addEventListener("blur", onBlur);
  canvas.addEventListener("blur", onBlur);
  const dispose = () => {
    document.removeEventListener("keydown", onKeyDown);
    document.removeEventListener("keyup", onKeyUp);
    window.removeEventListener("blur", onBlur);
  };

  // frame-rate independent: distance = speed * real elapsed seconds (capped so a stalled tab does not teleport you)
  S.step = function (dt) {
    const H = S.held, k = (c) => (H.has(c) ? 1 : 0);
    const fwd = k("KeyW") + k("ArrowUp") - k("KeyS") - k("ArrowDown");
    const str = k("KeyD") + k("ArrowRight") - k("KeyA") - k("ArrowLeft");
    const up = k("KeyE") + k("Space") - k("KeyQ") - k("KeyC");
    if (!fwd && !str && !up) return;
    const b = backDir(), yaw = S.cam.yaw;
    const f = [-b[0], -b[1], -b[2]], rt = [Math.cos(yaw), 0, -Math.sin(yaw)];
    const v = [f[0] * fwd + rt[0] * str, f[1] * fwd + up, f[2] * fwd + rt[2] * str];
    const n = Math.hypot(v[0], v[1], v[2]) || 1;
    const speed = S.radius * 0.35 * LV.flySpeed * (H.has("ShiftLeft") || H.has("ShiftRight") ? 4 : 1);
    for (let i = 0; i < 3; i++) S.fly.pos[i] += (v[i] / n) * speed * dt;
    S.dirty = true;
  };

  let last = 0;
  const tick = (t) => {
    if (!S.alive || !canvas.isConnected) { S.alive = false; dispose(); return; }
    const dt = last ? Math.min(0.1, (t - last) / 1000) : 0;
    last = t;
    if (S.mode === "fly" && S.held.size && dt) S.step(dt);
    if (S.dirty) S.draw();
    requestAnimationFrame(tick);
  };
  new ResizeObserver(() => { S.dirty = true; }).observe(canvas);
  S.frame();
  requestAnimationFrame(tick);
  return S;
}

function lvTip(i, x, y) {
  const t = document.querySelector("#lvtip");
  if (!t) return;
  if (i < 0 || !LV.doc) { t.hidden = true; return; }
  const r = LV.doc.records[i];
  t.hidden = false;
  t.textContent = `${r.name} #${r.index}${r.label ? " · " + r.label : ""}`;
  t.style.left = x + 12 + "px";
  t.style.top = y + 8 + "px";
}

function lvSelect(i) {
  location.hash = `area/${LV.id}/${i}`;
}

// --------------------------------------------------------------------------- the page
function lvChip(kind, set, on, count, onchange) {
  const lab = el("label", "lvchip" + (on ? " on" : ""));
  lab.title = LV_KIND_HELP[kind] || "";
  const cb = el("input");
  cb.type = "checkbox";
  cb.checked = on;
  const sw = el("span", "lvsw");
  sw.style.background = LV_COLORS[kind];
  lab.append(cb, sw, document.createTextNode(` ${kind} `), el("span", "n", count));
  cb.onchange = () => { cb.checked ? set.add(kind) : set.delete(kind); lab.classList.toggle("on", cb.checked); onchange(); };
  return lab;
}

function lvToggle(label, key, title) {
  const lab = el("label", "lvopt");
  lab.title = title || "";
  const cb = el("input");
  cb.type = "checkbox";
  cb.checked = LV.opt[key];
  cb.onchange = () => { LV.opt[key] = cb.checked; if (LV.scene) LV.scene.dirty = true; };
  lab.append(cb, document.createTextNode(" " + label));
  return lab;
}

// ---- bits, labels and steps open a CARD in the right column (hash #area/<id>/bit/flag:1555 | bit/event:100 | label/M04101 |
// step/vb04) instead of leaving the level page; the card itself links on to the bits / scripts views.
const lvHex = (n) => "0x" + n.toString(16).toUpperCase().padStart(2, "0");
const lvBitText = (kind, id) => (kind === "event" ? "ev " + lvHex(id) : String(id));
const lvVals = (f) => (f.values && f.values.length ? " = " + f.values.join("/") : "");          // event bytes: the value written
const lvCardHash = (type, ref, area) => `area/${area || LV.id}/${type}/${ref}`;

// ---- bit classes (tools/gamedata/bitclass.py -> tables/bit_classes.tsv, /api/level/bitclasses): every bit chip is coloured
// by what KIND of bit it is.  story / side = permanent main-story / optional progress (deep / light blue), collectible = chests,
// discoveries, Chams, moonfish, crew ... (green), nonperm = erased at every map change (orange), tempstory = saved but cleared
// again by a script (amber, dashed), system = system / unknown / unused (grey).  The table is [lo, hi, class, confidence, reason]
// ranges, looked up by bisection.  A legend click filters / highlights a class (body[data-lvbc], pure CSS, so every chip follows).
LV.bc = null;
LV.bcOn = new Set();
async function lvEnsureClasses() {
  if (LV.bc) return;
  try { LV.bc = await lvGet("/api/level/bitclasses"); } catch (e) { LV.bc = { classes: [], flag: [], event: [], why: [], confs: [] }; }
}
function lvBc(kind, id) {
  const t = LV.bc;
  if (!t || !t.classes.length) return null;
  const rows = kind === "event" ? t.event : t.flag;
  let lo = 0, hi = rows.length - 1;
  while (lo <= hi) {
    const m = (lo + hi) >> 1, r = rows[m];
    if (id < r[0]) hi = m - 1; else if (id > r[1]) lo = m + 1;
    else return { cls: t.classes[r[2]].id, label: t.classes[r[2]].label, conf: t.confs[r[3]], why: t.why[r[4]] };
  }
  return { cls: "system", label: "system / unknown", conf: "guess", why: "outside the bit-class table" };
}
const lvBcTip = (b) => `class: ${b.label} (${b.conf}) - ${b.why}`;
function lvCardLink(type, ref, text, cls, area, title) {
  let bc = null;
  if (type === "bit") { const m = /^(flag|event):(\d+)$/.exec(ref); if (m) bc = lvBc(m[1], +m[2]); }
  const a = link(text, lvCardHash(type, ref, area), (cls || "") + (bc ? ` lvbc bc-${bc.cls}` : ""));
  if (bc) title = (title ? title + "\n" : "") + lvBcTip(bc);
  if (title) a.title = title;
  a.onclick = (e) => e.stopPropagation();                  // follow the link, do not also select the table row
  return a;
}
// the legend: one button per class (swatch, label, how many distinct bits of this view are in it); click = show only that class
function lvBcSync() {
  if (LV.bcOn.size) document.body.dataset.lvbc = [...LV.bcOn].join(" "); else delete document.body.dataset.lvbc;
  document.querySelectorAll(".lvlg").forEach((b) => b.classList.toggle("on", LV.bcOn.has(b.dataset.cls)));
  document.querySelectorAll(".lvall").forEach((b) => { b.hidden = !LV.bcOn.size; });
  if (document.querySelector("#lvtable")) lvRefreshTable();
  if (LV_Y.redo && document.querySelector(".lvyield")) LV_Y.redo();
}
function lvLegend(counts, lead) {
  const row = el("div", "lvrow lvlegend");
  row.append(el("span", "lvlab", lead || "bit class"));
  for (const c of (LV.bc ? LV.bc.classes : [])) {
    const b = el("button", "lvlg bc-" + c.id + (LV.bcOn.has(c.id) ? " on" : ""));
    b.dataset.cls = c.id;
    b.append(el("span", "lvlgsw"), c.label, counts ? el("span", "n", " " + (counts[c.id] || 0)) : "");
    b.title = c.hint + "\n(click: show only this class; click again to release)";
    b.onclick = () => { LV.bcOn.has(c.id) ? LV.bcOn.delete(c.id) : LV.bcOn.add(c.id); lvBcSync(); };
    row.append(b);
  }
  const x = el("button", "lvbtn lvall", "show all");
  x.title = "release the class filter"; x.hidden = !LV.bcOn.size; x.onclick = () => { LV.bcOn.clear(); lvBcSync(); };
  row.append(x);
  return row;
}
// distinct bits of one record list, per class (a bit counts once however many labels touch it)
function lvBcCounts(flagLists) {
  const seen = new Set(), out = {};
  for (const list of flagLists) for (const f of list) {
    const k = f.kind + ":" + f.id;
    if (seen.has(k)) continue;
    seen.add(k);
    const c = f.cls || (lvBc(f.kind, f.id) || {}).cls;
    out[c] = (out[c] || 0) + 1;
  }
  return out;
}
const lvRecBits = (r) => (r.script ? [...r.script.flags.set, ...r.script.flags.clear, ...r.script.flags.test] : []);
const lvBitLink = (kind, id, text, cls, title) =>
  lvCardLink("bit", `${kind}:${id}`, text == null ? lvBitText(kind, id) : text, (kind === "event" ? "lvev " : "") + (cls || ""), null, title);
const lvLabelLink = (name, area, text, cls, title) => lvCardLink("label", name, text == null ? name : text, cls, area, title);

// an expression from sctdis ("flag[2556] == 0 && ev[0x64] == 2"): the bits in it are links, the text is untouched
function lvCond(text, cls) {
  const s = el("span", cls || "lvcond");
  const re = /flag\[(\d+)\]|ev\[0x([0-9A-Fa-f]+)\]/g;
  let last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) s.append(text.slice(last, m.index));
    const ev = m[2] != null;
    s.append(lvBitLink(ev ? "event" : "flag", ev ? parseInt(m[2], 16) : +m[1], m[0], "lvcl"));
    last = re.lastIndex;
  }
  s.append(text.slice(last));
  return s;
}

function lvFlagLink(f) {
  const s = el("span");
  s.append(lvBitLink(f.kind, f.id, lvBitText(f.kind, f.id) + lvVals(f), "lvnw"), el("span", "lvfn", " " + f.name));
  return s;
}

// ---- flag columns.  r.script.flags.{set,clear,test}: [{kind: "flag"|"event", id, name}] of the record's script label
// (levelapi._label_info: every FlagSet / FlagClr / handler write / test site of the label, minus bookkeeping noise).
const LV_FLAG_SHOW = 3;                 // ids listed in a cell before "+N"
const lvFid = (f) => lvBitText(f.kind, f.id) + lvVals(f);
const lvFlagTip = (f) => `${f.kind === "event" ? "event byte " + lvHex(f.id) + " (" + f.id + ")" : "flag " + f.id}${lvVals(f)}${f.name ? ": " + f.name : " (unnamed)"}`;
const LV_COLS = [
  { key: "#", sort: (r) => r.index, cell: (r) => el("td", "", r.index) },
  { key: "kind", sort: (r) => r.kind, cell: (r) => { const k = el("td"), sw = el("span", "lvsw"); sw.style.background = LV_COLORS[r.kind]; k.append(sw, " " + r.kind); return k; } },
  { key: "name", sort: (r) => r.name, cell: (r) => el("td", "", r.name) },
  { key: "objId", sort: (r) => r.objId, cell: (r) => el("td", "", r.objId < 0 ? "-" : r.objId) },
  { key: "label", sort: (r) => r.label || "~", cell: (r) => {
      const td = el("td", r.inScript ? "lvhit" : "lvdim");
      if (!r.label) td.textContent = "-";
      else if (r.inScript) td.append(lvLabelLink(r.label));
      else td.textContent = r.label + " ·";
      return td;
    } },
  { key: "pos", sort: null, cell: (r) => el("td", "", `${lvF(r.pos[0], 0)} ${lvF(r.pos[1], 0)} ${lvF(r.pos[2], 0)}`) },
  { key: "sets", flags: "set", sort: (r) => lvCount(r, "set"), cell: (r) => lvFlagCell(r, "set"),
    tip: "bits (flags; event bytes are shown as ev 0xNN = value) the record's script label writes: FlagSet, SetBVar, handler writes (chest / hakken / party). Click to sort by count." },
  { key: "clears", flags: "clear", sort: (r) => lvCount(r, "clear"), cell: (r) => lvFlagCell(r, "clear"),
    tip: "bits (flags / event bytes) the label clears (FlagClr). Click to sort by count." },
  { key: "tests", flags: "test", sort: (r) => lvCount(r, "test"), cell: (r) => lvFlagCell(r, "test"),
    tip: "bits this label's script reads (conditions), without changing them (e.g. a chest tests its opened bit 0x800 + chest number). Click to sort by count." },
  { key: "step", sort: (r) => r.guide.length, cell: (r) => {
      const td = el("td");
      r.guide.forEach((g, k) => { if (k) td.append(" "); td.append(lvCardLink("step", g.step, g.step, "", null, g.title)); });
      return td;
    } },
];
// column chooser: the hidden column keys are remembered per viewer (localStorage); `pos` starts hidden
const LV_COLS_DEFAULT_HIDDEN = ["pos"];
LV.hiddenCols = new Set((() => {
  try { const v = JSON.parse(lvStore.get("cols.hidden")); if (Array.isArray(v)) return v; } catch (e) { /* default */ }
  return LV_COLS_DEFAULT_HIDDEN;
})());
const lvVisibleCols = () => LV_COLS.filter((c) => !LV.hiddenCols.has(c.key));
const LV_NOISE_TIP = "Left out as bookkeeping (and only these): the cutscene bracket flags 1024 / 1087 / 1094, and any system, "
  + "scratch or unnamed work flag / event byte that 40 or more scripts touch. Chest, story, place and collectible bits are never dropped. "
  + "Ids open a card in the right column; hover an id for its name.";
const lvCount = (r, act) => (r.script ? r.script.flags[act].length : 0);

function lvFlagCell(r, act) {
  const td = el("td", "lvfl");
  const list = r.script ? r.script.flags[act] : [];
  if (!list.length) return td;
  const shown = list.slice(0, LV_FLAG_SHOW);
  shown.forEach((f, k) => {
    if (k) td.append(" ");
    td.append(lvBitLink(f.kind, f.id, lvFid(f), "lvnw", lvFlagTip(f)));       // the name lives in the tooltip only
  });
  if (list.length > shown.length) {
    td.append(el("span", "lvmore", ` +${list.length - shown.length}`));
    td.title = list.map(lvFlagTip).join("\n");
  }
  return td;
}

// every spelling a bit is searched by: "2084"; an event byte as "ev 0x64", "ev0x64", "ev[0x64]", "0x064", "ev100", "ev 100"
function lvBitForms(f) {
  if (f.kind !== "event") return String(f.id);
  const h = lvHex(f.id), h3 = "0x" + f.id.toString(16).toUpperCase().padStart(3, "0");
  return `ev ${h} ev${h} ev[${h}] ${h3} ev${f.id} ev ${f.id}${lvVals(f)}`;
}
// the filter box also matches flag ids ("2084", "ev12") and flag names of the record's script label
function lvHay(r) {
  let h = `${r.name} ${r.kind} ${r.label || ""} ${r.objId} ${r.index}`;
  if (r.script) for (const act of ["set", "clear", "test"]) for (const f of r.script.flags[act]) h += ` ${lvBitForms(f)} ${f.name || ""}`;
  return h.toLowerCase();
}

function lvTable() {
  const d = LV.doc, tb = el("table", "lvtab");
  const th = el("tr");
  const cols = lvVisibleCols();
  for (const c of cols) {
    const h = el("th", c.sort ? "lvsort" : "", c.key + (LV.sort.col === c.key ? (LV.sort.dir > 0 ? " ▲" : " ▼") : ""));
    h.title = c.tip ? c.tip + "\n\n" + LV_NOISE_TIP : c.sort ? "click to sort" : "";
    if (c.sort) h.onclick = () => {
      LV.sort = LV.sort.col === c.key ? (LV.sort.dir > 0 ? { col: c.key, dir: -1 } : { col: "", dir: 1 })
                                      : { col: c.key, dir: c.flags ? -1 : 1 };       // counts: biggest first
      lvRefreshTable();
    };
    th.append(h);
  }
  const thead = el("thead");
  thead.append(th);
  tb.append(thead);
  const body = el("tbody");
  const q = LV.q.trim().toLowerCase();
  let rows = d.records.filter((r) => (LV.markers.has(r.kind) || r.index === LV.sel) && (!LV.scriptOnly || r.inScript)
                                      && (!q || lvHay(r).includes(q))
                                      && (!LV.bcOn.size || lvRecBits(r).some((f) => LV.bcOn.has(f.cls))));
  const sc = LV_COLS.find((c) => c.key === LV.sort.col);
  if (sc && sc.sort && !LV.hiddenCols.has(sc.key)) {
    const dir = LV.sort.dir;
    rows = rows.map((r, i) => [r, i]).sort((a, b) => {
      const x = sc.sort(a[0]), y = sc.sort(b[0]);
      return (x < y ? -1 : x > y ? 1 : 0) * dir || a[1] - b[1];
    }).map((x) => x[0]);
  }
  for (const r of rows) {
    const tr = el("tr", r.index === LV.sel ? "on" : "");
    tr.dataset.i = r.index;
    for (const c of cols) tr.append(c.cell(r));
    tr.onclick = () => lvSelect(r.index);
    body.append(tr);
  }
  tb.append(body);
  return { tb, shown: rows.length };
}

// the "columns" menu: one checkbox per column, closes on an outside click
function lvColumnMenu() {
  const wrap = el("span", "lvcolwrap");
  const btn = el("button", "lvbtn", "columns ▾");
  btn.title = "show / hide table columns (remembered in this browser)";
  const pop = el("div", "lvcolpop");
  pop.hidden = true;
  for (const c of LV_COLS) {
    const lab = el("label", "lvopt");
    const cb = el("input");
    cb.type = "checkbox"; cb.checked = !LV.hiddenCols.has(c.key);
    cb.onchange = () => {
      cb.checked ? LV.hiddenCols.delete(c.key) : LV.hiddenCols.add(c.key);
      lvStore.set("cols.hidden", JSON.stringify([...LV.hiddenCols]));
      lvRefreshTable();
    };
    lab.append(cb, document.createTextNode(" " + c.key));
    pop.append(lab);
  }
  const reset = el("button", "lvbtn", "reset");
  reset.onclick = () => {
    LV.hiddenCols = new Set(LV_COLS_DEFAULT_HIDDEN);
    lvStore.set("cols.hidden", JSON.stringify([...LV.hiddenCols]));
    pop.querySelectorAll("input").forEach((cb, k) => { cb.checked = !LV.hiddenCols.has(LV_COLS[k].key); });
    lvRefreshTable();
  };
  pop.append(reset);
  btn.onclick = (e) => { e.stopPropagation(); pop.hidden = !pop.hidden; };
  document.addEventListener("click", (e) => { if (!wrap.contains(e.target)) pop.hidden = true; });
  wrap.append(btn, pop);
  return wrap;
}

function lvRefreshTable() {
  const host = document.querySelector("#lvtable");
  if (!host) return;
  const { tb, shown } = lvTable();
  host.textContent = "";
  host.append(tb);
  const c = document.querySelector("#lvcount");
  if (c) c.textContent = `${shown} of ${LV.doc.count} records`;
  const row = host.querySelector("tr.on");        // scroll the table only, never the page around it
  if (row) {
    const top = row.offsetTop - 28, bot = row.offsetTop + row.offsetHeight - host.clientHeight;
    if (host.scrollTop > top) host.scrollTop = top; else if (host.scrollTop < bot) host.scrollTop = bot;
  }
}


// --------------------------------------------------------------------------- the "yield" tab: what can this area give me?
// /api/level/yield?id=a101b | ?group=Valuan%20Battleship  (tools/gamedata/areayield.py: chests from the area's treasure records,
// rewards decoded from the script's operands, the bits its reachable labels set / clear, forced battles (opcode 112) and the
// random encounter tables, each enemy with exp / gold / drop table).  Presentation only.
const LV_Y = { cache: {}, scope: "area", noise: false };
const LV_CAT_ORDER = ["story", "collect", "places", "world", "events", "other", "system", "scratch", "minimap"];
const LV_CAT_HELP = {
  story: "story flags / event bytes", collect: "chests, discoveries, Chams, Moonfish, crew", places: "places visited", world: "world map state",
  events: "other event bytes", other: "unclassified", system: "system bits", scratch: "per-map scratch bits", minimap: "minimap / explored",
};
async function lvEnsureList() {
  if (LV.list) return;
  const [j] = await Promise.all([lvGet("/api/level/areas"), lvEnsureClasses()]);
  LV.list = j.areas; LV.groups = j.groups || {};
}
const lvAreaGroup = (id) => { const g = LV.groups || {}; return Object.keys(g).find((k) => g[k].includes(id)) || ""; };

async function lvYieldData(scope) {
  const grp = scope === "group" ? lvAreaGroup(LV.id) : "";
  const zone = scope === "zone" ? lvZoneOf(LV.id) : "";
  const url = zone ? "/api/level/yield?zone=" + lvEnc(zone) : grp ? "/api/level/yield?group=" + lvEnc(grp) : "/api/level/yield?id=" + lvEnc(LV.id);
  if (!LV_Y.cache[url]) LV_Y.cache[url] = await lvGet(url);
  return LV_Y.cache[url];
}

const lvPlural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
function lvGo(area, rec) { location.hash = rec == null ? `area/${area}` : `area/${area}/${rec}`; }
const lvDetail = (s, tip) => { const e = el("span", "lvdim", s); if (tip) e.title = tip; return e; };

function lvWhat(w) {
  const t = w.what;
  switch (t.kind) {
    case "item": return t.name ? `${t.name} ×${t.count}` : t.text;
    case "taken": return t.name ? `${t.name} taken (×${t.count})` : t.text;
    case "gold": return `${t.count} gold`;
    case "cham": return t.name ? `${t.name} (Cham #${t.number}, flag ${t.flag})` : t.text;
    case "discovery": return t.name ? `Discovery: ${t.name}${t.subtitle ? " — " + t.subtitle : ""} (flag ${t.flag})` : t.text;
    case "party": return `${t.name} ${t.action} the party`;
    case "crew": return `Crew: ${t.name}${t.post ? " (" + t.post + ")" : ""}`;
    default: return t.text || t.kind;
  }
}
const LV_KIND_LABEL = { item: "item", taken: "taken", gold: "gold", cham: "cham", discovery: "discovery", party: "party", crew: "crew", ship: "ship", chest: "chest?" };

// how a label starts + what gates it: the entry label and its trigger, the call-site gates down the GOSUB chain, then the
// instruction's own path condition
const lvTrigShort = (t) => {
  t = (t || "").split(/ \(|;/)[0].trim();
  if (/^map load/.test(t)) return "on map load";
  if (/^main stream/.test(t)) return "main loop (checked every idle tick)";
  if (/^A button/.test(t)) return "A button";
  if (/^walk into/.test(t)) return "walking into it";
  return t.length > 44 ? t.slice(0, 43) + "…" : t;
};
function lvHow(row) {
  const v = row.via && row.via[0];
  const trig = lvTrigShort(v ? v.trigger : row.trigger);
  const entry = v ? v.entry : row.label;
  const gates = (v ? v.path.map((p) => p.gate) : []).concat([row.cond]).filter(Boolean);
  return { entry, trig, gates };
}

function lvYTable(cols, rows, cls) {
  const tb = el("table", "lvytab" + (cls ? " " + cls : ""));
  const th = el("tr");
  for (const c of cols) th.append(el("th", "", c));
  const hd = el("thead"); hd.append(th); tb.append(hd);
  const body = el("tbody");
  for (const r of rows) body.append(r);
  tb.append(body);
  return tb;
}
const lvRow = (cells, onclick, title) => {
  const tr = el("tr", onclick ? "lvclick" : "");
  for (const c of cells) { const td = el("td"); if (c instanceof Node) td.append(c); else td.textContent = c == null ? "" : c; tr.append(td); }
  if (onclick) tr.onclick = onclick;
  if (title) tr.title = title;
  return tr;
};
function lvSection(title, n, note, open = true) {
  const d = el("details", "lvysec");
  d.open = open;
  const sm = el("summary");
  sm.append(el("b", "", title), el("span", "lvdim", ` · ${n}`));
  d.append(sm);
  if (note) d.append(el("p", "lvhelp", note));
  return d;
}

function lvEnemyName(e) {
  const s = el("span");
  s.append(el("span", "", e.en || e.name || `enemy ${e.id}`));
  const tip = [];
  if (!e.en && e.name) tip.push("no English name in names/enemy_names.tsv: Japanese record name shown");
  if (e.alt) { s.append(el("span", "lvdim", ` (global: ${e.altEn || e.alt})`)); tip.push(`the global ecinit copy of id ${e.id} is named ${e.altEn || e.alt}`); }
  if (e.unresolved) { s.append(el("span", "warn", " record not found")); }
  s.title = `id ${e.id}${tip.length ? "\n" + tip.join("\n") : ""}`;
  return s;
}
const lvDrops = (e) => (e.drops.length ? e.drops.map((d) => `${d.pct}% ×${d.count} ${d.name}`).join("; ") : "none");
const lvParty = (en, roster) => en.map((x) => `${x.count}× ${(() => { const e = roster.find((r) => r.id === x.id); return e ? (e.en || e.name || x.id) : x.id; })()}`).join(" + ");

function lvYieldRender(host, y, group) {
  LV_Y.redo = () => lvYieldRender(host, y, group);
  host.textContent = "";
  const multi = !!y.group;
  const col = (c) => (multi ? ["area"].concat(c) : c);
  const ar = (x) => (multi ? [el("a", "lvarea", x.area)] : []);
  const sumTxt = [lvPlural(y.chests.length, "chest"), lvPlural(y.rewards.length, "script reward"), lvPlural(y.bits.length, "bit"),
                  lvPlural(y.forced.length, "forced battle")].join(" · ");
  host.append(el("p", "lvhelp", (multi ? `${y.group}: ${y.areas.join(" ")} — ` : "") + sumTxt
    + ". Decoded from the area's .mld / .sct / .ect / .enp; flags are not evaluated, so a row says what the script CAN give and under what gate."));

  // ---- chests
  const sc = lvSection("Chests", y.chests.length, "Each chest: contents from the DOL chest table (chests.tsv), its opened bit 0x800 + chest number, the label M%05d = objId. Click a row to select the object.");
  sc.append(lvYTable(col(["contents", "chest", "bit", "label", "pos"]),
    y.chests.map((c) => {
      const cells = [c.contents + (c.unresolved ? " (not in chests.tsv)" : ""), c.chest, el("a", "", ""), c.label ? lvLabelLink(c.label, c.area) : "-", c.pos.join(" ")];
      cells[2] = lvBitLink("flag", c.flag, String(c.flag), "", `flag ${c.flag}`);
      const tr = lvRow((multi ? [c.area] : []).concat(cells), () => lvGo(c.area || LV.id, c.index),
        c.scripted ? `${c.trigger}${c.cond ? "\nwhen " + c.cond : ""}` : "no scptTREASURE site found for this label");
      if (!c.scripted) tr.classList.add("lvdim");
      return tr;
    })));
  if (!y.chests.length) sc.append(el("p", "lvdim", "no chest in " + (multi ? "these areas" : "this area")));
  host.append(sc);

  // ---- script rewards
  const sr = lvSection("Script rewards", y.rewards.length, "Every script instruction that hands the player something (AddItem, DelItem, TreasureFlag, ChamGet, GetHakken, PartyJoin / Leave, CrewJoin, ShipInstall) in a label the engine can start. 'starts' = the entry label and its trigger; 'when' = the gates of the GOSUB chain and of the instruction itself.");
  sr.append(lvYTable(col(["kind", "what", "label", "starts", "when"]),
    y.rewards.map((w) => {
      const h = lvHow(w);
      const startCell = el("span");
      startCell.append(lvLabelLink(h.entry, w.area, null, "lvlab2"), el("span", "lvdim", " " + h.trig));
      const whenCell = lvCond(h.gates.join("  →  ") || "always");
      const tr = lvRow((multi ? [w.area] : []).concat([LV_KIND_LABEL[w.what.kind] || w.what.kind, lvWhat(w), lvLabelLink(w.label, w.area), startCell, whenCell]),
        w.record != null ? () => lvGo(w.area || LV.id, w.record) : null,
        `${w.opname} at 0x${w.off.toString(16)}${w.conds.length > 1 ? "\nalso under: " + w.conds.join(" | ") : ""}\n${w.trigger}`);
      if (w.what.unresolved) tr.classList.add("lvdim");
      return tr;
    })));
  if (!y.rewards.length) sr.append(el("p", "lvdim", "none: the only things given here are chests and battle drops"));
  host.append(sr);

  // ---- bits
  const noisy = y.bits.filter((b) => b.noise).length;
  const sb = lvSection("Bits set / cleared", y.bits.length, "Flags (and event bytes, shown ev 0xNN = value written) the area's reachable scripts set or clear, deduped, plus the chest bits the chest handler sets. Hover for the name, click for the bit card in the right column. A trailing − = only cleared, ± = set and cleared.");
  const nz = el("label", "lvopt");
  const nzc = el("input"); nzc.type = "checkbox"; nzc.checked = LV_Y.noise;
  nzc.onchange = () => { LV_Y.noise = nzc.checked; lvYieldRender(host, y, group); };
  nz.append(nzc, document.createTextNode(` show ${noisy} bookkeeping bit${noisy === 1 ? "" : "s"} (cutscene bracket, scratch)`));
  sb.append(nz);
  sb.append(lvLegend(lvBcCounts([y.bits.filter((b) => LV_Y.noise || !b.noise)]), "bit class"));
  const byCls = {};
  for (const b of y.bits) if ((LV_Y.noise || !b.noise) && (!LV.bcOn.size || LV.bcOn.has(b.cls))) (byCls[b.cls || "system"] = byCls[b.cls || "system"] || []).push(b);
  for (const c of (LV.bc ? LV.bc.classes : [])) {
    const list = byCls[c.id];
    if (!list || !list.length) continue;
    const row = el("div", "lvbitrow");
    const lab = el("span", "lvbitcat bc-" + c.id, c.label); lab.title = c.hint;
    row.append(lab);
    for (const b of list) {
      const t = lvBitText(b.kind, b.id) + lvVals(b) + (b.clears.length ? (b.sets.length ? "±" : "−") : "");
      row.append(lvBitLink(b.kind, b.id, t, "lvbit" + (b.noise ? " lvdim" : ""),
        `${b.kind === "event" ? "event byte " + lvHex(b.id) + " (" + b.id + ")" : "flag " + b.id}${lvVals(b)}: ${b.name || "(unnamed)"}\ncategory: ${b.cat || "?"}\n${b.sets.length ? "sets in: " + b.sets.join(", ") : ""}${b.clears.length ? "\nclears in: " + b.clears.join(", ") : ""}`), " ");
    }
    sb.append(row);
  }
  host.append(sb);

  // ---- enemies
  const roster = new Map();                        // loot table rows, merged across contexts
  const addEnemy = (e, ctx) => {
    const key = `${e.id}|${e.name}|${e.exp}|${e.gold}|${lvDrops(e)}`;
    if (!roster.has(key)) roster.set(key, { e, ctx: new Set() });
    roster.get(key).ctx.add(ctx);
  };
  const se = lvSection("Enemies and possible loot", `${y.forced.length} forced · ${multi ? y.random.areas.length : (y.random.zones.length ? 1 : 0)} with random tables`,
    "FORCED = started by a script (opcode 112 scptEncountForce); RANDOM = the area's .ect zone tables x .enp parties. Exp, gold and the 4-slot drop table are the enemy record's raw fields (no level scaling or title bonus applied).");
  se.append(el("h4", "", "forced battles"));
  const fRows = y.forced.map((f) => {
    const h = lvHow(f);
    (f.roster || []).forEach((e) => addEnemy(e, "forced"));
    const exp = (f.enemies || []).reduce((a, x) => a + x.count * ((f.roster.find((r) => r.id === x.id) || {}).exp || 0), 0);
    const gold = (f.enemies || []).reduce((a, x) => a + x.count * ((f.roster.find((r) => r.id === x.id) || {}).gold || 0), 0);
    const st = el("span");
    st.append(lvLabelLink(h.entry, f.area, null, "lvlab2"), el("span", "lvdim", " " + h.trig));
    const tr = lvRow((multi ? [f.area] : []).concat([lvLabelLink(f.label, f.area), st, el("span", "lvnw", f.unresolved ? (f.note || "unresolved") : lvParty(f.enemies, f.roster || [])),
      el("span", "lvnw", f.unresolved ? "" : `${exp} exp · ${gold} gold`), f.table || "", lvCond(h.gates.join("  →  ") || "always")]),
      f.record != null ? () => lvGo(f.area || LV.id, f.record) : null,
      `scptEncountForce ${f.args.join(", ")}\n${f.trigger}\nstage (battle background) ${f.stage}`);
    return tr;
  });
  if (fRows.length) se.append(lvYTable(col(["label", "starts", "enemies", "total", "party table", "when"]), fRows));
  else se.append(el("p", "lvdim", "none"));

  se.append(el("h4", "", "random encounters"));
  const rnd = multi ? y.random.areas : [dict0(y)];
  function dict0(x) { return Object.assign({ area: x.area }, x.random); }
  let any = false;
  for (const r of rnd) {
    if (!r.zones.length) { if (!multi) se.append(el("p", "lvdim", "none: " + (r.why || "no table"))); continue; }
    any = true;
    const empty = r.zones.filter((z) => !z.parties.length).map((z) => z.zone);
    if (multi) se.append(el("div", "lvarea", r.area));
    for (const z of r.zones.filter((q) => q.parties.length)) {
      const head = el("div", "lvzone");
      head.append(el("b", "", `zone ${z.zone}`), el("span", "lvdim", ` · ${z.rate_pct}% rate · battle stage ${z.stage}`));
      head.title = "one .ect block; zone = block + 1 (fldEncountRoll). Which zone a spot of the map belongs to is not decoded.";
      se.append(head);
      se.append(lvYTable(["party", "weight", "enemies"], z.parties.map((p) => {
        r.roster.forEach((e) => { if (p.enemies.some((x) => x.id === e.id)) addEnemy(e, "random"); });
        return lvRow([p.party, p.weight + "%", lvParty(p.enemies, r.roster)]);
      }), "lvzt"));
    }
    if (empty.length) se.append(el("p", "lvdim", `zone${empty.length > 1 ? "s" : ""} ${empty.join(", ")}: no parties (no encounters)`));
  }
  if (!any && multi) se.append(el("p", "lvdim", "none of the areas has a random-encounter table"));

  se.append(el("h4", "", "enemy records and their loot"));
  const lootRows = [...roster.values()].map(({ e, ctx }) => lvRow([lvEnemyName(e), [...ctx].sort().join(" + "), e.level == null ? "" : e.level, e.hp == null ? "" : e.hp,
    e.exp == null ? "" : e.exp, e.gold == null ? "" : e.gold, e.unresolved ? "record not found: no drops can be given" : lvDrops(e)]));
  if (lootRows.length) se.append(lvYTable(["enemy", "where", "lv", "hp", "exp", "gold", "drops (chance, count, item)"], lootRows));
  else se.append(el("p", "lvdim", "no enemy"));
  host.append(se);
  if (y.notes && y.notes.length) host.append(el("p", "lvhelp", "notes: " + y.notes.join(" · ")));
}

async function lvYieldOpen(host) {
  host.textContent = "";
  const grp = lvAreaGroup(LV.id);
  const bar = el("div", "lvrow");
  const mk = (val, label) => {
    const b = el("button", "lvbtn" + (LV_Y.scope === val ? " on" : ""), label);
    b.onclick = () => { LV_Y.scope = val; lvYieldOpen(host); };
    return b;
  };
  bar.append(el("span", "lvlab", "scope"), mk("area", `this area (${LV.id})`));
  if (grp) bar.append(mk("group", `${grp} · ${LV.groups[grp].length} areas`));
  try { await lvEnsureZones(); } catch (e) { /* the zone scope is optional */ }
  const zn = lvZoneOf(LV.id), zareas = zn ? lvZoneAreas(zn) : [];
  if (zn && zareas.length > 1 && zn !== grp) bar.append(mk("zone", `zone ${zn} · ${zareas.length} areas`));
  host.append(bar);
  const body = el("div", "lvyield");
  host.append(body);
  body.append(el("p", "lvdim", "decoding…"));
  try {
    const sc = LV_Y.scope === "zone" && zn && zareas.length > 1 ? "zone" : grp && LV_Y.scope === "group" ? "group" : "area";
    const y = await lvYieldData(sc);
    lvYieldRender(body, y, grp);
  } catch (e) { body.textContent = ""; body.append(el("div", "warn", e.message)); }
}

// ---- the area list in three orderings (data: tables/zones.json -> /api/level/zones): RAW = alphabetical area ids,
// Zones = English place names with their areas, Playthrough = zones in story order, each entry with the area variants valid
// there and the gate (flags / ev[6]) that loads them.  The same area can sit under several playthrough entries.
async function lvEnsureZones() {
  if (LV.zdata) return;
  const z = await lvGet("/api/level/zones");
  LV.zdata = z; LV.zmap = {};
  for (const zz of z.zones) for (const a of zz.areas) LV.zmap[a] = zz.zone;
}
// cutscene / event copies (a002aa09) belong to the pure area they are named after
const lvPure = (id) => (LV.zmap[id] ? id : id.slice(0, 5));
const lvZoneOf = (id) => (LV.zmap[id] || LV.zmap[lvPure(id)] || "");
const lvZoneAreas = (zone) => {
  const have = new Set((LV.list || []).map((a) => a.id));
  const z = LV.zdata && LV.zdata.zones.find((q) => q.zone === zone);
  return z ? z.areas.filter((a) => have.has(a)) : [];
};
const lvZoneSave = () => lvStore.set("zopen", JSON.stringify([...LV.zopen]));

function lvGateChips(e, cur) {
  const box = el("span", "lvgate");
  const area = cur || e.areas[0] || e.entrance[0];       // the card opens in the right column and the current area stays
  for (const f of e.gate.flags) {
    box.append(lvCardLink("bit", `flag:${f.id}`, `flag ${f.id}${f.want === 0 ? " = 0" : f.want === 1 ? "" : " ?"}`, "lvgchip", area,
      `flag ${f.id}: ${f.want === 0 ? "must be clear" : f.want === 1 ? "must be set" : "tested in the gate"} to load these areas`));
  }
  if (e.ev6 != null) {
    box.append(lvCardLink("bit", "event:6", `ev ${lvHex(6)} = ${e.ev6}`, "lvgchip lvev" + (e.gate.ev.length ? "" : " dim"), area,
      `world chapter ${e.ev6} -> the world map is ${e.world.replace("a099", "me099")}.sct${e.gate.ev.length ? " (in the gate)" : ""}`));
  }
  return box;
}

function lvNavModes(ul) {
  const li = el("li", "lvmodes");
  for (const [k, label, tip] of [["raw", "By number", "alphabetical area ids"], ["zones", "Places", "areas grouped under an English place name"],
                                 ["play", "Story order", "zones in story order, with the variants valid at each point"]]) {
    const b = el("button", "lvbtn" + (LV.navMode === k ? " on" : ""), label);
    b.title = tip;
    b.onclick = (e) => { e.stopPropagation(); LV.navMode = k; lvStore.set("navmode", k); LEVEL.nav(); };
    li.append(b);
  }
  ul.append(li);
}

const LEVEL = {
  form: true,
  async nav() {
    const ul = $("#nav");
    ul.textContent = "";
    try { await lvEnsureList(); }
    catch (e) { ul.append(el("li", "svempty", e.message)); return; }
    lvNavModes(ul);
    if (LV.navMode !== "raw") {
      try { await lvEnsureZones(); }
      catch (e) { ul.append(el("li", "svempty", "zones: " + e.message)); LV.navMode = "raw"; }
    }
    const f = $("#navfilter").value.trim().toLowerCase();
    const cur = KEY ? decodeURIComponent(KEY) : "";
    const byId = Object.fromEntries(LV.list.map((a) => [a.id, a]));
    let scrolled = false;
    const add = (a, cls, entry) => {
      const lit = a.id === cur && (!entry || !LV.navEntry || LV.navEntry === entry);
      const li = el("li", (cls || "") + (lit ? " on" : ""));
      li.append(el("span", "", a.id), el("span", "n", [a.guide ? `${a.guide} steps` : "", a.records ?? ""].filter(Boolean).join(" · ")));
      li.title = a.script ? `${a.script}.sct` : "no script";
      li.onclick = () => { LV.navEntry = entry || 0; location.hash = "area/" + a.id; };
      ul.append(li);
      if (lit && !scrolled) { scrolled = true; requestAnimationFrame(() => li.scrollIntoView({ block: "nearest" })); }
    };
    const match = (a) => !f || a.id.includes(f) || (a.script || "").includes(f);
    const zmatch = (name) => !!f && name.toLowerCase().includes(f);

    if (LV.navMode === "raw") {
      const pure = LV.list.filter((a) => !a.variant && match(a));
      ul.append(el("li", "group", `areas · ${pure.length}`));
      pure.forEach((a) => add(a));
      const vars = LV.list.filter((a) => a.variant && match(a));
      if (f && vars.length) { ul.append(el("li", "group", `variants (cutscene / event copies) · ${vars.length}`)); vars.forEach((a) => add(a)); }
      else if (!f) ul.append(el("li", "group", "variants: type in the filter"));
      return;
    }

    if (LV.navMode === "zones") {
      const loose = LV.list.filter((a) => !a.variant && !lvZoneOf(a.id)).map((a) => a.id);
      const place = LV.zdata.zones.filter((z) => z.kind === "place").map((z) => z.zone).sort((x, y) => x.localeCompare(y));
      const rest = LV.zdata.zones.filter((z) => z.kind !== "place").map((z) => z.zone);
      const curZone = lvZoneOf(cur);
      let shown = 0;
      for (const name of [...place, ...rest, ...(loose.length ? ["(no zone)"] : [])]) {
        const ids = name === "(no zone)" ? loose : lvZoneAreas(name);
        if (!ids.length) continue;
        const hit = zmatch(name) ? ids : ids.filter((id) => match(byId[id]));
        const vhit = f ? LV.list.filter((a) => a.variant && (lvZoneOf(a.id) || "(no zone)") === name && match(a)).map((a) => a.id) : [];
        if (f && !hit.length && !vhit.length) continue;
        shown++;
        const open = f ? true : LV.zopen.has(name) || (name === curZone && !LV.zopen.has("!" + name));
        const zinfo = LV.zdata.zones.find((z) => z.zone === name);
        const gh = el("li", "group lvgroupli lvzone" + (name === curZone ? " cur" : ""));
        const tw = el("span", "twist", open ? "▾" : "▸");
        tw.onclick = (e) => {
          e.stopPropagation();
          if (open) { LV.zopen.delete(name); LV.zopen.add("!" + name); } else { LV.zopen.add(name); LV.zopen.delete("!" + name); }
          lvZoneSave(); LEVEL.nav();
        };
        gh.append(tw, el("span", "", name), el("span", "n", `${ids.length} area${ids.length === 1 ? "" : "s"}`));
        const yieldable = ids.length > 1 && zinfo && zinfo.kind === "place";
        gh.title = yieldable ? "open the first area on the yield tab, scoped to the whole zone" : "open the first area";
        gh.onclick = () => {
          LV.zopen.add(name); LV.zopen.delete("!" + name); lvZoneSave();
          if (yieldable) { LV_Y.scope = "zone"; LV.tab = "yield"; }
          location.hash = "area/" + ids[0];
        };
        ul.append(gh);
        if (open) { hit.forEach((id) => add(byId[id], "sub")); vhit.forEach((id) => add(byId[id], "sub")); }
      }
      if (!shown) ul.append(el("li", "svempty", "no zone or area matches"));
      return;
    }

    // playthrough
    let n = 0;
    for (const e of LV.zdata.playthrough) {
      const ids = [...e.areas, ...e.scenes].filter((id) => byId[id]);
      const hit = zmatch(e.zone) ? ids : ids.filter((id) => match(byId[id]));
      if (f && !hit.length) continue;
      n++;
      const hasCur = ids.includes(cur);
      const gh = el("li", "group lvgroupli lvplay" + (e.confidence === "low" ? " lvlow" : "") + (e.confidence === "hand" ? " lvhand" : "")
        + (hasCur && (!LV.navEntry || LV.navEntry === e.n) ? " cur" : ""));
      gh.append(el("span", "lvno", String(e.n)), el("span", "", e.zone));
      if (e.confidence === "hand") gh.append(el("span", "lvtag hand", "hand"));
      else if (e.confidence === "low") gh.append(el("span", "lvtag low", "low"));
      else if (e.confidence === "medium") gh.append(el("span", "lvtag mid", "med"));
      if (e.kind === "window") gh.append(el("span", "lvtag win", "window"));
      gh.append(el("span", "n lvpart", e.part));
      gh.title = `entry ${e.n} · story part ${e.part} · ${e.kind} · confidence ${e.confidence}\n` + e.evidence.join("\n");
      gh.onclick = () => { if (ids.length) { LV.navEntry = e.n; location.hash = "area/" + ids[0]; } };
      ul.append(gh);
      if (e.gate.flags.length || e.ev6 != null) {
        const gl = el("li", "lvgateli");
        gl.append(lvGateChips(e, cur));
        gl.title = e.gate.text ? "gate: " + e.gate.text : "no story gate: the entrance is open";
        gl.onclick = (ev) => ev.stopPropagation();
        ul.append(gl);
      }
      for (const id of hit) add(byId[id], "sub", e.n);
    }
    if (!n) ul.append(el("li", "svempty", "no playthrough entry matches"));
  },
  async open() {
    GRID = null; DATA = null;
    $("#modbar").hidden = true;
    if (LV.scene) { LV.scene.alive = false; LV.scene = null; }
    const h = $("#head");
    h.textContent = "";
    const id = KEY ? decodeURIComponent(KEY) : "";
    LV.id = id; LV.doc = null; LV.geom = null; LV.sel = null; LV.col = null;
    if (!id) {
      h.append(el("h2", "", "Maps in 3D"),
               el("p", "", "A field area as the game lays it out: every placed object of field/aNNNx.mld (chests, doors, touch zones, "
                 + "ladders, NPCs, walls) in 3-D, each joined to the M%05d label of the area's script that its objId names. "
                 + "Pick an area on the left. Read-only."));
      return;
    }
    h.append(el("h2", "", `Loading ${placeName(id) || id}`));
    try {
      await lvEnsureList();
      [LV.doc, LV.geom] = await Promise.all([lvGet("/api/level/area?id=" + lvEnc(id)), lvGet("/api/level/geom?id=" + lvEnc(id))]);
    } catch (e) { h.textContent = ""; h.append(el("div", "warn", e.message)); return; }
    LEVEL.render();
  },
  render() {
    const d = LV.doc, h = $("#head");
    h.textContent = "";
    const hit = d.records.filter((r) => r.inScript).length;
    h.append(el("h2", "", `${placeName(d.area) || d.area_name || "Map"} (${d.area})`),
             el("p", "", `${d.path} · ${d.count} records · ${d.script ? `script ${d.script}: ${hit} records name a label` : "no script"} · `
               + `${Object.keys(LV.geom.meshes).length} models`));
    if (d.script) {
      const p = h.lastChild;
      p.append(" · ", link(d.script, "scripts/" + d.script), el("span", "lvdim", " (the whole script, in the scripts view)"));
    }
    if (d.scriptError) h.append(el("div", "warn", "script join failed: " + d.scriptError));

    const host = el("div", "lvhost");
    h.append(host);
    LV.cut = null;
    const tip = el("div", "lvtipbox");
    tip.id = "lvtip"; tip.hidden = true;
    host.append(tip);
    LV.scene = lvScene(host);

    // toggles
    const bar = el("div", "lvbar");
    const row1 = el("div", "lvrow");
    row1.append(el("span", "lvlab", "markers"));
    const counts = d.kinds;
    for (const k of LV_KINDS) if (counts[k]) row1.append(lvChip(k, LV.markers, LV.markers.has(k), counts[k], () => { LV.scene.dirty = true; lvRefreshTable(); }));
    const row2 = el("div", "lvrow");
    row2.append(el("span", "lvlab", "scenery"));
    const hidden = { has: (k) => !LV.meshes.has(k), add: (k) => LV.meshes.delete(k), delete: (k) => LV.meshes.add(k) };
    for (const k of LV_KINDS) {
      if (!d.records.some((r) => r.kind === k && r.models.length)) continue;
      row2.append(lvChip(k, hidden, hidden.has(k), d.records.filter((r) => r.kind === k && r.models.length).length, () => { LV.scene.dirty = true; }));
    }
    const row3 = el("div", "lvrow");
    row3.append(lvToggle("scenery", "mesh", "draw the baked NJCM models"), lvToggle("textures", "tex"),
                lvToggle("unlit", "unlit", "texture colour without shading"),
                lvToggle("markers on top", "top", "draw markers through the walls"),
                lvToggle("zone boxes", "boxes", "touch zones: the unit box scaled by the record"),
                lvToggle("sky domes", "huge", "models wider than 1200 units (sky, sea, backdrops)"));
    const colT = lvToggle("walk mesh", "col", "the collision / walk mesh (GRND grids, GOBJ shapes), translucent, one colour per walk node; "
                          + "disc bind pose, chunk 0 of each record");
    const setCol = async (on) => {
      LV.opt.col = on;
      colT.querySelector("input").checked = on;
      if (on && !LV.col) {
        try { LV.col = await lvGet("/api/level/collision?id=" + lvEnc(LV.id)); LV.scene && LV.scene.colReset(); }
        catch (err) { LV.opt.col = false; colT.querySelector("input").checked = false; alert(err.message); }
      }
      if (LV.scene) LV.scene.dirty = true;
    };
    colT.querySelector("input").onchange = (e) => setCol(e.target.checked);
    if (new URLSearchParams(location.search).get("lvcol")) setCol(true);      // debug / screenshot hook
    const catchT = lvToggle("catch planes", "catch", "walk-mesh records wider than 1500 units (floor-catch planes under the map): hidden by default");
    row3.append(colT, catchT);
    const cut = el("label", "lvopt");
    cut.title = "section plane: hide scenery above this height (the roofs), to see into the rooms";
    const cr = el("input");
    cr.type = "range"; cr.min = Math.floor(LV.scene.ylo); cr.max = Math.ceil(LV.scene.yhi); cr.value = cr.max; cr.step = 1;
    const cv = el("span", "lvdim", "off");
    const qc = new URLSearchParams(location.search).get("lvcut");      // debug / screenshot hook
    if (qc != null) { cr.value = qc; LV.cut = +qc; cv.textContent = "y<" + LV.cut; }
    cr.oninput = () => { LV.cut = +cr.value >= +cr.max ? null : +cr.value; cv.textContent = LV.cut == null ? "off" : "y<" + LV.cut; LV.scene.dirty = true; };
    cut.append(document.createTextNode("cut above y "), cr, cv);
    row3.append(cut);
    const reset = el("button", "lvbtn", "frame all");
    reset.onclick = () => { LV.scene && LV.scene.frame(); reset.blur(); };
    row3.append(reset);
    // camera: orbit (default) or free fly; the choice is remembered per viewer
    const row4 = el("div", "lvrow");
    row4.append(el("span", "lvlab", "camera"));
    const flyB = el("button", "lvbtn");
    const spd = el("input");
    spd.type = "range"; spd.min = -2; spd.max = 1.3; spd.step = 0.02;
    const spv = el("span", "lvdim");
    const spl = el("label", "lvopt");
    spl.title = "fly speed, as a fraction of the area's size per second (mouse wheel over the view changes it too; Shift = x4)";
    spl.append(document.createTextNode("speed "), spd, spv);
    const help = el("span", "lvhelp");
    const HELP_ORBIT = "drag: orbit · shift/right-drag: pan · wheel: zoom · click a marker · double-click: frame all · F: fly camera";
    const HELP_FLY = "FLY (keys work while the pointer is over the view): W A S D / arrows move · Q E (or C Space) down / up · "
      + "Shift x4 · drag or right-drag: look · wheel: speed · click a marker · double-click: frame all · F: back to orbit";
    const sync = () => {
      const fly = LV.fly;
      flyB.textContent = fly ? "camera: fly (F)" : "camera: orbit (F)";
      flyB.classList.toggle("on", fly);
      flyB.title = "switch between the orbit camera and a free-fly camera (key F while the pointer is over the view); "
        + "the choice is remembered in this browser";
      spl.hidden = !fly;
      help.textContent = fly ? HELP_FLY : HELP_ORBIT;
      spd.value = Math.log10(LV.flySpeed);
      spv.textContent = " " + (LV.flySpeed >= 1 ? LV.flySpeed.toFixed(1) : LV.flySpeed.toFixed(2)) + "x";
    };
    LV.setFly = (on) => {
      LV.fly = !!on;
      lvStore.set("fly", LV.fly ? "1" : "0");
      if (LV.scene) LV.scene.setFly(LV.fly);
      sync();
    };
    LV.onSpeed = sync;
    spd.oninput = () => { LV.scene && LV.scene.setSpeed(Math.pow(10, +spd.value)); };
    flyB.onclick = () => { LV.setFly(!LV.fly); flyB.blur(); if (LV.scene) LV.scene.canvas.focus({ preventScroll: true }); };
    const qf = new URLSearchParams(location.search).get("lvfly");        // debug / screenshot hook (not remembered)
    if (qf != null) { LV.fly = qf === "1"; if (LV.scene) LV.scene.setFly(LV.fly); }
    sync();
    row4.append(flyB, spl, help);
    bar.append(row1, row2, row3, row4, lvLegend(lvBcCounts(d.records.map(lvRecBits))));
    const show = more("What to show, and the camera", bar);        // under the picture: the map comes first
    show.open = lvStore.get("bar") === "1";
    show.addEventListener("toggle", () => lvStore.set("bar", show.open ? "1" : "0"));
    h.append(show);

    // unplaced labels
    if (d.unplaced.length) {
      const det = el("details", "lvunplaced");
      det.append(el("summary", "", `${d.unplaced.length} script label${d.unplaced.length > 1 ? "s" : ""} with no record in this area`));
      const ul = el("div", "lvdim");
      d.unplaced.forEach((u, k) => {
        if (k) ul.append(" · ");
        ul.append(lvLabelLink(u.label), ` (${u.trigger}${u.guide.length ? "; " + u.guide.join(" ") : ""})`);
      });
      det.append(ul);
      h.append(det);
    }
    if (d.guide.length) {
      const det = el("details", "lvunplaced");
      det.append(el("summary", "", `${d.guide.length} walkthrough step${d.guide.length > 1 ? "s" : ""} in name this area`));
      for (const s of d.guide) { const dv = el("div"); dv.append(lvCardLink("step", s.step, s.step), `  ${s.title}${s.refs.length ? "  [" + s.refs.join(" ") + "]" : ""}`); det.append(dv); }
      h.append(det);
    }

    // tabs: records | yield
    const tabs = el("div", "lvtabs");
    const recPane = el("div"), yPane = el("div", "lvypane");
    const showTab = (t) => {
      LV.tab = t;
      recPane.hidden = t !== "records"; yPane.hidden = t !== "yield";
      tabs.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.tab === t));
      if (t === "yield" && !yPane.dataset.done) { yPane.dataset.done = "1"; lvYieldOpen(yPane); }
    };
    for (const [t, label, tip] of [["records", "records", "the placed objects of the area, joined to their script labels"],
                                   ["yield", "yield", "what this area (or its walkthrough group) can give: chests, script rewards, bits, enemies and loot"]]) {
      const b = el("button", "lvtabbtn", label); b.dataset.tab = t; b.title = tip; b.onclick = () => showTab(t);
      tabs.append(b);
    }
    h.append(tabs, recPane, yPane);

    // table
    const tools = el("div", "lvrow lvtools");
    const q = el("input");
    q.type = "search"; q.placeholder = "filter: name, kind, label, objId, flag 2084, ev 0x0C / ev12, bit name"; q.value = LV.q;
    q.oninput = () => { LV.q = q.value; lvRefreshTable(); };
    const so = el("label", "lvopt");
    const cb = el("input");
    cb.type = "checkbox"; cb.checked = LV.scriptOnly;
    cb.onchange = () => { LV.scriptOnly = cb.checked; lvRefreshTable(); };
    so.append(cb, document.createTextNode(" with a script label"));
    const cnt = el("span", "lvhelp"); cnt.id = "lvcount";
    tools.append(q, so, lvColumnMenu(), cnt);
    recPane.append(tools);
    const tbl = el("div", "lvtable");
    tbl.id = "lvtable";
    recPane.append(tbl);
    lvRefreshTable();
    const qp = new URLSearchParams(location.search);                      // debug / screenshot hooks
    if (qp.get("lvscope") === "group") LV_Y.scope = "group";
    showTab(qp.get("lvtab") === "yield" || LV.tab === "yield" ? "yield" : "records");
  },
  detail(i) {
    const d = LV.doc;
    if (typeof i === "string") return lvCardPane(i);
    if (!d || !d.records[i]) return null;
    lvHistTrack();
    const r = d.records[i];
    // picking a hidden kind (from a link) turns its marker on, so the pick is visible
    if (!LV.markers.has(r.kind)) { LV.markers.add(r.kind); const c = [...document.querySelectorAll(".lvrow .lvchip")].find((x) => x.textContent.trim().startsWith(r.kind + " ")); if (c) { c.classList.add("on"); c.querySelector("input").checked = true; } }
    const first = LV.sel !== i;
    LV.sel = i;
    if (LV.scene) { LV.scene.dirty = true; if (first && location.hash.split("/").length > 2) { /* keep the camera unless off-screen */ } }
    lvRefreshTable();
    const pane = lvInspector(r);
    lvHistTitle(`record #${r.index} ${r.name}`);
    pane.prepend(...lvNavBar());
    return pane;
  },
  aside() {
    const d = document.createElement("div");
    if (LV.id) { lvHistTrack(); lvHistTitle(`area ${LV.id}`); d.append(...lvNavBar()); }
    d.append(el("h3", "", "Maps in 3D"));
    d.append(el("p", "note", "Drag to turn the map, scroll to zoom, double-click to see all of it."),
             el("p", "note", "Click a marker or a row of the table: a chest, a door, a person. You then see here what starts it, which flags it sets or asks for, "
               + "and the first lines of its dialogue."),
             el("p", "note", "What kind of thing a marker is comes from its name in the file, so a few may be wrong."));
    return d;
  },
};

function lvInspector(r) {
  const d = LV.doc, box = document.createElement("div");
  const sw = el("span", "lvsw");
  sw.style.background = LV_COLORS[r.kind];
  const h3 = el("h3");
  h3.append(sw, ` ${r.name} `, el("span", "lvdim", `#${r.index}`));
  box.append(h3, el("div", "sub", `${r.kind} · objId ${r.objId < 0 ? "-" : r.objId} (0x${(r.objId >>> 0).toString(16)}) · record id ${r.id}`));
  const focus = el("button", "lvbtn", "centre camera here");
  focus.onclick = () => LV.scene && LV.scene.focus(r.index);
  box.append(focus);

  box.append(el("h4", "", "placement"));
  const dl = el("dl");
  const kv = (k, v) => { dl.append(el("dt", "", k)); const dd = el("dd"); if (v instanceof Node) dd.append(v); else dd.textContent = v; dl.append(dd); };
  kv("pos", r.pos.map((v) => lvF(v, 2)).join("  "));
  kv("rot (deg)", r.rot.map((v) => lvF(v, 2)).join("  "));
  kv("scale", r.scale.map((v) => lvF(v, 2)).join("  "));
  if (r.params.length) kv("params", r.params.map((v) => (v < 0 ? v : v > 9999 ? "0x" + v.toString(16) : v)).join(" "));
  if (r.kind === "chest" && r.params.length > 8) kv("chest number", `${r.params[8]} (flag ${0x800 + r.params[8]}: params[8], matches the opened-chest bit its script tests)`);
  if (r.texGroup.length) kv("texture sets", r.texGroup.join(", "));
  box.append(dl);

  box.append(el("h4", "", "script"));
  if (!r.label) box.append(el("p", "note", "objId is not a label number (no M%05d)."));
  else if (!d.script) box.append(el("p", "note", `${r.label}: this area has no script file.`));
  else if (!r.script) box.append(el("p", "note", `No label ${r.label} in ${d.script}.sct: a ${r.kind} record needs none, or it is driven from another script.`));
  else {
    const s = r.script;
    const t = el("div");
    t.append(lvLabelLink(s.label, null, `${d.script} ${s.label}`, "", "open the label card"), el("span", "lvdim", `  ${s.size} bytes · ${s.sites} flag sites`));
    box.append(t, el("p", "note", s.trigger));
    if (s.opens) box.append(el("p", "", "starts event: " + s.opens));
    if (s.callers && s.callers.length) {
      const p = el("p", "note", "also called from ");
      s.callers.forEach((c, k) => { if (k) p.append(", "); p.append(lvLabelLink(c)); });
      box.append(p);
    }
    for (const [name, list] of [["sets", s.flags.set], ["clears", s.flags.clear], ["tests", s.flags.test]]) {
      if (!list.length) continue;
      box.append(el("h4", "", name));
      const ul = el("ul", "lvflags");
      for (const f of list) { const li = el("li"); li.append(lvFlagLink(f)); ul.append(li); }
      box.append(ul);
    }
    if (s.noise && s.noise.length)
      box.append(el("p", "note", `${s.noise.length} bookkeeping bit${s.noise.length > 1 ? "s" : ""} left out: `
        + s.noise.map((n) => `${n.act} ${lvBitText(n.kind, n.id)}`).join(", ")));
    if (s.lines.length) {
      box.append(el("h4", "", "dialogue"));
      for (const l of s.lines) { const p = el("p", "lvline"); p.append(el("b", "", l.speaker ? l.speaker + ": " : ""), document.createTextNode(l.text)); box.append(p); }
    }
  }
  if (r.guide.length) {
    box.append(el("h4", "", "walkthrough"));
    for (const g of r.guide) { const dv = el("div"); dv.append(lvCardLink("step", g.step, g.step), `  ${g.title}`); box.append(dv); }
  }

  box.append(el("h4", "", "chunks"));
  const ch = el("dl");
  const kv2 = (k, v) => { ch.append(el("dt", "", k)); const dd = el("dd"); if (v instanceof Node) dd.append(v); else dd.textContent = v; ch.append(dd); };
  r.models.forEach((o, k) => {
    const m = LV.geom.meshes[o];
    const dd = el("span");
    dd.append(link(`NJCM 0x${o.toString(16)}`, `models/all/${lvEnc(d.path)}`), ` ${m ? m.triangles + " tri · " + m.bones + " bones" : ""}`);
    kv2(k ? "" : "models", dd);
  });
  if (!r.models.length) kv2("models", "none");
  r.collision.forEach((c, k) => {
    const w = r.walk && r.walk.chunks[k];
    kv2(k ? "" : "collision", `${c.tag} 0x${c.offset.toString(16)}${w ? " · " + w.tris + " tri" : ""}${k ? " (alternate)" : ""}`);
  });
  if (r.walk) {
    const dd = el("span");
    dd.append(`walk node ${r.walk.node}`);
    kv2("walk", dd);
    if (r.walk.links.length) {
      const l = el("span");
      r.walk.links.forEach((id, k) => {
        const to = d.records[r.walk.linkRecs[k]];
        if (k) l.append(", ");
        l.append(to ? link(`${id}`, `area/${LV.id}/${to.index}`) : String(id));
      });
      kv2("links to", l);
    }
    if (r.walk.bad.length) kv2("bad links", r.walk.bad.join(" ") + " (tags that resolve to nothing)");
  }
  if (r.motions.some((m) => m)) kv2("motions", r.motions.map((m, k) => m ? `${k}:${m.tag}@0x${m.offset.toString(16)}` : null).filter(Boolean).join("  "));
  if (r.ground.length) kv2("ground links", r.ground.join(" "));
  if (r.visible.length) kv2("visible", r.visible.join(" "));
  box.append(ch);
  return box;
}

// --------------------------------------------------------------------------- the right column: cards + back / forward history
// A bit, a script label or a walkthrough step opens a CARD here instead of leaving the level page.  The hash records it
// (#area/a101b/bit/flag:1555, .../bit/event:100, .../label/M04101, .../step/vb04) so reload and the browser's back button
// work; the column keeps its own small trail (record -> bit -> label ...) that the buttons walk.  Data comes from
// /api/save/bit (writers + readers, walkthrough changes) and /api/save/script, plus this area's own records.
// The trail mirrors the browser's own history for the level view: each entry is stamped with its position in
// history.state, so a browser back / forward lands on the right trail entry and the column's buttons simply call
// history.back() / forward().  Leaving the level view (any other hash) forgets the trail.
const LVH = { list: [], titles: {}, i: -1, tok: Math.random().toString(36).slice(2) };
function lvHistTrack() {
  const cur = location.hash.slice(1);
  if (LVH.list[LVH.i] === cur) return;
  const st = history.state;
  if (st && st.lvh === LVH.tok && LVH.list[st.i] === cur) LVH.i = st.i;        // back / forward onto an entry we made
  else {
    LVH.list.splice(LVH.i + 1);
    LVH.list.push(cur);
    LVH.i = LVH.list.length - 1;
  }
  try { history.replaceState({ lvh: LVH.tok, i: LVH.i }, ""); } catch (e) { /* the buttons still work through the hash */ }
}
window.addEventListener("hashchange", () => {
  if (!/^#area(\/|$)/.test(location.hash)) { LVH.list = []; LVH.i = -1; }
});
const lvHistTitle = (t) => { LVH.titles[LVH.list[LVH.i]] = t; };
function lvNavBar() {
  if (LVH.list.length < 2) return [];
  const bar = el("div", "lvnav");
  const mk = (txt, to) => {
    const b = el("button", "lvbtn", txt), ok = to >= 0 && to < LVH.list.length;
    b.disabled = !ok;
    if (ok) { b.title = LVH.titles[LVH.list[to]] || LVH.list[to]; b.onclick = () => history.go(to - LVH.i); }
    return b;
  };
  bar.append(mk("◀ back", LVH.i - 1), mk("forward ▶", LVH.i + 1));
  const trail = el("div", "lvtrail");
  const lo = Math.max(0, LVH.i - 3), hi = Math.min(LVH.list.length, LVH.i + 3);
  for (let k = lo; k < hi; k++) {
    if (k > lo) trail.append(" › ");
    const t = LVH.titles[LVH.list[k]] || LVH.list[k];
    if (k === LVH.i) trail.append(el("b", "", t));
    else trail.append(link(t, LVH.list[k]));
  }
  return [bar, trail];
}

// the scripts the open area / its guide group own: their sites are listed first
const lvScopeAreas = () => { const g = lvAreaGroup(LV.id); return g ? LV.groups[g] : [LV.id]; };
const lvScopeScripts = () => lvScopeAreas().map((a) => (LV.list.find((x) => x.id === a) || {}).script).filter(Boolean);
function lvFileArea(file) {                      // the area id whose script is `file` ("" = none in the level list)
  if (LV.doc && LV.doc.script === file) return LV.id;
  const m = (LV.list || []).filter((a) => a.script === file);
  return (m.find((a) => !a.variant) || m[0] || {}).id || "";
}
const lvSiteClass = (file) => (LV.doc && LV.doc.script === file ? 0 : lvScopeScripts().includes(file) ? 1 : 2);
function lvScopeTag(file) {
  const c = lvSiteClass(file), a = lvFileArea(file);
  const t = el("span", "lvscope s" + c, c === 0 ? "this area" : a || file);
  t.title = c === 0 ? `inside ${LV.id}` : c === 1 ? `inside the guide group of ${LV.id}: ${a}` : `another area${a ? " (" + a + "): its labels open there" : ""}`;
  return t;
}
// who: a script label of `file`: tag + label link (card; switches area if it is another one) + this area's records on it
function lvWho(file, label) {
  const s = el("span", "lvwho");
  s.append(lvScopeTag(file), " ");
  const a = lvFileArea(file);
  if (label) s.append(a ? lvLabelLink(label, a) : link(label, "scripts/" + file));
  if (a === LV.id && label)
    for (const r of LV.doc.records.filter((x) => x.label === label)) {
      s.append(" ", link(`▸ #${r.index} ${r.name}`, `area/${LV.id}/${r.index}`, "lvrec"));
    }
  return s;
}

function lvCardPane(type) {
  lvHistTrack();
  const ref = decodeURIComponent(ROUTE_REST || "");
  const tok = LV.cardTok = {};
  const pane = el("div", "lvcard");
  const body = type === "bit" ? lvBitCard(ref, tok) : type === "label" ? lvLabelCard(ref, tok) : type === "step" ? lvStepCard(ref)
             : el("p", "note", `unknown card ${type}/${ref}`);
  pane.append(...lvNavBar(), body);
  return pane;
}
const lvOut = (txt, hash) => { const a = link(txt + " ↗", hash, "lvout"); a.title = "the full page (leaves the level view)"; return a; };
const lvCardErr = (e) => el("div", "warn", e.message || String(e));

// ---- bit card
const LV_BITS = {};
function lvBitData(kind, id) {
  const prefer = lvScopeScripts().join(",");
  const key = `${kind}:${id}|${prefer}`;
  if (!LV_BITS[key]) LV_BITS[key] = lvGet(`/api/save/bit?kind=${kind}&id=${id}&prefer=${lvEnc(prefer)}`).catch((e) => { delete LV_BITS[key]; throw e; });
  return LV_BITS[key];
}
const lvWriteTag = { set: "set", clear: "clear", toggle: "toggle", write: "write" };
function lvDl(rows) {
  const dl = el("dl", "lvdl");
  for (const [k, v] of rows) {
    if (v == null || v === "") continue;
    dl.append(el("dt", "", k));
    const dd = el("dd");
    if (v instanceof Node) dd.append(v); else dd.textContent = v;
    dl.append(dd);
  }
  return dl;
}
function lvSiteGroups(rows, title, note, mk) {
  // rows: [{cls, el}] sorted this area -> group -> other; the other-area ones fold when there are in-scope ones
  const out = el("div");
  const near = rows.filter((r) => r.cls < 2), far = rows.filter((r) => r.cls === 2);
  out.append(el("h4", "", `${title} · ${rows.length}`));
  if (note) out.append(el("p", "lvhelp", note));
  if (!rows.length) return out;
  near.forEach((r) => out.append(r.el));
  if (far.length) {
    const det = el("details", "lvfar");
    det.open = !near.length;
    det.append(el("summary", "", `${far.length} in other areas`));
    far.forEach((r) => det.append(r.el));
    out.append(det);
  }
  return out;
}

function lvBitCard(ref, tok) {
  const box = el("div");
  const m = /^(flag|event):(\d+)$/.exec(ref);
  if (!m) { box.append(el("p", "note", `not a bit reference: ${ref}`)); return box; }
  const kind = m[1], id = +m[2];
  const nice = kind === "event" ? `event byte ${lvHex(id)}` : `flag ${id}`;
  lvHistTitle(kind === "event" ? `ev ${lvHex(id)}` : `flag ${id}`);
  const h3 = el("h3");
  const sw = el("span", "lvcardkind", kind === "event" ? "event byte" : "flag");
  h3.append(sw, " ", el("span", kind === "event" ? "lvev" : "", lvBitText(kind, id)));
  const hdr = el("div", "lvhdr");
  hdr.append(lvOut("open in bits view", `savebits/${kind}:${id}`));
  box.append(h3, hdr);
  const body = el("div");
  body.append(el("p", "lvdim", "loading…"));
  box.append(body);
  lvBitData(kind, id).then((c) => {
    if (tok !== LV.cardTok) return;
    body.textContent = "";
    const n = c.named || {};
    const cat = n.category || (c.block ? c.block.group : "");
    body.append(el("p", "lvname", n.name || "(not named yet)"));
    const sm = c.summary || {};
    const ctx = c.scripts || {};
    const k = c.class || lvBc(kind, id);
    let klass = "";
    if (k) {
      klass = el("span");
      const lbl = (LV.bc && LV.bc.classes.find((x) => x.id === k.cls) || {}).label || k.cls;
      klass.append(el("span", "lvbcchip bc-" + k.cls, lbl), el("span", "lvdim", ` ${k.conf} · `), k.why);
    }
    body.append(lvDl([
      ["class", klass],
      ["id", kind === "event" ? `${lvHex(id)} = ${id} (event byte)` : `${id} = 0x${id.toString(16).toUpperCase()} · word ${id >> 5} bit ${id & 31}`],
      ["kind", kind === "event" ? "event byte (a counter / value, not a bit)" : "flag (a bit)"],
      ["category", cat], ["status", n.status], ["scope", n.scope],
      ["block", c.block ? `${c.block.block} (${c.block.lo}-${c.block.hi}${c.block.status ? ", " + c.block.status : ""})` : ""],
      ["zone", c.zone ? `${c.zone.what || ""} ${c.zone.lo}-${c.zone.hi} (${c.zone.kind})` : ""],
      ["part", n.part], ["during", n.during], ["group", n.group],
      ["areas", sm.areas], ["values seen", sm.values],
      ["collectible", c.collectible && typeof c.collectible === "string" ? c.collectible : c.collectible ? JSON.stringify(c.collectible) : ""],
      ["chest", c.chest ? (typeof c.chest === "string" ? c.chest : Object.values(c.chest).join(" · ")) : ""],
    ]));
    if (n.evidence) { body.append(el("h4", "", "evidence")); body.append(el("p", "lvnote", n.evidence)); }
    if (c.locals && c.locals.length) {
      body.append(el("h4", "", "per map (area-local: one meaning per map)"));
      for (const l of c.locals) {
        const row = el("div", "lvsite");
        row.append(l.map === LV.id ? el("b", "", l.map) : link(l.map, `area/${l.map}`), el("span", "lvdim", ` ${l.status || ""} `), l.name);
        body.append(row);
      }
    }
    if (c.walk && c.walk.length) {
      body.append(el("h4", "", "seen in play"));
      for (const w of c.walk || [])
        body.append(el("div", "lvsite", `walkthrough ${w.from} → ${w.to}: ${w.on === undefined || w.on === null ? "= " + w.value : w.on ? "set" : "cleared"}: ${w.note}`));
      if (c.walk_state && c.walk_state.length) body.append(el("div", "lvhelp", `set at checkpoints: ${c.walk_state.join(", ")}`));
    }
    if (c.error) body.append(el("div", "warn", c.error));
    if (!ctx.blocks) return;

    // ---- writers: one row per set / clear / write site, grouped under the scene (block) that holds it
    const wrows = [];
    for (const b of ctx.blocks) {
      const row = el("div", "lvsite");
      row.append(lvWho(b.file, b.scene));
      if (b.opens) row.append(el("div", "lvdim", "event: " + b.opens));
      for (const w of b.writes) {
        const line = el("div", "lvw " + w.action);
        line.append(el("span", "lvact", lvWriteTag[w.action] || w.action));
        if (w.value !== "" && w.value != null) line.append(el("b", "", ` ${kind === "event" ? lvBitText(kind, id) : ""} = ${w.value}`));
        if (w.label && w.label !== b.scene) line.append(el("span", "lvdim", " in "), lvWho(b.file, w.label));
        row.append(line);
        if (w.cond) { const cl = el("div", "lvcl2"); cl.append("when ", lvCond(w.cond)); row.append(cl); }
        row.append(el("div", "lvdim lvtrig", lvTrigShort(w.trigger)));
      }
      for (const l of (b.lines || []).slice(0, 2)) row.append(el("div", "lvsay", (l.speaker ? l.speaker + ": " : "") + l.text));
      if ((b.lines || []).length > 2) row.append(el("div", "lvdim", `+${b.lines.length - 2} more lines`));
      wrows.push({ cls: lvSiteClass(b.file), el: row });
    }
    wrows.sort((a, b) => a.cls - b.cls);
    const cnt = ctx.counts || {};
    const nW = (cnt.set || 0) + (cnt.clear || 0) + (cnt.write || 0) + (cnt.toggle || 0);
    const sec = lvSiteGroups(wrows, "writers",
      `${nW} set / clear site${nW === 1 ? "" : "s"} in scripts` + (ctx.blocks.length >= 8 ? "; listing capped at 8 scenes, this area's and its group's first" : "")
      + (kind === "event" ? " · value written shown as ev 0xNN = v" : ""));
    body.append(sec);

    // ---- readers
    const rrows = [];
    for (const t of ctx.tests) {
      const row = el("div", "lvsite");
      row.append(lvWho(t.file, t.label));
      const ex = el("div", "lvcl2");
      ex.append(el("span", "lvact", "reads"), " ", el("span", "lvdim", t.op + " "), lvCond(t.expr));
      row.append(ex);
      if (t.cond) { const cl = el("div", "lvcl2"); cl.append("when ", lvCond(t.cond)); row.append(cl); }
      if (t.gated) row.append(el("div", "lvsay", "gates: " + t.gated));
      row.append(el("div", "lvdim lvtrig", lvTrigShort(t.trigger)));
      rrows.push({ cls: lvSiteClass(t.file), el: row });
    }
    rrows.sort((a, b) => a.cls - b.cls);
    body.append(lvSiteGroups(rrows, "readers", `${cnt.test || 0} test site${cnt.test === 1 ? "" : "s"}` + ((cnt.test || 0) > rrows.length ? `; ${rrows.length} listed, this area's and its group's first` : "")));
    if (ctx.debug && ctx.debug.length) body.append(el("p", "lvhelp", "also touched by debug scripts: " + ctx.debug.slice(0, 6).join(", ")));
  }).catch((e) => { if (tok === LV.cardTok) { body.textContent = ""; body.append(lvCardErr(e)); } });
  return box;
}

// ---- label card
const LV_SC = {};
function lvScript(name) {
  if (!LV_SC[name]) LV_SC[name] = lvGet("/api/save/script?name=" + lvEnc(name)).catch((e) => { delete LV_SC[name]; throw e; });
  return LV_SC[name];
}
function lvLabelCard(name, tok) {
  const box = el("div"), d = LV.doc;
  lvHistTitle("label " + name);
  const h3 = el("h3");
  h3.append(el("span", "lvcardkind", "label"), " ", name);
  box.append(h3);
  const hdr = el("div", "lvhdr");
  if (d.script) hdr.append(lvOut("open in scripts view", "scripts/" + d.script));
  box.append(hdr);
  const recs = d.records.filter((r) => r.label === name);
  if (recs.length) {
    const p = el("div", "lvhdr");
    p.append(el("span", "lvdim", "placed as "));
    recs.forEach((r, k) => { if (k) p.append(" "); p.append(link(`▸ #${r.index} ${r.name}`, `area/${LV.id}/${r.index}`, "lvrec")); });
    box.append(p);
  }
  const steps = d.guide.filter((s) => s.refs.includes(name) || recs.some((r) => r.guide.some((g) => g.step === s.step)));
  if (!d.script) { box.append(el("p", "note", "this area has no script file")); return box; }
  const body = el("div");
  body.append(el("p", "lvdim", "loading…"));
  box.append(body);
  lvScript(d.script).then((sd) => {
    if (tok !== LV.cardTok) return;
    body.textContent = "";
    const L = sd.labels.find((x) => x.name === name);
    if (!L) { body.append(el("p", "note", `No label ${name} in ${d.script}.sct: a ${recs.length ? "record names it but" : ""} script may not define it.`)); return; }
    const callers = (L.callers || []).map((c) => (typeof c === "object" ? c.from : c));
    const cl = callers.length ? (() => { const s = el("span"); callers.forEach((c, k) => { if (k) s.append(", "); s.append(lvLabelLink(c)); }); return s; })() : "";
    body.append(lvDl([
      ["script", `${d.script} · ${sd.area || d.area_name}`],
      ["trigger", L.trigger], ["starts event", L.opens], ["kind", `${L.kind} · ${L.size} bytes · ${L.n_sites} bit sites`],
      ["called from", cl], ["aliases", (L.aliases || []).join(", ")],
    ]));
    if (steps.length) {
      body.append(el("h4", "", "walkthrough"));
      for (const s of steps) { const dv = el("div"); dv.append(lvCardLink("step", s.step, s.step), "  " + s.title); body.append(dv); }
    }
    // ---- bits: set / clear / test with the value and the gate, bookkeeping bits folded
    const sites = L.items.filter((x) => x.t === "site");
    const sect = (title, acts) => {
      const list = sites.filter((x) => acts.includes(x.action));
      const seen = new Set(), keep = [], noise = [];
      for (const x of list) {
        const k = `${x.action}|${x.kind}|${x.id}|${x.value}|${x.cond}`;
        if (seen.has(k)) continue;
        seen.add(k);
        (x.noise ? noise : keep).push(x);
      }
      if (!keep.length && !noise.length) return;
      body.append(el("h4", "", keep.length ? `${title} · ${keep.length}` : `${title} · bookkeeping only`));
      const row = (x) => {
        const r = el("div", "lvw");
        r.append(lvBitLink(x.kind, x.id, lvBitText(x.kind, x.id) + (x.kind === "event" && x.value !== "" && x.action !== "test" ? ` = ${x.value}` : ""), "lvnw"),
          el("span", "lvfn", " " + (x.name || "unnamed")));
        if (x.action === "test") { const e = el("div", "lvcl2"); e.append(el("span", "lvdim", x.op + " "), lvCond(x.expr)); r.append(e); }
        if (x.cond) { const e = el("div", "lvcl2"); e.append("when ", lvCond(x.cond)); r.append(e); }
        if (x.gated) r.append(el("div", "lvsay", "gates: " + x.gated));
        return r;
      };
      keep.forEach((x) => body.append(row(x)));
      if (noise.length) {
        const det = el("details", "lvfar");
        det.append(el("summary", "", `${noise.length} bookkeeping bit${noise.length > 1 ? "s" : ""}`));
        noise.forEach((x) => det.append(row(x)));
        body.append(det);
      }
    };
    sect("sets", ["set", "write"]);
    sect("clears", ["clear", "toggle"]);
    sect("tests", ["test"]);
    const lines = L.items.filter((x) => x.t === "line");
    if (lines.length) {
      body.append(el("h4", "", `dialogue · ${lines.length}`));
      for (const l of lines.slice(0, 12)) body.append(el("div", "lvsay", (l.speaker ? l.speaker + ": " : "") + l.text));
      if (lines.length > 12) body.append(el("div", "lvdim", `+${lines.length - 12} more lines`));
    }
    // ---- rewards / battles from the yield data (decoded once per area)
    const rw = el("div");
    rw.append(el("p", "lvdim", "rewards: loading…"));
    body.append(rw);
    lvYieldAreaOnly().then((y) => {
      if (tok !== LV.cardTok) return;
      rw.textContent = "";
      const mine = (w) => w.label === name || (w.via || []).some((v) => v.entry === name);
      const rws = y.rewards.filter(mine), ch = y.chests.filter((c) => c.label === name), fb = y.forced.filter(mine);
      if (!rws.length && !ch.length && !fb.length) { rw.append(el("p", "lvdim", "rewards / forced battles: none decoded for this label")); return; }
      rw.append(el("h4", "", `rewards · ${rws.length + ch.length + fb.length}`));
      for (const c of ch) rw.append(el("div", "lvw", `chest ${c.chest}: ${c.contents}`));
      for (const w of rws) {
        const r = el("div", "lvw");
        r.append(el("b", "", `${LV_KIND_LABEL[w.what.kind] || w.what.kind} `), lvWhat(w));
        const gates = lvHow(w).gates;
        if (gates.length) { const e = el("div", "lvcl2"); e.append("when ", lvCond(gates.join("  →  "))); r.append(e); }
        rw.append(r);
      }
      for (const f of fb) rw.append(el("div", "lvw", `forced battle: ${f.unresolved ? (f.note || "unresolved") : lvParty(f.enemies, f.roster || [])}`));
    }).catch((e) => { rw.textContent = ""; rw.append(lvCardErr(e)); });
  }).catch((e) => { if (tok === LV.cardTok) { body.textContent = ""; body.append(lvCardErr(e)); } });
  return box;
}
async function lvYieldAreaOnly() {
  const url = "/api/level/yield?id=" + lvEnc(LV.id);
  if (!LV_Y.cache[url]) LV_Y.cache[url] = await lvGet(url);
  return LV_Y.cache[url];
}

// ---- step card (a names/guide.tsv row that names this area)
function lvStepCard(ref) {
  const box = el("div"), d = LV.doc;
  const s = d.guide.find((x) => x.step === ref);
  lvHistTitle("step " + ref);
  const h3 = el("h3");
  h3.append(el("span", "lvcardkind", "step"), " ", ref);
  box.append(h3);
  if (!s) { box.append(el("p", "note", `No walkthrough step ${ref} names ${LV.id}.`)); return box; }
  box.append(el("p", "lvname", s.title));
  const refs = el("span");
  s.refs.forEach((r, k) => {
    if (k) refs.append(" ");
    const f = /^(flag|event):(\d+)$/.exec(r);
    refs.append(f ? lvBitLink(f[1], +f[2], r) : lvLabelLink(r));
  });
  box.append(lvDl([["group", s.group], ["note", s.note], ["refs", s.refs.length ? refs : ""]]));
  const recs = d.records.filter((r) => r.guide.some((g) => g.step === ref));
  if (recs.length) {
    const p = el("div", "lvhdr");
    p.append(el("span", "lvdim", "records: "));
    recs.forEach((r, k) => { if (k) p.append(" "); p.append(link(`▸ #${r.index} ${r.name}`, `area/${LV.id}/${r.index}`, "lvrec")); });
    box.append(p);
  }
  return box;
}

const LEVELVIEWS = { area: LEVEL };
