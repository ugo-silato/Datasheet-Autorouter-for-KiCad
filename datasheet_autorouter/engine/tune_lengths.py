#!/usr/bin/env python3
"""Length tuning of tracks that are ALREADY on the board.

The nets given are measured (copper length from pad to pad); the shorter
ones get serpentines ("meanders") until they reach the target: the length of
the longest net of the group, or a length given by the user. Everything else
on the board is an obstacle and is never touched; the tracks of the tuned
nets stay where they are, only straight stretches of them are replaced by a
serpentine of the same start and end.

Rules kept: 0/45/90-degree segments only (the corners of a serpentine are
cut at 45 degrees, never a 90-degree elbow), the clearances of the board
(exact check), nothing closer than 0.5 mm to the ends of a stretch (pads,
vias, joints stay as they are).

    python tune_lengths.py board.kicad_pcb --net /OUT_A --net /OUT_B
                           [--target MM] [--tolerance MM] [--out FILE.json]

The result (JSON) lists, per net, the length before and after, and the
track pieces to remove and to add; the plugin applies them to the open
board (and can undo them). Without --out the result is printed.
"""

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from route_board import (Router, load_options, read_rules, board_copper_layers,   # noqa: E402
                         read_project, find_project)


# ---------------------------------------------------------------------------
# geometry of one serpentine
# ---------------------------------------------------------------------------

def bump_extra(A, c, tw):
    """Extra length of ONE bump of height A (45-degree corners of size c,
    flat top tw) compared with the straight stretch it replaces:
    path = 4 c sqrt(2) + 2 (A - 2c) + tw, straight = 4c + tw."""
    return 2 * A + 4 * c * (math.sqrt(2) - 2)


def serpentine(a, b, n, A, c, tw, gw, side):
    """Points of a serpentine of n bumps on the straight stretch a -> b,
    centred on it, bumps of height A on the 'side' (+1 / -1) of the line.
    Each bump: 45-degree up, straight up, 45-degree, flat top, 45-degree,
    straight down, 45-degree down; gw of straight track between bumps.
    Returns the list of points from a to b."""
    L = math.dist(a, b)
    ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
    nx, ny = -uy * side, ux * side                 # the normal, on the chosen side
    pitch = 4 * c + tw
    used = n * pitch + (n - 1) * gw
    s = (L - used) / 2                             # straight part before the first bump

    def P(s_, t_):
        return (round(a[0] + ux * s_ + nx * t_, 4), round(a[1] + uy * s_ + ny * t_, 4))
    pts = [a]
    for k in range(n):
        s0 = s + k * (pitch + gw)
        for ds, t in ((0, 0), (c, c), (c, A - c), (2 * c, A), (2 * c + tw, A),
                      (3 * c + tw, A - c), (3 * c + tw, c), (4 * c + tw, 0)):
            q = P(s0 + ds, t)
            if q != pts[-1]:
                pts.append(q)
    if pts[-1] != b:
        pts.append(b)
    return pts


def plan(L, E, w, clear, a_max=3.0, margin=0.5):
    """Sizes of a serpentine adding E mm on a straight stretch L mm long:
    candidates (n bumps, height A, corner c, top tw, gap gw), the most
    compact first (more bumps, lower height). [] if it cannot fit."""
    out = []
    room = L - 2 * margin
    for n in range(1, 200):
        # corner and spacing: the legs of the bumps keep the clearance
        for A in _heights(E, n, w, clear, a_max):
            c = min(A / 3, 0.3)
            tw = gw = max(w + clear + 0.02 - 2 * c, 0.1)
            used = n * (4 * c + tw) + (n - 1) * gw
            if used > room:
                return sorted(out, key=lambda q: q[1])
            out.append((n, A, c, tw, gw))
    return sorted(out, key=lambda q: q[1])        # low serpentines first (they stay close to the track)


def _heights(E, n, w, clear, a_max):
    """Height of n bumps that together add exactly E (bisection), if it is
    between the smallest sensible bump and a_max."""
    def extra(A):
        c = min(A / 3, 0.3)
        return n * bump_extra(A, c, 0)
    lo, hi = max(w + clear, 0.3), a_max
    if extra(hi) < E or extra(lo) > E:
        return []
    for _ in range(40):
        mid = (lo + hi) / 2
        if extra(mid) < E:
            lo = mid
        else:
            hi = mid
    return [hi]


# ---------------------------------------------------------------------------
# lengths of the nets on the board
# ---------------------------------------------------------------------------

def net_length(router, net):
    """Copper length of a net: all its track segments (an arc counts as its
    chords). Also returns a note when the net branches (then the length is
    the total, not one pad-to-pad path)."""
    it = router.fixed.get(net, {"tracks": []})
    L = sum(math.dist(a, b) for l, a, b, w in it["tracks"])
    pads = [p for p in router.net_pads.get(net, [])]
    note = ""
    if len(pads) > 2:
        note = f"{len(pads)} pads: the length is the total of all its branches"
    return L, note


def tune_net(router, net, extra_needed, tol, store=None, a_max=3.0):
    """Add serpentines to 'net' for extra_needed mm. Straight segments are
    tried from the longest; each new piece must keep the exact clearances.
    store: where the net's tracks are (router.fixed for tracks already on
    the board, router.items for the tracks the router has just drawn).
    Returns (removed [(l, a, b, w)], added [(l, a, b, w)], extra done)."""
    it = (router.fixed if store is None else store)[net]
    removed, added = [], []
    done = 0.0
    segs = sorted(list(it["tracks"]), key=lambda t: -math.dist(t[1], t[2]))
    for seg in segs:
        need = extra_needed - done
        if need <= tol:
            break
        l, a, b, w = seg
        L = math.dist(a, b)
        if L < 2.0:
            break                                  # the others are even shorter
        best = None
        # the whole amount on this stretch, else as much as fits (3/4, 1/2, 1/4)
        for part in (need, need * 0.75, need * 0.5, need * 0.25):
            for n, A, c, tw, gw in plan(L, part, w, router.clear, a_max=a_max):
                for side in (1, -1):
                    pts = serpentine(a, b, n, A, c, tw, gw, side)
                    new = [(l, p, q) for p, q in zip(pts, pts[1:])]
                    # check without the old straight piece (it is replaced)
                    it["tracks"].remove(seg)
                    router._geom_ver += 1
                    ok = all(router._exact_ok(net, [s], [], w) for s in new)
                    it["tracks"].append(seg)
                    router._geom_ver += 1
                    if ok:
                        best = (pts, part)
                        break
                if best:
                    break
            if best:
                break
        if not best:
            continue
        pts, part = best
        it["tracks"].remove(seg)
        new = [(l, p, q, w) for p, q in zip(pts, pts[1:])]
        it["tracks"].extend(new)
        router._geom_ver += 1
        removed.append(seg)
        added.extend(new)
        done += sum(math.dist(p, q) for p, q in zip(pts, pts[1:])) - L
    return removed, added, done


def write_tuned(src, dst, result):
    """A copy of the board with the changes: the replaced straight pieces
    taken out, the serpentines put in (used for the check and the preview)."""
    import re
    import uuid
    text = Path(src).read_text(encoding="utf-8")
    gone = {(r[0], round(r[1], 3), round(r[2], 3), round(r[3], 3), round(r[4], 3)) for r in result["remove"]}

    def keep(m):
        b = m.group(0)
        lay = re.search(r'\(layer "([^"]+)"', b)
        ends = re.findall(r"\((?:start|end) ([-\d.]+) ([-\d.]+)\)", b)
        if lay and len(ends) == 2:
            (x1, y1), (x2, y2) = [(round(float(x), 3), round(float(y), 3)) for x, y in ends]
            if (lay.group(1), x1, y1, x2, y2) in gone or (lay.group(1), x2, y2, x1, y1) in gone:
                return ""
        return b
    text = re.sub(r"\n\t\(segment\n.*?\n\t\)", keep, text, flags=re.S)
    add = "".join(f'\n\t(segment\n\t\t(start {x1:.4f} {y1:.4f})\n\t\t(end {x2:.4f} {y2:.4f})\n'
                  f'\t\t(width {w})\n\t\t(layer "{l}")\n\t\t(net "{n}")\n\t\t(uuid "{uuid.uuid4()}")\n\t)'
                  for l, x1, y1, x2, y2, w, n in result["add"])
    text = text.rstrip()
    Path(dst).write_text(text[:-1].rstrip() + add + "\n)\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="Length tuning of existing tracks (serpentines)")
    ap.add_argument("board")
    ap.add_argument("--net", action="append", default=[], help="a net of the group (repeatable)")
    ap.add_argument("--target", type=float, default=None,
                    help="length to reach in mm (default: the longest net of the group)")
    ap.add_argument("--tolerance", type=float, default=0.1, help="allowed difference in mm (default 0.1)")
    ap.add_argument("--out", default=None, help="write the result here (JSON)")
    ap.add_argument("--write", default=None, metavar="FILE.kicad_pcb",
                    help="also write a copy of the board with the serpentines")
    args = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
    if len(args.net) < (1 if args.target else 2):
        sys.exit("give at least two nets (or one net and --target)")
    layers = board_copper_layers(args.board)
    project = read_project(find_project(args.board, None))
    opts, _ = load_options(args.board, layers, project)
    router = Router(args.board, read_rules(None), None, opts, [])
    names = {}
    for n in args.net:                             # accept the name with or without the leading "/"
        hit = n if n in router.net_id else ("/" + n if "/" + n in router.net_id else None)
        if hit is None:
            sys.exit(f"net not found on the board: {n}")
        names[n] = hit
    lengths = {}
    for n, real in names.items():
        L, note = net_length(router, real)
        if L <= 0:
            sys.exit(f"net {real} has no tracks on the board: route it first")
        lengths[real] = (L, note)
    target = args.target if args.target else max(L for L, _ in lengths.values())
    result = {"target": round(target, 3), "tolerance": args.tolerance, "nets": {}, "remove": [], "add": []}
    lname = router.layers
    print(f"Target length: {target:.2f} mm (tolerance {args.tolerance} mm)")
    for net, (L, note) in lengths.items():
        need = target - L
        info = {"before": round(L, 3), "after": round(L, 3), "ok": abs(need) <= args.tolerance, "note": note}
        if need > args.tolerance:
            removed, added, done = tune_net(router, net, need, args.tolerance)
            info["after"] = round(L + done, 3)
            info["ok"] = abs(target - (L + done)) <= args.tolerance
            if not info["ok"]:
                info["note"] = (info["note"] + "; " if info["note"] else "") + \
                    f"{target - L - done:.2f} mm still missing: no room for more serpentines"
            for l, a, b, w in removed:
                result["remove"].append([lname[l], a[0], a[1], b[0], b[1], w, net])
            for l, a, b, w in added:
                result["add"].append([lname[l], a[0], a[1], b[0], b[1], w, net])
        elif need < -args.tolerance:
            info["note"] = (info["note"] + "; " if info["note"] else "") + \
                "longer than the target: a track cannot be shortened here"
        result["nets"][net] = info
        print(f"{'OK ' if info['ok'] else 'NO '} {net}: {info['before']:.2f} -> {info['after']:.2f} mm"
              + (f"  ({info['note']})" if info["note"] else ""))
    if args.write:
        write_tuned(args.board, args.write, result)
    text = json.dumps(result, indent=1)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        print(text)


if __name__ == "__main__":
    main()
