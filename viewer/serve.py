#!/usr/bin/env python3
"""The viewer's server: the page in viewer/web/, and what the page asks for.

    viewer/serve.py [PORT] [--open]       default port 8123, the next free one if it is taken; --open starts your browser
    viewer/serve.py --prerender [JOBS]    make every song now instead of when it is first played, then stop
    --save-roots id=path,id=path          (or $SOA_SAVE_ROOTS) the folders the save editor may use; the default is Dolphin's
                                          memory cards and ~/Documents/soa-edited

It listens on this computer only.  Textures, models and sounds are read from your extracted disc when they are asked for and never
written into the repository, except the songs and effects already played, which are kept in viewer/web/data/<version>/audio (git-ignored).

    /api/texture?path=&off=   /api/mesh?path=   /api/export.glb?path=&njcm=&motions=
    /api/sound?name=                recordings        /api/bgm?bank=&song=     songs and effects kept as notes
    /api/labels, POST /api/label    names/asset_labels.tsv
    /api/save/...                   saveapi.py and scriptapi.py        /api/level/...   levelapi.py
"""
import functools
import http.server
import time
import json
import math
import os
import re
import sys
import urllib.parse
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "tools", "gamedata"))
import aklz   # noqa: E402
import gvr    # noqa: E402
import ninja  # noqa: E402
import njcm   # noqa: E402
import gltf    # noqa: E402
import dsp    # noqa: E402
import musyx  # noqa: E402
import sfx    # noqa: E402
import threading
import paths  # noqa: E402
import saveapi                                                   # noqa: E402
import scriptapi                                                 # noqa: E402
import levelapi                                                  # noqa: E402

# The page is read from disk on every request, but the API is the Python that was imported when the server started.
# After an update a server that still runs would answer the new page in the old shapes; /api/version lets the page notice.
API = 31         # bump whenever the shape of an /api response changes
STARTED = time.strftime("%H:%M:%S")

_files = {}

_pngs = {}
_meshes = {}

# What each asset is, as typed in the page: kept in a file of the repository, so that it can be shared.
LABELS = os.path.join(ROOT, "names", "asset_labels.tsv")


def read_labels():
    out = {}
    if not os.path.exists(LABELS):
        return out
    with open(LABELS, encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("#") or not line.strip():
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 2 and parts[0].strip():
                out[parts[0].strip()] = parts[1].strip()
    return out


def write_label(path, label):
    labels = read_labels()
    if label:
        labels[path] = label
    else:
        labels.pop(path, None)
    header = []
    if os.path.exists(LABELS):
        with open(LABELS, encoding="utf-8") as fh:
            header = [l for l in fh if l.startswith("#")]
    width = max((len(p) for p in labels), default=8)
    with open(LABELS, "w", encoding="utf-8", newline="\n") as fh:
        fh.writelines(header)
        for p in sorted(labels):
            fh.write(f"{p.ljust(width)}\t{labels[p]}\n")
    return labels


def container(rel):
    if ".." in rel or rel.startswith("/") or "\\" in rel or ":" in rel:
        raise ValueError("bad path")
    if rel not in _files:
        _files[rel] = aklz.load(os.path.join(ninja.DECOMP, rel))
    return _files[rel]


def mesh_json(rel):
    """Skinned meshes, their bones and their motions, per NJ block.

    Vertices are sent UNPOSED -- each corner is a list of (bone, local position,
    normal, weight) -- so the page can re-pose them per frame from the motion keys.
    Baking here would mean re-fetching the model for every animation frame.
    """
    if rel in _meshes:
        return _meshes[rel]
    buf = container(rel)
    blocks = ninja.blocks(buf)
    bank = ninja.texture_bank(buf)
    out = []
    for bi, blk in enumerate(blocks):
        tmap = ninja.block_textures(blk, bank)
        for njcm_off in blk["models"]:
            try:
                sk = njcm.parse_skinned(buf, njcm_off)
                corners = sk.resolve()
            except Exception:
                continue
            groups = []
            for g in sk.groups:
                idx = [i for t in g["tris"] for i in t]
                if not idx:
                    continue
                tid = g["texture"]
                src, off = rel, tmap.get(tid)
                groups.append({
                    "idx": idx, "texture": tid, "off": off, "src": src,
                    "volume": bool(g.get("volume")),
                    "name": blk["names"][tid]
                            if tid is not None and tid < len(blk["names"]) else None,
                })
            if not groups:
                continue
            skin = [[[b, p[0], p[1], p[2], n[0], n[1], n[2], w]
                     for (b, p, n, w) in c["skin"]] for c in corners]
            motions = []
            for moff in blk["motions"]:
                try:
                    m = njcm.parse_motion(buf, moff, len(sk.bones))
                except Exception:
                    m = None
                if m:
                    motions.append({"offset": moff, "frames": m["frames"],
                                    "nodes": m["nodes"]})
            out.append({
                "block": bi, "njcm": njcm_off,
                "name": (blk["names"] or [""])[0],
                "who": ninja.party_of(blk["names"]),
                "bones": [{"parent": b["parent"], "pos": b["pos"],
                           "rot": [r / 65536.0 * 6.283185307179586 for r in b["rot"]],
                           "scl": b["scl"]} for b in sk.bones],
                "skin": skin,
                "uv": [c for cn in corners for c in cn["uv"]],
                "groups": groups,
                "motions": motions,
                "triangles": sum(len(g["idx"]) // 3 for g in groups),
                "textures": sorted({g["off"] for g in groups
                                    if g["off"] is not None and g["src"] == rel}),
            })
    combined = combine(out)
    doc = {"path": rel, "blocks": ([combined] if combined else []) + out,
           "triangles": sum(b["triangles"] for b in out)}
    _meshes[rel] = scrub(doc)
    return _meshes[rel]


_exports = {}


def export_glb(q):
    """(glb bytes, filename) for /api/export.glb.  Everything is decoded by
    tools/gamedata/gltf.py over the same parsers /api/mesh and /api/texture use; the
    textures come from this process's own PNG cache.

        path=<container under decomp/>  njcm=<offset> | all | (blank: biggest)
        actor=<id>&mesh=<n>             instead of path+njcm (the built actors.json)
        motions=all | none | 0,3,5      (default all)
        hitboxes=1 doublesided=1 unlit=1 materialcolors=0 vertexcolors=0
    """
    one = lambda k, d="": (q.get(k) or [d])[0]            # noqa: E731
    flag = lambda k, d=False: one(k, "1" if d else "0") not in ("0", "")  # noqa: E731
    label = None
    if one("actor"):
        path, model, row = gltf.actor_target(one("actor"), int(one("mesh", "0")))
        label = gltf._safe(row["label"] or row["id"])
        model = str(model)
    else:
        path, model = one("path"), one("njcm")
        if not path:
            raise ValueError("path or actor required")
    motions = one("motions", "all")
    if motions not in ("all", "none"):
        motions = [int(x) for x in motions.split(",") if x]
    key = (path, model, repr(motions), tuple(sorted((k, tuple(v)) for k, v in q.items()
                                                    if k not in ("path", "njcm", "motions"))))
    if key not in _exports:
        if len(_exports) > 6:                              # small LRU-ish bound
            _exports.pop(next(iter(_exports)))
        data, info = gltf.export(
            path, model or None, motions, local=False, name=label,
            png=lambda _buf, off: texture_png(path, off),
            hit_boxes=flag("hitboxes"), double_sided=flag("doublesided"),
            unlit=flag("unlit"), material_colors=flag("materialcolors", True),
            vertex_colors=flag("vertexcolors", True))
        stem = label or os.path.splitext(os.path.basename(path))[0]
        suffix = "" if not model or model == "all" else f"_{int(model, 0):X}"
        _exports[key] = (data, gltf._safe(stem + suffix) + ".glb")
    return _exports[key]


def scrub(doc):
    """Replace non-finite floats, and say which blocks had them.

    `json.dumps` writes a bare `NaN`, which is not JSON: `JSON.parse` rejects the
    whole document, so ONE bad float made a whole container unloadable and the
    viewer showed a black canvas with "no geometry".  The floats come from njcm.py
    walking a chunk it has misread -- bone index 1313489741, coordinates at 1e+22 --
    so the honest fix is to keep the container loadable, mark the block that is
    wrong, and leave the parser bug visible instead of crashing the page.
    """
    try:
        json.dumps(doc, allow_nan=False)
        return doc
    except ValueError:
        pass

    def fix(v):
        if isinstance(v, float):
            return v if math.isfinite(v) else 0.0
        if isinstance(v, list):
            return [fix(x) for x in v]
        if isinstance(v, dict):
            return {k: fix(x) for k, x in v.items()}
        return v

    for i, b in enumerate(doc["blocks"]):
        try:
            json.dumps(b, allow_nan=False)
        except ValueError:
            doc["blocks"][i] = fix(b)
            doc["blocks"][i]["bad"] = True
    return doc


# WebGL indices here are 16-bit, so a merge past this many corners would wrap
MAX_CORNERS = 65536


def combine(blocks):
    """One synthetic block holding every block of the container, or None.

    **The blocks of a container are already in world coordinates** -- a battle stage
    keeps its braziers at x=+236 and x=-236 and its floor pads where they belong --
    so drawing them together assembles the scene with no placement data at all.
    Showing one block at a time is what made an arena look like "just some ice":
    the walls were in the next block. Field containers still need `NMLD` to place
    whole models against each other, but within one container this is enough.

    Bones and corners are concatenated, so every parent and bone reference shifts by
    the running base. Motions are dropped: they belong to a single block, and the
    picker still offers each block on its own to play them.
    """
    if len(blocks) < 2:
        return None
    if sum(len(b["skin"]) for b in blocks) > MAX_CORNERS:
        return None
    bones, skin, uv, groups = [], [], [], []
    for b in blocks:
        bone0, corner0 = len(bones), len(skin)
        for bn in b["bones"]:
            bones.append({**bn, "parent": None if bn["parent"] is None
                                        else bn["parent"] + bone0})
        skin += [[[c[0] + bone0] + c[1:] for c in corner] for corner in b["skin"]]
        uv += b["uv"]
        for g in b["groups"]:
            groups.append({**g, "idx": [i + corner0 for i in g["idx"]]})
    return {"block": -1, "njcm": None, "name": f"all {len(blocks)} blocks",
            "who": None, "bones": bones, "skin": skin, "uv": uv, "groups": groups,
            "motions": [],
            "triangles": sum(b["triangles"] for b in blocks),
            "textures": sorted({o for b in blocks for o in b["textures"]})}


# Decoding a track is a sequential ADPCM recurrence -- 4.5 s for the longest stream
# on the disc, instant for the rest -- so it happens on request and the last few
# stay in memory.  Pre-rendering all 310 would be ~700 MB of WAV.
_wavs = {}


def track_wav(name):
    if name not in _wavs:
        if len(_wavs) > 6:
            _wavs.pop(next(iter(_wavs)))
        _wavs[name] = dsp.track_wav(name)
    return _wavs[name]


# A MusyX song is rendered, not decoded: a sequencer and a synth run over the whole
# piece, 5-30 s for one song (tools/gamedata/musyx.py).  So a render is kept on disk
# under viewer/web/data/<version>/audio/ (generated, gitignored, like the rest of data/) and only
# ever done once; nothing is rendered ahead of a request unless asked with
# --prerender (the 107 songs are ~1.1 GB of WAV, ~70 s on 24 cores).  Inside the server one
# render runs at a time: the GIL would serialise them anyway, and a boss bank's 14
# prefetches must not fight each other.  --prerender uses one process per core.
BGM_DIR = paths.AUDIO
# The render is at MusyX's own mix level, which peaks at ~1.3 on the dense tracks
# (the DSP clips there too).  The viewer plays every song at the same fixed gain,
# so relative loudness between songs is the game's.
BGM_GAIN = 0.7
_bgm_lock = threading.Lock()
_bgm_banks = {}
_bgm_mem = {}


def bgm_render(bank, song):
    """Render one song (bank: a musyx.Bank or a name) into the disk cache."""
    if isinstance(bank, str):
        bank = musyx.Bank(bank, shared=musyx.SHARED_BANK)
    base = os.path.join(BGM_DIR, f"{bank.name}_{song}_v{musyx.RENDER_VERSION}")
    t0 = time.time()
    pcm, meta = musyx.render(bank, song) if bank.name.startswith("m0") else sfx.render(bank.name, song)
    if pcm is None:                             # on the disc, but with a volume of nothing
        meta["silent"], pcm = True, musyx.np.zeros((320, 2), "f4")
    meta["render_seconds"] = round(time.time() - t0, 1)
    meta["gain"] = BGM_GAIN
    meta["rate"] = musyx.MIX_RATE
    os.makedirs(BGM_DIR, exist_ok=True)
    # written under a temporary name: a half-written pair must never look cached
    with open(base + ".wav.tmp", "wb") as fh:
        fh.write(musyx.wav_bytes(pcm, gain=BGM_GAIN))
    with open(base + ".json.tmp", "w", encoding="utf-8") as fh:
        json.dump(meta, fh)
    os.replace(base + ".wav.tmp", base + ".wav")
    os.replace(base + ".json.tmp", base + ".json")
    return meta


def _prerender_one(job):
    bank, song = job
    base = os.path.join(BGM_DIR, f"{bank}_{song}_v{musyx.RENDER_VERSION}")
    if os.path.exists(base + ".json") and os.path.exists(base + ".wav"):
        return bank, song, None
    return bank, song, bgm_render(bank, song)


def bgm_prerender(jobs):
    """Fill the BGM cache with every m0 song, one process per core, and drop the
    renders of older RENDER_VERSIONs."""
    import glob
    import multiprocessing
    keep = f"_v{musyx.RENDER_VERSION}."
    stale = [f for f in glob.glob(os.path.join(BGM_DIR, "*_v*.*")) if keep not in f]
    for f in stale:
        os.remove(f)
    todo = [(name, i) for name, n in musyx.banks("m0") for i in range(n)]
    print(f"{len(todo)} songs, {jobs} processes, {len(stale)} stale files removed",
          flush=True)
    t0 = time.time()
    with multiprocessing.Pool(min(60, jobs)) as pool:
        for k, (bank, song, meta) in enumerate(
                pool.imap_unordered(_prerender_one, todo), 1):
            what = "cached" if meta is None else f"{meta['render_seconds']}s"
            print(f"  [{k}/{len(todo)}] {bank}.{song} {what}", flush=True)
    print(f"done in {time.time() - t0:.0f}s", flush=True)


def bgm_song(bank, song):
    """(wav bytes, meta) for one song, rendering it on first request."""
    if not bank.isalnum() or not 0 <= song < 512:
        raise KeyError(bank)
    key = (bank, song)
    if key in _bgm_mem:
        return _bgm_mem[key]
    base = os.path.join(BGM_DIR, f"{bank}_{song}_v{musyx.RENDER_VERSION}")
    with _bgm_lock:
        if key not in _bgm_mem:
            if not (os.path.exists(base + ".json") and os.path.exists(base + ".wav")):
                if bank not in _bgm_banks:
                    _bgm_banks.clear()           # one bank's samples at a time
                    _bgm_banks[bank] = musyx.Bank(bank, shared=musyx.SHARED_BANK)
                bgm_render(_bgm_banks[bank], song)
            with open(base + ".wav", "rb") as fh:
                wav = fh.read()
            with open(base + ".json", encoding="utf-8") as fh:
                meta = json.load(fh)
            if len(_bgm_mem) > 40:
                _bgm_mem.pop(next(iter(_bgm_mem)))
            _bgm_mem[key] = (wav, meta)
    return _bgm_mem[key]


def texture_png(rel, off):
    key = (rel, off)
    if key not in _pngs:
        w, h, rgba = gvr.decode(container(rel), off)
        _pngs[key] = gvr.png(w, h, rgba)
    return _pngs[key]



class Handler(http.server.SimpleHTTPRequestHandler):
    # The page's code and its data must never be cached: a stale mesh.js or models.json fails in a way that looks like
    # a data bug.  Without a Cache-Control header browsers may reuse /data/*.json without asking, so everything build.py
    # writes is no-store too.  The decoded /api/ bodies are cached for a day; the api version in their URLs is for that.
    def translate_path(self, path):
        full = super().translate_path(path)         # data/ is the folder of this version of the game
        data = os.path.join(WEB, "data")
        return paths.DATA + full[len(data):] if full.startswith(data + os.sep) else full

    def end_headers(self):
        path = self.path.split("?")[0]
        if not path.startswith("/api/") \
                and (path.startswith("/data/")
                     or path.endswith((".js", ".css", ".html", ".json", "/"))):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_POST(self):
        route = self.path.split("?")[0]
        n = int(self.headers.get("Content-Length", 0))
        if n > 1 << 26:                         # larger than any memory card
            return self.send_error(413)
        try:
            req = json.loads(self.rfile.read(n) or b"{}")
            if route.startswith("/api/label"):
                if not self.save_guard(post=True):
                    raise PermissionError("cross-site or non-JSON request refused")
                labels = write_label(req["path"].strip(),
                                     req.get("label", "").strip())
                out = {"ok": True, "count": len(labels)}
            elif route.startswith("/api/save/") and not self.save_guard(post=True):
                raise PermissionError("cross-site or non-JSON request refused")
            elif route == "/api/save/open":
                out = saveapi.open_file(req)
            elif route == "/api/save/check":
                out = saveapi.check(req.get("ref"), req.get("assigns", []))
            elif route == "/api/save/flagrow":
                out = scriptapi.edit_flag(req)
            elif route == "/api/save/write":
                out = saveapi.write(req)
            else:
                self.send_error(404)
                return
        except Exception as e:
            # The message is the whole point: a rejected edit must name the
            # field and the reason.
            body = json.dumps({"ok": False, "error": str(e)}).encode()
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        body = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def save_guard(self, post):
        """Saves are real files: the request must be addressed to this computer and, for writes, must not be one that
        another web page could send without a CORS preflight (needs Content-Type: application/json)."""
        if not self.local_host():
            return False
        return not post or (self.headers.get("Content-Type") or "").split(";")[0].strip() == "application/json"

    def save_get(self, route, q):
        """The save editor's read routes: JSON, never cached (a save changes under the page)."""
        try:
            if not self.save_guard(post=False):
                raise PermissionError("request refused (Host is not localhost)")
            one = lambda k: q[k][0]
            if route == "/api/save/roots":
                out = saveapi.roots_json()
            elif route == "/api/save/list":
                out = saveapi.list_dir(one("dir"))
            elif route == "/api/save/show":
                out = saveapi.show(one("ref"))
            elif route == "/api/save/diff":
                out = saveapi.diff(one("a"), one("b"))
            elif route == "/api/save/catalog":
                out = saveapi.catalog()
            elif route == "/api/save/presets":
                out = saveapi.story_presets()
            elif route == "/api/save/preset":
                out = saveapi.story_preset(one("ref"), one("part"), q.get("add_only", ["0"])[0] == "1",
                                           q.get("debug_items", ["0"])[0] == "1")
            elif route == "/api/save/flagctx":
                out = saveapi.flag_context(one("kind"), one("id"))
            elif route == "/api/save/scripts":
                out = scriptapi.scripts()
            elif route == "/api/save/script":
                out = scriptapi.script(one("name"))
            elif route == "/api/save/bits":
                out = scriptapi.bits(q.get("kind", ["flag"])[0])
            elif route == "/api/save/bit":
                out = scriptapi.bit(one("kind"), one("id"), [x for x in q.get("prefer", [""])[0].split(",") if x])
            elif route == "/api/save/guide":
                out = saveapi.guide()
            elif route == "/api/save/walk":
                out = saveapi.walkthrough()
            elif route == "/api/save/walkapply":
                out = saveapi.walkthrough_assigns(one("ref"), one("cp"))
            else:
                self.send_error(404)
                return
            status = 200
        except Exception as e:                      # a bad ref is a message on the page, not a stack trace
            out, status = {"ok": False, "error": str(e.args[0]) if isinstance(e, KeyError) else str(e)}, 400
        body = json.dumps(out).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def export_get(self, q):
        """/api/export.glb: a model as glTF 2.0 binary, sent as a download."""
        try:
            body, name = export_glb(q)
            status = 200
        except Exception as e:                      # a bad path/offset is a message, not a trace
            body, name, status = (json.dumps({"ok": False, "error": str(e)}).encode(), None,
                                  400)
        self.send_response(status)
        self.send_header("Content-Type", "model/gltf-binary" if name else "application/json")
        if name:
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def level_get(self, route, q):
        """The level viewer's read routes: JSON, decoded from the disc mirror on request, never cached by the browser."""
        try:
            out = levelapi.dispatch(route, q)
            status = 200
        except Exception as e:                      # a bad id is a message on the page, not a stack trace
            out, status = {"ok": False, "error": str(e.args[0]) if isinstance(e, KeyError) else str(e)}, 400
        body = json.dumps(out, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def local_host(self):
        """The request is addressed to this computer.  A web page elsewhere can point its own name at 127.0.0.1 (DNS
        rebinding) and would then read the answers; its Host header still says that other name."""
        host = re.sub(r":\d+$", "", self.headers.get("Host") or "").lower()
        return host in ("localhost", "127.0.0.1", "[::1]")

    def do_HEAD(self):
        if not self.local_host():
            return self.send_error(403, "open the viewer as http://localhost")
        super().do_HEAD()

    def do_GET(self):
        if not self.local_host():
            return self.send_error(403, "open the viewer as http://localhost")
        if not self.path.startswith("/api/"):
            return super().do_GET()
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if self.path.startswith("/api/save/"):
            return self.save_get(self.path.split("?")[0], q)
        if self.path.startswith("/api/level/"):
            return self.level_get(self.path.split("?")[0], q)
        if self.path.split("?")[0] == "/api/export.glb":
            return self.export_get(q)
        mesh = self.path.startswith("/api/mesh")
        labels = self.path.startswith("/api/labels")
        sound = self.path.startswith("/api/sound")
        bgm = self.path.startswith("/api/bgm")
        meta = None
        version = self.path.startswith("/api/version")
        try:
            if version:
                body = json.dumps({"api": API, "started": STARTED, "version": paths.VERSIONS[paths.VERSION],
                                   "language": paths.LANG if paths.VERSION == paths.EUROPE else "",
                                   "port": self.server.server_address[1]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if labels:
                body = json.dumps(read_labels()).encode()
            elif mesh:
                body = json.dumps(mesh_json(q["path"][0])).encode()
            elif sound:
                body = track_wav(q["name"][0])
            elif bgm:
                body, meta = bgm_song(q["bank"][0], int(q["song"][0]))
            else:
                body = texture_png(q["path"][0], int(q["off"][0]))
        except Exception as e:                      # a bad offset is a 404, not a crash
            self.send_error(404, str(e))
            return
        ctype = ("application/json" if (mesh or labels)
                 else "audio/wav" if (sound or bgm) else "image/png")
        # Seeking in an <audio> element needs byte ranges, and the base handler only
        # serves them for files on disk -- these bodies are generated.
        rng = self.headers.get("Range", "") if sound else ""
        start, stop = 0, len(body)
        if rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a) if a else 0
            stop = min(int(b) + 1, len(body)) if b else len(body)
            if start >= len(body):
                self.send_error(416)
                return
        partial = (start, stop) != (0, len(body))
        chunk = body[start:stop]
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", ctype)
        if sound:
            self.send_header("Accept-Ranges", "bytes")
        if meta is not None:
            # loop points and the sequence end, for the page's Web Audio player
            self.send_header("X-Bgm-Meta", json.dumps(meta, separators=(",", ":")))
        if partial:
            self.send_header("Content-Range",
                             f"bytes {start}-{stop - 1}/{len(body)}")
        self.send_header("Content-Length", str(len(chunk)))
        # Decoded game data never changes for a given API version, and the page puts `v=` into those URLs, so a new version
        # is asked for again.  The labels change every time someone types in the box: never cache them.
        self.send_header("Cache-Control",
                         "no-store" if labels
                         else "max-age=86400")   # decoded game data: stable
                                                 # for a given API version
        self.end_headers()
        self.wfile.write(chunk)

    # One line for each request: it shows whether the browser reached this server at all.  Set VIEWER_QUIET=1 to silence it.
    def handle_one_request(self):
        # A browser that navigates away closes the socket in the middle of an answer; SimpleHTTPRequestHandler prints a
        # traceback for that, which only hides the useful lines.
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def log_message(self, fmt, *a):
        if os.environ.get("VIEWER_QUIET"):
            return
        sys.stderr.write("%s  %s\n" % (time.strftime("%H:%M:%S"), fmt % a))
        sys.stderr.flush()


class Server(http.server.ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"       # on Windows this would let two servers share one port


def main():
    # --save-roots id=path,id=path may appear anywhere; strip it before the positional port parse
    _args, _spec, _i = [], None, 1
    while _i < len(sys.argv):
        if sys.argv[_i] == "--save-roots" and _i + 1 < len(sys.argv):
            _spec, _i = sys.argv[_i + 1], _i + 2
        elif sys.argv[_i].startswith("--save-roots="):
            _spec, _i = sys.argv[_i].split("=", 1)[1], _i + 1
        else:
            _args.append(sys.argv[_i])
            _i += 1
    sys.argv[1:] = _args
    saveapi.configure(_spec)
    if "--open" in sys.argv:
        sys.argv.remove("--open")
        _open = True
    else:
        _open = False

    if len(sys.argv) > 1 and sys.argv[1] == "--prerender":
        bgm_prerender(int(sys.argv[2]) if len(sys.argv) > 2 else os.cpu_count() or 4)
        sys.exit(0)

    if len(sys.argv) > 1 and not sys.argv[1].isdigit():
        print(__doc__)
        sys.exit(0 if sys.argv[1] in ("-h", "--help") else "not a port: " + sys.argv[1])
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8123

    if not os.path.exists(os.path.join(paths.DATA, "index.json")):
        sys.exit("No game data yet for the disc in %s. Run:  python3 viewer/build.py" % paths.DISC)

    # Windows may call these something else, and the browser would then refuse them
    http.server.SimpleHTTPRequestHandler.extensions_map.update({".json": "application/json", ".js": "text/javascript", ".css": "text/css"})
    handler = functools.partial(Handler, directory=WEB)
    # If the port is taken, walk up until one is free, and say so clearly: it is usually an older instance of this server,
    # and a browser on the old address would keep talking to old code.
    for p in range(port, port + 10):
        try:
            srv = Server(("127.0.0.1", p), handler)
        except OSError:
            continue
        if p != port:
            # printed with flush: this is the one message that must not sit in a buffer
            print("!" * 68, flush=True)
            print(f"!  PORT {port} IS ALREADY IN USE -- serving on {p} instead.", flush=True)
            print(f"!  If that is an older viewer/serve.py, close it: the page it", flush=True)
            print(f"!  serves is read fresh off disk but its API is frozen at start.", flush=True)
            print(f"!  Then open http://localhost:{p}/ , not {port}.", flush=True)
            print("!" * 68, flush=True)
        print(f"http://localhost:{p}/   (api {API}, ctrl-c to stop)", flush=True)
        saveapi.warm_index()                     # so the first map and the first flag do not wait for the scripts
        if _open:
            webbrowser.open(f"http://localhost:{p}/")
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            sys.exit(0)
    sys.exit(f"no free port in {port}..{port + 9}")


if __name__ == "__main__":          # a helper process loads this file too, and must not start a second server
    main()
