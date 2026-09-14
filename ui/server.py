#!/usr/bin/env python3
"""SubverseLab Sampler — yerel dalga formu arayuzu.

    python3 ui/server.py            # http://127.0.0.1:8787

Ayni motoru (engine/) CLI ile paylasir: burada sadece bolge secimi ve dilim
sinirlarini elle duzenleme katmani var. Sunucu yalnizca 127.0.0.1'e baglanir.
"""

import atexit
import json
import mimetypes
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from engine import analyze as analyze_mod
from engine import chop as chop_mod
from engine import fetch
from engine import peaks as peaks_mod
from engine import write as write_mod

DEFAULT_OUT = os.path.abspath(os.path.join(ROOT, "..", "..", "04_Sample_Packs"))
HOST, PORT = "127.0.0.1", 8787
MAX_BODY = 1 << 20

JOBS = {}
JOBS_LOCK = threading.Lock()
SESSION_DIR = tempfile.mkdtemp(prefix="sampler_ui_")
atexit.register(lambda: shutil.rmtree(SESSION_DIR, ignore_errors=True))


def make_playback_copy(src, dest):
    """16-bit WAV: float32 WAV playback is not reliable across browsers."""
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", src, "-c:a", "pcm_s16le", dest],
        check=True, capture_output=True,
    )
    return dest


def load_job(payload):
    source = (payload.get("source") or "").strip()
    if not source:
        raise ValueError("kaynak bos")
    start = fetch.parse_timestamp(payload.get("from") or None)
    end = fetch.parse_timestamp(payload.get("to") or None)
    if start is not None and end is not None and end <= start:
        raise ValueError("bitis, baslangictan buyuk olmali")

    job_id = uuid.uuid4().hex[:12]
    workdir = os.path.join(SESSION_DIR, job_id)
    resolved = fetch.resolve(source, workdir, start=start, end=end, quiet=True)

    top_db = float(payload.get("top_db") or 30.0)
    analysis = analyze_mod.analyze(resolved["wav"], top_db=top_db)
    bpm = payload.get("bpm")
    if bpm:
        analysis = analyze_mod.apply_bpm_override(
            analysis, float(bpm), fetch.parse_timestamp(payload.get("grid_offset") or None)
        )

    playback = make_playback_copy(resolved["wav"], os.path.join(workdir, "playback.wav"))
    job = {
        "id": job_id,
        "wav": resolved["wav"],
        "playback": playback,
        "meta": resolved["meta"],
        "origin": resolved["origin"],
        "analysis": analysis,
        "workdir": workdir,
    }
    with JOBS_LOCK:
        JOBS[job_id] = job

    return {
        "id": job_id,
        "meta": job["meta"],
        "origin": job["origin"],
        "duration": analysis["duration_s"],
        "bpm": analysis["bpm"],
        "bpm_method": analysis["bpm_method"],
        "onsets": analysis["onset_times"],
        "beats": analysis["beat_times"],
        "peak_dbfs": analysis["peak_dbfs"],
        "onset_count": analysis["onset_count"],
    }


def get_job(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        raise ValueError("oturum bulunamadi — sayfayi yenileyip tekrar yukle")
    return job


def chop_job(payload):
    job = get_job(payload.get("id"))
    mode = payload.get("mode", "transient")
    params = {
        "min_len": float(payload.get("min_len", 0.08)),
        "max_len": float(payload["max_len"]) if payload.get("max_len") else None,
        "tail": float(payload.get("tail", 0.0)),
        "bars": int(payload.get("bars", 2)),
        "beats_per_bar": int(payload.get("beats_per_bar", 4)),
        "seconds": float(payload.get("seconds", 2.0)),
    }
    analysis = job["analysis"]
    bpm = payload.get("bpm")
    if bpm:
        analysis = analyze_mod.apply_bpm_override(
            analysis, float(bpm), fetch.parse_timestamp(payload.get("grid_offset") or None)
        )
    regions = chop_mod.run(mode, analysis, params)

    # The manifest must describe how the slices were actually made: keep the
    # analysis the chop really used (bpm override included), not the original
    # detection, and remember the parameters for export.
    job["analysis"] = analysis
    job["last_chop"] = {"mode": mode, **params,
                        "bpm_override": float(bpm) if bpm else None,
                        "grid_offset": payload.get("grid_offset") or None}

    window = payload.get("window")
    if window:
        lo, hi = float(window[0]), float(window[1])
        regions = [r for r in regions if r["end"] > lo and r["start"] < hi]
    return {"mode": mode, "regions": regions, "beats": analysis["beat_times"],
            "bpm": analysis["bpm"]}


def export_job(payload):
    job = get_job(payload.get("id"))
    regions = payload.get("regions") or []
    if not regions:
        raise ValueError("dilim yok")
    mode = payload.get("mode", "manual")
    out_root = os.path.abspath(os.path.expanduser(payload.get("out") or DEFAULT_OUT))

    title = job["meta"].get("title") or "sample"
    slug = payload.get("name") or fetch.slugify(title)
    if job["meta"].get("video_id") and not payload.get("name"):
        slug = f"{slug}_{job['meta']['video_id']}"
    pack_dir = os.path.join(out_root, slug)
    os.makedirs(pack_dir, exist_ok=True)

    audio, sr = analyze_mod.load_stereo(job["wav"])
    if payload.get("include_source", True):
        shutil.copy2(job["wav"], os.path.join(pack_dir, "_source.wav"))

    normalize = payload.get("normalize_dbfs")
    result = write_mod.write_slices(
        audio, sr,
        [{"start": float(r["start"]), "end": float(r["end"])} for r in regions],
        os.path.join(pack_dir, mode), mode,
        fade_ms=float(payload.get("fade", 5.0)),
        normalize_db=(float(normalize) if normalize not in (None, "") else None),
        bit_depth=int(payload.get("bit_depth", 24)),
        max_slices=int(payload.get("max_slices", 500)),
    )

    manifest_path = os.path.join(pack_dir, "manifest.json")
    manifest = {}
    if os.path.exists(manifest_path):
        try:
            with open(manifest_path) as handle:
                manifest = json.load(handle)
        except json.JSONDecodeError:
            manifest = {}
    manifest.update({
        "tool": "subverselab-sampler",
        "version": "0.2.0",
        "interface": "waveform-ui",
        "source": {**job["meta"], "origin": job["origin"]},
        "audio": {"sample_rate": sr, "channels": int(audio.shape[1]),
                  "bit_depth_written": int(payload.get("bit_depth", 24))},
        "analysis": {k: v for k, v in job["analysis"].items()
                     if k not in ("beat_times", "onset_times", "loud_regions")},
        "chop_params": job.get("last_chop", {"mode": mode, "note": "elle cizilen dilimler"}),
        "render": {"fade_ms": float(payload.get("fade", 5.0)),
                   "normalize_dbfs": normalize},
        "data_source": "measured:this_run",
    })
    modes = [m for m in manifest.get("modes", []) if m.get("mode") != mode]
    modes.append(result)
    manifest["modes"] = modes
    write_mod.write_manifest(pack_dir, manifest)

    return {"pack_dir": pack_dir, "written": result["slices_written"],
            "skipped_silent": result["skipped_silent"], "mode": mode}


class Handler(BaseHTTPRequestHandler):
    server_version = "SubverseLabSampler/0.2"

    def log_message(self, fmt, *args):
        sys.stderr.write("  %s\n" % (fmt % args))

    def _send(self, code, body, content_type="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path, content_type=None):
        if not os.path.exists(path):
            return self._send(404, {"error": "bulunamadi"})
        content_type = content_type or mimetypes.guess_type(path)[0] or "application/octet-stream"
        size = os.path.getsize(path)
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Accept-Ranges", "none")
        self.end_headers()
        with open(path, "rb") as handle:
            shutil.copyfileobj(handle, self.wfile)

    def do_GET(self):
        route = urlparse(self.path)
        query = parse_qs(route.query)
        try:
            if route.path in ("/", "/index.html"):
                return self._file(os.path.join(HERE, "index.html"), "text/html; charset=utf-8")
            if route.path == "/api/peaks":
                job = get_job(query.get("id", [""])[0])
                start = float(query.get("start", ["0"])[0])
                end_raw = query.get("end", [""])[0]
                end = float(end_raw) if end_raw else None
                buckets = int(query.get("buckets", ["1200"])[0])
                return self._send(200, peaks_mod.envelope(job["wav"], start, end, buckets))
            if route.path == "/api/audio":
                job = get_job(query.get("id", [""])[0])
                return self._file(job["playback"], "audio/wav")
            if route.path == "/api/defaults":
                return self._send(200, {"out": DEFAULT_OUT, "modes": list(chop_mod.MODES)})
            return self._send(404, {"error": "yok"})
        except ValueError as error:
            return self._send(400, {"error": str(error)})
        except Exception as error:  # noqa: BLE001 - surface it in the UI
            return self._send(500, {"error": f"{type(error).__name__}: {error}"})

    def do_POST(self):
        route = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self._send(413, {"error": "istek cok buyuk"})
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._send(400, {"error": "gecersiz JSON"})

        handlers = {"/api/load": load_job, "/api/chop": chop_job, "/api/export": export_job}
        handler = handlers.get(route.path)
        if not handler:
            return self._send(404, {"error": "yok"})
        try:
            return self._send(200, handler(payload))
        except (ValueError, fetch.FetchError) as error:
            return self._send(400, {"error": str(error)})
        except Exception as error:  # noqa: BLE001
            return self._send(500, {"error": f"{type(error).__name__}: {error}"})


def main():
    port = int(os.environ.get("SAMPLER_PORT", PORT))
    server = ThreadingHTTPServer((HOST, port), Handler)
    print(f"SubverseLab Sampler UI  ->  http://{HOST}:{port}")
    print(f"paketler               ->  {DEFAULT_OUT}")
    print("durdurmak icin Ctrl+C")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nkapatiliyor")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
