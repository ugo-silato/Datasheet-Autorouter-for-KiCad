#!/usr/bin/env python3
"""
autoroute.py - the whole chain with one command.

    datasheets -> constraints -> placement check -> rules -> routing -> verification

Usage examples:
    python autoroute.py board.kicad_pcb
    python autoroute.py board.kicad_pcb --datasheet U2=LC76G.pdf,LC76G_design_guide.pdf
    python autoroute.py board.kicad_pcb --constraints IC1=my_part.json --no-datasheets

What it does, step by step:
  1. CONSTRAINTS  For every component it finds the layout constraints:
                    a. a JSON given with --constraints REF=file.json
                    b. a datasheet given with --datasheet REF=file.pdf (read
                       with Claude: Claude Code, an API key, or by hand in chat)
                    c. the library: constraint files already made, matched to
                       the component value written on the board (e.g. the value
                       "ADA4817-1ACPZ-R7" matches library/ADA4817.json)
                  A component with no constraints is routed with the general
                  rules only. Nothing here is mandatory: with no AI at all the
                  router still routes the whole board.
  2. PLACEMENT    Checks the placement against the constraints (warnings only).
  3. RULES        Writes the KiCad custom rules (.kicad_dru) for all components.
  4. ROUTING      Routes a COPY of the board (<board>_routed.kicad_pcb). The
                  original file is never modified; tracks already on the board
                  are kept exactly as they are.
  5. VERIFICATION Independent check of the result, compared with the original.
  6. REPORT       One HTML page with everything: <board>_autoroute_report.html

Every step is one of the standalone scripts of this folder, started as a
separate process, so each of them can still be used on its own.
"""
import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from check_placement import load_board

HERE = Path(__file__).resolve().parent
LIBRARY = HERE / "library"       # constraint files shipped with the tool
CACHE = HERE / "cache"           # constraint files extracted on this computer


def run(script, *args):
    """Run one of the scripts of this folder with the same Python.
    Returns (exit code, text printed, seconds)."""
    t0 = time.time()
    if os.environ.get("PROFILE_ROUTER") and script == "route_board.py":
        args = ("-m", "cProfile", "-o", os.environ["PROFILE_ROUTER"], str(HERE / script)) + tuple(args)
        proc = subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
        return proc.returncode, (proc.stdout + proc.stderr).strip(), time.time() - t0
    proc = subprocess.run([sys.executable, str(HERE / script), *map(str, args)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    return proc.returncode, (proc.stdout + proc.stderr).strip(), time.time() - t0


def library_files():
    """Constraint files available without any AI: {NAME (upper case): path}.
    Files extracted on this computer (cache) win over the shipped library."""
    out = {}
    for folder in (LIBRARY, CACHE):
        if folder.is_dir():
            for f in sorted(folder.glob("*.json")):
                out[f.stem.upper()] = f
    return out


def match_library(value, lib):
    """Library entry for a component value: the longest library name contained
    in the value ('ADA4817-1ACPZ-R7' contains 'ADA4817'). None if no match."""
    v = re.sub(r"[^A-Z0-9]", "", value.upper())
    hits = [n for n in lib if len(n) >= 4 and re.sub(r"[^A-Z0-9]", "", n) in v]
    return lib[max(hits, key=len)] if hits else None


def pairs(items, what):
    """Parse repeated REF=VALUE command-line options into a dict."""
    out = {}
    for item in items:
        if "=" not in item:
            sys.exit(f"--{what} expects REF=FILE, got: {item}")
        ref, val = item.split("=", 1)
        out[ref.strip()] = val.strip()
    return out


def find_claude():
    """True if the Claude Code command is installed on this computer."""
    return shutil.which("claude") is not None


def step_constraints(args, fps):
    """Step 1. Returns ({ref: json path}, rows for the report, notes)."""
    given = pairs(args.constraints, "constraints")
    sheets = pairs(args.datasheet, "datasheet")
    lib = library_files()
    found, rows, notes = {}, [], []
    for ref, path in given.items():
        if ref not in fps:
            sys.exit(f"{ref} is not on the board")
        if not Path(path).exists():
            sys.exit(f"File not found: {path}")
        found[ref] = Path(path)
        rows.append((ref, fps[ref].value, "file given", Path(path).name))
    for ref, pdfs in sheets.items():
        if ref not in fps:
            sys.exit(f"{ref} is not on the board")
        if ref in found:
            continue
        if args.no_datasheets:
            notes.append(f"{ref}: datasheet ignored (--no-datasheets)")
            continue
        backend = args.backend or ("claude-code" if find_claude() else None)
        if backend is None:
            notes.append(f"{ref}: datasheet NOT read - Claude Code is not installed and no --backend was "
                         f"chosen (api = API key, manual = by hand in chat). Routed with general rules.")
            continue
        # the component name used for the cache: the value on the board, cleaned up
        name = re.sub(r"[^A-Za-z0-9_-]", "", fps[ref].value) or ref
        code, text, sec = run("extract_constraints.py", name, *pdfs.split(","), "--backend", backend)
        out = CACHE / f"{name}.json"
        if code == 0 and out.exists():
            found[ref] = out
            rows.append((ref, fps[ref].value, f"datasheet read ({backend}, {sec:.0f} s)", out.name))
        else:
            notes.append(f"{ref}: extraction failed - {text.splitlines()[-1] if text else 'no output'}")
    # everything else: look in the library by the value written on the board
    for ref, f in sorted(fps.items()):
        if ref in found or len(f.pads) < 3:
            continue
        hit = match_library(f.value, lib)
        if hit:
            found[ref] = hit
            rows.append((ref, f.value, "library", hit.name))
    # ICs left without constraints: listed, so the user knows where to look
    bare = [f"{r} ({f.value})" for r, f in sorted(fps.items())
            if r not in found and len(f.pads) >= 5 and re.match(r"(U|IC)\d", r)]
    return found, rows, notes, bare


def count_lines(text, words):
    """How many output lines start with each of the given words."""
    return {w: sum(1 for ln in text.splitlines() if ln.startswith(w)) for w in words}


def merge_rules(files, out):
    """Join the per-component .kicad_dru files into one (a single version line)."""
    body = ["(version 1)"]
    for f in files:
        txt = Path(f).read_text(encoding="utf-8")
        body.append(re.sub(r"^\(version \d+\)\s*", "", txt).strip())
    Path(out).write_text("\n\n".join(body) + "\n", encoding="utf-8")


def section(title, state, summary, text, color):
    """One collapsible block of the HTML report."""
    return (f'<details><summary><span class="tag" style="background:{color}">{html.escape(state)}</span> '
            f'<b>{html.escape(title)}</b> &mdash; {html.escape(summary)}</summary>'
            f'<pre>{html.escape(text) or "(nothing printed)"}</pre></details>')


def main():
    ap = argparse.ArgumentParser(description="Datasheet-aware autorouter: the whole chain with one command")
    ap.add_argument("board", help=".kicad_pcb (never modified: the result is a copy)")
    ap.add_argument("--datasheet", action="append", default=[], metavar="REF=FILE.pdf[,FILE2.pdf]",
                    help="datasheet(s) of a component, read with Claude (repeatable)")
    ap.add_argument("--constraints", action="append", default=[], metavar="REF=FILE.json",
                    help="ready constraints file of a component (repeatable)")
    ap.add_argument("--backend", choices=["claude-code", "api", "manual"], default=None,
                    help="how to read datasheets (default: Claude Code if installed)")
    ap.add_argument("--layer-use", action="append", default=[], metavar="LAYER=power|signal|any",
                    help="what a copper layer is for (power, signal, any, ground), "
                         "e.g. --layer-use B.Cu=power --layer-use F.Cu=signal")
    ap.add_argument("--priority", choices=["signal_first", "power_first"], default=None,
                    help="which nets get the best paths")
    ap.add_argument("--pair", action="append", default=[], metavar="POS,NEG",
                    help="differential pair routed as two coupled tracks (repeatable)")
    ap.add_argument("--zone", action="append", default=[], metavar="LAYER=NET",
                    help="make a supply net a copper zone on a layer (repeatable)")
    ap.add_argument("--current", action="append", default=[], metavar="NET=AMPS",
                    help="current of a supply net: tracks made wide enough (IPC-2221; repeatable)")
    ap.add_argument("--diff-pairs", action="store_true",
                    help="route as coupled pairs all the nets named like a pair (X+ / X-, X_P / X_N)")
    ap.add_argument("--critical", action="append", default=[], metavar="NET",
                    help="net to make as short as possible (repeatable)")
    ap.add_argument("--critical-class", action="append", default=[], metavar="CLASS",
                    help="every net of this KiCad net class is critical (repeatable)")
    ap.add_argument("--no-datasheet-critical", action="store_true",
                    help="do not add the datasheet 'short' nets to the critical ones (given with --critical)")
    ap.add_argument("--list-datasheet-critical", default=None, metavar="FILE",
                    help="only find the constraints and write the datasheet 'short' nets to FILE, then stop")
    ap.add_argument("--pair-impedance", type=float, default=0.0, metavar="OHM",
                    help="differential impedance of the pairs (width and gap from the stack-up)")
    ap.add_argument("--only", action="append", default=[], metavar="NET",
                    help="route only these nets (repeatable)")
    ap.add_argument("--user-areas", default=None, metavar="LAYER",
                    help="User layer whose shapes guide the router (no route / nopour / corridor)")
    ap.add_argument("--layer-cost", action="append", default=[], metavar="LAYER=X",
                    help="price of a layer for the router, 1 = normal")
    ap.add_argument("--stitch", type=float, default=0.0, metavar="MM",
                    help="stitching vias on a square grid of MM mm between the ground planes (0 = none)")
    ap.add_argument("--edge-fence", type=float, default=0.0, metavar="MM",
                    help="ground vias along the board edge, one every MM (0 = none)")
    ap.add_argument("--edge-inset", type=float, default=1.0, metavar="MM",
                    help="distance of the edge via fence from the edge (default 1 mm)")
    ap.add_argument("--return-vias", action="store_true",
                    help="a ground via next to every signal via (return current)")
    ap.add_argument("--thermal-vias", action="store_true",
                    help="vias inside the exposed pads of the ICs")
    ap.add_argument("--pair-gnd-vias", type=float, default=0.0, metavar="MM",
                    help="ground vias on both sides of the coupled pairs, one every MM (0 = none)")
    ap.add_argument("--optimize", type=int, default=0, metavar="N",
                    help="after routing, route every net again up to N rounds (0 = no)")
    ap.add_argument("--optimize-time", type=float, default=60.0, metavar="S",
                    help="time limit of the optimization in seconds")
    ap.add_argument("--xtalk-len", type=float, default=None, metavar="MM",
                    help="3W rule: move apart signals side by side for at least MM (default 5, 0 = off)")
    ap.add_argument("--passes", type=int, default=None, help="how many passes over the open nets")
    ap.add_argument("--events", default=None, metavar="FILE",
                    help="append progress events (JSON lines) to this file (live preview of the plugin)")
    ap.add_argument("--stop-file", default=None, metavar="FILE",
                    help="the router stops cleanly as soon as this file exists")
    ap.add_argument("--copper-json", default=None, metavar="FILE",
                    help="also write the new copper as JSON (used by the KiCad plugin)")
    ap.add_argument("--kicad-cli", default=None, metavar="PATH",
                    help="kicad-cli for the final check with KiCad's own DRC (found automatically if omitted)")
    ap.add_argument("--no-kicad-drc", action="store_true", help="skip the final check with KiCad's DRC")
    ap.add_argument("--no-datasheets", action="store_true", help="do not read any datasheet")
    ap.add_argument("--no-library", action="store_true", help="do not use the constraints library")
    args = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Windows console
    except AttributeError:
        pass

    board = Path(args.board)
    if not board.exists():
        sys.exit(f"File not found: {board}")
    stem = board.with_suffix("")
    fps, _ = load_board(str(board))
    blocks, t_start = [], time.time()

    def tell(obj):
        """One progress event for a listener (the plugin window), if asked for."""
        if args.events:
            with open(args.events, "a", encoding="utf-8") as ev:
                ev.write(json.dumps(obj) + "\n")
    GREEN, AMBER, RED, GREY = "#2e7d32", "#b26a00", "#c62828", "#607d8b"

    # ---- 1. constraints ---------------------------------------------------
    print("1/5  Constraints ...")
    tell({"t": "step", "n": 1, "name": "Constraints"})
    if args.no_library:
        global LIBRARY, CACHE
        LIBRARY = CACHE = Path("/nonexistent")
    found, rows, notes, bare = step_constraints(args, fps)
    txt = "\n".join(f"{r:8} {v:28} {how:34} {f}" for r, v, how, f in rows)
    txt += ("\n\n" + "\n".join(notes)) if notes else ""
    txt += ("\n\nICs routed with the general rules only (no constraints found):\n  " + ", ".join(bare)) if bare else ""
    blocks.append(section("1. Constraints", "OK" if found else "NONE",
                          f"{len(found)} components with datasheet constraints, {len(bare)} ICs without",
                          txt, GREEN if found else GREY))
    for n in notes:
        print("     NOTE", n)
    print(f"     {len(found)} components with constraints" + (f", {len(bare)} ICs without" if bare else ""))

    if args.list_datasheet_critical:
        # list mode for the plugin window: the router reads the constraints,
        # writes the 'short' nets and stops (no placement check, no routing)
        cmd = [board]
        for ref, f in sorted(found.items()):
            cmd += [f"--constraints={ref}={f}"]
        code, text, _ = run("route_board.py", *cmd, f"--list-datasheet-critical={args.list_datasheet_critical}")
        print(text)
        sys.exit(code)

    # ---- 2. placement -----------------------------------------------------
    print("2/5  Placement check ...")
    tell({"t": "step", "n": 2, "name": "Placement check"})
    out, tot = [], {"FAIL": 0, "WARN": 0, "OK": 0}
    for ref, f in sorted(found.items()):
        code, text, _ = run("check_placement.py", board, f, "--ref", ref)
        c = count_lines(text, tot)
        for k in tot:
            tot[k] += c[k]
        out.append(f"===== {ref} ({fps[ref].value}) =====\n{text}")
    state = "FAIL" if tot["FAIL"] else "WARN" if tot["WARN"] else "OK" if found else "SKIPPED"
    blocks.append(section("2. Placement check", state,
                          f"{tot['OK']} ok, {tot['WARN']} warnings, {tot['FAIL']} failed "
                          f"(one report per component: <board>_<ref>_placement_report.html)",
                          "\n\n".join(out), RED if tot["FAIL"] else AMBER if tot["WARN"] else GREEN if found else GREY))
    print(f"     {tot['OK']} ok, {tot['WARN']} warnings, {tot['FAIL']} failed")

    # ---- 3. rules ---------------------------------------------------------
    print("3/5  Rules ...")
    tell({"t": "step", "n": 3, "name": "Rules"})
    out, files = [], []
    for ref, f in sorted(found.items()):
        code, text, _ = run("generate_rules.py", board, f, "--ref", ref)
        dru = Path(f"{stem}_{ref}.kicad_dru")
        if code == 0 and dru.exists():
            files.append(dru)
        out.append(f"===== {ref} =====\n{text}")
    rules = None
    if files:
        rules = Path(f"{stem}_autoroute.kicad_dru")
        merge_rules(files, rules)
    blocks.append(section("3. Rules", "OK" if rules else "SKIPPED",
                          f"{len(files)} components -> {rules.name if rules else 'no rule file'}",
                          "\n\n".join(out), GREEN if rules else GREY))
    print(f"     {rules.name if rules else 'no rules (no constraints)'}")

    # ---- 4. routing -------------------------------------------------------
    print("4/5  Routing ...")
    tell({"t": "step", "n": 4, "name": "Routing"})
    cmd = [board] + ([rules] if rules else [])
    for ref, f in sorted(found.items()):
        cmd += [f"--constraints={ref}={f}"]
    for item in args.layer_use:
        cmd += [f"--layer-use={item}"]
    if args.priority:
        cmd += ["--priority", args.priority]
    if args.passes:
        cmd += ["--passes", args.passes]
    for pr in args.pair:
        cmd += [f"--pair={pr}"]
    for z in args.zone:
        cmd += [f"--zone={z}"]
    for c in args.current:
        cmd += [f"--current={c}"]
    if args.diff_pairs:
        cmd += ["--diff-pairs"]
    for n in args.critical:
        cmd += [f"--critical={n}"]
    if args.no_datasheet_critical:
        cmd += ["--no-datasheet-critical"]
    if args.stitch and args.stitch > 0:
        cmd += [f"--stitch={args.stitch}"]
    if args.edge_fence and args.edge_fence > 0:           # via fence along the board edge
        cmd += [f"--edge-fence={args.edge_fence}", f"--edge-inset={args.edge_inset}"]
    if args.return_vias:                                  # ground via beside each signal via
        cmd += ["--return-vias"]
    if args.thermal_vias:                                 # vias in the exposed pads
        cmd += ["--thermal-vias"]
    if args.pair_gnd_vias and args.pair_gnd_vias > 0:     # ground vias along the pairs
        cmd += [f"--pair-gnd-vias={args.pair_gnd_vias}"]
    if args.optimize and args.optimize > 0:               # route the nets again, keep the better ones
        cmd += [f"--optimize={args.optimize}", f"--optimize-time={args.optimize_time}"]
    if args.xtalk_len is not None:                        # 3W rule threshold
        cmd += [f"--xtalk-len={args.xtalk_len}"]
    if args.user_areas:
        cmd += [f"--user-areas={args.user_areas}"]
    if args.pair_impedance:
        cmd += [f"--pair-impedance={args.pair_impedance}"]
    for n in args.only:
        cmd += [f"--only={n}"]
    for item in args.layer_cost:
        cmd += [f"--layer-cost={item}"]
    for c in args.critical_class:
        cmd += [f"--critical-class={c}"]
    for opt, val in (("--events", args.events), ("--stop-file", args.stop_file), ("--copper-json", args.copper_json)):
        if val:
            cmd += [opt, val]
    code, text, sec = run("route_board.py", *cmd)
    routed = Path(f"{stem}_routed.kicad_pcb")
    m = re.search(r"Routed (\d+)/(\d+) nets", text)
    done, total = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    ok = code == 0 and m and done == total
    blocks.append(section("4. Routing", "OK" if ok else "INCOMPLETE" if m else "ERROR",
                          (f"{done} of {total} nets connected in {sec:.0f} s -> {routed.name}" if m
                           else "the router stopped with an error"),
                          text, GREEN if ok else RED))
    print(f"     {done}/{total} nets in {sec:.0f} s" if m else "     ERROR - see the report")

    # ---- 5. verification --------------------------------------------------
    print("5/5  Verification ...")
    tell({"t": "step", "n": 5, "name": "Verification"})
    v_ok, v_sum = False, "not run"
    if routed.exists() and m:
        code, text, _ = run("verify_routing.py", routed, "--baseline", board,
                            *[f"--only={n}" for n in args.only])
        kinds = {k: int(n) for k, n in re.findall(r"^(CONNECT|CLEAR|EDGE|KEEPOUT|VIA-PAD|VIA-VIA|DUPLICATE)\s+(\d+)",
                                                  text, re.M)}
        v_ok = code == 0
        v_sum = ", ".join(f"{k} {n}" for k, n in kinds.items()) or "no result"
        code2, text2, _ = run("find_right_angles.py", routed)
        text += "\n\n===== right angles =====\n" + text2
        blocks.append(section("5. Verification", "OK" if v_ok else "PROBLEMS", v_sum, text, GREEN if v_ok else RED))
    else:
        blocks.append(section("5. Verification", "SKIPPED", "no routed board to check", "", GREY))
    print(f"     {v_sum}")

    # ---- 5b. the same board checked by KiCad itself ------------------------
    # KiCad fills the zones exactly as it will in the editor and runs its DRC
    # with the project's rules; problems already in the original are set aside.
    k_ok, k_sum = True, "skipped"
    if routed.exists() and m and not args.no_kicad_drc:
        print("     KiCad DRC ...")
        tell({"t": "step", "n": 5, "name": "KiCad DRC"})
        kargs = [routed, "--baseline", board] + (["--kicad-cli", args.kicad_cli] if args.kicad_cli else [])
        code, text, _ = run("kicad_drc.py", *kargs)
        if code == 2:
            k_sum = "not done: " + (text.strip().splitlines() or ["kicad-cli not found"])[-1]
            blocks.append(section("5b. KiCad DRC", "SKIPPED", k_sum, text, GREY))
        else:
            kn = {k: int(n) for k, n in re.findall(r"^KICAD-(NEW|UNCONNECTED|EXISTING)\s+(\d+)", text, re.M)}
            k_ok = code == 0
            k_sum = (f"new errors {kn.get('NEW', '?')}, unconnected {kn.get('UNCONNECTED', '?')}, "
                     f"already in the board {kn.get('EXISTING', '?')}")
            blocks.append(section("5b. KiCad DRC", "OK" if k_ok else "PROBLEMS", k_sum, text, GREEN if k_ok else RED))
        print(f"     KiCad DRC: {k_sum}")

    # ---- 6. report --------------------------------------------------------
    good = ok and v_ok and k_ok
    head = (f"All {total} nets connected, no errors found." if good else
            f"{done} of {total} nets connected - see the sections marked in red." if m else
            "The run did not complete - see section 4.")
    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>Autoroute report - {html.escape(board.name)}</title>
<style>
 body {{ font-family: system-ui, sans-serif; max-width: 1100px; margin: 2em auto; padding: 0 1em; color: #222; }}
 h1 {{ font-size: 1.4em; }}
 .verdict {{ padding: .8em 1em; border-radius: 6px; color: #fff; background: {GREEN if good else RED}; font-size: 1.1em; }}
 details {{ border: 1px solid #ccc; border-radius: 6px; margin: .7em 0; padding: .5em .8em; }}
 summary {{ cursor: pointer; }}
 .tag {{ color: #fff; border-radius: 4px; padding: .1em .5em; font-size: .85em; }}
 pre {{ white-space: pre-wrap; font-size: .85em; background: #f6f6f6; padding: .8em; border-radius: 4px; }}
 p.small {{ color: #555; font-size: .9em; }}
</style></head><body>
<h1>Autoroute report &mdash; {html.escape(board.name)}</h1>
<div class="verdict">{html.escape(head)}</div>
<p class="small">Result: <b>{html.escape(routed.name)}</b> (a copy; the original board was not modified).
Open it in KiCad and press B to fill the zones. Total time {time.time() - t_start:.0f} s.
Click a section to see the details.</p>
{''.join(blocks)}
</body></html>"""
    report = Path(f"{stem}_autoroute_report.html")
    report.write_text(page, encoding="utf-8")
    tell({"t": "result", "good": bool(good), "done": done, "total": total, "verify": v_sum, "head": head,
          "kicad_drc": k_sum,
          "seconds": round(time.time() - t_start), "routed": str(routed), "report": str(report),
          "stopped": "STOPPED by the user" in (blocks[3] if len(blocks) > 3 else "")})
    print(f"\n{head}\nBoard : {routed}\nReport: {report}")
    sys.exit(0 if good else 1)


if __name__ == "__main__":
    main()
