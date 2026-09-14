#!/usr/bin/env python3
"""SubverseLab Sampler — chop plani.

Bir kaydi uc modda degerlendirir (warp dongu / one-shot / drum sampler),
adaylari puanlar ve verilen yuzdelere gore dagitip satir satir sunar:

    ESER | KESILEN ORNEK | YAPILAN ISLEM | ALINMAK ISTENEN SONUC | PUAN

    python3 plan.py kayit.wav --bpm 103 --mix warp=60,oneshot=25,drum=15 --count 20
    python3 plan.py "https://youtu.be/..." --count 12 --write
"""

import argparse
import datetime as dt
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from engine import analyze as analyze_mod
from engine import fetch
from engine import score as score_mod
from engine import write as write_mod

DEFAULT_OUT = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "04_Sample_Packs")
)

WEIGHTS = {
    "warp":    {"_level": 1.0, "_flat": 1.5, "_harm": 1.5, "_grid": 1.0},
    "oneshot": {"_attack": 1.5, "_isolation": 1.0, "_decay": 1.0, "_level": 1.0},
}


def parse_mix(text):
    mix = {}
    for part in text.split(","):
        if "=" not in part:
            raise SystemExit(f"--mix bicimi 'warp=60,oneshot=25,drum=15': {part}")
        key, val = part.split("=", 1)
        key = key.strip().lower()
        if key == "drum":
            raise SystemExit("drum modu kaldirildi: sampler davul yazmaz.")
        if key not in ("warp", "oneshot"):
            raise SystemExit(f"bilinmeyen mod: {key} (warp | oneshot)")
        mix[key] = float(val)
    total = sum(mix.values())
    if total <= 0:
        raise SystemExit("--mix toplami sifir olamaz")
    return {k: v / total for k, v in mix.items()}


def allocate(mix, count):
    """Yuzdeleri tam sayiya cevirir, kalani en buyuk paydan verir."""
    raw = {k: v * count for k, v in mix.items()}
    out = {k: int(v) for k, v in raw.items()}
    while sum(out.values()) < count:
        k = max(raw, key=lambda k: raw[k] - out[k])
        out[k] += 1
    return out


def timecode(seconds):
    m = int(seconds // 60)
    return f"{m}:{seconds - m * 60:05.2f}"


def build(analysis, y, sr, bars, beats_per_bar, bpm, need):
    rows = {}
    if need.get("warp"):
        cands = score_mod.warp_candidates(y, sr, analysis["beat_times"], bars, beats_per_bar)
        rows["warp"] = score_mod.rank(cands, WEIGHTS["warp"])[:need["warp"]]
    if need.get("oneshot"):
        shots = score_mod.oneshot_candidates(y, sr, analysis["onset_times"])
        rows["oneshot"] = score_mod.rank(shots, WEIGHTS["oneshot"])[:need["oneshot"]]
    return rows


def describe(mode, item, bpm, bars):
    """YAPILAN ISLEM ve ALINMAK ISTENEN SONUC."""
    length = item["end"] - item["start"]
    if mode == "warp":
        return (f"{bpm:.0f} BPM'e warp, {bars} bar",
                f"parcayi bastan sona tasiyacak dongu")
    return (f"transientten kes, {length * 1000:.0f} ms, fade 5 ms",
            "temiz tek atis — loop disi katman")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="plan", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", help="YouTube URL veya yerel dosya")
    ap.add_argument("--mix", default="warp=75,oneshot=25",
                    help="modlarin yuzde dagilimi [warp=75,oneshot=25]")
    ap.add_argument("--count", type=int, default=20, help="toplam oneri sayisi [20]")
    ap.add_argument("--bpm", type=float, default=None, help="tempoyu elle ver")
    ap.add_argument("--grid-offset", default=None, help="--bpm gridinin baslangici")
    ap.add_argument("--bars", type=int, default=2, help="warp dongusu bar sayisi [2]")
    ap.add_argument("--beats-per-bar", type=int, default=4)
    ap.add_argument("--from", dest="start", default=None, metavar="TS")
    ap.add_argument("--to", dest="end", default=None, metavar="TS")
    ap.add_argument("--write", action="store_true", help="onerileri WAV olarak da yaz")
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--name", default=None)
    ap.add_argument("--json", dest="as_json", action="store_true", help="tabloyu degil JSON bas")
    args = ap.parse_args(argv)

    mix = parse_mix(args.mix)
    need = allocate(mix, args.count)
    workdir = tempfile.mkdtemp(prefix="plan_")
    try:
        resolved = fetch.resolve(args.source, workdir,
                                 start=fetch.parse_timestamp(args.start),
                                 end=fetch.parse_timestamp(args.end), quiet=True)
        meta = resolved["meta"]
        title = meta.get("title") or os.path.basename(args.source)
        analysis = analyze_mod.analyze(resolved["wav"])
        if args.bpm:
            analysis = analyze_mod.apply_bpm_override(
                analysis, args.bpm, fetch.parse_timestamp(args.grid_offset))
        bpm = analysis["bpm"]

        y, sr = analyze_mod.load_mono(resolved["wav"])
        rows = build(analysis, y, sr, args.bars, args.beats_per_bar, bpm, need)

        plan = []
        for mode in ("warp", "oneshot"):
            for item in rows.get(mode, []):
                op, goal = describe(mode, item, bpm, args.bars)
                plan.append({
                    "eser": title, "mod": mode,
                    "baslangic_s": round(item["start"], 3),
                    "bitis_s": round(item["end"], 3),
                    "uzunluk_s": round(item["end"] - item["start"], 3),
                    "islem": op, "hedef": goal,
                    "puan": item["score"], "bilesenler": item["components"],
                })

        if args.as_json:
            print(json.dumps({"eser": title, "bpm": bpm, "mix": mix,
                              "istenen": need, "plan": plan},
                             indent=2, ensure_ascii=False))
            return 0

        print(f"\nESER: {title}")
        print(f"tempo {bpm:.1f} BPM{' (elle)' if args.bpm else ' (tespit)'} · "
              f"sure {analysis['duration_s']:.1f} sn · "
              f"dagilim " + " ".join(f"{k}%{100*v:.0f}→{need[k]}" for k, v in mix.items()))
        print()
        head = f"{'#':>3} {'MOD':<8} {'KESİLEN ÖRNEK':<20} {'YAPILAN İŞLEM':<38} {'ALINMAK İSTENEN SONUÇ':<40} {'PUAN':>5}"
        print(head); print("-" * len(head))
        for i, row in enumerate(plan, 1):
            span = f"{timecode(row['baslangic_s'])}–{timecode(row['bitis_s'])}"
            print(f"{i:>3} {row['mod']:<8} {span:<20} {row['islem'][:37]:<38} "
                  f"{row['hedef'][:39]:<40} {row['puan']:>5.1f}")
        for mode in ("warp", "oneshot"):
            got = len(rows.get(mode, []))
            if got < need.get(mode, 0):
                print(f"\n  not: {mode} icin {need[mode]} istendi, {got} aday olcum "
                      f"esigini gecti — eksik kalan tahmin edilmedi.")

        if args.write:
            audio, wsr = analyze_mod.load_stereo(resolved["wav"])
            slug = args.name or fetch.slugify(title)
            pack = os.path.join(os.path.abspath(os.path.expanduser(args.out)), slug)
            for mode in ("warp", "oneshot"):
                regions = [{"start": r["baslangic_s"], "end": r["bitis_s"]}
                           for r in plan if r["mod"] == mode]
                if regions:
                    write_mod.write_slices(audio, wsr, regions,
                                           os.path.join(pack, mode), mode,
                                           fade_ms=5.0, bit_depth=24, max_slices=200)
            with open(os.path.join(pack, "plan.json"), "w") as fh:
                json.dump({"tool": "subverselab-sampler/plan", "version": "0.3.0",
                           "created_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                           "eser": title, "source": {**meta, "origin": resolved["origin"]},
                           "bpm": bpm, "bpm_method": analysis["bpm_method"],
                           "mix": mix, "istenen": need, "plan": plan,
                           "data_source": "measured:this_run"}, fh,
                          indent=2, ensure_ascii=False)
            print(f"\nyazildi → {pack}")
        return 0
    except fetch.FetchError as err:
        print(f"hata: {err}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
