"""Command line: chop, watch, status, techniques."""
from __future__ import annotations

from pathlib import Path
import argparse
import json
import sys
import time

from .chopper import DEFAULT_BUDGET, chop_source
from .project import ChopProject
from .techniques import TECHNIQUES

from engine.paths import chop_project_dir
from samplereader.match import rank
from samplereader.profile import load_profile
from samplereader.read import iter_audio, read_file

DEFAULT_PROJECT = Path(chop_project_dir())


def _collect(targets: list[str], limit: int | None) -> list[Path]:
    paths: list[Path] = []
    seen: set[str] = set()
    for target in targets:
        for path in iter_audio(target):
            key = str(path.resolve())
            if key not in seen:
                seen.add(key)
                paths.append(path)
    return paths[:limit] if limit else paths


def _gate_by_profile(paths: list[Path], profile_path: str, any_tempo: bool,
                     top: int | None) -> list[Path]:
    """Keep only what sample-reader says belongs next to our own material."""
    profile = load_profile(profile_path)
    print(f"Profile gore eleniyor: {len(paths)} aday okunuyor...", file=sys.stderr)
    readings = [read_file(p) for p in paths]
    matches = rank(readings, profile, require_tempo_window=not any_tempo)
    kept = [Path(m.path) for m in matches][: top or None]
    print(f"  {len(kept)}/{len(paths)} dosya profile uydu.", file=sys.stderr)
    return kept


def _resolve_techniques(names: list[str] | None) -> list[str]:
    if not names:
        return list(TECHNIQUES.keys())
    unknown = [n for n in names if n not in TECHNIQUES]
    if unknown:
        raise SystemExit(f"Bilinmeyen teknik: {', '.join(unknown)}")
    return names


def _run(args, project: ChopProject, paths: list[Path]) -> int:
    technique_ids = _resolve_techniques(args.techniques)
    stem_dirs = [Path(d) for d in (args.stem_dir or [])]

    total_chops = 0
    for i, path in enumerate(paths, 1):
        print(f"[{i}/{len(paths)}] {path.name}", file=sys.stderr)
        report = chop_source(
            path, project,
            technique_ids=technique_ids,
            budget=args.per_technique,
            stem_dirs=stem_dirs,
            redo=args.redo,
        )
        if report.status == "already":
            print("  zaten islenmis, atlandi.")
            continue
        if report.status == "unreadable":
            print(f"  OKUNAMADI: {report.error}")
            continue
        for technique_id, outcome in report.techniques.items():
            if "chops" in outcome:
                print(f"  {technique_id:<18} {outcome['chops']:>3} chop")
            else:
                print(f"  {technique_id:<18}   -   atlandi: {outcome['skipped']}")
        total_chops += report.chop_count
        print(f"  -> {report.chop_count} dosya yazildi.")
    print(f"\nToplam {total_chops} chop yazildi: {project.root}")
    return 0


def cmd_chop(args) -> int:
    project = ChopProject.open(args.project)
    paths = _collect(args.targets, args.limit)
    if not paths:
        print("Ses dosyasi bulunamadi.", file=sys.stderr)
        return 1
    if args.match:
        paths = _gate_by_profile(paths, args.match, args.any_tempo, args.top)
        if not paths:
            print("Profile uyan dosya yok, hicbir sey parcalanmadi.")
            return 0
    return _run(args, project, paths)


def cmd_watch(args) -> int:
    """Re-scan every --every seconds. Nothing already in the ledger is redone,
    so the loop only costs anything when new material has landed."""
    project = ChopProject.open(args.project)
    print(f"Izleniyor: {', '.join(args.targets)}", file=sys.stderr)
    print(f"Proje: {project.root}   her {args.every} sn'de bir tarama. Ctrl-C ile cik.",
          file=sys.stderr)
    while True:
        paths = _collect(args.targets, args.limit)
        if paths:
            # chop_source hashes and checks the ledger before it loads
            # anything, so re-offering the whole folder every pass is cheap.
            _run(args, project, paths)
        try:
            time.sleep(args.every)
        except KeyboardInterrupt:
            print("\nDurduruldu.", file=sys.stderr)
            return 0


def cmd_status(args) -> int:
    project = ChopProject.open(args.project)
    sources = project.known_sources()
    chops = project.chop_rows()
    print(f"Proje: {project.root}")
    print(f"  kaynak: {len(sources)}   chop: {len(chops)}")
    if not chops:
        return 0

    by_technique: dict[str, int] = {}
    for row in chops:
        by_technique[row["technique"]] = by_technique.get(row["technique"], 0) + 1
    print("\n  teknik            chop")
    for technique_id in TECHNIQUES:
        print(f"  {technique_id:<18}{by_technique.get(technique_id, 0):>4}")

    skips: dict[str, int] = {}
    for row in sources.values():
        for outcome in (row.get("techniques") or {}).values():
            if isinstance(outcome, dict) and "skipped" in outcome:
                skips[outcome["skipped"]] = skips.get(outcome["skipped"], 0) + 1
    if skips:
        print("\n  atlanma nedenleri:")
        for reason, count in sorted(skips.items(), key=lambda kv: -kv[1]):
            print(f"    {count:>4}  {reason}")
    return 0


def cmd_techniques(args) -> int:
    if args.json:
        print(json.dumps(
            [{"id": t.id, "tag": t.tag, "display_name": t.display_name,
              "role": t.role, "needs_grid": t.needs_grid}
             for t in TECHNIQUES.values()], indent=2, ensure_ascii=False))
        return 0
    for technique in TECHNIQUES.values():
        gate = "tempo gerekir" if technique.needs_grid else "temposuz da calisir"
        print(f"{technique.id:<18} {technique.display_name:<18} ({gate})")
        print(f"  {technique.role}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="samplechopper",
        description="sample-reader'in olctugu kaydi Ableton teknikleriyle parcalar.",
    )
    parser.add_argument("--project", default=str(DEFAULT_PROJECT),
                        help="Chop projesi klasoru")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_chop_args(p):
        p.add_argument("targets", nargs="+", help="Dosya veya klasor")
        p.add_argument("--techniques", nargs="+", default=None,
                       help="Sadece bu teknikler (varsayilan: hepsi)")
        p.add_argument("--per-technique", type=int, default=DEFAULT_BUDGET,
                       help="Teknik basina en fazla kac chop")
        p.add_argument("--stem-dir", nargs="+", default=None,
                       help="Ayrilmis stem klasorleri (vocal_chop icin)")
        p.add_argument("--limit", type=int, default=None)
        p.add_argument("--redo", action="store_true",
                       help="Ledger'i yok say, her seyi yeniden parcala")

    p_chop = sub.add_parser("chop", help="Kaynaklari parcala ve projeye yaz")
    add_chop_args(p_chop)
    p_chop.add_argument("--match", default=None,
                        help="sample-reader profili; sadece uyan dosyalar parcalanir")
    p_chop.add_argument("--top", type=int, default=None,
                        help="--match ile: en yakin kac dosya")
    p_chop.add_argument("--any-tempo", action="store_true",
                        help="--match ile: tempo kapisini kapat")
    p_chop.set_defaults(func=cmd_chop)

    p_watch = sub.add_parser("watch", help="Klasoru izle, yeni gelen malzemeyi parcala")
    add_chop_args(p_watch)
    p_watch.add_argument("--every", type=int, default=300, help="Tarama araligi (sn)")
    p_watch.set_defaults(func=cmd_watch, match=None, top=None, any_tempo=False)

    p_status = sub.add_parser("status", help="Projede ne var")
    p_status.set_defaults(func=cmd_status)

    p_tech = sub.add_parser("techniques", help="Teknikleri listele")
    p_tech.add_argument("--json", action="store_true")
    p_tech.set_defaults(func=cmd_techniques)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
