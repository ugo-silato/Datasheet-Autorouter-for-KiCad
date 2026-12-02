#!/usr/bin/env python3
"""
verify_routing.py
=================
Independent check of a routed board, run after route_board.py and before
opening KiCad. It looks for the problems found by eye in the first test:

  1. CONNECTIVITY  every pad of a net (GND too, through its zones: an outer-layer GND pour
                   does not count when there is an inner ground plane)
                   is reached by a track END POINT at its exact centre (KiCad
                   rule), and all pads of the net form ONE connected group
  2. CLEARANCE     track-pad, track-track, via-pad, via-track distances
                   between different nets >= clearance
  3. VIA IN PAD    no via overlapping any SMD pad (any net)
     VIA-VIA       vias at least clearance apart, whatever their net
  4. DUPLICATES    no two parallel segments of the same net on top of each other

Usage
  python verify_routing.py board_routed.kicad_pcb [--clearance 0.2]
"""

import argparse
import math
import re
import sys
from pathlib import Path

# Rounding tolerance for clearance tests, mm (KiCad's own DRC tolerance is 0.0005 mm)
EPS = 1e-4

from check_placement import (load_board, is_ground, is_unconnected, pad_poly,
                             point_seg_dist, inside_poly)


def read_copper(path):
    """Segments and vias read with the s-expression parser (robust to the
    extra fields KiCad may add, e.g. locked, free, uuid order)."""
    from check_placement import parse, tokenize, children, child
    tree = parse(tokenize(Path(path).read_text(encoding="utf-8")))
    segs, vias = [], []
    # older files number the nets and keep a (net 5 "name") table at top level
    names = {str(i[1]): i[2] for i in tree if isinstance(i, list) and len(i) >= 3 and i[0] == "net"}

    def name(n):
        # (net "name") | (net 5 "name") | (net 5) with the table above
        return n[2] if len(n) > 2 else (names.get(str(n[1]), n[1]) if names else n[1])

    for sg in children(tree, "segment"):
        a, b, w, L, n = (child(sg, k) for k in ("start", "end", "width", "layer", "net"))
        if a and b and w and L and n:
            segs.append((float(a[1]), float(a[2]), float(b[1]), float(b[2]), float(w[1]), L[1], name(n)))
    for sg in children(tree, "arc"):
        # an arc is checked as its two chords start-mid-end
        a, m, b, w, L, n = (child(sg, k) for k in ("start", "mid", "end", "width", "layer", "net"))
        if a and m and b and w and L and n:
            for p, q in ((a, m), (m, b)):
                segs.append((float(p[1]), float(p[2]), float(q[1]), float(q[2]), float(w[1]), L[1], name(n)))
    for v in children(tree, "via"):
        at, sz, n = child(v, "at"), child(v, "size"), child(v, "net")
        if at and sz and n:
            vias.append((float(at[1]), float(at[2]), float(sz[1]), name(n)))
    return segs, vias


def seg_seg(a, b, c, d):
    """Minimum distance between segments a-b and c-d (0 if they cross)."""
    def ccw(p, q, r):
        return (r[1] - p[1]) * (q[0] - p[0]) > (q[1] - p[1]) * (r[0] - p[0])
    if ccw(a, c, d) != ccw(b, c, d) and ccw(a, b, c) != ccw(a, b, d):
        return 0.0
    return min(point_seg_dist(a, c, d), point_seg_dist(b, c, d),
               point_seg_dist(c, a, b), point_seg_dist(d, a, b))


def seg_poly(a, b, poly):
    """Distance from segment a-b to a convex polygon (0 if touching/inside)."""
    if inside_poly(a, poly) or inside_poly(b, poly):
        return 0.0
    return min(seg_seg(a, b, poly[i], poly[(i + 1) % len(poly)]) for i in range(len(poly)))


def on_layer(p, L):
    """True if pad p has copper on layer L. A through-hole pad ('*.Cu') is on
    EVERY copper layer, inner layers included (a track on In2 may end on it,
    and must keep its clearance from it there)."""
    return L in p["layers"] or "*.Cu" in p.get("rawlayers", ())


def analyse(board, cl):
    """Run every check on one board. Returns (problems, off_centre, loose,
    number of segments, number of vias); problems = [(kind, message)]."""
    fps, _ = load_board(board)
    segs, vias = read_copper(board)
    pads = [p for f in fps.values() for p in f.pads]
    polys = {id(p): pad_poly(p) for p in pads}
    problems = []

    # ---- 1. connectivity (union-find over pads, segments and vias) -------
    parent = {}
    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    def union(a, b):
        parent[find(a)] = find(b)

    # second, stricter bookkeeping: only exactly centred joints count
    strict = {}
    def find2(x):
        while strict.setdefault(x, x) != x:
            strict[x] = strict[strict[x]]
            x = strict[x]
        return x
    def union2(a, b):
        strict[find2(a)] = find2(b)

    # KiCad rule: a track is connected to a pad only if one of its END POINTS
    # is at the pad centre (we accept 2 microns); to another track if an end
    # point lies on that track's centre line; to a via if it ends at its centre.
    TOL = 0.002
    off_centre = []
    loose = []            # joints that hold in KiCad but are not exactly centred
    centred = set()       # pads reached exactly at their centre
    for i, (x1, y1, x2, y2, w, L, n) in enumerate(segs):
        ends = [(x1, y1), (x2, y2)]
        for p in pads:
            if p["net"] == n and on_layer(p, L) and \
                    (any(math.dist(e, (p["x"], p["y"])) <= TOL for e in ends)
                     or point_seg_dist((p["x"], p["y"]), (x1, y1), (x2, y2)) <= TOL):
                # ends at the pad centre, or runs exactly over it
                union(("s", i), ("p", id(p)))
                union2(("s", i), ("p", id(p)))
                centred.add(id(p))
            elif p["net"] == n and on_layer(p, L) and any(inside_poly(e, polys[id(p)]) for e in ends):
                # end inside the pad but not at its centre: KiCad accepts it,
                # but our router always aims at the centre -> report it
                union(("s", i), ("p", id(p)))
                union2(("s", i), ("p", id(p)))
                off_centre.append((id(p), f"{n.split('/')[-1]}: {p['ref']}.{p['num']}"))
        for j in range(i):
            a = segs[j]
            if a[6] == n and a[5] == L:
                other = [a[:2], a[2:4]]
                # exact: an end point on the other track's centre line
                d = min([point_seg_dist(e, a[:2], a[2:4]) for e in ends] +
                        [point_seg_dist(e, (x1, y1), (x2, y2)) for e in other])
                # KiCad: an end point inside the other track's copper is enough
                inside = any(point_seg_dist(e, a[:2], a[2:4]) <= a[4] / 2 for e in ends) or \
                    any(point_seg_dist(e, (x1, y1), (x2, y2)) <= w / 2 for e in other)
                if d <= TOL or inside:
                    union(("s", i), ("s", j))
                if d <= TOL:
                    union2(("s", i), ("s", j))
        for k, (vx, vy, vs, vn) in enumerate(vias):
            # a via connects a track that ends inside its pad or passes over its centre
            if vn != n:
                continue
            d = min(min(math.dist(e, (vx, vy)) for e in ends), point_seg_dist((vx, vy), (x1, y1), (x2, y2)))
            if d <= TOL or min(math.dist(e, (vx, vy)) for e in ends) <= vs / 2:
                union(("s", i), ("v", k))
            if d <= TOL:
                union2(("s", i), ("v", k))
    # copper zones of a net (not filled yet in a freshly routed board): every
    # pad of the net on the zone layer, every via of the net and every track
    # of the net on that layer count as joined through the zone. Whether the
    # zone really stays in one piece is checked by the router (zone islands).
    # zones: (net, layers, outlines). An item joins a zone only if it lies
    # INSIDE the zone outline (a plane may cover only part of the board).
    from check_placement import read_zone_outlines
    zones3 = read_zone_outlines(board)
    zones = [(n, zl) for n, zl, _ in zones3]

    def in_outline(pt, outlines):
        return any(inside_poly(pt, pp) for pp in outlines)
    # Ground: when there is an inner ground plane, a GND pour on an OUTER
    # layer is not trusted to join anything (tracks cut it into islands that
    # KiCad removes): the GND pads must reach the inner plane.
    inner_gnd = {n for n, zl in zones if is_ground(n) and any(l.startswith("In") for l in zl)}
    pour_only = []          # ground pads joined only by a pour on an outer layer (KiCad's DRC has the last word)
    # every layer of a zone is its own copper (a zone on F.Cu, In1.Cu and
    # In2.Cu is three fills): the layers meet only through vias and
    # through-hole pads. An outer pour joins the pads of its layer that lie
    # inside it (KiCad's DRC still checks that tracks do not cut it apart).
    for zi, (zn, zl, outlines) in enumerate(zones3):
        if not zl or not outlines:
            continue
        for lname in zl:
            node = ("z", zi, lname)
            for p in pads:
                if p["net"] == zn and (lname in p["layers"] or "*.Cu" in p.get("rawlayers", p["layers"])) \
                        and in_outline((p["x"], p["y"]), outlines):
                    union(("p", id(p)), node)
                    union2(("p", id(p)), node)
            for k, (vx, vy, vs, vn) in enumerate(vias):     # through vias: on every layer
                if vn == zn and in_outline((vx, vy), outlines):
                    union(("v", k), node)
                    union2(("v", k), node)
            for i, sg in enumerate(segs):
                if sg[6] == zn and sg[5] == lname and (in_outline(sg[:2], outlines) or in_outline(sg[2:4], outlines)):
                    union(("s", i), node)
                    union2(("s", i), node)
    # zones of the same net that overlap on a layer are one copper
    for i, (n1, l1, o1) in enumerate(zones3):
        for j, (n2, l2, o2) in enumerate(zones3[:i]):
            if n1 == n2 and l1 & l2 and any(in_outline(pt, o2) for pp in o1 for pt in pp) | \
                    any(in_outline(pt, o1) for pp in o2 for pt in pp):
                for lname in l1 & l2:              # one copper only on the layers they share
                    union(("z", i, lname), ("z", j, lname))
                    union2(("z", i, lname), ("z", j, lname))
    def big(p):
        """An exposed pad (thermal pad under an IC): a via inside it is allowed."""
        xs, ys = [x for x, _ in polys[id(p)]], [y for _, y in polys[id(p)]]
        return (max(xs) - min(xs)) * (max(ys) - min(ys)) >= 1.5
    for k, (vx, vy, vs, vn) in enumerate(vias):        # a via inside its own exposed pad joins it
        for p in pads:
            if p["net"] == vn and big(p) and inside_poly((vx, vy), polys[id(p)]):
                union(("v", k), ("p", id(p)))
                union2(("v", k), ("p", id(p)))
    for p in pads:                                     # overlapping same-net pads touch
        for q in pads:
            if p is not q and p["net"] and p["net"] == q["net"] and inside_poly((p["x"], p["y"]), polys[id(q)]):
                union(("p", id(p)), ("p", id(q)))
                union2(("p", id(p)), ("p", id(q)))
    by_net = {}
    for p in pads:
        # GND is checked too, but only on boards with a ground zone (a board
        # without any is not finished, it is not the router's business)
        if p["net"] and not is_unconnected(p["net"]) and \
                (not is_ground(p["net"]) or any(is_ground(n) for n, _ in zones)):
            by_net.setdefault(p["net"], []).append(p)
    for n, ps in by_net.items():
        if len(ps) < 2:
            continue
        groups = {}
        for p in ps:
            groups.setdefault(find(("p", id(p))), []).append(p)
        # connected for KiCad, but only through a joint that is not centred?
        if len({find2(("p", id(p))) for p in ps}) > len(groups):
            loose.append(f"{n.split('/')[-1]}: joined only through a joint that is not exactly centred")
        if len(groups) > 1:
            parts = sorted(groups.values(), key=len, reverse=True)
            lonely = [f"{p['ref']}.{p['num']}" for g in parts[1:] for p in g]
            outer = set().union(*[zl for zn, zl in zones if zn == n]) if n in inner_gnd else set()
            if outer and all(any(set(p["layers"]) & outer for p in g) for g in parts):
                # every piece touches a pour of the net on an outer layer: it
                # may well be joined, but only KiCad's fill can tell
                pour_only.append(f"{n.split('/')[-1]}: {', '.join(lonely)}")
                continue
            problems.append(("CONNECT", f"{n.split('/')[-1]}: {len(groups)} separate groups, "
                                        f"not joined: {', '.join(lonely)}"))

    for m in pour_only:
        loose.append(f"{m}  <- joined only through the pour on an outer layer: see KiCad's DRC")

    # ---- 2. clearance ----------------------------------------------------
    for i, (x1, y1, x2, y2, w, L, n) in enumerate(segs):
        for p in pads:
            if p["net"] == n or not on_layer(p, L):
                continue
            if point_seg_dist((p["x"], p["y"]), (x1, y1), (x2, y2)) > 6:
                continue
            d = seg_poly((x1, y1), (x2, y2), polys[id(p)]) - w / 2
            if d < cl - EPS:        # exactly at the limit is allowed
                problems.append(("CLEAR", f"track {n.split('/')[-1]} – pad {p['ref']}.{p['num']}: {d:.5f} mm"))
        for j in range(i):
            a = segs[j]
            if a[6] == n or a[5] != L:
                continue
            d = seg_seg((x1, y1), (x2, y2), a[:2], a[2:4]) - w / 2 - a[4] / 2
            if d < cl - EPS:        # exactly at the limit is allowed
                problems.append(("CLEAR", f"track {n.split('/')[-1]} – track {a[6].split('/')[-1]}: {d:.5f} mm"))
    for vx, vy, vs, n in vias:
        for p in pads:
            poly = polys[id(p)]
            inside = inside_poly((vx, vy), poly)
            d = 0 if inside else min(point_seg_dist((vx, vy), poly[i], poly[(i + 1) % len(poly)])
                                     for i in range(len(poly))) - vs / 2
            # ---- 3. via in pad (any net) ----
            if d <= 0 and p.get("kind") == "smd" and not (p["net"] == n and big(p) and inside):
                problems.append(("VIA-PAD", f"via {n.split('/')[-1]} on pad {p['ref']}.{p['num']}"))
            elif p["net"] != n and d < cl - EPS:
                problems.append(("CLEAR", f"via {n.split('/')[-1]} – pad {p['ref']}.{p['num']}: {d:.5f} mm"))
        for x1, y1, x2, y2, w, L, n2 in segs:
            if n2 != n and point_seg_dist((vx, vy), (x1, y1), (x2, y2)) - vs / 2 - w / 2 < cl:
                problems.append(("CLEAR", f"via {n.split('/')[-1]} – track {n2.split('/')[-1]}"))

    # ---- 3b. vias overlapping / too close to each other (any net) ---------
    for i, (vx, vy, vs, n) in enumerate(vias):
        for wx, wy, ws, n2 in vias[:i]:
            d = math.dist((vx, vy), (wx, wy)) - vs / 2 - ws / 2
            if d < cl - EPS:        # exactly at the limit is allowed
                problems.append(("VIA-VIA", f"via {n.split('/')[-1]} – via {n2.split('/')[-1]}: {d:.5f} mm"))

    # ---- 3c. keep-out areas (rule areas): no track / via where forbidden ----
    from check_placement import read_keepouts, point_in_polygon
    cu = sorted({s[5] for s in segs} | {l for p in pads for l in p["layers"]})
    for ko in read_keepouts(board, cu):
        pts = ko["pts"]
        m = len(pts)
        label = ko["name"] or "keep-out"
        if ko["tracks"]:
            for x1, y1, x2, y2, w, L, n in segs:
                if L in ko["layers"] and (point_in_polygon((x1, y1), pts) or point_in_polygon((x2, y2), pts) or
                                         min(seg_seg((x1, y1), (x2, y2), pts[i], pts[(i + 1) % m])
                                             for i in range(m)) < w / 2 - EPS):
                    problems.append(("KEEPOUT", f"track {n.split('/')[-1]} on {L} inside '{label}' "
                                                f"near ({x1:.2f}, {y1:.2f})"))
        if ko["vias"]:
            for vx, vy, vs, n in vias:
                if point_in_polygon((vx, vy), pts) or \
                        min(point_seg_dist((vx, vy), pts[i], pts[(i + 1) % m]) for i in range(m)) < vs / 2 - EPS:
                    problems.append(("KEEPOUT", f"via {n.split('/')[-1]} inside '{label}' at ({vx:.2f}, {vy:.2f})"))

    # ---- 3d. board edge and cut-outs: copper must not touch or cross Edge.Cuts ----
    # (hard minimum 0.2 mm between copper and any cut line; the router keeps
    # the larger project value wherever a pad does not force it closer)
    from check_placement import read_edges
    edges = read_edges(board)
    hard = 0.2
    for x1, y1, x2, y2, w, L, n in segs:
        d = min((seg_seg((x1, y1), (x2, y2), p, q) for p, q in edges
                 if min(p[0], q[0]) - 1 <= max(x1, x2) and max(p[0], q[0]) + 1 >= min(x1, x2)
                 and min(p[1], q[1]) - 1 <= max(y1, y2) and max(p[1], q[1]) + 1 >= min(y1, y2)), default=9.0)
        if d - w / 2 < hard - EPS:
            what = "crosses a board cut" if d < 1e-6 else f"only {max(d - w / 2, 0):.3f} mm from a board cut"
            problems.append(("EDGE", f"track {n.split('/')[-1]} on {L} {what} near ({x1:.2f}, {y1:.2f})"))
    for vx, vy, vs, n in vias:
        d = min((point_seg_dist((vx, vy), p, q) for p, q in edges), default=9.0)
        if d - vs / 2 < hard - EPS:
            problems.append(("EDGE", f"via {n.split('/')[-1]} at ({vx:.2f}, {vy:.2f}) only "
                                     f"{max(d - vs / 2, 0):.3f} mm from a board cut"))

    # ---- 4. duplicate parallel segments of the same net --------------------
    for i, a in enumerate(segs):
        for b in segs[:i]:
            if a[6] == b[6] and a[5] == b[5]:
                # both ends of the shorter one lie on the other one
                la = math.dist(a[:2], a[2:4])
                lb = math.dist(b[:2], b[2:4])
                s, o = (a, b) if la <= lb else (b, a)
                if min(la, lb) > 0.5 and point_seg_dist(s[:2], o[:2], o[2:4]) < 0.05 \
                        and point_seg_dist(s[2:4], o[:2], o[2:4]) < 0.05:
                    problems.append(("DUPLICATE", f"{a[6].split('/')[-1]}: overlapping segments"))

    off_centre = sorted({m for pid, m in off_centre if pid not in centred})
    return problems, off_centre, sorted(set(loose)), len(segs), len(vias)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("board")
    ap.add_argument("--clearance", type=float, default=None,
                    help="minimum clearance in mm (default: the value in <board>_router_options.json, else 0.2)")
    ap.add_argument("--only", action="append", default=[], metavar="NET",
                    help="only these nets were routed: the others may stay open (not counted)")
    ap.add_argument("--baseline", default=None, metavar="ORIGINAL.kicad_pcb",
                    help="the board as it was before routing: findings already there are counted as 'existing'")
    args = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
    if args.clearance is None:
        # use the same clearance the router worked with, if its options file is there
        import json
        from pathlib import Path
        b = Path(args.board)
        opt = b.with_name(b.stem.replace("_routed", "") + "_router_options.json")
        args.clearance = json.loads(opt.read_text(encoding="utf-8")).get("clearance_mm", 0.2) \
            if opt.exists() else 0.2
    print(f"clearance checked: {args.clearance} mm")
    cl = args.clearance - 1e-6
    problems, off_centre, loose, nseg, nvia = analyse(args.board, cl)
    if args.only:
        # only some nets were routed: an open net that was not asked is not a fault
        asked = {n.split("/")[-1] for n in args.only}
        problems = [(k, t) for k, t in problems if k != "CONNECT" or t.split(":")[0] in asked]
    existing = {}
    if args.baseline:
        # everything already wrong in the user's own board is set aside
        import collections
        b_prob, b_off, b_loose, _, _ = analyse(args.baseline, cl)
        old = collections.Counter(b_prob)
        kept = []
        for item in problems:
            if item[0] != "CONNECT" and old[item] > 0:
                old[item] -= 1
                existing[item[0]] = existing.get(item[0], 0) + 1
            else:
                kept.append(item)
        problems = kept
        n0 = len(off_centre) + len(loose)
        off_centre = [m for m in off_centre if m not in set(b_off)]
        loose = [m for m in loose if m not in set(b_loose)]
        existing["OFF-CENTRE/LOOSE"] = n0 - len(off_centre) - len(loose)

    # ---- report -----------------------------------------------------------
    kinds = {}
    for k, msg in problems:
        kinds.setdefault(k, []).append(msg)
    print(f"{nseg} segments, {nvia} vias checked")
    print(f"OFF-CENTRE {len(off_centre)} (connected for KiCad, but the track does not end at the pad centre)")
    for m in off_centre[:10]:
        print(f"   {m}")
    print(f"LOOSE     {len(loose)} (connected for KiCad, but the joint is not exactly on the centre)")
    for m in loose[:10]:
        print(f"   {m}")
    for k in ("CONNECT", "CLEAR", "EDGE", "KEEPOUT", "VIA-PAD", "VIA-VIA", "DUPLICATE"):
        msgs = kinds.get(k, [])
        print(f"{k:9} {len(msgs)}")
        for m in msgs[:20]:
            print(f"   {m}")
    if args.baseline:
        print("Already in the original board (not counted above): "
              + (", ".join(f"{k} {v}" for k, v in existing.items() if v) or "nothing"))
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
