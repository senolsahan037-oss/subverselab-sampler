"""The sampler has to run from this repository alone.

Every command runs in a subprocess whose HOME is an empty folder, so a hidden
dependency on another checkout on the developer's machine shows up here.
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SR = 44100
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not installed")


@pytest.fixture(scope="module")
def recording(tmp_path_factory):
    """Sixteen seconds at 90 BPM: a tone with a noise hit on every beat."""
    n = SR * 16
    t = np.arange(n) / SR
    y = 0.15 * np.sin(2 * np.pi * 220 * t)
    rng = np.random.default_rng(0)
    for beat in range(24):
        start = int(beat * SR * 60 / 90)
        hit = rng.standard_normal(8000) * np.exp(-np.linspace(0, 9, 8000)) * 0.25
        y[start:start + 8000] += hit[: n - start]
    path = tmp_path_factory.mktemp("audio") / "recording.wav"
    sf.write(path, np.clip(y, -1, 1), SR)
    return path


def run(tmp_path, *args):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env.update(HOME=str(home), SAMPLER_PACKS_DIR=str(tmp_path / "packs"),
               SAMPLER_CHOP_PROJECT=str(tmp_path / "chops"))
    done = subprocess.run([sys.executable, *map(str, args)], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout


@pytest.mark.parametrize("command", [
    ("sampler.py",), ("plan.py",), ("bench.py",), ("agent.py",), ("liveproj.py",),
    ("-m", "samplechopper"), ("-m", "samplereader"),
])
def test_every_command_starts(tmp_path, command):
    assert "usage" in run(tmp_path, *command, "--help").lower()


@needs_ffmpeg
def test_cli_slices_a_recording_into_a_pack(tmp_path, recording):
    run(tmp_path, "sampler.py", recording, "--mode", "transient,bars", "--bpm", "90")
    pack = tmp_path / "packs" / "recording"
    manifest = json.loads((pack / "manifest.json").read_text())
    assert [m["mode"] for m in manifest["modes"]] == ["transient", "bars"]
    for mode in manifest["modes"]:
        assert mode["slices_written"] > 0
        for item in mode["slices"]:
            assert (pack / item["file"]).is_file()
    # Two bars at 90 BPM.
    assert sf.info(str(pack / manifest["modes"][1]["slices"][0]["file"])).duration == pytest.approx(16 / 3, abs=0.01)


@needs_ffmpeg
def test_plan_scores_a_recording(tmp_path, recording):
    plan = json.loads(run(tmp_path, "plan.py", recording, "--bpm", "90", "--count", "3", "--json"))
    assert plan["plan"] and all(0 <= row["puan"] <= 100 for row in plan["plan"])


def test_chopper_measures_and_cuts_with_the_bundled_reader(tmp_path, recording):
    run(tmp_path, "-m", "samplechopper", "chop", recording, "--techniques", "one_shot_hit")
    assert list((tmp_path / "chops").rglob("*_hit*.wav"))


@needs_ffmpeg
def test_waveform_ui_loads_chops_and_exports(tmp_path, recording):
    from ui import server as ui

    httpd = ui.ThreadingHTTPServer(("127.0.0.1", 0), ui.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    base = f"http://127.0.0.1:{httpd.server_port}"

    def post(route, body):
        request = urllib.request.Request(base + route, json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
        with opener.open(request, timeout=120) as response:
            return json.load(response)

    try:
        with opener.open(base + "/") as response:
            assert response.status == 200
        job = post("/api/load", {"source": str(recording)})
        with opener.open(f"{base}/api/peaks?id={job['id']}&buckets=100") as response:
            assert len(json.load(response)["max"]) == 100
        regions = post("/api/chop", {"id": job["id"], "mode": "bars", "bpm": 90})["regions"]
        done = post("/api/export", {"id": job["id"], "mode": "bars", "regions": regions,
                                    "out": str(tmp_path / "ui")})
        assert done["written"] == len(regions) > 0
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_default_output_stays_here_unless_told_otherwise(tmp_path, monkeypatch):
    from engine import paths

    monkeypatch.delenv("SAMPLER_PACKS_DIR", raising=False)
    checkout = tmp_path / "a" / "b" / "sampler"
    monkeypatch.setattr(paths, "ROOT", str(checkout))
    assert paths.packs_dir() == str(checkout / "output" / "packs")
    (tmp_path / "a" / "04_Sample_Packs").mkdir(parents=True)
    assert paths.packs_dir() == str(tmp_path / "a" / "04_Sample_Packs")
    monkeypatch.setenv("SAMPLER_PACKS_DIR", str(tmp_path / "mine"))
    assert paths.packs_dir() == str(tmp_path / "mine")
