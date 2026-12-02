#!/usr/bin/env python3
"""Width and gap of a differential pair for a target impedance.

The stack-up is read from the board file (Board Setup > Board Stackup in
KiCad: thickness of every copper and dielectric layer, epsilon_r of the
dielectrics). The formulas are the classic closed-form approximations
(IPC-2141 and Wadell), good to a few per cent for usual boards:

  outer layer (edge-coupled microstrip, plane on the next copper layer)
      Z0    = 87 / sqrt(er + 1.41) * ln(5.98 h / (0.8 w + t))
      Zdiff = 2 Z0 (1 - 0.48 exp(-0.96 s / h))
  inner layer (edge-coupled stripline between two planes)
      Z0    = 60 / sqrt(er) * ln(4 b / (0.67 pi (0.8 w + t)))
      Zdiff = 2 Z0 (1 - 0.347 exp(-2.9 s / b))

w = track width, s = gap between the two tracks, t = copper thickness,
h = dielectric between the track and its plane, b = distance between the two
planes of a stripline. For a precise value use a field solver or ask the PCB
maker for its impedance table: the report says these are calculated values.

    python impedance.py board.kicad_pcb --target 90 [--layer F.Cu] [--gap 0.15]
"""

import argparse
import math
import re
from pathlib import Path


def read_stackup(path):
    """The stack-up of the board, top to bottom:
    [{"name", "kind": "copper"|"dielectric", "t": mm, "er": float|None}].
    Empty list if the board has no stack-up section."""
    text = Path(path).read_text(encoding="utf-8")
    m = re.search(r"\(stackup\b(.*?)\n\t\t\(copper_finish|\(stackup\b(.*?)\n\t\t\)", text, re.S)
    if not m:
        return []
    body = m.group(1) or m.group(2) or ""
    out = []
    for lm in re.finditer(r'\(layer "([^"]+)"(.*?)\n\t\t\t\)', body, re.S):
        name, blk = lm.group(1), lm.group(2)
        typ = re.search(r'\(type "([^"]+)"\)', blk)
        typ = typ.group(1).lower() if typ else ""
        th = re.search(r"\(thickness ([\d.]+)", blk)
        er = re.search(r"\(epsilon_r ([\d.]+)\)", blk)
        if typ == "copper":
            out.append({"name": name, "kind": "copper", "t": float(th.group(1)) if th else 0.035, "er": None})
        elif typ in ("core", "prepreg") or name.lower().startswith("dielectric"):
            out.append({"name": name, "kind": "dielectric", "t": float(th.group(1)) if th else 0.2,
                        "er": float(er.group(1)) if er else 4.5})
    return out


def geometry(stack, layer):
    """How a track on 'layer' sees its planes: ("microstrip", h, t, er) on an
    outer layer, ("stripline", b, t, er) on an inner one (b = from the copper
    layer above to the one below), None if the layer is not in the stack-up."""
    cu = [i for i, x in enumerate(stack) if x["kind"] == "copper"]
    idx = next((i for i in cu if stack[i]["name"] == layer), None)
    if idx is None:
        return None
    t = stack[idx]["t"]
    pos = cu.index(idx)
    if pos in (0, len(cu) - 1):                  # outer layer: dielectric towards the inside
        rng = range(idx + 1, cu[1]) if pos == 0 else range(cu[-2] + 1, idx)
        diel = [stack[i] for i in rng]
        h = sum(d["t"] for d in diel) or 0.2
        er = sum(d["er"] * d["t"] for d in diel) / h if diel else 4.5
        return ("microstrip", h, t, er)
    above = [stack[i] for i in range(cu[pos - 1] + 1, idx)]
    below = [stack[i] for i in range(idx + 1, cu[pos + 1])]
    diel = above + below
    b = sum(d["t"] for d in diel) + t
    er = sum(d["er"] * d["t"] for d in diel) / max(sum(d["t"] for d in diel), 1e-9) if diel else 4.5
    return ("stripline", b, t, er)


def zdiff(w, s, geo):
    """Differential impedance (ohm) of two tracks w wide, s apart."""
    kind, h, t, er = geo
    if kind == "microstrip":
        z0 = 87.0 / math.sqrt(er + 1.41) * math.log(max(5.98 * h / (0.8 * w + t), 1.0001))
        return 2 * z0 * (1 - 0.48 * math.exp(-0.96 * s / h))
    z0 = 60.0 / math.sqrt(er) * math.log(max(4 * h / (0.67 * math.pi * (0.8 * w + t)), 1.0001))
    return 2 * z0 * (1 - 0.347 * math.exp(-2.9 * s / h))


def solve(target, geo, gap_min, w_min=0.1, w_max=2.0):
    """Width and gap for the target impedance. The gap starts at the
    smallest allowed one (tightest coupling, narrowest pair) and grows only
    if no width >= w_min reaches the target. Returns (w, s, z) or None."""
    s = gap_min
    for _ in range(40):
        # the impedance falls as the width grows: bisection on the width
        lo, hi = w_min, w_max
        if zdiff(lo, s, geo) < target:
            s *= 1.15                            # even the narrowest is too low: wider gap
            continue
        if zdiff(hi, s, geo) > target:
            return None                          # even 2 mm is too high: impossible here
        for _ in range(60):
            mid = (lo + hi) / 2
            if zdiff(mid, s, geo) > target:
                lo = mid
            else:
                hi = mid
        w = round((lo + hi) / 2, 3)
        return w, round(s, 3), zdiff(w, round(s, 3), geo)
    return None


def main():
    ap = argparse.ArgumentParser(description="Differential pair width and gap for a target impedance")
    ap.add_argument("board")
    ap.add_argument("--target", type=float, required=True, help="differential impedance in ohm (e.g. 90)")
    ap.add_argument("--layer", default="F.Cu")
    ap.add_argument("--gap", type=float, default=0.15, help="smallest gap allowed (mm)")
    args = ap.parse_args()
    stack = read_stackup(args.board)
    geo = geometry(stack, args.layer)
    if geo is None:
        raise SystemExit("no stack-up for this layer in the board (KiCad: Board Setup > Board Stackup)")
    res = solve(args.target, geo, args.gap)
    kind, h, t, er = geo
    print(f"{args.layer}: {kind}, {'h' if kind == 'microstrip' else 'b'} = {h:.3f} mm, t = {t:.3f} mm, er = {er:.2f}")
    if res is None:
        print("no width reaches the target on this layer")
    else:
        w, s, z = res
        print(f"width {w} mm, gap {s} mm -> {z:.1f} ohm (target {args.target})")


if __name__ == "__main__":
    main()
