"use strict";
// The colour the page gives the box, for WebGL.
function stageColour(host) {
  const c = (getComputedStyle(host).backgroundColor.match(/[\d.]+/g) || [20, 20, 20]).map(Number);
  return [c[0] / 255, c[1] / 255, c[2] / 255, 1];
}
// Skinned model view. No library.
//
// serve.py sends the model UNPOSED: bones with their rest transform, and each
// corner as a list of (bone, local position, normal, weight). Posing is therefore
// just "rebuild the bone matrices, re-sum the corners", which is the same code
// path for the rest pose and for any animation frame.

(function () {
  const VERT = `
    attribute vec3 aPos; attribute vec3 aNrm; attribute vec2 aUV;
    uniform mat4 uMVP; uniform mat3 uN;
    varying vec3 vN; varying vec2 vUV;
    void main() {
      vN = normalize(uN * aNrm);
      vUV = aUV;
      gl_Position = uMVP * vec4(aPos, 1.0);
    }`;
  const FRAG = `
    precision mediump float;
    varying vec3 vN; varying vec2 vUV;
    uniform vec3 uKey; uniform vec3 uFill;
    uniform sampler2D uTex; uniform float uHasTex; uniform float uUnlit;
    void main() {
      vec3 n = normalize(vN);
      float key = max(dot(n, normalize(vec3(0.4, 0.7, 0.6))), 0.0);
      float rim = pow(1.0 - abs(n.z), 2.0);
      if (uHasTex > 0.5) {
        vec4 t = texture2D(uTex, vUV);
        if (t.a < 0.35) discard;
        gl_FragColor = vec4(t.rgb * mix(0.5 + 0.7 * key, 1.0, uUnlit), 1.0);
      } else {
        gl_FragColor = vec4(uFill * 0.35 + uKey * key * 0.85
                            + vec3(0.10, 0.13, 0.18) * rim, 1.0);
      }
    }`;

  const mul = (a, b) => {
    const o = new Float32Array(16);
    for (let i = 0; i < 4; i++)
      for (let j = 0; j < 4; j++)
        o[i * 4 + j] = a[i * 4] * b[j] + a[i * 4 + 1] * b[4 + j]
                     + a[i * 4 + 2] * b[8 + j] + a[i * 4 + 3] * b[12 + j];
    return o;
  };
  const perspective = (fov, asp, n, f) => {
    const t = 1 / Math.tan(fov / 2);
    return new Float32Array([t / asp, 0, 0, 0, 0, t, 0, 0, 0, 0, (f + n) / (n - f), -1,
                             0, 0, 2 * f * n / (n - f), 0]);
  };
  const rotY = (a) => new Float32Array([Math.cos(a), 0, -Math.sin(a), 0, 0, 1, 0, 0,
                                        Math.sin(a), 0, Math.cos(a), 0, 0, 0, 0, 1]);
  const rotX = (a) => new Float32Array([1, 0, 0, 0, 0, Math.cos(a), Math.sin(a), 0,
                                        0, -Math.sin(a), Math.cos(a), 0, 0, 0, 0, 1]);
  const translate = (x, y, z) => new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0,
                                                   x, y, z, 1]);

  // Ninja's own composition: rotate ZYX, then scale the columns. 3x4, row-major.
  function local(pos, rot, scl) {
    const [rx, ry, rz] = rot, cx = Math.cos(rx), sx = Math.sin(rx);
    const cy = Math.cos(ry), sy = Math.sin(ry), cz = Math.cos(rz), sz = Math.sin(rz);
    const m = [cy * cz, cz * sx * sy - cx * sz, cx * cz * sy + sx * sz, pos[0],
               cy * sz, cx * cz + sx * sy * sz, -cz * sx + cx * sy * sz, pos[1],
               -sy, cy * sx, cx * cy, pos[2]];
    for (let r = 0; r < 3; r++)
      for (let c = 0; c < 3; c++) m[r * 4 + c] *= scl[c];
    return m;
  }
  // Rotation on its own, so a retarget can correct it before it is baked into
  // the local matrix. Same convention as local() -- they must not drift apart.
  function rotmat(rot) {
    const [rx, ry, rz] = rot, cx = Math.cos(rx), sx = Math.sin(rx);
    const cy = Math.cos(ry), sy = Math.sin(ry), cz = Math.cos(rz), sz = Math.sin(rz);
    return [cy * cz, cz * sx * sy - cx * sz, cx * cz * sy + sx * sz,
            cy * sz, cx * cz + sx * sy * sz, -cz * sx + cx * sy * sz,
            -sy, cy * sx, cx * cy];
  }
  function mul3(a, b) {
    const o = new Array(9);
    for (let r = 0; r < 3; r++)
      for (let c = 0; c < 3; c++)
        o[r * 3 + c] = a[r * 3] * b[c] + a[r * 3 + 1] * b[3 + c] + a[r * 3 + 2] * b[6 + c];
    return o;
  }
  // Rotation-only matrices are orthonormal, so the transpose IS the inverse --
  // which is why the world retarget below accumulates rotation separately from
  // translation and scale instead of inverting a full 3x4.
  function tr3(a) {
    return [a[0], a[3], a[6], a[1], a[4], a[7], a[2], a[5], a[8]];
  }
  // World-space rest orientation of every bone, parents before children.
  function restRot(bones) {
    const w = [];
    for (let i = 0; i < bones.length; i++) {
      const L = rotmat(bones[i].rot), p = bones[i].parent;
      w[i] = p != null && w[p] ? mul3(w[p], L) : L;
    }
    return w;
  }
  function localR(pos, R, scl) {
    const m = [R[0], R[1], R[2], pos[0], R[3], R[4], R[5], pos[1],
               R[6], R[7], R[8], pos[2]];
    for (let r = 0; r < 3; r++)
      for (let c = 0; c < 3; c++) m[r * 4 + c] *= scl[c];
    return m;
  }
  function concat(A, B) {                  // 3x4 * 3x4
    const o = new Array(12);
    for (let r = 0; r < 3; r++)
      for (let c = 0; c < 4; c++)
        o[r * 4 + c] = A[r * 4] * (c < 3 ? B[c] : B[3])
                     + A[r * 4 + 1] * (c < 3 ? B[4 + c] : B[7])
                     + A[r * 4 + 2] * (c < 3 ? B[8 + c] : B[11])
                     + (c === 3 ? A[r * 4 + 3] : 0);
    return o;
  }
  // sparse keys: hold before the first, hold after the last, lerp between
  function sample(keys, frame, fallback) {
    if (!keys || !keys.length) return fallback;
    if (frame <= keys[0][0]) return [keys[0][1], keys[0][2], keys[0][3]];
    const last = keys[keys.length - 1];
    if (frame >= last[0]) return [last[1], last[2], last[3]];
    for (let i = 1; i < keys.length; i++) {
      if (frame <= keys[i][0]) {
        const a = keys[i - 1], b = keys[i];
        const t = (frame - a[0]) / Math.max(b[0] - a[0], 1e-6);
        return [a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t,
                a[3] + (b[3] - a[3]) * t];
      }
    }
    return fallback;
  }

  function compile(gl, src, kind) {
    const s = gl.createShader(kind);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS))
      throw new Error(gl.getShaderInfoLog(s));
    return s;
  }

  window.mountMesh = async function (host, url, onStatus) {
    const canvas = document.createElement("canvas");
    canvas.className = "meshview";
    host.append(canvas);
    const gl = canvas.getContext("webgl", { antialias: true, alpha: false });
    if (!gl) { onStatus && onStatus("WebGL unavailable"); return; }

    let full;
    try {
      full = await (await fetch(url)).json();
    } catch (e) { onStatus && onStatus("no geometry"); return; }
    if (!full.blocks || !full.blocks.length) { onStatus && onStatus("no triangles"); return; }
    // A container bundles every model a place needs; drawing them together piles
    // them on the origin, because placement lives outside the NJCM.
    full.blocks.sort((a, b) => b.triangles - a.triangles);
    // The models view steps through a container by index; the actors view knows
    // WHICH model it wants (an NJCM offset) and cannot know where it lands in the
    // sorted list, so it hands over a predicate instead.
    if (host.pick) {
      const k = full.blocks.findIndex(host.pick);
      if (k >= 0) host.blockIndex = k;
    }
    const doc = full.blocks[host.blockIndex || 0];
    host.blocks = full.blocks;
    // A RETARGET drives this model with another model's animations.  Ninja
    // addresses motion keys by bone index in tree order, so the whole swap is
    // `motion.nodes[MAP[i]]` instead of `motion.nodes[i]`; MAP[i] < 0 means this
    // bone gets no keys and holds its rest pose, which makes it ride its parent
    // rigidly rather than flail.
    const RT = host.retarget || null;
    const MAP = RT ? RT.map : null;
    // The BASE rig's rest skeleton. Its presence selects the world retarget:
    // see `pose` below for why copying local keys is not enough.
    const BB = RT && RT.baseBones ? RT.baseBones : null;
    const BREST = BB ? restRot(BB) : null;
    const DREST = RT ? restRot(doc.bones) : null;
    host.motions = RT ? RT.motions : (doc.motions || []);

    const prog = gl.createProgram();
    gl.attachShader(prog, compile(gl, VERT, gl.VERTEX_SHADER));
    gl.attachShader(prog, compile(gl, FRAG, gl.FRAGMENT_SHADER));
    gl.linkProgram(prog);
    gl.useProgram(prog);
    const aPos = gl.getAttribLocation(prog, "aPos");
    const aNrm = gl.getAttribLocation(prog, "aNrm");
    const aUV = gl.getAttribLocation(prog, "aUV");

    const white = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, white);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE,
                  new Uint8Array([255, 255, 255, 255]));
    // keyed by source file + offset: a model's textures are not always in the
    // container it lives in (a field caches actors but not their skins)
    const texes = new Map();
    const key = (g) => `${g.src}|${g.off}`;
    const wanted = new Map();
    for (const g of doc.groups) if (g.off != null) wanted.set(key(g), g);
    for (const [k, g] of wanted) {
      const t = gl.createTexture();
      texes.set(k, t);
      const img = new Image();
      img.onload = () => {
        gl.bindTexture(gl.TEXTURE_2D, t);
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
      };
      // `v` is the server's api version: decoded data is cached for a day, so a
      // decoder change has to change the URL or the browser keeps the old one
      img.src = "/api/texture?path=" + encodeURIComponent(g.src) + "&off=" + g.off
              + (url.match(/[?&]v=(\d+)/) ? "&v=" + RegExp.$1 : "");
    }

    const n = doc.skin.length;
    const pos = new Float32Array(n * 3), nrm = new Float32Array(n * 3);
    const pb = gl.createBuffer(), nb = gl.createBuffer(), tb = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, tb);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(doc.uv), gl.STATIC_DRAW);
    const groups = doc.groups.map((g) => {
      const ib = gl.createBuffer();
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, ib);
      gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint16Array(g.idx), gl.STATIC_DRAW);
      return { ib, n: g.idx.length, tex: g.off == null ? null : key(g),
               volume: g.volume };
    });

    // ---- posing
    const world = doc.bones.map(() => null);
    const drot = doc.bones.map(() => null);        // this rig, animated, rotation only
    const brot = BB ? BB.map(() => null) : null;   // the base rig, likewise

    function pose(motion, frame) {
      // ---- WORLD RETARGET.
      //
      // Copying the base's LOCAL rotation key onto this bone is only valid when
      // the two chains correspond link for link. They do not: the rigs are the
      // same skeleton at different levels of detail, so a bone here can answer
      // to a base bone several links up or down. Copy locally under that and the
      // rotation lands at the wrong joint, its ancestors contribute nothing, and
      // the model comes apart.
      //
      // So drive the ORIENTATION IN WORLD SPACE and convert back:
      //
      //     want  = Rworld_base_anim(b) . Rworld_base_rest(b)^-1 . Rworld_rest(i)
      //     local = Rworld_anim(parent)^-1 . want
      //
      // Where the two rests agree this is the identity and nothing changes, and
      // where they do not it is the only formulation that stays correct across a
      // difference in subdivision. Bones with no counterpart keep their rest
      // orientation and ride the parent.
      if (BB && motion) {
        for (let b = 0; b < BB.length; b++) {
          const bb = BB[b], k = motion.nodes[b] || {};
          const L = rotmat(sample(k.rot, frame, bb.rot));
          brot[b] = bb.parent != null && brot[bb.parent]
                  ? mul3(brot[bb.parent], L) : L;
        }
      }
      for (let i = 0; i < doc.bones.length; i++) {
        const b = doc.bones[i];
        const src = MAP ? MAP[i] : i;
        const k = motion && src >= 0 ? (motion.nodes[src] || {}) : {};
        // Position keys on a limb are absolute bone offsets, so replaying the
        // base's would give this model the BASE's proportions and tear its skin
        // off its rest pose.  Rotation carries the motion; the root keeps its
        // position keys because that is what moves the character through the
        // world.  `rootOnly: false` replays them all, to see the difference.
        const takePos = !RT || !RT.rootOnly || b.parent == null;
        const par = b.parent != null && drot[b.parent] ? drot[b.parent] : null;
        let R;
        if (BB && motion && src >= 0 && brot[src]) {
          const want = mul3(brot[src], mul3(tr3(BREST[src]), DREST[i]));
          drot[i] = want;
          R = par ? mul3(tr3(par), want) : want;
        } else {
          R = BB ? rotmat(b.rot) : rotmat(sample(k.rot, frame, b.rot));
          drot[i] = par ? mul3(par, R) : R;
        }
        const L = localR(takePos ? sample(k.pos, frame, b.pos) : b.pos, R,
                         sample(k.scl, frame, b.scl));
        world[i] = b.parent != null && world[b.parent] ? concat(world[b.parent], L) : L;
      }
      for (let c = 0; c < n; c++) {
        let x = 0, y = 0, z = 0, nx = 0, ny = 0, nz = 0;
        for (const [bi, px, py, pz, mx, my, mz, w] of doc.skin[c]) {
          const M = world[bi];
          if (!M) continue;
          x += w * (M[0] * px + M[1] * py + M[2] * pz + M[3]);
          y += w * (M[4] * px + M[5] * py + M[6] * pz + M[7]);
          z += w * (M[8] * px + M[9] * py + M[10] * pz + M[11]);
          nx += w * (M[0] * mx + M[1] * my + M[2] * mz);
          ny += w * (M[4] * mx + M[5] * my + M[6] * mz);
          nz += w * (M[8] * mx + M[9] * my + M[10] * mz);
        }
        pos[c * 3] = x; pos[c * 3 + 1] = y; pos[c * 3 + 2] = z;
        nrm[c * 3] = nx; nrm[c * 3 + 1] = ny; nrm[c * 3 + 2] = nz;
      }
      gl.bindBuffer(gl.ARRAY_BUFFER, pb);
      gl.bufferData(gl.ARRAY_BUFFER, pos, gl.DYNAMIC_DRAW);
      gl.bindBuffer(gl.ARRAY_BUFFER, nb);
      gl.bufferData(gl.ARRAY_BUFFER, nrm, gl.DYNAMIC_DRAW);
    }

    let motion = null, frame = 0, playing = true, showTex = true, showVol = false;
    let unlit = false;
    pose(null, 0);
    let lo = [1e9, 1e9, 1e9], hi = [-1e9, -1e9, -1e9];
    for (let i = 0; i < n; i++)
      for (let k = 0; k < 3; k++) {
        const v = pos[i * 3 + k];
        if (Number.isFinite(v)) { lo[k] = Math.min(lo[k], v); hi[k] = Math.max(hi[k], v); }
      }
    const mid = lo.map((v, i) => (v + hi[i]) / 2);
    const span = Math.max(...hi.map((v, i) => v - lo[i]), 1e-3);

    // NOT doc.motions: under a retarget the animation list is the BASE model's,
    // and indexing the donor's own motions with a base index plays the wrong
    // animation through a map built for the other rig -- which renders as a
    // torn-apart model and reads as "the retarget is broken".
    host.setMotion = (i) => {
      motion = i == null || i < 0 ? null : host.motions[i];
      frame = 0;
      host.onFrame && host.onFrame(0, motion ? motion.frames : 0);
    };
    host.setPlaying = (v) => (playing = v);
    host.setFrame = (f) => { frame = f; };
    host.setTextures = (v) => (showTex = v);
    host.setVolumes = (v) => (showVol = v);
    host.setUnlit = (v) => (unlit = v);
    host.setSpin = (v) => (spin = v);

    let yaw = 0.6, pitch = 0.2, dist = span * 2.1, drag = null, spin = false;
    // The camera survives a remount, which is what makes an A/B switch worth
    // having: flipping between two models from a different angle each time
    // compares nothing. `dist` travels as a MULTIPLE OF SPAN so the two models
    // are framed alike even when one is bigger than the other.
    host.getCamera = () => ({ yaw, pitch, zoom: dist / span });
    host.setCamera = (c) => {
      if (!c) return;
      yaw = c.yaw;
      pitch = c.pitch;
      dist = Math.max(span * 0.3, Math.min(span * 8, c.zoom * span));
    };
    canvas.addEventListener("pointerdown", (e) => {
      drag = [e.clientX, e.clientY]; canvas.setPointerCapture(e.pointerId);
    });
    canvas.addEventListener("pointermove", (e) => {
      if (!drag) return;
      yaw += (e.clientX - drag[0]) * 0.01;
      pitch = Math.max(-1.5, Math.min(1.5, pitch + (e.clientY - drag[1]) * 0.01));
      drag = [e.clientX, e.clientY];
    });
    addEventListener("pointerup", () => { drag = null; });
    canvas.addEventListener("wheel", (e) => {
      e.preventDefault();
      dist = Math.max(span * 0.3, Math.min(span * 8, dist * (1 + e.deltaY * 0.001)));
    }, { passive: false });
    canvas.addEventListener("dblclick", () => host.classList.toggle("expanded"));

    gl.enable(gl.DEPTH_TEST);
    gl.enable(gl.CULL_FACE);
    const dark = pageIsDark()
                 && document.documentElement.dataset.theme !== "light";
    onStatus && onStatus(`${doc.triangles} triangles · ${doc.bones.length} bones · `
                         + `${(doc.textures || []).length} textures · `
                         + `${host.motions.length} animations`);

    let last = performance.now();
    // Stop when THIS canvas leaves the page, not when the host does.  Stepping to
    // another block replaces the canvas inside a host that stays connected, so a
    // host-only check would leave every model viewed before still animating, with its GL context, textures and buffers
    // alive.  Browsers limit the number of WebGL contexts, so the context is released too, not only the loop.
    let dead = false;
    const release = () => {
      if (dead) return;
      dead = true;
      for (const t of texes.values()) gl.deleteTexture(t);
      texes.clear();
      const ext = gl.getExtension("WEBGL_lose_context");
      if (ext) ext.loseContext();
    };
    host.release = release;
    function draw(now) {
      if (!canvas.isConnected) return release();
      const dt = Math.min((now - last) / 1000, 0.1);
      last = now;
      if (motion && playing) {
        frame = (frame + dt * 30) % Math.max(motion.frames, 1);   // Ninja runs at 30fps
        host.onFrame && host.onFrame(frame, motion.frames);
      }
      if (motion) pose(motion, frame);
      const dpr = Math.min(devicePixelRatio || 1, 2);
      const w = canvas.clientWidth | 0, h = canvas.clientHeight | 0;
      if (canvas.width !== w * dpr || canvas.height !== h * dpr) {
        canvas.width = w * dpr; canvas.height = h * dpr;
      }
      gl.viewport(0, 0, canvas.width, canvas.height);
      gl.clearColor(...stageColour(host));
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      if (spin) yaw += 0.004;

      const view = mul(mul(translate(-mid[0], -mid[1], -mid[2]),
                           mul(rotY(yaw), rotX(pitch))),
                       translate(0, 0, -dist));
      const mvp = mul(view, perspective(0.9, Math.max(w / Math.max(h, 1), 0.01),
                                        span * 0.01, span * 20));
      gl.uniformMatrix4fv(gl.getUniformLocation(prog, "uMVP"), false, mvp);
      const r = mul(rotY(yaw), rotX(pitch));
      gl.uniformMatrix3fv(gl.getUniformLocation(prog, "uN"), false,
                          new Float32Array([r[0], r[1], r[2], r[4], r[5], r[6],
                                            r[8], r[9], r[10]]));
      gl.uniform3f(gl.getUniformLocation(prog, "uKey"), 0.85, 0.78, 0.66);
      gl.uniform3f(gl.getUniformLocation(prog, "uFill"),
                   ...(dark ? [0.16, 0.17, 0.2] : [0.62, 0.60, 0.56]));
      const uHas = gl.getUniformLocation(prog, "uHasTex");
      gl.uniform1f(gl.getUniformLocation(prog, "uUnlit"), unlit ? 1 : 0);
      gl.uniform1i(gl.getUniformLocation(prog, "uTex"), 0);
      gl.activeTexture(gl.TEXTURE0);

      gl.bindBuffer(gl.ARRAY_BUFFER, pb);
      gl.enableVertexAttribArray(aPos);
      gl.vertexAttribPointer(aPos, 3, gl.FLOAT, false, 0, 0);
      gl.bindBuffer(gl.ARRAY_BUFFER, nb);
      gl.enableVertexAttribArray(aNrm);
      gl.vertexAttribPointer(aNrm, 3, gl.FLOAT, false, 0, 0);
      gl.bindBuffer(gl.ARRAY_BUFFER, tb);
      gl.enableVertexAttribArray(aUV);
      gl.vertexAttribPointer(aUV, 2, gl.FLOAT, false, 0, 0);
      for (const g of groups) {
        if (g.volume && !showVol) continue;          // hit boxes, not art
        const t = g.tex && texes.get(g.tex);
        gl.bindTexture(gl.TEXTURE_2D, t || white);
        gl.uniform1f(uHas, showTex && t ? 1 : 0);
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, g.ib);
        gl.drawElements(gl.TRIANGLES, g.n, gl.UNSIGNED_SHORT, 0);
      }
      requestAnimationFrame(draw);
    }
    requestAnimationFrame(draw);
  };
})();
