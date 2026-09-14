#!/usr/bin/env python3
"""SubverseLab YouTube Sampler — CLI.

Bir YouTube linkini (ya da yerel bir ses/video dosyasini) alir, sesi indirir,
tempo/transient analizini yapar ve secilen chop moduna gore WAV dilimler yazar.

    python3 sampler.py "https://youtu.be/..." --mode transient
    python3 sampler.py kayit.wav --mode bars --bars 4 --normalize
    python3 sampler.py "https://youtu.be/..." --from 1:12 --to 1:44 --mode all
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
from engine import chop as chop_mod
from engine import compat
from engine import fetch
from engine import write as write_mod

DEFAULT_OUT = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "04_Sample_Packs")
)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="sampler",
        description="YouTube linkinden veya yerel dosyadan sample paketi uretir.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("source", help="YouTube URL veya yerel ses/video dosyasi")
    parser.add_argument("--mode", default="transient",
                        help="transient | bars | fixed | silence | all "
                             "(virgulle birden fazla: transient,bars)")
    parser.add_argument("--out", default=DEFAULT_OUT, help=f"paket klasoru (varsayilan: {DEFAULT_OUT})")
    parser.add_argument("--name", default=None, help="paket klasor adi (varsayilan: video basligi)")

    parser.add_argument("--from", dest="start", default=None, metavar="TS",
                        help="baslangic: 83 | 1:23 | 1:23.5 | 01:02:03")
    parser.add_argument("--to", dest="end", default=None, metavar="TS", help="bitis")

    parser.add_argument("--min-len", type=float, default=0.08,
                        help="en kisa dilim, saniye (transient/silence) [0.08]")
    parser.add_argument("--max-len", type=float, default=None,
                        help="en uzun dilim, saniye (transient) [sinirsiz]")
    parser.add_argument("--tail", type=float, default=0.0,
                        help="dilim sonuna eklenecek kuyruk, saniye [0.0]")
    parser.add_argument("--bars", type=int, default=2, help="bars modunda dilim basina bar [2]")
    parser.add_argument("--beats-per-bar", type=int, default=4, help="olcu [4]")
    parser.add_argument("--seconds", type=float, default=2.0, help="fixed modunda dilim suresi [2.0]")
    parser.add_argument("--top-db", type=float, default=30.0,
                        help="silence modunda sessizlik esigi, dB [30] "
                             "(dusuk = daha az/uzun dilim)")
    parser.add_argument("--exclude", default=None, metavar="A:B,C:D",
                        help="'leftover' modu icin loop'a ayirdigin araliklar "
                             "(orn. 1:49:1:56,2:10:2:18 yerine 109:117,112:120 saniye)")
    parser.add_argument("--vocal-ref", default=None, metavar="WAV",
                        help="ayrilmis vokal stem'i; 'gaps' modu vokalin sustugu "
                             "araliklari dilim yapar (intro + cevap boslukları)")
    parser.add_argument("--bpm", type=float, default=None,
                        help="tempoyu elle ver; bars modu tespit yerine bu gridi kullanir")
    parser.add_argument("--grid-offset", default=None, metavar="TS",
                        help="--bpm gridinin baslangici [ilk transient]")

    parser.add_argument("--fade", type=float, default=5.0, help="dilim basi/sonu fade, ms [5]")
    parser.add_argument("--normalize", nargs="?", type=float, const=-1.0, default=None,
                        metavar="DBFS", help="tepe normalize et (varsayilan hedef -1.0 dBFS)")
    parser.add_argument("--bit-depth", type=int, choices=(16, 24, 32), default=24, help="[24]")
    parser.add_argument("--max-slices", type=int, default=200, help="mod basina dilim ust siniri [200]")

    parser.add_argument("--analyze-only", action="store_true",
                        help="hicbir sey yazma, sadece analizi goster")
    parser.add_argument("--no-source", action="store_true",
                        help="_source.wav dosyasini pakete kopyalama")
    parser.add_argument("--quiet", action="store_true")
    return parser


def resolve_modes(value):
    if value.strip().lower() == "all":
        return list(chop_mod.MODES)
    modes = [m.strip().lower() for m in value.split(",") if m.strip()]
    unknown = [m for m in modes if m not in chop_mod.MODES]
    if unknown:
        raise SystemExit(f"bilinmeyen mod: {', '.join(unknown)} "
                         f"(gecerli: {', '.join(chop_mod.MODES)}, all)")
    return modes


def log(quiet, message):
    if not quiet:
        print(message, flush=True)


def main(argv=None):
    args = build_parser().parse_args(argv)
    modes = resolve_modes(args.mode)
    start = fetch.parse_timestamp(args.start)
    end = fetch.parse_timestamp(args.end)
    if start is not None and end is not None and end <= start:
        raise SystemExit("--to, --from degerinden buyuk olmali.")

    workdir = tempfile.mkdtemp(prefix="sampler_")
    try:
        log(args.quiet, f"[1/4] kaynak aliniyor: {args.source}")
        resolved = fetch.resolve(args.source, workdir, start=start, end=end, quiet=args.quiet)
        meta = resolved["meta"]
        title = meta.get("title") or "sample"
        log(args.quiet, f"      {title}")

        log(args.quiet, "[2/4] analiz")
        analysis = analyze_mod.analyze(resolved["wav"], top_db=args.top_db)
        if args.vocal_ref:
            ref = os.path.abspath(os.path.expanduser(args.vocal_ref))
            if not os.path.exists(ref):
                raise SystemExit(f"vokal stem'i bulunamadi: {ref}")
            analysis["vocal_free_regions"] = analyze_mod.vocal_free_regions(
                resolved["wav"], ref, min_len=args.min_len)
            log(args.quiet, f"      {len(analysis['vocal_free_regions'])} vokalsiz aralik")
        if args.bpm:
            analysis = analyze_mod.apply_bpm_override(
                analysis, args.bpm, fetch.parse_timestamp(args.grid_offset)
            )
        log(args.quiet, f"      sure {analysis['duration_s']:.2f}s | "
                        f"bpm ~{analysis['bpm']:.1f} | "
                        f"{analysis['onset_count']} transient | "
                        f"tepe {analysis['peak_dbfs']:.1f} dBFS")

        if args.analyze_only:
            report = dict(analysis)
            for key in ("beat_times", "onset_times", "loud_regions"):
                report[key] = f"<{len(analysis[key])} deger>"
            print(json.dumps({"source": meta, "analysis": report}, indent=2, ensure_ascii=False))
            return 0

        exclude = []
        if args.exclude:
            for chunk in args.exclude.split(","):
                if ":" not in chunk:
                    raise SystemExit(f"--exclude bicimi 'baslangic:bitis': {chunk}")
                a, b = chunk.rsplit(":", 1)
                exclude.append((fetch.parse_timestamp(a), fetch.parse_timestamp(b)))
            log(args.quiet, f"      {len(exclude)} aralik loop'a ayrildi, disi kesilecek")

        slug = args.name or fetch.slugify(title)
        if meta.get("video_id") and not args.name:
            slug = f"{slug}_{meta['video_id']}"
        pack_dir = os.path.join(os.path.abspath(os.path.expanduser(args.out)), slug)
        os.makedirs(pack_dir, exist_ok=True)

        audio, sr = analyze_mod.load_stereo(resolved["wav"])
        if not args.no_source:
            shutil.copy2(resolved["wav"], os.path.join(pack_dir, "_source.wav"))

        params = {
            "min_len": args.min_len, "max_len": args.max_len, "tail": args.tail,
            "bars": args.bars, "beats_per_bar": args.beats_per_bar, "seconds": args.seconds,
            "top_db": args.top_db, "bpm_override": args.bpm,
            "exclude": exclude,
        }

        log(args.quiet, f"[3/4] dilimleniyor: {', '.join(modes)}")
        results, total = [], 0
        for mode in modes:
            regions = chop_mod.run(mode, analysis, params)
            result = write_mod.write_slices(
                audio, sr, regions, os.path.join(pack_dir, mode), mode,
                fade_ms=args.fade, normalize_db=args.normalize,
                bit_depth=args.bit_depth, max_slices=args.max_slices,
            )
            results.append(result)
            total += result["slices_written"]
            note = ""
            if result["regions_found"] == 0:
                note = "  (bu modda bolge bulunamadi)"
            elif result["truncated_at_max_slices"]:
                note = f"  (--max-slices {args.max_slices} ile kesildi)"
            log(args.quiet, f"      {mode:<9} {result['slices_written']:>4} dilim{note}")

        manifest = {
            "tool": "subverselab-sampler",
            "version": "0.1.0",
            "created_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "source": {**meta, "origin": resolved["origin"]},
            "audio": {"sample_rate": sr, "channels": int(audio.shape[1]),
                      "bit_depth_written": args.bit_depth},
            "analysis": {k: v for k, v in analysis.items()
                         if k not in ("beat_times", "onset_times", "loud_regions")},
            "chop_params": params,
            "render": {"fade_ms": args.fade, "normalize_dbfs": args.normalize,
                       "max_slices": args.max_slices},
            "modes": results,
            "env": {"shims": compat.SHIMS_APPLIED},
            "data_source": "measured:this_run",
        }
        write_mod.write_manifest(pack_dir, manifest)

        log(args.quiet, f"[4/4] {total} dilim yazildi")
        log(args.quiet, f"      {pack_dir}")
        return 0
    except fetch.FetchError as error:
        print(f"hata: {error}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
