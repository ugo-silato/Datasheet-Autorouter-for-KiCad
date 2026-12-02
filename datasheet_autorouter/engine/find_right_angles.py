#!/usr/bin/env python3
"""
find_right_angles.py - list the 90-degree corners of a routed board.

Two track segments of the same net and layer that meet at a right angle are
sorted by where they meet:
  - at a pad centre : two branches leaving a pad, hidden by the pad copper
  - inside a pad    : a bend on the pad, away from its centre
  - at a via        : a track that changes direction on a via
  - free space      : a real visible corner (these are the ones to fix)

Usage:
    python find_right_angles.py board_routed.kicad_pcb
"""
import collections
import math
import re
import sys

from check_placement import load_board, pad_poly, inside_poly
from verify_routing import read_copper


def main():
    board = sys.argv[1]
    fps, _ = load_board(board)
    pads = [p for f in fps.values() for p in f.pads]
    segs, via_list = read_copper(board)        # same reader as the verifier
    ends = collections.defaultdict(list)       # (point, net, layer) -> other ends
    vias = [(v[0], v[1]) for v in via_list]
    for x1, y1, x2, y2, w, layer, net in segs:
        ends[((x1, y1), net, layer)].append((x2, y2))
        ends[((x2, y2), net, layer)].append((x1, y1))
    kinds = collections.Counter()
    free = []
    for (p, net, layer), others in ends.items():
        if len(others) != 2:
            continue                           # track end or T-junction: not a corner
        u = (others[0][0] - p[0], others[0][1] - p[1])
        v = (others[1][0] - p[0], others[1][1] - p[1])
        if abs(u[0] * v[0] + u[1] * v[1]) > 1e-6:
            continue                           # not a right angle
        if any(q["net"] == net and math.dist(p, (q["x"], q["y"])) < 1e-3 for q in pads):
            kinds["at pad centre"] += 1
        elif any(q["net"] == net and layer in q["layers"] and inside_poly(p, pad_poly(q)) for q in pads):
            kinds["inside a pad"] += 1
        elif any(math.dist(p, w) < 1e-3 for w in vias):
            kinds["at a via"] += 1
        else:
            kinds["free space"] += 1
            # shortest of the two legs: tells a tiny step from a real corner
            free.append((net, layer, p, round(min(math.dist(p, others[0]), math.dist(p, others[1])), 3)))
    print(f"{board}: " + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())) if kinds else f"{board}: none")
    for net, layer, p, leg in free:
        print(f"   {net} on {layer} at {p}, shortest leg {leg} mm")


if __name__ == "__main__":
    main()
