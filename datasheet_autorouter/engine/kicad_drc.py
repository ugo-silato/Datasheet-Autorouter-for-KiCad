"""
kicad_drc.py - the final check done by KiCad itself.

Runs KiCad's own DRC (kicad-cli pcb drc) on the routed board, with the zones
filled exactly as KiCad fills them, and compares the result with the same
DRC on the board as it was before routing: problems that were already in
the user's board are set aside, only what the router added is reported.

Usage:  python kicad_drc.py ROUTED.kicad_pcb [--baseline ORIGINAL.kicad_pcb] [--kicad-cli PATH]

Exit code: 0 = nothing new and nothing left unconnected, 1 = problems,
2 = kicad-cli not found or failed (the check could not be done).
"""
import argparse
import collections
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)     # no console flashing on Windows


def find_kicad_cli(given=None):
    """Path of kicad-cli: the one given, $KICAD_CLI, the PATH, or the usual
    install folders (the newest KiCad first). None if not found."""
    cands = [given, os.environ.get("KICAD_CLI"), shutil.which("kicad-cli")]
    if os.name == "nt":
        roots = [os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramW6432", ""),
                 os.path.expanduser(r"~\AppData\Local\Programs")]
        found = []
        for r in roots:
            if r:
                found += glob.glob(os.path.join(r, "KiCad", "*", "bin", "kicad-cli.exe"))

        def ver(p):
            """KiCad version from the folder name ('10.0' -> (10, 0)), for sorting."""
            m = re.search(r"KiCad[\\/](\d+)(?:\.(\d+))?", p)
            return (int(m.group(1)), int(m.group(2) or 0)) if m else (0, 0)
        cands += sorted(found, key=ver, reverse=True)
    elif sys.platform == "darwin":
        cands.append("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli")
    else:
        cands += ["/usr/bin/kicad-cli", "/usr/local/bin/kicad-cli"]
    return next((c for c in cands if c and os.path.isfile(c)), None)


def run_drc(cli, board, timeout=600):
    """KiCad DRC of one board, zones refilled first. Returns the JSON report
    (dict) or raises RuntimeError with KiCad's message.

    KiCad takes the net classes and the custom rules from the project file
    and the .kicad_dru with the SAME name as the board, so the board is
    checked as a copy in a temporary folder together with copies of those."""
    board = Path(board)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        copy = tmp / "board.kicad_pcb"
        shutil.copy2(board, copy)
        # project and rules: those of the board itself, else those of the
        # original board (a routed copy 'x_routed.kicad_pcb' belongs to 'x')
        stems = [board.stem, re.sub(r"_routed$", "", board.stem)]
        for ext in (".kicad_pro", ".kicad_dru"):
            for st in stems:
                src = board.with_name(st + ext)
                if src.exists():
                    shutil.copy2(src, tmp / ("board" + ext))
                    break
        out = tmp / "drc.json"
        cmd = [cli, "pcb", "drc", "--format", "json", "--units", "mm", "--severity-error",
               "--refill-zones", "--output", str(out), str(copy)]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
        if not out.exists():
            raise RuntimeError((p.stderr or p.stdout or f"kicad-cli exit code {p.returncode}").strip()[-800:])
        return json.loads(out.read_text(encoding="utf-8"))


def _key(v):
    """What identifies a violation independently of where it is drawn: its
    type and the description of the objects involved (positions and ids of
    new copper change from run to run)."""
    items = tuple(sorted(re.sub(r"\[\d+(\.\d+)?\s*mm\]|\(\d+(\.\d+)? mm\)", "", i.get("description", ""))
                         for i in v.get("items", [])))
    return v.get("type", "?"), items


def compare(after, before=None):
    """New violations (not in 'before'), violations already there, and the
    unconnected items left after routing."""
    old = collections.Counter(_key(v) for v in (before or {}).get("violations", []))
    new, kept = [], 0
    for v in after.get("violations", []):
        k = _key(v)
        if old[k] > 0:
            old[k] -= 1
            kept += 1
        else:
            new.append(v)
    return new, kept, after.get("unconnected_items", [])


def describe(v):
    """One line for a violation: description, then the objects with their place."""
    parts = []
    for it in v.get("items", [])[:2]:
        pos = it.get("pos") or {}
        where = f" @ ({pos.get('x', 0):.2f}, {pos.get('y', 0):.2f})" if pos else ""
        parts.append(it.get("description", "?") + where)
    return f"{v.get('description', v.get('type', '?'))}: " + " / ".join(parts)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board")
    ap.add_argument("--baseline", default=None, help="the board before routing (its problems are set aside)")
    ap.add_argument("--kicad-cli", default=None, help="path of kicad-cli (found automatically if omitted)")
    args = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
    cli = find_kicad_cli(args.kicad_cli)
    if not cli:
        print("KICAD-DRC skipped: kicad-cli not found (it comes with KiCad 8 or later)")
        sys.exit(2)
    print(f"kicad-cli: {cli}")
    try:
        after = run_drc(cli, args.board)
        before = run_drc(cli, args.baseline) if args.baseline else None
    except Exception as err:
        print(f"KICAD-DRC failed: {err}")
        sys.exit(2)
    new, kept, unconnected = compare(after, before)
    print(f"KiCad {after.get('kicad_version', '?')}, zones refilled")
    print(f"KICAD-NEW {len(new)}")
    by_type = collections.Counter(v.get("type", "?") for v in new)
    for t, n in by_type.most_common():
        print(f"   {t}: {n}")
    for v in new[:30]:
        print(f"   - {describe(v)}")
    print(f"KICAD-UNCONNECTED {len(unconnected)}")
    for v in unconnected[:30]:
        print(f"   - {describe(v)}")
    print(f"KICAD-EXISTING {kept} (already in the board before routing, not counted)")
    sys.exit(0 if not new and not unconnected else 1)


if __name__ == "__main__":
    main()
