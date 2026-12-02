#!/usr/bin/env python3
"""
generate_rules.py
=================
Stage 2b of the "datasheet-aware autorouter" project.

Turns the "routing_rule" constraints of a component (JSON schema v0.2) into
KiCad custom design rules (.kicad_dru), using the real nets of the board.
The router (and KiCad's DRC) will then respect them.

What it does
  - maps each constraint to the board nets (module pins -> nets, RF chain)
  - computes the 50 ohm track width from the board stackup (grounded
    coplanar waveguide, the usual choice for GNSS RF on 2-layer FR4)
  - writes one KiCad rule per constraint that KiCad can express
    (track_width, via_count, clearance)
  - lists the constraints KiCad rules cannot express (ground guard,
    stitching vias, smooth bends...) as notes for the router / review
  - respects the user's work: on nets already routed it reports problems as
    warnings and keeps the existing geometry; only catastrophic problems
    (e.g. a track too thin for its current) stay errors. Interpreted
    values are always warnings.

It never modifies the board: it writes
  <board>_<ref>.kicad_dru   rules to paste into the project's .kicad_dru
  <board>_<ref>_rules.html  what was generated and why
(Prototype only: in the final plugin this happens inside a KiCad window.)

Usage:
  python generate_rules.py board.kicad_pcb LC76G.json --ref U2 [--gap 0.2]
"""

import argparse   # command-line parsing
import html       # escaping in the HTML summary
import json       # constraints file
import math       # impedance formulas
import re         # pin names
import sys        # exit / console encoding
from pathlib import Path

# Reuse the board parser and RF-chain logic of the placement checker
from check_placement import (load_board, rf_chain, find_antenna, is_ground,
                             is_unconnected, parse, tokenize, children, child)


# ===========================================================================
# 1. Stackup and 50 ohm width (grounded coplanar waveguide)
# ===========================================================================

def read_stackup(path):
    """Return (dielectric thickness under F.Cu in mm, epsilon_r, copper mm).
    Defaults to standard 1.6 mm FR4 if the board has no stackup."""
    tree = parse(tokenize(Path(path).read_text(encoding="utf-8")))
    setup = child(tree, "setup")
    st = child(setup, "stackup") if setup else None
    h, er, t = 1.51, 4.5, 0.035
    if st:
        layers = children(st, "layer")
        names = [l[1] for l in layers]
        if "F.Cu" in names:
            i = names.index("F.Cu")
            cu = child(layers[i], "thickness")
            if cu:
                t = float(cu[1])
            # first dielectric below F.Cu = distance to the reference plane
            for l in layers[i + 1:]:
                ty = child(l, "type")
                if ty and ty[1] in ("core", "prepreg"):
                    th, e = child(l, "thickness"), child(l, "epsilon_r")
                    if th:
                        h = float(th[1])
                    if e:
                        er = float(e[1])
                    break
    return h, er, t


def ellipk(k):
    """Complete elliptic integral of the first kind K(k), via the AGM."""
    a, b = 1.0, math.sqrt(1 - k * k)
    for _ in range(40):
        a, b = (a + b) / 2, math.sqrt(a * b)
    return math.pi / (2 * a)


def k_ratio(k):
    """K(k)/K(k') with k' = sqrt(1-k^2)."""
    return ellipk(k) / ellipk(math.sqrt(1 - k * k))


def cpwg_z0(w, g, h, er):
    """Impedance of a grounded coplanar waveguide (track w, gap g to the side
    ground, height h over the bottom ground), copper thickness neglected.
    Standard conformal-mapping formula (Wadell)."""
    k = w / (w + 2 * g)
    k1 = math.tanh(math.pi * w / (4 * h)) / math.tanh(math.pi * (w + 2 * g) / (4 * h))
    r, r1 = k_ratio(k), k_ratio(k1)
    eeff = (1 + er * r1 / r) / (1 + r1 / r)
    return 60 * math.pi / math.sqrt(eeff) / (r + r1), eeff


def cpwg_width(z0, g, h, er):
    """Track width giving impedance z0 for a given gap (bisection)."""
    lo, hi = 0.05, 5.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if cpwg_z0(mid, g, h, er)[0] > z0:   # too narrow -> impedance too high
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# ===========================================================================
# 2. Mapping constraint pins to board nets
# ===========================================================================

def pin_nets(c, module):
    """Board nets for the pins named in nets_pins.
    Matches 'VCC (pin 8)' by pin number, or 'VCC' / '1PPS' by pin function
    (KiCad stores e.g. 'VCC_8'). Ground and unconnected nets are left out."""
    nets = set()
    for s in c.get("nets_pins", []):
        nums = re.findall(r"pins?\s+([\d,\s]+)", s)
        name = re.split(r"[\s(]", s.strip())[0].upper()
        for p in module.pads:
            hit = False
            for group in nums:
                if p["num"] in [n.strip() for n in group.split(",")]:
                    hit = True
            func = p.get("func", "").upper()
            if name and (func == name or func.startswith(name + "_")):
                hit = True
            if hit and not is_ground(p["net"]) and not is_unconnected(p["net"]):
                nets.add(p["net"])
    return nets


def condition(nets, side="A"):
    """KiCad rule condition matching any of the nets."""
    return " || ".join(f"{side}.NetName == '{n}'" for n in sorted(nets))


def short(n):
    """Readable net name for comments."""
    return n.split("/")[-1]


# ===========================================================================
# 3. Rule generation
# ===========================================================================

def existing_tracks(path):
    """{net: {"widths": [...], "vias": n}} for the copper already on the board.
    Existing copper means the user already worked on that net."""
    tree = parse(tokenize(Path(path).read_text(encoding="utf-8")))
    out = {}
    for kind in ("segment", "arc"):
        for t in children(tree, kind):
            net, w = child(t, "net"), child(t, "width")
            if net and w:
                out.setdefault(net[-1], {"widths": [], "vias": 0})["widths"].append(float(w[1]))
    for v in children(tree, "via"):
        net = child(v, "net")
        if net:
            out.setdefault(net[-1], {"widths": [], "vias": 0})["vias"] += 1
    return out


def cpwg_gap(z0, w, h, er):
    """Side-ground gap that gives impedance z0 for an EXISTING track width w."""
    lo, hi = 0.02, 3.0
    if cpwg_z0(w, hi, h, er)[0] < z0:      # even a far ground cannot reach z0: too wide
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        if cpwg_z0(w, mid, h, er)[0] < z0:  # gap too small -> impedance too low
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def min_width_for_current(i_a, dT=10.0, cu_mm=0.035):
    """IPC-2221 external layer: minimum track width (mm) for current i_a (A)
    with a temperature rise dT (degC)."""
    area_mil2 = (i_a / (0.048 * dT ** 0.44)) ** (1 / 0.725)
    return area_mil2 / (cu_mm / 0.0254) * 0.0254


# Severity policy (decided with the user, 9 Nov 2026):
#  - explicit datasheet value on an UNROUTED net   -> error (the router must obey)
#  - interpreted value                             -> warning (never an error)
#  - net already routed by the user                -> warning: report, then let it be
#  - catastrophic (part would not work / be damaged) -> error, even if routed


def rule_block(name, comment, cond, constraint, severity):
    """Format one KiCad custom rule with its severity."""
    return (f'(rule "{name}"\n'
            + "".join(f"  # {line}\n" for line in comment)
            + f"  (severity {severity})\n"
            f'  (condition "{cond}")\n'
            f"  (constraint {constraint}))")


def make_rules(data, fps, module, board, gap):
    """Return (list of (constraint, rule text or None, note, nets)), stackup, RF nets."""
    rf_pad = next((p for p in module.pads if "RF_IN" in p["net"].upper()), None)
    rf_nets = set()
    if rf_pad:
        nets, parts = rf_chain(fps, module, rf_pad["net"])
        rf_nets = {n for n in nets if not is_ground(n) and not is_unconnected(n)}
    h, er, t = read_stackup(board)
    copper = existing_tracks(board)

    # Peak supply current from the constraints (largest *_peak_current_ma value)
    peak_ma = 0
    for c in data.get("constraints", []):
        for k, val in (c.get("value") or {}).items():
            if "peak_current_ma" in k and isinstance(val, (int, float)):
                peak_ma = max(peak_ma, val)

    out = []
    for c in data.get("constraints", []):
        if c.get("phase") != "routing_rule":
            continue
        cid, cat = c["id"], c.get("category", "")
        v = c.get("value") or {}
        text = (c.get("description", "") + " " + " ".join(c.get("nets_pins", []))).lower()
        is_rf = "rf" in re.findall(r"[a-z_]+", text) or "rf_in" in text
        nets = rf_nets if is_rf else pin_nets(c, module)
        interpreted = c.get("origin") == "interpreted"
        routed = [n for n in nets if copper.get(n, {}).get("widths")]
        cond = condition(nets) if nets else ""
        rule, note = None, ""

        if cat == "impedance" and v.get("impedance_ohm") and nets:
            z = v["impedance_ohm"]
            if routed:
                # The user already routed the RF: verify, do not impose
                widths = sorted({w for n in routed for w in copper[n]["widths"]})
                w = max(widths, key=lambda x: sum(copper[n]["widths"].count(x) for n in routed))
                g = cpwg_gap(z, w, h, er)
                note = (f"Already routed by you: {w:.2f} mm track. For {z} ohm (CPWG, h={h} mm, "
                        f"er={er}) the ground must be ≈ {g:.2f} mm from the track — check it. "
                        if g else f"Already routed: {w:.2f} mm cannot reach {z} ohm on this stackup. ")
                other = [x for x in widths if abs(x - w) > 0.01]
                if other:
                    note += f"Other widths on the RF nets: {', '.join(f'{x:.2f}' for x in other)} mm. "
                note += "Rule keeps your width, as a warning."
                rule = rule_block(f"{cid} RF {z} ohm (your width)",
                                  [c.get("description", ""), f"existing width {w:.2f} mm, gap for {z} ohm ≈ {g:.2f} mm" if g else ""],
                                  cond, f"track_width (min {w - 0.02:.2f}mm) (opt {w:.2f}mm) (max {w + 0.02:.2f}mm)",
                                  "warning")
            else:
                # Not routed yet: propose the width from the stackup
                w = cpwg_width(z, gap, h, er)
                z_chk, eeff = cpwg_z0(w, gap, h, er)
                note = (f"Not routed yet: {w:.2f} mm with {gap} mm gap to GND on both sides "
                        f"(Z0={z_chk:.1f} ohm). Change --gap to get another width.")
                rule = (rule_block(f"{cid} RF {z} ohm CPWG",
                                   [c.get("description", ""), f"h={h} mm, er={er}, gap {gap} mm -> w={w:.2f} mm"],
                                   cond, f"track_width (min {w - 0.02:.2f}mm) (opt {w:.2f}mm) (max {w + 0.02:.2f}mm)",
                                   "warning" if interpreted else "error")
                        + "\n" + rule_block(f"{cid} RF ground gap", [f"coplanar ground at {gap} mm"],
                                             f"({cond}) && B.NetName == 'GND'",
                                             f"clearance (min {gap:.2f}mm)",
                                             "warning" if interpreted else "error"))
        elif cat == "via" and "max_vias" in v and nets and "scope" not in v:
            n = v["max_vias"]
            have = max((copper.get(x, {}).get("vias", 0) for x in nets), default=0)
            sev = "warning" if (interpreted or routed) else "error"
            if routed:
                note = (f"Already routed: {have} via(s) on these nets"
                        + (f", more than {n}: reported as warning." if have > n else ", OK."))
            rule = rule_block(f"{cid} max {n} vias", [c.get("description", "")], cond,
                              f"via_count (max {n})", sev)
        elif cat == "width" and "min_width_mm" in v and nets:
            wmin = v["min_width_mm"]
            # Physical minimum from the peak current: below it the track is a real problem
            need = min_width_for_current(peak_ma / 1000) if peak_ma else 0
            have = min((w for x in nets for w in copper.get(x, {}).get("widths", [])), default=None)
            if have is not None and have < need:
                sev = "error"     # catastrophic: track too thin for the current
                note = f"Your {have:.2f} mm is below the {need:.3f} mm needed for {peak_ma} mA: real problem."
            else:
                sev = "warning" if (interpreted or routed) else "error"
                note = (f"{'Interpreted value. ' if interpreted else ''}"
                        f"Peak {peak_ma} mA needs only ≈ {need:.3f} mm (IPC-2221, +10 °C)"
                        + (f"; your {have:.2f} mm is fine." if have is not None else "."))
            # Respect the user's work: on routed nets, an acceptable existing width
            # becomes the minimum (no warnings on what the user already did)
            use = wmin
            if have is not None and have >= need and have < wmin:
                use = have
                note += f" Rule minimum set to your {have:.2f} mm instead of {wmin} mm."
            rule = rule_block(f"{cid} min width {use} mm", [c.get("description", "")], cond,
                              f"track_width (min {use}mm)", sev)
        elif cat == "isolation" and v.get("min_clearance_mm") and nets:
            cl = v["min_clearance_mm"]
            rule = rule_block(f"{cid} isolation {cl} mm", [c.get("description", "")],
                              f"({cond}) && B.NetName != 'GND' && A.NetName != B.NetName",
                              f"clearance (min {cl}mm)",
                              "warning" if (interpreted or routed) else "error")
        else:
            if not nets and cat not in ("ground",):
                note = "No matching net on this board. "
            note += {"ground": "Router task: GND pour / guard ground around these nets, "
                               "stitching vias, no isolated copper. Checked after routing.",
                     "isolation": "No numeric clearance in the datasheet: router keeps these "
                                  "nets apart with GND between them; checked after routing.",
                     "via": "Not a per-net via count: checked after routing (GND vias at caps).",
                     "impedance": "Geometry rule (smooth bends, no stubs): router style, "
                                  "checked after routing."}.get(cat, "Checked after routing.")
        out.append((c, rule, note, sorted(nets)))
    return out, (h, er, t), sorted(rf_nets)


def write_dru(path, module, items, stack):
    """Write the rules file (KiCad custom rules syntax, version 1)."""
    h, er, t = stack
    lines = ["(version 1)",
             f"# Generated from datasheet constraints for {module.ref} ({module.value})",
             f"# Stackup used: dielectric {h} mm, er {er}, copper {t} mm",
             "# Paste these rules into the project's .kicad_dru (Board Setup > Custom Rules)",
             ""]
    for c, rule, note, nets in items:
        if rule:
            lines.append(rule)
            lines.append("")
    Path(path).write_text("\n".join(lines), encoding="utf-8")


def write_html(path, module, items, stack, rf_nets):
    """Summary: every routing_rule with what was generated or why not."""
    rows = []
    for c, rule, note, nets in items:
        if rule and "(severity error)" in rule:
            kind, color = "rule: ERROR", "#ffc0c0"
        elif rule:
            kind, color = "rule: warning", "#fff3c4"
        else:
            kind, color = "router note", "#e6eefc"
        rows.append(f'<tr style="background:{color}"><td>{c["id"]}</td>'
                    f'<td>{html.escape(c.get("description", ""))}<br><small>{c.get("origin", "")}'
                    f'</small></td><td>{html.escape(", ".join(short(n) for n in nets))}</td>'
                    f'<td><b>{kind}</b></td><td>{html.escape(note)}'
                    + (f'<pre>{html.escape(rule)}</pre>' if rule else "") + "</td></tr>")
    h, er, t = stack
    page = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>Routing rules {html.escape(module.ref)}</title>
<style>body{{font-family:sans-serif;font-size:13px}}table{{border-collapse:collapse}}
td,th{{border:1px solid #bbb;padding:4px;vertical-align:top}}th{{background:#ddd}}
pre{{background:#f6f6f6;padding:4px;margin:4px 0 0}}</style></head><body>
<h2>Routing rules — {html.escape(module.ref)} ({html.escape(module.value)})</h2>
<p>Stackup: dielectric {h} mm, εr {er}, copper {t} mm<br>
RF chain nets: {html.escape(', '.join(short(n) for n in rf_nets) or 'none')}</p>
<table><tr><th>id</th><th>constraint</th><th>nets</th><th>result</th><th>details</th></tr>
{''.join(rows)}</table></body></html>"""
    Path(path).write_text(page, encoding="utf-8")


# ===========================================================================
# 4. Main
# ===========================================================================

def main():
    ap = argparse.ArgumentParser(description="Generate KiCad routing rules from datasheet constraints")
    ap.add_argument("board", help=".kicad_pcb (only read)")
    ap.add_argument("constraints", help="constraints JSON")
    ap.add_argument("--ref", required=True, help="component reference, e.g. U2")
    ap.add_argument("--gap", type=float, default=0.2,
                    help="RF track to side ground gap in mm (default 0.2)")
    args = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Windows console
    except AttributeError:
        pass

    fps, _ = load_board(args.board)
    if args.ref not in fps:
        sys.exit(f"{args.ref} not found on the board")
    module = fps[args.ref]
    data = json.loads(Path(args.constraints).read_text(encoding="utf-8"))

    items, stack, rf_nets = make_rules(data, fps, module, args.board, args.gap)
    base = Path(args.board).with_name(f"{Path(args.board).stem}_{args.ref}")
    write_dru(str(base) + ".kicad_dru", module, items, stack)
    write_html(str(base) + "_rules.html", module, items, stack, rf_nets)

    for c, rule, note, nets in items:
        tag = ("ERR " if "(severity error)" in rule else "WARN") if rule else "NOTE"
        print(f"{tag:4} {c['id']}  {', '.join(short(n) for n in nets) or '-'}"
              f"  {note[:90]}")
    print(f"\nRules: {base}.kicad_dru\nSummary: {base}_rules.html")


if __name__ == "__main__":
    main()
