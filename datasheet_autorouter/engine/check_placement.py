#!/usr/bin/env python3
"""
check_placement.py
==================
Stage 2a of the "datasheet-aware autorouter" project.

Checks the COMPONENT PLACEMENT of a KiCad 10 board against the layout
constraints extracted from the datasheets (JSON schema v0.2, Stage 1).
It never modifies the board: it only reads the .kicad_pcb and writes a report.

Only constraints with "phase": "placement_check" are evaluated. Each result is:
  OK      -> the placement satisfies the constraint
  WARN    -> possible problem: the user decides (Fix / Ignore in the report)
  FIX     -> WARN the user marked to fix (from the saved decisions)
  IGNORED -> WARN the user accepted as it is
  INFO  -> measured value shown, nothing to judge automatically
  SKIP  -> cannot be checked automatically (reason given)

Usage:
  python check_placement.py board.kicad_pcb LC76G.json --ref U2
  (--ref = reference designator of the component the JSON describes)

Output:
  <board>_<ref>_placement_report.html  (next to the board file)
  plus a short summary in the terminal.
  The report's "Save decisions" button downloads <board>_<ref>_decisions.json;
  the next run finds it by itself next to the board or in Downloads.
  (Prototype only: in the final KiCad plugin all this happens inside a window.)
"""

import argparse   # command-line parsing
import html       # escaping text in the HTML report
import json       # reading the constraints file
import math       # rotations and distances
import re         # parsing pin names, values and descriptions
import sys        # exit codes
from collections import deque   # breadth-first search along the RF chain
from pathlib import Path         # file paths


# ===========================================================================
# 1. Minimal S-expression parser for .kicad_pcb files
# ===========================================================================

_TOKEN_CACHE = {}       # text -> tokens: the same board is read by several parts of the router


def tokenize(text):
    """Split the file into '(' , ')' , quoted strings and bare atoms.
    The result of the last few texts is kept: the board file is tokenized
    once, not by every function that reads it (the token list is never
    changed by its users, parse() only reads it)."""
    key = (len(text), hash(text))
    hit = _TOKEN_CACHE.get(key)
    if hit is not None:
        return hit
    tokens = _tokenize(text)
    if len(_TOKEN_CACHE) > 4:
        _TOKEN_CACHE.clear()
    _TOKEN_CACHE[key] = tokens
    return tokens


def _tokenize(text):
    """The real work of tokenize()."""
    tokens, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch in " \t\r\n":                 # skip whitespace
            i += 1
        elif ch in "()":                    # parentheses are tokens on their own
            tokens.append(ch)
            i += 1
        elif ch == '"':                     # quoted string, with \" escapes
            j, buf = i + 1, []
            while text[j] != '"':
                if text[j] == "\\":
                    buf.append(text[j + 1])
                    j += 2
                else:
                    buf.append(text[j])
                    j += 1
            tokens.append(("str", "".join(buf)))   # tagged so "(" in strings is safe
            i = j + 1
        else:                               # bare atom: keyword or number
            j = i
            while j < n and text[j] not in ' \t\r\n()"':
                j += 1
            tokens.append(text[i:j])
            i = j
    return tokens


def parse(tokens):
    """Build nested Python lists from the token list (iterative, no recursion limit)."""
    stack, cur = [], []
    for t in tokens:
        if t == "(":
            stack.append(cur)
            cur = []
        elif t == ")":
            done = cur
            cur = stack.pop()
            cur.append(done)
        else:
            cur.append(t[1] if isinstance(t, tuple) else t)  # unwrap strings
    return cur[0]


def children(node, name):
    """All sub-lists of 'node' whose first element is 'name'."""
    return [c for c in node if isinstance(c, list) and c and c[0] == name]


def child(node, name):
    """First sub-list called 'name', or None."""
    found = children(node, name)
    return found[0] if found else None


# ===========================================================================
# 2. Board model: footprints, pads (absolute coordinates), nets, outlines
# ===========================================================================

def rotate(x, y, deg):
    """Rotate a local point by the footprint angle (KiCad: y axis points down)."""
    a = math.radians(deg)
    return x * math.cos(a) + y * math.sin(a), -x * math.sin(a) + y * math.cos(a)


class Footprint:
    """One placed component with what the checks need."""

    def __init__(self, node):
        self.lib = node[1]                                   # library:footprint name
        at = child(node, "at")
        self.x, self.y = float(at[1]), float(at[2])          # placement origin
        self.rot = float(at[3]) if len(at) > 3 else 0.0      # rotation in degrees
        self.side = child(node, "layer")[1]                  # F.Cu or B.Cu
        # Properties: Reference, Value, ...
        props = {p[1]: p[2] for p in children(node, "property") if len(p) > 2}
        self.ref = props.get("Reference", "?")
        self.value = props.get("Value", "")
        # Pads: number, absolute position, net name
        self.pads = []
        for p in children(node, "pad"):
            pat = child(p, "at")
            lx, ly = float(pat[1]), float(pat[2])
            dx, dy = rotate(lx, ly, self.rot)
            net = child(p, "net")
            # KiCad 10 writes (net "name"); older versions (net 3 "name")
            netname = net[-1] if net else ""
            size = child(p, "size")
            w, h = (float(size[1]), float(size[2])) if size else (0.5, 0.5)
            # In .kicad_pcb the pad angle is absolute (footprint angle included)
            pang = float(pat[3]) if len(pat) > 3 else self.rot
            pf = child(p, "pinfunction")       # e.g. "VCC_8": pin name in the symbol
            lay = child(p, "layers")           # copper layers of the pad
            cu = [l for l in (lay[1:] if lay else []) if l.endswith(".Cu")]
            if lay and not cu:
                continue                 # paste / mask only (e.g. the paste windows of an exposed pad): no copper
            if "*.Cu" in cu:                   # through-hole pad: every copper layer
                cu = ["F.Cu", "B.Cu"]
            # Custom pads: the real copper is drawn by "primitives" around a
            # tiny anchor. Collect the corner points (pad-local coordinates),
            # grown by half the outline width, so the pad gets its true size.
            prim = []
            for pr in children(p, "primitives"):
                for g in pr[1:]:
                    if not isinstance(g, list):
                        continue
                    wd = child(g, "width")
                    grow = float(wd[1]) / 2 if wd else 0.0
                    pts = [(float(q[1]), float(q[2])) for sub in children(g, "pts")
                           for q in sub[1:] if isinstance(q, list) and q[0] == "xy"]
                    pts += [(float(q[1]), float(q[2])) for key in ("start", "end", "center")
                            for q in children(g, key)]
                    for qx, qy in pts:
                        prim += [(qx - grow, qy - grow), (qx + grow, qy - grow),
                                 (qx + grow, qy + grow), (qx - grow, qy + grow)]
            self.pads.append({"num": p[1], "x": self.x + dx, "y": self.y + dy,
                              "prim": prim,       # corner points of a custom pad shape ([] otherwise)
                              "func": pf[1] if pf else "",
                              "layers": cu or [self.side],
                              # raw copper layer list ("*.Cu" = every copper layer)
                              "rawlayers": [l for l in (lay[1:] if lay else []) if l.endswith(".Cu")] or [self.side],
                              "kind": p[2] if len(p) > 2 else "smd",  # smd / thru_hole / np_thru_hole
                              "shape": p[3] if len(p) > 3 else "rect",  # rect / roundrect / circle / oval
                              "net": netname, "w": w, "h": h, "ang": pang,
                              "ref": None})   # owner reference, filled below
        for pd in self.pads:                     # each pad knows its component
            pd["ref"] = self.ref
        # Outline points: courtyard if present, otherwise the pads
        self.outline = self._courtyard(node) or [(p["x"], p["y"]) for p in self.pads] \
            or [(self.x, self.y)]
        # Physical body: the Fab layer outline (falls back to the courtyard).
        # Needed because some courtyards already include a keep-out margin.
        self.body = self._courtyard(node, "Fab") or self.outline

    def _courtyard(self, node, layer_tag="CrtYd"):
        """Absolute points of the graphics on the courtyard layer (or on another
        layer, e.g. 'Fab' for the body outline): fp_line/rect/poly/circle."""
        pts = []
        for item in node:
            if not (isinstance(item, list) and item and str(item[0]).startswith("fp_")):
                continue
            layer = child(item, "layer")
            if not layer or layer_tag not in layer[1]:
                continue
            local = []
            for key in ("start", "end", "center", "mid"):     # line, rect, arc, circle
                k = child(item, key)
                if k:
                    local.append((float(k[1]), float(k[2])))
            pts_node = child(item, "pts")                     # polygons
            if pts_node:
                local += [(float(xy[1]), float(xy[2])) for xy in children(pts_node, "xy")]
            if item[0] == "fp_rect" and len(local) >= 2:      # add the other 2 corners
                (x1, y1), (x2, y2) = local[0], local[1]
                local += [(x1, y2), (x2, y1)]
            for lx, ly in local:
                dx, dy = rotate(lx, ly, self.rot)
                pts.append((self.x + dx, self.y + dy))
        return pts

    def bbox(self, which="outline"):
        """Axis-aligned bounding box (xmin, ymin, xmax, ymax) of the courtyard
        (which='outline') or of the physical body (which='body')."""
        pts = self.body if which == "body" else self.outline
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return min(xs), min(ys), max(xs), max(ys)

    def nets(self):
        """Set of nets this footprint touches (empty names removed)."""
        return {p["net"] for p in self.pads if p["net"]}


def load_board(path):
    """Read the .kicad_pcb and return ({reference: Footprint}, tracks).
    tracks = {net name: [list of copper pieces]} where each piece is a polyline
    [(x, y), ...] (segments and arcs), plus via positions per net."""
    tree = parse(tokenize(Path(path).read_text(encoding="utf-8")))
    fps = {}
    for node in children(tree, "footprint"):
        fp = Footprint(node)
        fps[fp.ref] = fp

    tracks, vias = {}, {}
    for seg in children(tree, "segment"):            # straight track pieces
        a, b = child(seg, "start"), child(seg, "end")
        net = child(seg, "net")
        if net:
            tracks.setdefault(net[-1], []).append(
                [(float(a[1]), float(a[2])), (float(b[1]), float(b[2]))])
    for arc in children(tree, "arc"):                # arc track pieces
        a, m, b = child(arc, "start"), child(arc, "mid"), child(arc, "end")
        net = child(arc, "net")
        if net:
            tracks.setdefault(net[-1], []).append(
                arc_points((float(a[1]), float(a[2])), (float(m[1]), float(m[2])),
                           (float(b[1]), float(b[2]))))
    for via in children(tree, "via"):                # vias join layers
        at, net = child(via, "at"), child(via, "net")
        if net:
            vias.setdefault(net[-1], []).append((float(at[1]), float(at[2])))
    return fps, {"tracks": tracks, "vias": vias}


def arc_points(a, m, b, n=12):
    """Approximate an arc (start, mid, end) with n+1 points on its circle."""
    (x1, y1), (x2, y2), (x3, y3) = a, m, b
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-9:                         # collinear: it is a straight line
        return [a, b]
    ux = ((x1**2 + y1**2) * (y2 - y3) + (x2**2 + y2**2) * (y3 - y1) + (x3**2 + y3**2) * (y1 - y2)) / d
    uy = ((x1**2 + y1**2) * (x3 - x2) + (x2**2 + y2**2) * (x1 - x3) + (x3**2 + y3**2) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    t1, t2, t3 = (math.atan2(p[1] - uy, p[0] - ux) for p in (a, m, b))
    # choose the direction (cw/ccw) that passes through the mid point
    def ccw_span(f, t):
        return (t - f) % (2 * math.pi)
    span = ccw_span(t1, t3)
    if ccw_span(t1, t2) > span:               # mid not on the ccw way: go cw
        span -= 2 * math.pi
    return [(ux + r * math.cos(t1 + span * i / n), uy + r * math.sin(t1 + span * i / n))
            for i in range(n + 1)]


# ===========================================================================
# 3. Geometry and helper functions
# ===========================================================================

def box_distance(a, b):
    """Edge-to-edge distance between two bounding boxes (0 if they overlap)."""
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    dx = max(bx1 - ax2, ax1 - bx2, 0)
    dy = max(by1 - ay2, ay1 - by2, 0)
    return math.hypot(dx, dy)


def pad_distance(p, q):
    """Centre-to-centre distance between two pads."""
    return math.hypot(p["x"] - q["x"], p["y"] - q["y"])


def is_ground(net):
    """True for ground nets (GND, /GND, GNDA, AGND...)."""
    name = net.split("/")[-1].upper()
    return name.startswith("GND") or name.endswith("GND")


def is_unconnected(net):
    """KiCad names single-pin nets 'unconnected-(...)'."""
    return not net or net.startswith("unconnected-")


def parse_value(v):
    """'10uF' -> 1e-5, '33pF' -> 3.3e-11, '4u7' -> 4.7e-6. None if not a value."""
    m = re.match(r"^\s*(\d+(?:[.,]\d+)?)\s*([pnuµm]?)(\d*)", v or "")
    if not m:
        return None
    num = float(m.group(1).replace(",", "."))
    if m.group(3):                        # '4u7' style: digits after the unit
        num = float(f"{m.group(1)}.{m.group(3)}")
    mult = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "": 1}[m.group(2)]
    return num * mult


def fmt_cap(v):
    """Pretty-print a capacitance in pF/nF/uF."""
    for unit, m in (("uF", 1e-6), ("nF", 1e-9), ("pF", 1e-12)):
        if v >= m:
            return f"{v / m:g} {unit}"
    return f"{v:g} F"


def pin_numbers(c):
    """Pin numbers mentioned in nets_pins, e.g. 'VCC (pin 8)' -> ['8']."""
    out = []
    for s in c.get("nets_pins", []):
        out += re.findall(r"pins?\s+([\d,\s]+)", s)
    nums = []
    for group in out:
        nums += [n.strip() for n in group.split(",") if n.strip()]
    return nums


# Capacitors farther than this from the pin belong to other circuits
# (e.g. the LDO output cap): they are listed but not judged.
LOCAL_RADIUS_MM = 15.0


def is_dnp(fp):
    """Footprint marked as not populated by its value (DNP / NM / NC)."""
    return fp.value.strip().upper() in {"DNP", "NM", "NC", "N/A", "DNF"}


# ===========================================================================
# 3b. Signal paths: trace length between two pads
#     - routed:    tracks exist -> real copper length (like KiCad shows)
#     - estimated: no tracks    -> straight line from pad EDGE to pad EDGE,
#                                  following the parts in series
# ===========================================================================

TRACKS = {"tracks": {}, "vias": {}}   # filled in main() from the board
PADS_BY_NET = {}                      # net -> all pads on it, filled in main()


def point_in_polygon(pt, pts):
    """True if pt is inside the polygon 'pts' (any shape, also concave):
    classic ray-casting test."""
    x, y = pt
    inside = False
    n = len(pts)
    for i in range(n):
        (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _arc_points(start, mid, end, step_deg=6.0):
    """Points along the arc through start, mid, end (KiCad gr_arc), every
    step_deg degrees. Falls back to the two chords if the points are aligned."""
    (x1, y1), (x2, y2), (x3, y3) = start, mid, end
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-12:
        return [start, mid, end]
    # centre of the circle through the three points
    cx = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) + (x3 * x3 + y3 * y3) * (y1 - y2)) / d
    cy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) + (x3 * x3 + y3 * y3) * (x2 - x1)) / d
    r = math.hypot(x1 - cx, y1 - cy)
    a1, a2, a3 = (math.atan2(y - cy, x - cx) for x, y in (start, mid, end))
    # go from a1 to a3 in the direction that passes through a2
    def ccw(a, b):
        return (b - a) % (2 * math.pi)
    sweep = ccw(a1, a3) if ccw(a1, a2) <= ccw(a1, a3) else -ccw(a3, a1)
    n = max(2, int(abs(sweep) / math.radians(step_deg)) + 1)
    return [(cx + r * math.cos(a1 + sweep * k / n), cy + r * math.sin(a1 + sweep * k / n)) for k in range(n + 1)]


def read_edges(path):
    """Everything drawn on the Edge.Cuts layer, as a list of straight
    segments [((x1, y1), (x2, y2))]: the outer contour of the board and
    every cut-out (slots, holes), whether drawn on the board or inside a
    footprint. Arcs and circles are cut into short chords."""
    from pathlib import Path
    tree = parse(tokenize(Path(path).read_text(encoding="utf-8")))
    segs = []

    def add_item(item, to_board):
        lay = child(item, "layer")
        if not lay or lay[1] != "Edge.Cuts":
            return
        kind = item[0][3:]                       # gr_line / fp_line -> line

        def pt(key):
            k = child(item, key)
            return to_board(float(k[1]), float(k[2])) if k else None

        pts = []
        if kind == "line":
            pts = [pt("start"), pt("end")]
        elif kind == "arc":
            pts = _arc_points(pt("start"), pt("mid"), pt("end"))
        elif kind == "circle":
            c, e = pt("center"), pt("end")
            r = math.dist(c, e)
            pts = [(c[0] + r * math.cos(math.radians(a)), c[1] + r * math.sin(math.radians(a)))
                   for a in range(0, 361, 6)]
        elif kind == "rect":
            (x1, y1), (x2, y2) = pt("start"), pt("end")
            pts = [(x1, y1), (x2, y1), (x2, y2), (x1, y2), (x1, y1)]
        elif kind == "poly":
            pts = [to_board(float(q[1]), float(q[2])) for sub in children(item, "pts")
                   for q in sub[1:] if isinstance(q, list) and q[0] == "xy"]
            pts = pts + pts[:1]
        segs.extend((a, b) for a, b in zip(pts, pts[1:]) if a and b and math.dist(a, b) > 1e-9)

    for item in tree:
        if isinstance(item, list) and item and str(item[0]).startswith("gr_"):
            add_item(item, lambda x, y: (x, y))
    for f in children(tree, "footprint"):
        at = child(f, "at")
        fx, fy = float(at[1]), float(at[2])
        rot = float(at[3]) if len(at) > 3 else 0.0
        for item in f:
            if isinstance(item, list) and item and str(item[0]).startswith("fp_"):
                # footprint graphics are stored relative to the footprint
                add_item(item, lambda x, y: (fx + rotate(x, y, rot)[0], fy + rotate(x, y, rot)[1]))
    return segs


def read_zone_outlines(path):
    """Copper zones of a board (rule areas excluded):
    [(net, set of layer names, [outline polygons as [(x, y)]])]."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    out = []
    for z in re.findall(r"\n\t\(zone\b(.*?)\n\t\)", text, re.S):
        if re.search(r"\(keepout\b", z):
            continue
        m_n = re.search(r'\((?:net_name|net) "([^"]+)"\)', z)
        m_l = re.search(r"\(layers? ([^)]*)\)", z)
        if not m_n or not m_l:
            continue
        polys = []
        # the outline: each "(polygon (pts ...))" block, read with balanced
        # parentheses (the points may run over many lines); filled polygons
        # are not outlines and are skipped
        for m in re.finditer(r"\(polygon\b", z):
            if z[max(0, m.start() - 20):m.start()].rstrip().endswith("(filled_polygon"):
                continue
            depth, i = 0, m.start()
            while i < len(z):
                depth += {"(": 1, ")": -1}.get(z[i], 0)
                if depth == 0:
                    break
                i += 1
            block = z[m.start():i + 1]
            pts = [(float(x), float(y)) for x, y in re.findall(r"\(xy ([\d.\-]+) ([\d.\-]+)\)", block)]
            if len(pts) >= 3:
                polys.append(pts)
        out.append((m_n.group(1), set(re.findall(r'"([^"]+)"', m_l.group(1))), polys))
    return out


def read_user_areas(path, layer):
    """Areas drawn by hand on a User layer (e.g. "User.1") to guide the
    autorouter. Closed shapes: rectangles (gr_rect), polygons (gr_poly),
    circles (gr_circle, as a 24-sided polygon). A text placed INSIDE a shape
    on the same layer says what the area is:
      no text            -> "noroute": no tracks and no vias of the router
      "nopour"           -> no copper pour there (no ground plane, no supply
                            zone, no stitching vias); tracks allowed
      "net NAME" / NAME  -> corridor reserved to net NAME: the other nets keep out
    Returns [{"kind": "noroute"|"nopour"|"corridor", "net": str|None,
    "pts": [(x, y)]}]."""
    from pathlib import Path
    import math as _m
    tree = parse(tokenize(Path(path).read_text(encoding="utf-8")))

    def on_layer(node):
        lay = child(node, "layer")
        return bool(lay) and len(lay) > 1 and lay[1] == layer

    def xy(node, name):
        n = child(node, name)
        return (float(n[1]), float(n[2])) if n else None
    shapes, texts = [], []
    for node in tree[1:]:
        if not isinstance(node, list) or not node or not on_layer(node):
            continue
        if node[0] == "gr_rect":
            (x1, y1), (x2, y2) = xy(node, "start"), xy(node, "end")
            shapes.append([(x1, y1), (x2, y1), (x2, y2), (x1, y2)])
        elif node[0] == "gr_poly":
            pts = child(node, "pts")
            poly = [(float(q[1]), float(q[2])) for q in (pts or [])[1:] if isinstance(q, list) and q[0] == "xy"]
            if len(poly) >= 3:
                shapes.append(poly)
        elif node[0] == "gr_circle":
            c, e = xy(node, "center"), xy(node, "end")
            r = _m.dist(c, e)
            shapes.append([(c[0] + r * _m.cos(2 * _m.pi * k / 24), c[1] + r * _m.sin(2 * _m.pi * k / 24))
                           for k in range(24)])
        elif node[0] == "gr_text" and len(node) > 1:
            at = child(node, "at")
            if at:
                texts.append((str(node[1]).strip(), (float(at[1]), float(at[2]))))
    out = []
    for poly in shapes:
        label = next((t for t, pos in texts if point_in_polygon(pos, poly)), "")
        low = label.lower().replace(" ", "").replace("-", "").replace("_", "")
        if not label:
            out.append({"kind": "noroute", "net": None, "pts": poly})
        elif low in ("nopour", "noground", "noplane", "nogroundplane"):
            out.append({"kind": "nopour", "net": None, "pts": poly})
        else:
            net = re.sub(r"^\s*net[\s:=]+", "", label, flags=re.I).strip()
            out.append({"kind": "corridor", "net": net, "pts": poly})
    return out


def read_keepouts(path, copper_layers):
    """Keep-out areas of a board: the KiCad rule areas (zones with a
    'keepout' block), on the board itself or inside a footprint (those are
    stored in board coordinates too).

    An area whose name starts with "noroute" (also "no route", "no-route",
    "autorouter") is closed to the autorouter for tracks and vias even if
    all its KiCad boxes say "allowed": the way to reserve a zone without
    KiCad's DRC flagging the tracks already drawn in it.

    Returns [{"layers": [names], "pts": [(x, y)], "tracks": bool, "vias":
    bool, "name": str}] where tracks / vias = True means NOT allowed there.
    Areas that only forbid copper pours or footprints are skipped."""
    from pathlib import Path
    tree = parse(tokenize(Path(path).read_text(encoding="utf-8")))
    out = []
    for holder in [tree] + children(tree, "footprint"):
        for z in children(holder, "zone"):
            ko = child(z, "keepout")
            nm0 = child(z, "name")
            name = nm0[1] if nm0 and len(nm0) > 1 else ""
            # an area reserved by its name: only the autorouter stays out
            reserved = bool(re.match(r"\s*(no[ _-]?route|autorouter)", name, re.I))
            if not ko and not reserved:
                continue
            rule = {k[0]: k[1] for k in (ko or [])[1:] if isinstance(k, list) and len(k) > 1}
            no_tracks = reserved or rule.get("tracks") == "not_allowed"
            no_vias = reserved or rule.get("vias") == "not_allowed"
            if not (no_tracks or no_vias):
                continue
            lay = child(z, "layers") or child(z, "layer") or []
            names = []
            for token in lay[1:]:
                if token == "*.Cu":
                    names += copper_layers                 # every copper layer
                elif token == "F&B.Cu":
                    names += [n for n in ("F.Cu", "B.Cu") if n in copper_layers]
                elif token in copper_layers:
                    names.append(token)
            nm = child(z, "name")
            for poly in children(z, "polygon"):
                pts = [(float(q[1]), float(q[2])) for sub in children(poly, "pts")
                       for q in sub[1:] if isinstance(q, list) and q[0] == "xy"]
                if len(pts) >= 3 and names:
                    out.append({"layers": names, "pts": pts, "tracks": no_tracks, "vias": no_vias,
                                "name": nm[1] if nm and len(nm) > 1 else ""})
    return out


def pad_poly(p):
    """Pad outline as a convex polygon in absolute coordinates.
    rect/roundrect -> rectangle; circle -> 16-gon; oval -> stadium.
    (Round pads matter: treating them as squares puts track ends on the
    square's corners, outside the real copper.)"""
    hw, hh = p["w"] / 2, p["h"] / 2
    shape = p.get("shape", "rect")
    local = []
    if shape == "custom" and p.get("prim"):
        # custom pad: convex outline around the drawn copper and the anchor
        # (a little larger than an L-shaped pad, which is the safe side)
        local = convex_hull(p["prim"] + [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)])
    elif shape == "circle":
        r = min(hw, hh)
        local = [(r * math.cos(2 * math.pi * i / 16), r * math.sin(2 * math.pi * i / 16)) for i in range(16)]
    elif shape == "oval":
        # stadium = convex hull of the two end-cap circles
        r = min(hw, hh)
        cx, cy = (hw - r, 0.0) if hw >= hh else (0.0, hh - r)
        cand = []
        for sx in (1, -1):
            for k in range(16):
                a = 2 * math.pi * k / 16
                cand.append((sx * cx + r * math.cos(a), sx * cy + r * math.sin(a)))
        local = convex_hull(cand)
    else:
        local = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    pts = []
    for lx, ly in local:
        dx, dy = rotate(lx, ly, p["ang"])
        pts.append((p["x"] + dx, p["y"] + dy))
    return pts


def convex_hull(points):
    """Monotone-chain convex hull, counter-clockwise."""
    pts = sorted(set((round(x, 6), round(y, 6)) for x, y in points))
    if len(pts) < 3:
        return pts
    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lower, upper = [], []
    for q in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], q) <= 0:
            lower.pop()
        lower.append(q)
    for q in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], q) <= 0:
            upper.pop()
        upper.append(q)
    return lower[:-1] + upper[:-1]


def point_seg_dist(pt, a, b):
    """Distance from point pt to segment a-b."""
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0 if L2 == 0 else max(0, min(1, ((pt[0] - ax) * dx + (pt[1] - ay) * dy) / L2))
    return math.hypot(pt[0] - ax - t * dx, pt[1] - ay - t * dy)


def inside_poly(pt, poly):
    """Point inside a convex polygon (pad rectangle)?"""
    sign = 0
    for i in range(len(poly)):
        (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % len(poly)]
        cross = (x2 - x1) * (pt[1] - y1) - (y2 - y1) * (pt[0] - x1)
        if cross != 0:
            if sign == 0:
                sign = 1 if cross > 0 else -1
            elif (cross > 0) != (sign > 0):
                return False
    return True


def edge_gap(p, q):
    """Pad edge to pad edge distance (0 if they touch): the shortest
    possible trace between the two pads."""
    a, b = pad_poly(p), pad_poly(q)
    if any(inside_poly(v, b) for v in a) or any(inside_poly(v, a) for v in b):
        return 0.0
    d = float("inf")
    for i in range(len(a)):
        for j in range(len(b)):
            d = min(d, point_seg_dist(a[i], b[j], b[(j + 1) % len(b)]),
                    point_seg_dist(b[j], a[i], a[(i + 1) % len(a)]))
    return d


def nearest_edge_points(p, q):
    """Approximate the two closest points of the pads (for drawing the
    estimated trace as a segment, used to clip it against an antenna body)."""
    best = None
    for v in pad_poly(p):
        for w in pad_poly(q):
            d = math.dist(v, w)
            if best is None or d < best[0]:
                best = (d, v, w)
    # move the corner points towards the pad centres if the pads face each other
    return best[1], best[2]


def routed_length(p, q):
    """Real copper length between pads p and q on the same net, following the
    tracks (Dijkstra on track end points; vias join layers).
    Returns (length, list of polylines used) or (None, None) if not routed."""
    net = p["net"]
    pieces = TRACKS["tracks"].get(net, [])
    if not pieces:
        return None, None
    key = lambda pt: (round(pt[0], 3), round(pt[1], 3))   # merge coincident points
    graph = {}
    def link(u, v, w, piece):
        graph.setdefault(u, []).append((v, w, piece))
        graph.setdefault(v, []).append((u, w, piece))
    for poly in pieces:
        L = sum(math.dist(poly[i], poly[i + 1]) for i in range(len(poly) - 1))
        link(key(poly[0]), key(poly[-1]), L, poly)
    # Pads as virtual nodes, joined (cost 0) to every track end inside them.
    # A and B are the two pads we measure between; every OTHER pad on the
    # same net is also a node, because a trace often continues through a pad
    # (e.g. pin -> C5 pad -> C4 pad).
    def touches(node, poly):
        return inside_poly(node, poly) or \
            min(point_seg_dist(node, poly[i], poly[(i + 1) % len(poly)]) for i in range(len(poly))) < 0.05
    pa, pb = pad_poly(p), pad_poly(q)
    others = [(f"P{i}", pad_poly(x)) for i, x in enumerate(PADS_BY_NET.get(net, []))
              if x is not p and x is not q]
    for node in [n for n in graph if isinstance(n, tuple)]:
        if touches(node, pa):
            link("A", node, 0, None)
        if touches(node, pb):
            link(node, "B", 0, None)
        for name, poly in others:
            if touches(node, poly):
                link(name, node, 0, None)
    # A trace may also run straight THROUGH a pad (its end points outside):
    # split such segments at the pad, joining the pad node to both ends.
    pads_here = [("A", p), ("B", q)] + \
        [(f"P{i}", x) for i, x in enumerate(PADS_BY_NET.get(net, [])) if x is not p and x is not q]
    for poly in pieces:
        for i in range(len(poly) - 1):
            a, b = poly[i], poly[i + 1]
            for name, pd in pads_here:
                c = (pd["x"], pd["y"])
                if point_seg_dist(c, a, b) <= min(pd["w"], pd["h"]) / 2:
                    # distance along the segment from a to the pad centre projection
                    seg = math.dist(a, b)
                    t = 0 if seg == 0 else ((c[0] - a[0]) * (b[0] - a[0]) + (c[1] - a[1]) * (b[1] - a[1])) / seg**2
                    t = max(0, min(1, t))
                    # only for 2-point pieces the ends are graph nodes
                    if len(poly) == 2:
                        if name == "B":
                            link(key(a), "B", t * seg, [a, c])
                            link(key(b), "B", (1 - t) * seg, [c, b])
                        else:
                            link(name, key(a), t * seg, [c, a])
                            link(name, key(b), (1 - t) * seg, [c, b])
    if "A" not in graph or "B" not in graph:
        return None, None
    # Dijkstra from A to B (counter breaks ties: nodes are not comparable)
    import heapq
    dist, prev = {"A": 0}, {}
    heap, n = [(0, 0, "A")], 0
    while heap:
        d, _, u = heapq.heappop(heap)
        if u == "B":
            break
        if d > dist.get(u, float("inf")):
            continue
        for v, w, piece in graph[u]:
            nd = d + w
            if nd < dist.get(v, float("inf")):
                dist[v], prev[v] = nd, (u, piece)
                n += 1
                heapq.heappush(heap, (nd, n, v))
    if "B" not in dist:
        return None, None
    used, node = [], "B"
    while node != "A":
        node, piece = prev[node]
        if piece:
            used.append(piece)
    return dist["B"], used


def hop(p, q):
    """One trace between two pads of the same net: routed if possible,
    otherwise estimated edge to edge. Returns (length, polylines, routed?)."""
    L, polys = routed_length(p, q)
    if L is not None:
        return L, polys, True
    a, b = nearest_edge_points(p, q)
    return edge_gap(p, q), [[a, b]], False


def signal_path(fps, start, goals, skip_refs=()):
    """Try first using only real traces on nets that have tracks (no
    estimated shortcuts there); if that finds nothing (board partly routed),
    allow estimates everywhere."""
    return _signal_path(fps, start, goals, skip_refs, strict=True) \
        or _signal_path(fps, start, goals, skip_refs, strict=False)


def _signal_path(fps, start, goals, skip_refs=(), strict=True):
    """Shortest signal path from pad 'start' to any pad in 'goals', walking
    along nets (traces) and through series parts (resistors, filters...).
    Ground nets are never used. Returns a dict:
      length  -> total trace length (mm), part bodies not counted
      parts   -> references of the parts crossed in series
      routed  -> True if every trace was routed, False if any is estimated
      polys   -> polylines of the traces (for clipping against an antenna)
      end     -> goal pad reached
    or None if the goal cannot be reached."""
    import heapq
    goal_ids = {id(g) for g in goals}
    # Pads by net (signal nets only)
    by_net = {}
    for f in fps.values():
        for pd in f.pads:
            if pd["net"] and not is_ground(pd["net"]) and not is_unconnected(pd["net"]):
                by_net.setdefault(pd["net"], []).append(pd)
    counter = 0                                   # tie-breaker for the heap
    heap = [(0.0, counter, start, [], [], [])]   # flags: one True/False per trace
    best = {id(start): 0.0}
    while heap:
        d, _, pad, parts, flags, polys = heapq.heappop(heap)
        if id(pad) in goal_ids:
            return {"length": d, "parts": parts, "routed": bool(flags) and all(flags),
                    "flags": flags, "polys": polys, "end": pad}
        if d > best.get(id(pad), float("inf")):
            continue
        nexts = []
        # (a) along the net: a trace to another component's pad
        for q in by_net.get(pad["net"], []):
            if q["ref"] != pad["ref"]:
                L, pl, r = hop(pad, q)
                # strict: on a net that has tracks, an estimated hop would be
                # a shortcut that does not exist on copper -> not allowed
                if strict and not r and TRACKS["tracks"].get(pad["net"]):
                    continue
                nexts.append((q, L, parts, flags + [r], polys + pl))
        # (b) through a small series part: from this pad to its other signal pads
        f = fps.get(pad["ref"])
        if f and pad is not start and pad["ref"] not in skip_refs and len(f.pads) <= 6:
            for q in f.pads:
                if q is not pad and q["net"] and not is_ground(q["net"]) \
                        and not is_unconnected(q["net"]):
                    nexts.append((q, 0.0, parts + [f.ref], flags, polys))
        for q, L, pr, r, pl in nexts:
            nd = d + L
            if nd < best.get(id(q), float("inf")) - 1e-9:
                best[id(q)] = nd
                counter += 1
                heapq.heappush(heap, (nd, counter, q, pr, r, pl))
    return None


def length_inside_box(polys, box):
    """Part of the path that lies inside a box (e.g. under a patch antenna)."""
    x1, y1, x2, y2 = box
    total = 0.0
    for poly in polys:
        for i in range(len(poly) - 1):
            (ax, ay), (bx, by) = poly[i], poly[i + 1]
            n = 50
            seg = math.dist(poly[i], poly[i + 1])
            hits = sum(1 for k in range(n)
                       if x1 <= ax + (bx - ax) * (k + .5) / n <= x2
                       and y1 <= ay + (by - ay) * (k + .5) / n <= y2)
            total += seg * hits / n
    return total


def pad_label(pd):
    """'U2 pad 11 (RF_IN)' style label for the report."""
    return f"{pd['ref']} pad {pd['num']} ({pd['net'].split('/')[-1]})"


def path_mode(path):
    """'routed', 'estimated edge-to-edge' or 'partly routed (n of m traces)'."""
    f = path.get("flags", [])
    if f and all(f):
        return "routed"
    if any(f):
        return f"partly routed ({sum(f)} of {len(f)} traces, rest estimated)"
    return "estimated edge-to-edge"


def describe(path):
    """Text for a signal path: length, mode and the parts it goes through."""
    mode = path_mode(path)
    via = f" via {', '.join(path['parts'])}" if path["parts"] else ""
    return f"{path['length']:.1f} mm {mode}{via}"


# ===========================================================================
# 4. RF chain discovery (antenna connector -> ... -> RF_IN)
# ===========================================================================

def rf_chain(fps, module, rf_net):
    """Follow the RF signal from the module's RF_IN net through series parts
    (resistors, inductors, capacitors, filters) to the antenna/connector.
    Returns (ordered list of signal nets, set of parts on the chain)."""
    nets_seen = {rf_net}
    parts = set()
    order = [rf_net]
    queue = deque([rf_net])
    while queue:
        net = queue.popleft()
        for ref, fp in fps.items():
            if ref == module.ref or net not in fp.nets():
                continue
            parts.add(ref)                       # anything touching the RF nets
            # Continue through the part's other non-ground nets
            for other in fp.nets() - {net}:
                if is_ground(other) or is_unconnected(other) or other in nets_seen:
                    continue
                # Do not leak into power nets or big parts (MCU, shield)
                if len(fp.pads) > 6:
                    continue
                nets_seen.add(other)
                order.append(other)
                queue.append(other)
    return order, parts


def find_antenna(fps, parts):
    """The antenna feed: a connector/antenna part on the chain (ANT*, J*, AE*)."""
    for ref in sorted(parts):
        if re.match(r"^(ANT|AE|J)\d", ref):
            return fps[ref]
    return None


# ===========================================================================
# 5. The individual checks
#    Each returns a list of (status, measured text) for one constraint.
# ===========================================================================

def check_keepout(c, fps, module):
    """Minimum body-to-body distance between the module and every other part.
    Bodies come from the Fab layer (not the courtyard: a courtyard may already
    contain the 3 mm margin, which would count it twice)."""
    limit = (c.get("value") or {}).get("min_distance_mm")
    if limit is None:
        return [("SKIP", "no min_distance_mm in the constraint")]
    mbox = module.bbox("body")
    close = []
    for ref, fp in fps.items():
        if ref == module.ref or len(fp.pads) > 40:      # skip the module and shield/board outlines
            continue
        if fp.side != module.side:                      # other side: no solder/rework conflict
            continue
        d = box_distance(mbox, fp.bbox("body"))
        if d < limit:
            close.append((d, ref))
    if not close:
        return [("OK", f"all components at ≥ {limit} mm from the module")]
    close.sort()
    lst = ", ".join(f"{r} {d:.1f} mm" for d, r in close)
    return [("WARN", f"{len(close)} parts closer than {limit} mm, "
                     f"body edge to {module.ref} body edge (Fab outline): {lst}")]


def check_decoupling(c, fps, module):
    """Capacitors on the pin's net: order by value and trace length to the pin.
    Distance = trace from the module pin to the capacitor pad (routed or
    estimated edge-to-edge), the quantity 'near the pin' is really about."""
    pins = pin_numbers(c)
    if not pins:
        return [("SKIP", "no pin number in nets_pins")]
    pad = next((p for p in module.pads if p["num"] == pins[0]), None)
    if not pad or is_unconnected(pad["net"]):
        return [("SKIP", f"pin {pins[0]} not connected on this board")]
    net = pad["net"]
    caps = []
    for ref, fp in fps.items():
        if not ref.startswith("C") or is_dnp(fp):
            continue
        ns = fp.nets()
        if net in ns and any(is_ground(n) for n in ns):
            val = parse_value(fp.value)
            if val is None:
                continue
            cpad = next(p for p in fp.pads if p["net"] == net)
            L, _, routed = hop(pad, cpad)        # direct trace on the same net
            caps.append((val, ref, L, routed, cpad))
    if not caps:
        return [("WARN", f"no decoupling capacitor found on {net.split('/')[-1]}")]

    results = []
    far = [x for x in caps if x[2] > LOCAL_RADIUS_MM]          # other circuits
    caps = [x for x in caps if x[2] <= LOCAL_RADIUS_MM]        # local decoupling
    if far:
        results.append(("INFO", "ignored (farther than %g mm): " % LOCAL_RADIUS_MM
                        + ", ".join(f"{x[1]} {fmt_cap(x[0])} {x[2]:.1f} mm" for x in far)))
    if not caps:
        return results + [("WARN", "no capacitor within %g mm of the pin" % LOCAL_RADIUS_MM)]
    caps.sort(key=lambda x: x[0])   # smallest value first
    mode = "routed" if all(x[3] for x in caps) else "estimated edge-to-edge"
    listing = ", ".join(f"{x[1]} {fmt_cap(x[0])} {x[2]:.1f} mm" for x in caps)
    results.append(("INFO", f"trace from {pad_label(pad)} ({mode}): {listing}"))

    dists = [x[2] for x in caps]
    if all(dists[i] <= dists[i + 1] + 0.2 for i in range(len(dists) - 1)):  # 0.2 mm tolerance
        results.append(("OK", "smallest capacitor closest to the pin (descending order)"))
    else:
        results.append(("WARN", "capacitor order is not 'smallest closest to the pin'"))

    v = c.get("value") or {}
    lim_s = v.get("max_distance_smallest_cap_mm") or v.get("max_distance_mm_smallest")
    lim_l = v.get("max_distance_largest_cap_mm")
    if lim_s is not None:
        x = caps[0]
        results.append(("OK" if x[2] <= lim_s else "WARN",
                        f"smallest cap {x[1]} pad {x[4]['num']}: {x[2]:.1f} mm of trace "
                        f"from {pad_label(pad)} (limit {lim_s} mm)"))
    if lim_l is not None:
        x = caps[-1]
        results.append(("OK" if x[2] <= lim_l else "WARN",
                        f"largest cap {x[1]} pad {x[4]['num']}: {x[2]:.1f} mm of trace "
                        f"from {pad_label(pad)} (limit {lim_l} mm)"))
    return results


def check_tvs_order(c, fps, module):
    """Power path: TVS first, then the capacitors, then the pin.
    The TVS on a supply net should be farther (along the trace) from the
    module pin than every local decoupling capacitor."""
    out = []
    for pad in module.pads:
        if is_ground(pad["net"]) or is_unconnected(pad["net"]):
            continue
        tvs, caps = [], []
        for ref, fp in fps.items():
            ns = fp.nets()
            if pad["net"] not in ns or not any(is_ground(n) for n in ns) or is_dnp(fp):
                continue
            q = next(x for x in fp.pads if x["net"] == pad["net"])
            L = hop(pad, q)[0]
            if ref.startswith("D"):
                tvs.append((L, ref))
            elif ref.startswith("C") and L <= LOCAL_RADIUS_MM:
                caps.append((L, ref))
        if not tvs or not caps:
            continue
        name = pad["net"].split("/")[-1]
        dt, dc = min(tvs), max(caps)
        if dt[0] >= dc[0] - 0.2:
            out.append(("OK", f"{name}: TVS {dt[1]} at {dt[0]:.1f} mm of trace from "
                              f"{pad_label(pad)}, beyond the farthest capacitor {dc[1]} ({dc[0]:.1f} mm)"))
        else:
            out.append(("WARN", f"{name}: TVS {dt[1]} at {dt[0]:.1f} mm is closer to "
                                f"{pad_label(pad)} than {dc[1]} ({dc[0]:.1f} mm): "
                                "supply may not pass the TVS first"))
    return out or [("SKIP", "no TVS + capacitor pair found on module supply pins")]


def check_rf_length(c, fps, module, rf):
    """RF trace length from RF_IN to the antenna feed, along the signal path
    (shortest branch, e.g. through the SAW bypass if it is shorter)."""
    net, parts, antenna = rf[:3]
    if not antenna:
        return [("SKIP", "antenna connector not found on the RF chain")]
    start = next(p for p in module.pads if p["net"] == net)
    path = signal_path(fps, start, antenna.pads)
    if not path:
        return [("SKIP", f"no signal path from {pad_label(start)} to {antenna.ref}")]
    # Part of the trace under the antenna body: fixed by the antenna size
    inside = length_inside_box(path["polys"], antenna.bbox())
    outside = path["length"] - inside
    text = (f"{pad_label(start)} → {pad_label(path['end'])}: {describe(path)}; "
            f"{inside:.1f} mm under the antenna body (fixed by its size), "
            f"{outside:.1f} mm outside")
    v = c.get("value") or {}
    limit = v.get("max_length_mm") or v.get("warn_length_mm")
    if limit is None:
        return [("INFO", text)]
    return [("OK" if outside <= limit else "WARN", f"{text}; limit {limit} mm on the outside part")]


def check_rf_part_near(c, fps, module, rf, kind):
    """Proximity of one RF sub-circuit, measured as trace length along the
    signal path (routed or estimated edge-to-edge):
       kind='saw' -> SAW filter near RF_IN
       kind='pi'  -> matching network near the antenna
       kind='tvs' -> RF ESD/TVS near the antenna
    For a large antenna (patch) the trace under its body is not counted."""
    net, parts, antenna = rf[:3]
    limit = (c.get("value") or {}).get("max_distance_mm")
    rf_pad = next(p for p in module.pads if p["net"] == net)

    if kind == "saw":
        cand = [fps[r] for r in parts if r.startswith("FL")
                or (len(fps[r].pads) >= 3 and not r.startswith(("Q", "U")))]
        start = rf_pad
    else:
        if not antenna:
            return [("SKIP", "antenna connector not found on the RF chain")]
        start = antenna.pads[0]
        if kind == "tvs":
            cand = [fps[r] for r in parts if r.startswith("D")]
        else:  # pi network: the 3 two-pad R/C/L parts nearest to the antenna
            cand = [fps[r] for r in parts if r[0] in "RCL" and len(fps[r].pads) == 2]
            cand = sorted(cand, key=lambda f: min(math.dist((start["x"], start["y"]),
                                                            (p["x"], p["y"])) for p in f.pads))[:3]
    if not cand:
        return [("SKIP", f"no {kind.upper()} part found on the RF chain")]

    out = []
    for f in cand:
        # goals: the part's signal pads (never its GND pads)
        goals = [p for p in f.pads if not is_ground(p["net"]) and not is_unconnected(p["net"])]
        path = signal_path(fps, start, goals, skip_refs={f.ref})
        if not path:
            out.append(("SKIP", f"{f.ref}: no signal path from {pad_label(start)}"))
            continue
        L = path["length"]
        note = ""
        if kind != "saw":
            under = length_inside_box(path["polys"], antenna.bbox())
            if under > 0.05:
                L -= under
                note = f" ({under:.1f} mm under the antenna body not counted)"
        dnp = " (DNP)" if is_dnp(f) else ""
        text = (f"{pad_label(path['end'])}{dnp} ← {pad_label(start)}: "
                f"{L:.1f} mm {path_mode(path)}"
                f"{' via ' + ', '.join(path['parts']) if path['parts'] else ''}{note}")
        if limit is None:
            out.append(("INFO", text))
        else:
            out.append(("OK" if L <= limit else "WARN", f"{text} (limit {limit} mm)"))
    return out


def check_rf_isolation(c, fps, module, rf):
    """RF chain and antenna away from MCUs, crystals and other radios."""
    net, parts, antenna = rf[:3]
    limit = (c.get("value") or {}).get("min_distance_mm")
    # Noise sources: crystals/oscillators (Y*, X*) and ICs with many pins (MCUs)
    sources = [f for r, f in fps.items()
               if r != module.ref and (r.startswith(("Y", "X"))
                                       or (r.startswith("U") and len(f.pads) >= 16))]
    if not sources:
        return [("OK", "no MCU or crystal on this board near the RF chain")]
    out = []
    rf_parts = [fps[r] for r in parts]
    for s in sources:
        d = min(box_distance(s.bbox(), p.bbox()) for p in rf_parts)
        if limit is None:
            out.append(("INFO", f"{s.ref} ({s.value}) {d:.1f} mm from the RF chain"))
        else:
            out.append(("OK" if d >= limit else "WARN",
                        f"{s.ref} ({s.value}) {d:.1f} mm from the RF chain (min {limit} mm)"))
    return out


def check_pin_pullup(c, fps, module):
    """Pull-up resistor close to a module pin (e.g. D_SEL): trace length."""
    pins = pin_numbers(c)
    if not pins:
        return [("SKIP", "no pin number in nets_pins")]
    pad = next((p for p in module.pads if p["num"] == pins[0]), None)
    if not pad or is_unconnected(pad["net"]):
        return [("SKIP", f"pin {pins[0]} not connected on this board: nothing to place")]
    limit = (c.get("value") or {}).get("max_distance_mm")
    res = []
    for r, f in fps.items():
        if r.startswith("R") and pad["net"] in f.nets():
            q = next(x for x in f.pads if x["net"] == pad["net"])
            L, _, routed = hop(pad, q)
            res.append((L, r, routed))
    if not res:
        return [("WARN", f"no resistor on {pad_label(pad)}")]
    L, r, routed = min(res)
    text = f"{r}: {L:.1f} mm {'routed' if routed else 'estimated edge-to-edge'} from {pad_label(pad)}"
    if limit is None:
        return [("INFO", text)]
    return [("OK" if L <= limit else "WARN", f"{text} (limit {limit} mm)")]


# ===========================================================================
# 6. Dispatcher: choose the check for each placement constraint
# ===========================================================================

def dispatch(c, fps, module, rf):
    """Pick a check from category + description keywords."""
    cat = c.get("category", "")
    desc = (c.get("description", "") + " " + " ".join(c.get("nets_pins", []))).lower()

    def has(*words):
        """True if any of the words appears as a whole word in the description."""
        return any(re.search(rf"\b{re.escape(w)}\b", desc) for w in words)

    if cat == "keepout":
        return check_keepout(c, fps, module)
    if cat == "decoupling":
        return check_decoupling(c, fps, module)
    if has("tvs") and (has("vcc") or has("v_bckp")):
        return check_tvs_order(c, fps, module)
    if rf[0] is None and (has("rf") or has("antenna") or has("saw")):
        return [("SKIP", "RF_IN not connected on this board")]
    if cat == "length" and has("rf"):
        return check_rf_length(c, fps, module, rf)
    if cat == "isolation" and (has("rf") or has("antenna")):
        return check_rf_isolation(c, fps, module, rf)
    if has("saw") and cat == "placement" and not has("share"):
        return check_rf_part_near(c, fps, module, rf, "saw")
    if (has("tvs") or has("esd")) and cat == "placement":
        return check_rf_part_near(c, fps, module, rf, "tvs")
    if (has("pi") or has("matching")) and cat == "placement":
        return check_rf_part_near(c, fps, module, rf, "pi")
    if has("pull-up", "pullup"):
        return check_pin_pullup(c, fps, module)
    return [("SKIP", "no automatic check for this constraint yet: verify by eye")]


# ===========================================================================
# 7. User decisions (Fix / Ignore) and report
# ===========================================================================

# Row colours by status; FIX and IGNORED come from the user's saved decisions
COLORS = {"OK": "#d8f0d8", "WARN": "#ffd9a8", "FIX": "#ffc0c0", "IGNORED": "#e8e8e8",
          "INFO": "#e6eefc", "SKIP": "#f4f4f4"}


def decision_key(cid, text):
    """Stable key for one WARN row: constraint id + text without numbers.
    Numbers are removed so a decision survives small placement changes
    (e.g. 'C5 at 4.2 mm' and 'C5 at 4.0 mm' get the same key)."""
    return cid + "|" + re.sub(r"\d+(\.\d+)?", "#", text)


def decisions_name(board, ref):
    """File name the report saves, e.g. 'Quectel_LC76G_U2_decisions.json'."""
    return f"{Path(board).stem}_{ref}_decisions.json"


def load_decisions(board, ref):
    """Look for the decisions file next to the board, then in the user's
    Downloads folder (where the browser saves it), so the user never has to
    move files. If the browser renamed it ('... (1).json'), take the newest."""
    stem = Path(decisions_name(board, ref)).stem
    places = [Path(board).resolve().parent, Path.home() / "Downloads"]
    found = []
    for folder in places:
        if folder.is_dir():
            found += list(folder.glob(stem + "*.json"))
    if not found:
        return {}, None
    newest = max(found, key=lambda f: f.stat().st_mtime)   # latest save wins
    try:
        data = json.loads(newest.read_text(encoding="utf-8"))
        return data.get("decisions", {}), newest
    except (ValueError, OSError):
        return {}, newest


def apply_decisions(rows, decisions):
    """Turn WARN into FIX or IGNORED where the user already decided."""
    out = []
    for c, results in rows:
        new = []
        for status, text in results:
            d = decisions.get(decision_key(c["id"], text)) if status == "WARN" else None
            new.append(({"fix": "FIX", "ignore": "IGNORED"}.get(d, status), text))
        out.append((c, new))
    return out


def write_report(path, board, module, rows, rf, decisions_file):
    """HTML report with Fix / Ignore buttons on every WARN-type row and a
    Save button that downloads the decisions as JSON."""
    body = []
    for c, results in rows:
        src = ", ".join(f"{s.get('document')} p.{s.get('page')}"
                        for s in c.get("source", []) if isinstance(s, dict)) \
            if isinstance(c.get("source"), list) else html.escape(str(c.get("source", "")))
        first = True
        for status, text in results:
            key = decision_key(c["id"], text)
            # Buttons only where there is something to decide
            if status in ("WARN", "FIX", "IGNORED"):
                sel = {"FIX": "fix", "IGNORED": "ignore"}.get(status, "")
                buttons = (f'<td class="dec" data-key="{html.escape(key)}" data-sel="{sel}">'
                           '<button data-v="fix">Fix</button> '
                           '<button data-v="ignore">Ignore</button></td>')
            else:
                buttons = "<td></td>"
            body.append(
                f'<tr style="background:{COLORS[status]}">'
                + (f'<td rowspan="{len(results)}">{c["id"]}</td>'
                   f'<td rowspan="{len(results)}">{html.escape(c.get("description", ""))}'
                   f'<br><small>{c.get("origin", "")} · {src}</small></td>' if first else "")
                + f"<td><b>{status}</b></td><td>{html.escape(text)}</td>{buttons}</tr>")
            first = False
    counts = {s: sum(1 for _, r in rows for st, _ in r if st == s) for s in COLORS}
    chain = " → ".join(n.split("/")[-1] for n in rf[3]) if rf[3] else "not found"
    fname = decisions_name(board, module.ref)
    loaded = f"Decisions loaded from: {html.escape(str(decisions_file))}" if decisions_file \
        else "No saved decisions yet."
    page = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>Placement check {html.escape(module.ref)}</title>
<style>body{{font-family:sans-serif;font-size:13px}}table{{border-collapse:collapse}}
td,th{{border:1px solid #bbb;padding:4px;vertical-align:top}}th{{background:#ddd}}
button{{cursor:pointer}} button.on{{background:#333;color:#fff}}
#save{{font-size:15px;padding:6px 16px;margin:10px 0}}</style></head><body>
<h2>Placement check — {html.escape(module.ref)} ({html.escape(module.value)})</h2>
<p>Board: {html.escape(str(board))}<br>
{' · '.join(f'{k} {v}' for k, v in counts.items() if v)}<br>
RF chain nets: {html.escape(chain)}<br>{loaded}</p>
<p>For each warning choose <b>Fix</b> (you will change the placement) or <b>Ignore</b>
(it is fine as it is), then press <b>Save</b>. The next run reads the decisions automatically.</p>
<button id="save">Save decisions</button>
<table><tr><th>id</th><th>constraint</th><th>status</th><th>measured</th><th>decision</th></tr>
{''.join(body)}</table>
<script>
// Toggle Fix / Ignore on each row (click again to clear)
document.querySelectorAll("td.dec").forEach(td => {{
  const paint = () => td.querySelectorAll("button").forEach(
      b => b.classList.toggle("on", b.dataset.v === td.dataset.sel));
  td.querySelectorAll("button").forEach(b => b.onclick = () => {{
    td.dataset.sel = (td.dataset.sel === b.dataset.v) ? "" : b.dataset.v;
    paint();
  }});
  paint();   // show decisions loaded from the previous run
}});
// Save: collect the choices and download them as a JSON file
document.getElementById("save").onclick = () => {{
  const decisions = {{}};
  document.querySelectorAll("td.dec").forEach(td => {{
    if (td.dataset.sel) decisions[td.dataset.key] = td.dataset.sel;
  }});
  const blob = new Blob([JSON.stringify({{module: "{html.escape(module.ref)}",
      saved: new Date().toISOString(), decisions}}, null, 1)], {{type: "application/json"}});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "{fname}";
  a.click();
}};
</script></body></html>"""
    Path(path).write_text(page, encoding="utf-8")


# ===========================================================================
# 8. Main
# ===========================================================================

def main():
    ap = argparse.ArgumentParser(description="Check component placement against datasheet constraints")
    ap.add_argument("board", help=".kicad_pcb file (only read, never modified)")
    ap.add_argument("constraints", help="constraints JSON from extract_constraints.py")
    ap.add_argument("--ref", required=True, help="reference of the component, e.g. U2")
    args = ap.parse_args()

    # Windows consoles (cp1252) cannot print ≈ or →: force UTF-8 output
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

    fps, tracks = load_board(args.board)
    TRACKS.update(tracks)        # used by the signal-path functions
    for f in fps.values():       # pads grouped by net, for routed lengths
        for pd in f.pads:
            if pd["net"]:
                PADS_BY_NET.setdefault(pd["net"], []).append(pd)
    if args.ref not in fps:
        sys.exit(f"{args.ref} not found on the board")
    module = fps[args.ref]
    data = json.loads(Path(args.constraints).read_text(encoding="utf-8"))

    # RF chain, if the module has a pin whose net name contains RF_IN
    rf_pad = next((p for p in module.pads if "RF_IN" in p["net"].upper()), None)
    if rf_pad:
        nets, parts = rf_chain(fps, module, rf_pad["net"])
        antenna = find_antenna(fps, parts)
        rf = (rf_pad["net"], parts, antenna, nets)
    else:
        rf = (None, set(), None, [])

    # Run every placement_check constraint
    rows = []
    for c in data.get("constraints", []):
        if c.get("phase") != "placement_check":
            continue
        try:
            results = dispatch(c, fps, module, rf)
        except Exception as e:      # one failing check must not stop the report
            results = [("SKIP", f"check error: {e}")]
        rows.append((c, results))

    # Apply the user's previous Fix / Ignore decisions, if any
    decisions, dfile = load_decisions(args.board, args.ref)
    rows = apply_decisions(rows, decisions)
    if dfile:
        print(f"Decisions loaded: {dfile}")

    # Terminal summary
    for c, results in rows:
        for status, text in results:
            print(f"{status:7} {c['id']}  {text}")
    # one report per component, so several components of a board do not overwrite each other
    out = Path(args.board).with_name(f"{Path(args.board).stem}_{args.ref}_placement_report.html")
    write_report(out, args.board, module, rows, rf, dfile)
    print(f"\nReport: {out}")


if __name__ == "__main__":
    main()
