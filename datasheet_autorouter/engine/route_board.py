#!/usr/bin/env python3
"""
route_board.py  (version 2)
===========================
Our own PCB autorouter for KiCad 10 boards, any number of copper layers,
no external tools. Prototype of the router that will live inside the
KiCad plugin; there the options below will be a settings window.

Ideas taken from established routers (Freerouting, KiCadRoutingTools,
Eagle/Fusion autorouter):
  * A* search whose state includes the DIRECTION of travel, so turns can
    be charged: straight is cheap, 45-degree turns cost, 90-degree turns
    cost more, sharper turns are forbidden -> straight, tidy tracks
  * octilinear tracks only (0 / 45 / 90 degrees)
  * a PREFERRED DIRECTION per layer with a "wrong-way" cost. Defaults:
    2 layers -> top in any direction, bottom = ground pour used only for
    short bridges (expensive); 4+ layers -> inner planes next to the outer
    layers, signal layers alternating horizontal / vertical
  * layer roles: signal / plane / unused, and a per-layer cost factor
  * expensive vias, a ground return (stitching) via next to every signal via
  * critical nets first (RF, supply chains, via-limited), then the rest
  * rip-up and reroute: a connection that cannot be made rips up the
    non-critical nets in its way and those nets are routed again later
  * tracks start and end exactly at pad centres, entering pads straight

Inputs
  board.kicad_pcb            placed components, no tracks needed
  rules.kicad_dru (optional) from generate_rules.py: widths, via limits
  <board>_router_options.json  created with defaults on the first run;
                             edit it and run again (future: settings window)
Output
  <board>_routed.kicad_pcb   a COPY with tracks, vias and GND zones

Usage
  python route_board.py board.kicad_pcb [rules.kicad_dru] --ref U2
"""

import argparse
import fnmatch
import heapq
import json
import itertools
import math
import os
import re
import sys
import time
import uuid
from pathlib import Path

import numpy as np
from scipy.ndimage import distance_transform_edt, label as nd_label

from check_placement import (load_board, rf_chain, is_ground, is_unconnected,
                             parse, tokenize, children, child, pad_poly,
                             parse_value, is_dnp, inside_poly, point_seg_dist,
                             read_keepouts, point_in_polygon, read_edges, read_user_areas)
from verify_routing import seg_poly, seg_seg
from check_placement import point_seg_dist as point_seg
try:                                    # compiled A* (pip install numba); falls back to Python
    from astar_fast import FastAStar, HAVE_NUMBA
except ImportError:
    HAVE_NUMBA = False

EMPTY, BLOCK = -1, -2          # grid values: free cell / edge or keep-out

# 8 directions, 45 degrees apart: (d_row, d_col). Row grows downwards.
DIRS = [(0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1), (-1, 0), (-1, 1)]
HORIZONTAL, VERTICAL = {0, 4}, {2, 6}


# ===========================================================================
# 1. Options (future: settings window in the KiCad plugin)
# ===========================================================================

# Net names that normally carry a supply voltage (used when no datasheet
# constraint says which pins are supply pins)
SUPPLY_RE = re.compile(r"(^|[/_ ])([+-]?\d+(\.\d+)?V\d*[A-Za-z]*|VCC[\w.]*|VDD[\w.]*|VEE\w*|VSS\w*|AVDD|DVDD|VBAT\w*|"
                       r"VBUS|VIN|VSYS|VREF\w*|PWR\w*)$", re.I)


def is_supply(net):
    """True when the net name looks like a supply rail (+5V, -5V, 3V3, VCC...)."""
    return bool(SUPPLY_RE.search(net))


# Pin names that mark a supply pin of a regulator, DC-DC module or connector
PIN_SUPPLY_RE = re.compile(r"^[+-]?V(IN|OUT|CC|DD|EE|BUS|BAT|SYS)\w*$|^[+-]VS$|^VBUS$", re.I)


def supply_nets(fps):
    """Every supply net of the board: by its own name, or because one of its
    pads is a supply pin by name (+Vin, -Vout, VBUS, VCC...). Ground excluded."""
    out = set()
    for f in fps.values():
        for p in f.pads:
            n = p["net"]
            if n and not is_ground(n) and (is_supply(n) or PIN_SUPPLY_RE.match(str(p.get("func") or ""))):
                out.add(n)
    return out


def board_copper_layers(path):
    """Copper layers in physical order: F.Cu, In1.Cu, In2.Cu, ..., B.Cu."""
    tree = parse(tokenize(Path(path).read_text(encoding="utf-8")))
    names = [l[1] for l in child(tree, "layers")[1:] if isinstance(l, list) and str(l[1]).endswith(".Cu")]
    inner = sorted([n for n in names if n.startswith("In")], key=lambda n: int(re.findall(r"\d+", n)[0]))
    return [n for n in ["F.Cu"] if n in names] + inner + [n for n in ["B.Cu"] if n in names]


def board_layer_types(path):
    """The type KiCad stores for every copper layer: {name: 'signal' |
    'power' | 'mixed' | 'jumper'} (Board Setup > Board Editor Layers)."""
    tree = parse(tokenize(Path(path).read_text(encoding="utf-8")))
    return {l[1]: (l[2] if len(l) > 2 else "signal") for l in child(tree, "layers")[1:]
            if isinstance(l, list) and str(l[1]).endswith(".Cu")}


def default_options(layers):
    """Sensible defaults, like other autorouters ship with."""
    opts = {
        "_help": "Edit and run again. role: signal | plane | unused; direction: H | V | any; "
                 "cost: extra price per mm on that layer (1 = normal).",
        "grid_mm": 0.1,
        "clearance_mm": 0.2,
        "track_width_mm": 0.2,
        "via_diameter_mm": 0.6,
        "via_drill_mm": 0.3,
        "edge_clearance_mm": 0.3,
        "costs": {
            "via": 30.0,           # one via costs like 3 mm of track (grid 0.1)
            "wrong_way": 0.25,     # extra factor against the layer direction (0.25: a via pair pays off only after ~24 mm)
            "diagonal": 0.3,       # extra factor for 45-degree steps
            "pad_escape": 6.0,         # per step across the exit corridor of a fine-pitch pin of
                                       # another net: nobody fences a pin in before it is routed
            "pad_escape_mm": 1.0,      # length of that corridor beyond the pad edge
            "pad_escape_max_pad_mm": 0.45,  # pads narrower than this are 'fine pitch'
            "short_hop_mm": 3.0,       # pad pairs of one net closer than this are joined first of all
            "parallel_overlap": 1.5,   # per step running right over/under a track of another net on a
                                       # facing signal layer (no plane in between): crossing is cheap,
                                       # running parallel on top of it is expensive
            "turn_45": 6.0,        # price of a 45-degree bend (in grid steps): fewer useless doglegs
            "turn_90": 8.0,        # price of a 90-degree bend
            "keep_clear_own_layer": 20.0,  # per step under a 'solid ground' component, on its own layer
            "keep_clear_plane": 3.0,       # per step under it on the other layers
            "keep_clear_via": 15.0,        # extra price of a via under it
            "keep_clear_pad_zone_mm": 1.2, # own nets: free only this close to their own pads
        },
        "keep_clear_margin_mm": 0.5,
        "chamfer_mm": 1.0,
        "neck_length_mm": 0.5,     # narrow part beyond the pad edge when a track must neck down
        "neck_min_wide_mm": 1.0,   # wide pieces shorter than this between necks become narrow
        "rf_neck_max_fraction": 0.05,  # RF: narrow length above this fraction of lambda -> WARNING
        "rf_ground_gap_mm": 0.15,  # RF track to ground pour gap used for the impedance estimate
        "rf_frequency_mhz": None,  # if not given by the datasheet constraints         # 90-degree corners are cut at 45 degrees, up to this length
        # Rip-up: nets in the way of a connection that does not fit are taken
        # away and routed again at once; the change is kept only if they all
        # come back complete (otherwise the board is restored).
        "rip_up": {"enabled": True,
                   "max_rip_ups": 150,        # attempts per run
                   "max_nets_at_once": 6,     # nets moved for one connection
                   "max_depth": 2,            # a moved net may itself move others, this deep
                   "max_per_net": 6},         # times one net may be moved
        "search": {
            "max_expansions": 5000000,  # per connection: stop instead of freezing the PC (memory is preallocated)
            "heuristic_weight": 1.3,    # >1 faster (greedier), 1 = shortest paths, slower
            "probe_expansions": 150000,  # first, cheap attempt; if it runs out, reachability is checked
            "retry_factor": 4,          # a failed connection is retried with 4x the iterations
        },
        "stitching_vias": True,    # GND return via near signal vias
        "stitch_max_mm": 2.0,      # one GND via serves every signal via within this distance
        "gnd_net": "GND",
        # Who gets the free board first:
        #   "signal_first": RF, the signal nets named by the datasheets, the
        #                   other signals, and the supply nets last
        #   "power_first":  RF, supply pins with their decoupling capacitors,
        #                   then the signals
        # Every layer has "use": "any", "power" (supply nets) or "signal".
        # A net on a layer meant for the other kind costs this many times more,
        # so it goes there only for short stretches (reaching its own pads).
        "layer_use_cost": 4.0,
        "critical_via_cost": 6.0,      # via price for critical nets (normal nets: costs.via)
        "priority": "signal_first",
        "passes": 4,               # extra rounds over the nets still open (stops when nothing improves)
        # For a connection that fits in no other way: narrower track near its pads
        "last_resort": {"enabled": True, "min_track_mm": 0.15, "radius_mm": 2.0},
        "gnd_zones": "planes_or_all",   # zones on plane layers, or on all layers if none
        "layers": {},
    }
    n = len(layers)
    if n <= 2:
        # 2 layers: route on top in any direction; the bottom stays a ground
        # pour and is used only for short bridges (high cost per mm), so the
        # return path under the tracks stays as continuous as possible
        for i, name in enumerate(layers):
            opts["layers"][name] = {"role": "signal", "direction": "any",
                                    "cost": 1.0 if i == 0 else 4.0}
    else:
        # 4+ layers: the layers next to the outer ones are planes (ground /
        # power). Signal layers are free in any direction: a layer change is
        # made only for an obstacle or to avoid a long detour. A preferred
        # direction (H / V) can still be set per layer for dense boards.
        planes = {1, n - 2}
        for i, name in enumerate(layers):
            if i in planes:
                opts["layers"][name] = {"role": "plane", "direction": "any", "cost": 1.0}
            else:
                opts["layers"][name] = {"role": "signal", "direction": "any", "cost": 1.0}
    return opts


def find_project(board, explicit=None):
    """Locate the KiCad project file (.kicad_pro) that belongs to a board.

    Order: the file given on the command line, the file with the same name
    as the board, the same name without the _notracks / _routed suffixes of
    our test copies, and finally the only .kicad_pro in the board's folder."""
    if explicit:
        return Path(explicit)
    b = Path(board)
    stem = b.stem
    for cand in (stem, re.sub(r"(_notracks|_routed)+$", "", stem)):
        f = b.with_name(cand + ".kicad_pro")
        if f.exists():
            return f
    found = sorted(b.parent.glob("*.kicad_pro"))
    return found[0] if len(found) == 1 else None


def read_project(path):
    """Design values the user already set in KiCad (Board Setup > Net Classes).

    Returns {"default": {clearance, track_width, via_diameter, via_drill},
             "classes": {name: {...}}, "patterns": [(pattern, class)],
             "assign": {net: class}}  - or None when there is no project."""
    if not path or not Path(path).exists():
        return None
    pro = json.loads(Path(path).read_text(encoding="utf-8"))
    ns = pro.get("net_settings", {})
    keys = ("clearance", "track_width", "via_diameter", "via_drill", "diff_pair_width", "diff_pair_gap")
    classes = {c.get("name", "Default"): {k: c[k] for k in keys if isinstance(c.get(k), (int, float))}
               for c in ns.get("classes", [])}
    assign = {}
    for net, cl in (ns.get("netclass_assignments") or {}).items():
        assign[net] = cl[0] if isinstance(cl, list) and cl else cl
    edge = pro.get("board", {}).get("design_settings", {}).get("rules", {}).get("min_copper_edge_clearance")
    return {"default": classes.get("Default", {}), "classes": classes, "edge_clearance": edge,
            "patterns": [(q.get("pattern", ""), q.get("netclass", "")) for q in ns.get("netclass_patterns") or []],
            "assign": assign}


def ipc2221_width(amps, rise_c=10.0, copper_um=35.0, internal=False):
    """Track width (mm) that carries 'amps' with a temperature rise of
    'rise_c' degrees, IPC-2221: I = k * dT^0.44 * A^0.725, A in square mils,
    k = 0.048 for outer layers, 0.024 for inner layers."""
    if amps <= 0:
        return 0.0
    k = 0.024 if internal else 0.048
    area_mil2 = (amps / (k * rise_c ** 0.44)) ** (1 / 0.725)
    thick_mil = copper_um / 25.4
    return area_mil2 / thick_mil * 0.0254


def find_diff_pairs(nets):
    """Differential pairs by name, with KiCad's rule: two nets whose names
    differ only in the last character, '+'/'-' or 'P'/'N' (USB_D+ / USB_D-,
    LVDS_P / LVDS_N). Returns [(positive, negative)]."""
    names = set(nets)
    out = []
    for n in sorted(names):
        for pos, neg in (("+", "-"), ("P", "N")):
            if n.endswith(pos) and len(n) > 1 and n[:-1] + neg in names:
                out.append((n, n[:-1] + neg))
    return out


def class_of(net, project):
    """Net class of a net according to the project (explicit assignment
    first, then the wildcard patterns), or 'Default'."""
    if net in project["assign"]:
        return project["assign"][net]
    for pattern, cls in project["patterns"]:
        if fnmatch.fnmatchcase(net, pattern):
            return cls
    return "Default"


def layer_use_from_board(board, defaults):
    """Take the purpose of each layer from the layer types of the board.

    KiCad creates every layer as 'signal', so that alone says nothing. As
    soon as the user has marked at least one layer as 'power' (or 'mixed'),
    the types are a statement: power -> supply nets, signal -> signals,
    mixed -> anything. Returns a note for the log, or None."""
    types = board_layer_types(board)
    if all(t == "signal" for t in types.values()):
        return None
    # KiCad 'power' is a plane layer (a zone covers it): a ground plane here.
    # 'mixed' is where the supply tracks go, 'signal' is for signals.
    for name, lay in defaults["layers"].items():
        t = types.get(name, "signal")
        if t == "power":
            lay["role"], lay["use"] = "plane", "any"
        else:
            lay["role"] = "signal" if lay.get("role") == "plane" else lay.get("role", "signal")
            lay["use"] = {"mixed": "power", "signal": "signal"}.get(t, "any")
    return "Layer purposes from the board (Board Setup > Board Editor Layers): " + ", ".join(
        f"{n} = {defaults['layers'][n]['use']}" for n in defaults["layers"])


def load_options(board, layers, project=None):
    """Read <board>_router_options.json, creating it with defaults if missing.
    Missing keys (e.g. a layer added later) are filled from the defaults.
    When the options file is created, track width, clearance and via size
    are taken from the Default net class of the KiCad project, if any."""
    path = Path(board).with_name(Path(board).stem + "_router_options.json")
    defaults = default_options(layers)
    for lay in defaults["layers"].values():
        lay.setdefault("use", "any")               # what the layer is for: any / power / signal
    if not path.exists():
        note = layer_use_from_board(board, defaults)
        if note:
            print(note)
    if project and not path.exists():
        d = project["default"]
        for key, opt in (("clearance", "clearance_mm"), ("track_width", "track_width_mm"),
                         ("via_diameter", "via_diameter_mm"), ("via_drill", "via_drill_mm")):
            if d.get(key, 0) > 0:
                defaults[opt] = d[key]
        if isinstance(project.get("edge_clearance"), (int, float)) and project["edge_clearance"] > 0:
            defaults["edge_clearance_mm"] = project["edge_clearance"]     # copper to edge / slots
        print("Defaults from the KiCad project: " + ", ".join(
            f"{k} {defaults[k]} mm" for k in ("track_width_mm", "clearance_mm", "via_diameter_mm", "via_drill_mm",
                                               "edge_clearance_mm")))
    if path.exists():
        user = json.loads(path.read_text(encoding="utf-8"))
        for k, v in defaults.items():
            if isinstance(v, dict):
                merged = dict(v)
                merged.update(user.get(k, {}))
                user[k] = merged
            else:
                user.setdefault(k, v)
        for name in layers:                      # keep only existing layers
            user["layers"].setdefault(name, defaults["layers"][name])
        user["layers"] = {n: user["layers"][n] for n in layers}
        opts = user
    else:
        opts = defaults
        path.write_text(json.dumps(opts, indent=2), encoding="utf-8")
        print(f"Created {path.name} with default options (edit it to change the router)")
    return opts, path


def read_rules(path):
    """Per-net settings from the generated .kicad_dru:
    {net: {"width": mm, "max_vias": n}}"""
    rules = {}
    if not path:
        return rules
    for block in re.split(r"\n(?=\(rule )", Path(path).read_text(encoding="utf-8")):
        nets = re.findall(r"A\.NetName == '([^']+)'", block)
        if not nets:
            continue
        opt = re.search(r"\(opt ([\d.]+)mm\)", block)
        mn = re.search(r"track_width \(min ([\d.]+)mm\)", block)
        vias = re.search(r"via_count \(max (\d+)\)", block)
        soft = "(severity warning)" in block      # interpreted / existing-work rule
        for n in nets:
            r = rules.setdefault(n, {})
            if opt:
                r["width"] = float(opt.group(1))
            elif mn:
                r["width"] = max(r.get("width", 0), float(mn.group(1)))
            if vias:
                r["max_vias"] = int(vias.group(1))
                r["max_vias_soft"] = soft
    return rules


# ===========================================================================
# 2. Board outline and grid
# ===========================================================================

def board_outline(path):
    """Bounding box of the board edge (gr_* items on Edge.Cuts)."""
    tree = parse(tokenize(Path(path).read_text(encoding="utf-8")))
    xs, ys = [], []
    for item in tree:
        if isinstance(item, list) and item and str(item[0]).startswith("gr_"):
            layer = child(item, "layer")
            if layer and layer[1] == "Edge.Cuts":
                for key in ("start", "end", "mid", "center"):
                    k = child(item, key)
                    if k:
                        xs.append(float(k[1]))
                        ys.append(float(k[2]))
    if not xs:
        sys.exit("No board outline (Edge.Cuts) found")
    return min(xs), min(ys), max(xs), max(ys)


class Grid:
    """N copper layers as integer grids: cell = net id of the copper there,
    EMPTY or BLOCK. The origin is aligned to the step so that pads placed on
    round coordinates fall on cell centres."""

    def __init__(self, box, step, n_layers, edge_clear):
        x0, y0, x1, y1 = box
        self.step = step
        self.x0 = math.floor(x0 / step) * step
        self.y0 = math.floor(y0 / step) * step
        self.nx = int(math.ceil((x1 - self.x0) / step)) + 1
        self.ny = int(math.ceil((y1 - self.y0) / step)) + 1
        self.L = n_layers
        self.owner = np.full((n_layers, self.ny, self.nx), EMPTY, dtype=np.int32)
        m = max(1, int(math.ceil(edge_clear / step)))
        self.owner[:, :m, :] = BLOCK
        self.owner[:, -m:, :] = BLOCK
        self.owner[:, :, :m] = BLOCK
        self.owner[:, :, -m:] = BLOCK

    def cell(self, x, y):
        return int(round((y - self.y0) / self.step)), int(round((x - self.x0) / self.step))

    def world(self, r, c):
        return round(self.x0 + c * self.step, 6), round(self.y0 + r * self.step, 6)

    def poly_cells(self, poly, grow=0.0):
        """Cells whose centre is inside a convex polygon grown by 'grow' mm."""
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        r0, c0 = self.cell(min(xs) - grow, min(ys) - grow)
        r1, c1 = self.cell(max(xs) + grow, max(ys) + grow)
        out = []
        for r in range(max(r0, 0), min(r1, self.ny - 1) + 1):
            for c in range(max(c0, 0), min(c1, self.nx - 1) + 1):
                x, y = self.world(r, c)
                if inside_poly((x, y), poly) or (grow > 0 and min(
                        point_seg_dist((x, y), poly[i], poly[(i + 1) % len(poly)])
                        for i in range(len(poly))) <= grow):
                    out.append((r, c))
        return out

    def line_cells(self, a, b):
        """Cells crossed by the straight line between two world points."""
        (r0, c0), (r1, c1) = self.cell(*a), self.cell(*b)
        n = max(abs(r1 - r0), abs(c1 - c0))
        if n == 0:
            return [(r0, c0)]
        return [(round(r0 + (r1 - r0) * k / n), round(c0 + (c1 - c0) * k / n)) for k in range(n + 1)]


def step_table(L, layer_dir, layer_cost, costs):
    """Price of one grid step per layer and direction (wrong-way, diagonal,
    layer cost included). Shared by the Python and the compiled A*."""
    tab = np.zeros((L, 8), dtype=np.float64)
    for l in range(L):
        for d, (dr, dc) in enumerate(DIRS):
            base = math.sqrt(2) * (1 + costs["diagonal"]) if dr and dc else 1.0
            pref = layer_dir[l]
            if pref == "H" and d not in HORIZONTAL:
                base *= 1 + (costs["wrong_way"] if d in VERTICAL else costs["wrong_way"] / 2)
            elif pref == "V" and d not in VERTICAL:
                base *= 1 + (costs["wrong_way"] if d in HORIZONTAL else costs["wrong_way"] / 2)
            tab[l, d] = base * layer_cost[l]
    return tab


# ===========================================================================
# 3. A* with direction in the state
# ===========================================================================

def astar(free, via_ok, sources, goals, layer_ok, layer_dir, layer_cost, costs,
          allow_via, penalty=None, max_expansions=400000, h_weight=1.15, via_extra=None):
    """free[l]  : bool grid, track centre allowed on layer l
    via_ok     : bool grid, a through via fits here
    sources    : list of (l, r, c);  goals: set of (l, r, c)
    layer_dir  : per layer 'H' | 'V' | 'any'
    penalty    : optional float grid per layer added per step (rip-up probe)
    Returns list of (l, r, c) or None."""
    if not goals:
        return None
    L = len(free)
    ny, nx = free[0].shape
    gl = list(goals)
    sample = gl if len(gl) <= 30 else gl[:: len(gl) // 30]
    cmin = min(layer_cost[l] for l in range(L) if layer_ok[l])

    def h(r, c):
        # octile distance to the nearest goal sample, times the cheapest step
        best = float("inf")
        for _, gr, gc in sample:
            dr, dc = abs(gr - r), abs(gc - c)
            best = min(best, max(dr, dc) + 0.41421356 * min(dr, dc))
        return best * cmin * h_weight        # >1 = greedier: faster, slightly longer paths

    # step cost per layer and direction
    step = []
    for l in range(L):
        row = []
        for d, (dr, dc) in enumerate(DIRS):
            base = math.sqrt(2) * (1 + costs["diagonal"]) if dr and dc else 1.0
            pref = layer_dir[l]
            if pref == "H" and d not in HORIZONTAL:
                base *= 1 + (costs["wrong_way"] if d in VERTICAL else costs["wrong_way"] / 2)
            elif pref == "V" and d not in VERTICAL:
                base *= 1 + (costs["wrong_way"] if d in HORIZONTAL else costs["wrong_way"] / 2)
            row.append(base * layer_cost[l])
        step.append(row)
    turn = [0.0, costs["turn_45"], costs["turn_90"]]

    g, prev, heap, n = {}, {}, [], 0
    for l, r, c in sources:
        if layer_ok[l] and free[l][r, c]:
            s = (l, r, c, -1)                       # -1 = no direction yet
            g[s] = 0.0
            heapq.heappush(heap, (h(r, c), n, s))
            n += 1
    expanded = 0
    while heap:
        _, _, node = heapq.heappop(heap)
        expanded += 1
        if expanded > max_expansions:
            return None          # give up: never freeze on an impossible connection
        l, r, c, d = node
        if (l, r, c) in goals:
            path = [(l, r, c)]
            while node in prev:
                node = prev[node]
                path.append(node[:3])
            out = []
            for p in reversed(path):                # remove duplicates from vias
                if not out or out[-1] != p:
                    out.append(p)
            return out
        gd = g[node]
        # same-layer moves
        for nd, (dr, dc) in enumerate(DIRS):
            if d >= 0:
                t = min(abs(nd - d), 8 - abs(nd - d))
                if t > 2:
                    continue                        # no sharp (acute) turns
                tc = turn[t]
            else:
                tc = 0.0
            rr, cc = r + dr, c + dc
            if not (0 <= rr < ny and 0 <= cc < nx) or not free[l][rr, cc]:
                continue
            if dr and dc and not (free[l][r + dr, c] and free[l][r, c + dc]):
                continue                            # do not cut corners
            cost = gd + step[l][nd] + tc
            if penalty is not None:
                cost += penalty[l][rr, cc]
            nb = (l, rr, cc, nd)
            if cost < g.get(nb, float("inf")):
                g[nb] = cost
                prev[nb] = node
                heapq.heappush(heap, (cost + h(rr, cc), n, nb))
                n += 1
        # through via to any other allowed layer
        if allow_via and via_ok[r, c]:
            for l2 in range(L):
                if l2 != l and layer_ok[l2] and free[l2][r, c]:
                    nb = (l2, r, c, -1)
                    cost = gd + costs["via"] + (via_extra[r, c] if via_extra is not None else 0.0)
                    if cost < g.get(nb, float("inf")):
                        g[nb] = cost
                        prev[nb] = node
                        heapq.heappush(heap, (cost + h(r, c), n, nb))
                        n += 1
    return None


# ===========================================================================
# 4. The router
# ===========================================================================

def _plain(o):
    """JSON helper: numpy numbers become ordinary Python numbers."""
    return o.item() if hasattr(o, "item") else str(o)


class Router:
    def __init__(self, board, rules, ref, opts, components=None):
        self.opts = opts
        self.layers = list(opts["layers"].keys())
        self.L = len(self.layers)
        self.role = [opts["layers"][n]["role"] for n in self.layers]
        self.ldir = [opts["layers"][n]["direction"] for n in self.layers]
        self.lcost = [float(opts["layers"][n]["cost"]) for n in self.layers]
        self.use = [opts["layers"][n].get("use", "any") for n in self.layers]   # any / power / signal
        self.costs = {k: float(v) / (1 if k == "via" else 1) for k, v in opts["costs"].items()}
        self.clear = opts["clearance_mm"]
        self.def_w = opts["track_width_mm"]
        self.via_size, self.via_drill = opts["via_diameter_mm"], opts["via_drill_mm"]
        self.rules = rules
        self.fps, _ = load_board(board)
        self.module = self.fps.get(ref)
        self.edge_clear = opts["edge_clearance_mm"]          # copper to board edge / cut-out
        # the grid covers the bounding box of Edge.Cuts; the real contour and
        # the cut-outs are applied afterwards by _block_edges()
        self.grid = Grid(board_outline(board), opts["grid_mm"], self.L, 0.0)
        # net ids
        self.net_id, self.net_name = {}, []
        for f in self.fps.values():
            for p in f.pads:
                if p["net"] and p["net"] not in self.net_id:
                    self.net_id[p["net"]] = len(self.net_name)
                    self.net_name.append(p["net"])
        self.all_pads = [pd for f in self.fps.values() for pd in f.pads]
        self.power_nets = supply_nets(self.fps)              # by net name or by supply pin name
        self.polys = {id(pd): pad_poly(pd) for pd in self.all_pads}
        self.net_pads = {}
        for pd in self.all_pads:
            if pd["net"]:
                self.net_pads.setdefault(pd["net"], []).append(pd)
        self.pad_cells = {}
        self._paint_pads()
        self._block_antennas()
        self._block_edges(board)
        self._block_keepouts(board)
        self.base_owner = self.grid.owner.copy()     # pads + edge + antennas only
        # no via on any pad
        padmask = np.zeros((self.grid.ny, self.grid.nx), dtype=bool)
        for cells in self.pad_cells.values():
            for _, r, c in cells:
                padmask[r, c] = True
        self.pad_dist = distance_transform_edt(~padmask) * self.grid.step
        self._padmask = padmask
        self._via_pad_cache = {}   # net id -> where a via fits as far as the pads go
        # Datasheet constraints per component: [(Footprint, constraints dict)]
        self.components = []
        for cref, data in (components or []):
            if cref in self.fps:
                self.components.append((self.fps[cref], data))
            else:
                print(f"WARNING: {cref} from the constraints is not on the board")
        if self.module is None and self.components:
            self.module = self.components[0][0]
        self._keep_clear()
        self._escape_corridors()
        self.esc_any = [bool(m.any()) for m in self.esc_total]     # which layers have corridors at all
        self._esc_own_set = {}
        self.fast = FastAStar(self.L, self.grid.ny, self.grid.nx) if HAVE_NUMBA else None
        self.steps = step_table(self.L, self.ldir, self.lcost, self.costs)
        self._steps_cache = {tuple(self.lcost): self.steps}     # one table per set of layer costs
        self._cur_lcost, self._cur_steps = self.lcost, self.steps
        self.items = {}            # net -> {"tracks": [(layer_idx, a, b, w)], "vias": [(x, y)]}
        self.protected = set()     # nets never ripped up (critical)
        self.critical = set()      # nets the user wants as short as possible (see _use_layers_for)
        self.critical_order = []   # the same nets in the user's order of priority (first = most important)
        self.crit_relaxed = []     # critical nets whose interpreted via limit was lifted
        self.pair_log = []         # (positive, negative, result text) of every differential pair
        self.pair_centres = []     # (pos, neg, [(layer, centre line)], half spacing, width) of the coupled parts
        # supply nets made as a copper zone: {net: layer index}; their pads
        # only need a short track and a via down to the zone (see plane_drops)
        self.zone_nets = {}
        self.zone_prio = {}        # net -> priority written for its zone (see write_board)
        self.plane_cover = {}      # net -> cells where its plane really is (None = everywhere)
        self._cover_now = None     # the mask of the net being joined to its plane
        self.drops = {}            # id(pad) -> (net, pad, plane layer, tracks, vias) of each pad-to-plane drop
        self.use_orig = list(self.use)     # the user's use of each layer, before any zone
        self._win = None           # search window (rows, cols) while a link is being looked for
        self.pair_layers = None    # layers where the pairs may go (target impedance), None = any
        self.zone_pen = {}         # layer -> (zone outline mask, zone net): only INSIDE it the layer is reserved
        self.iso = {}              # net -> [(rival nets, exclusion mask, constraint id)] ("not parallel")
        for i, n in enumerate(self.layers):
            zn = opts["layers"][n].get("zone_net")
            if zn and zn in self.net_pads:
                self.zone_nets[zn] = i
                self.use[i] = "zone"               # every other net avoids this layer
        self._base_costs = dict(self.costs)
        self._crit_costs = dict(self.costs, via=float(opts.get("critical_via_cost", 6.0)))
        self.necks = []
        self.rf_nets = set()       # length-critical nets (filled by plan())
        self._neck = None          # active neck-down: (narrow width, [(x, y, radius)])
        self.soft_breaks = []      # (net, limit) warning-level via limits exceeded
        self.ripped_log = []
        self.prehops = {}          # net -> [(pad a, pad b, covered cells)] routed by short_hops()
        self.unreachable = 0       # searches stopped early because no path could exist
        self.fail_count = {}       # net -> connections still missing after its last routing
        self.effort = 0            # 0 on the first pass, +1 on every further pass (see _rip_transaction)
        self.rip_tries = 0         # rip-up transactions attempted
        self.rip_skipped = []      # (net, pad, movable nets found) when no transaction was possible
        self.rip_done = []         # (net, [nets moved for it]) for the transactions that were kept
        self._busy = []            # nets being routed further up the call stack (never ripped)
        self.Dall = None           # cached distance-to-any-copper maps (see _free_maps)
        self._bulk = False         # True while everything is being repainted
        self._geom_ver = 0         # bumped whenever copper is added or removed
        self._geom_cache = None    # numpy tables for the exact clearance check
        # Copper already on the board (the user's own work): kept exactly as
        # it is. Same structure as self.items, never ripped up or rewritten.
        self.fixed = self._read_existing(board)
        self._groups_cache = {}    # net -> (version, connected pieces), see _net_groups
        self._ev = None            # open events file (see events_open), None = no events
        self._ev_seen = (set(), set())   # tracks and vias already told to the listener
        self._ev_time = 0.0        # when the copper was last told
        self._stop_file = None     # the router stops cleanly when this file appears
        self._stop_time, self._stopped = 0.0, False
        if self.fixed:
            self._repaint()

    # ---- progress events and clean stop (used by the KiCad plugin) ----------
    def events_open(self, path, stop_file=None):
        """Start telling the progress to a listener.

        Every event is one JSON object on one line, appended to 'path'. The
        listener (the plugin window) reads the new lines a few times per
        second and draws them. The first event describes the board (edge,
        pads, copper already there), so the listener needs no parser."""
        self._stop_file = stop_file
        if not path:
            return
        self._ev = open(path, "a", encoding="utf-8")
        pads = [{"l": sorted(self._pad_layers(pd)), "net": pd["net"],
                 "poly": [[round(x, 3), round(y, 3)] for x, y in self.polys[id(pd)]]}
                for pd in self.all_pads]
        g = self.grid
        x0, y0 = g.world(0, 0)
        x1, y1 = g.world(g.ny - 1, g.nx - 1)
        self.emit({"t": "board", "layers": self.layers, "box": [x0, y0, x1, y1],
                   "edges": [[round(a[0], 3), round(a[1], 3), round(b[0], 3), round(b[1], 3)]
                             for a, b in self.edge_segs],
                   "pads": pads, "via": self.via_size,
                   "fixed": [[l, round(a[0], 3), round(a[1], 3), round(b[0], 3), round(b[1], 3), w]
                             for it in self.fixed.values() for l, a, b, w in it["tracks"]],
                   "fixed_vias": [[round(v[0], 3), round(v[1], 3)]
                                  for it in self.fixed.values() for v in it["vias"]]})

    def emit(self, obj):
        """Write one event (nothing happens when no listener was asked for)."""
        if self._ev:
            self._ev.write(json.dumps(obj, separators=(",", ":"), default=_plain) + "\n")
            self._ev.flush()

    def sync(self, force=False):
        """Tell the listener which copper appeared and which disappeared
        since the last time. It compares the whole routed copper with what
        was already told, so no rip-up or restore can be missed. Unless
        forced it runs at most about 8 times per second: the router is never
        slowed down by a listener."""
        if not self._ev:
            return
        now = time.time()
        if not force and now - self._ev_time < 0.12:
            return
        self._ev_time = now
        tr = {(n, l, round(a[0], 3), round(a[1], 3), round(b[0], 3), round(b[1], 3), w)
              for n, it in self.items.items() for l, a, b, w in it["tracks"]}
        vi = {(n, round(v[0], 3), round(v[1], 3)) for n, it in self.items.items() for v in it["vias"]}
        old_t, old_v = self._ev_seen
        if tr != old_t or vi != old_v:
            self.emit({"t": "cu", "add": sorted(tr - old_t), "del": sorted(old_t - tr),
                       "vadd": sorted(vi - old_v), "vdel": sorted(old_v - vi)})
            self._ev_seen = (tr, vi)

    def stop_requested(self):
        """True once the stop file exists (looked for at most 5 times per
        second). The router then finishes the step it is in, leaves every net
        as it is and writes its normal output: a stop never loses the work."""
        if self._stopped or not self._stop_file:
            return self._stopped
        now = time.time()
        if now - self._stop_time > 0.2:
            self._stop_time = now
            self._stopped = os.path.exists(self._stop_file)
        return self._stopped

    # ---- copper the user already drew --------------------------------------
    def _read_existing(self, board):
        """Tracks, arcs and vias already present in the board file.
        Returns {net: {"tracks": [(layer, a, b, width)], "vias": [(x, y)],
        "via_size": mm}}. An arc is kept as its two chords (start-mid-end),
        which is accurate enough for an obstacle."""
        tree = parse(tokenize(Path(board).read_text(encoding="utf-8")))
        # older files number the nets: (net 5 "name") table at top level
        names = {str(i[1]): i[2] for i in tree
                 if isinstance(i, list) and len(i) >= 3 and i[0] == "net"}

        def net_of(node):
            n = child(node, "net")
            if not n:
                return ""
            if len(n) > 2:
                return n[2]
            return names.get(str(n[1]), n[1]) if names else n[1]

        def xy(node, key):
            k = child(node, key)
            return (float(k[1]), float(k[2]))

        fixed = {}
        for item in tree:
            if not isinstance(item, list) or not item or item[0] not in ("segment", "arc", "via"):
                continue
            net = net_of(item) or "<no net>"
            if net not in self.net_id:                 # copper of a net without pads
                self.net_id[net] = len(self.net_name)
                self.net_name.append(net)
            it = fixed.setdefault(net, {"tracks": [], "vias": [], "via_size": self.via_size})
            if item[0] == "via":
                it["vias"].append(xy(item, "at"))
                size = child(item, "size")
                if size:
                    it["via_size"] = max(it["via_size"], float(size[1]))
                continue
            lay = child(item, "layer")
            if not lay or lay[1] not in self.layers:
                continue
            l = self.layers.index(lay[1])
            w = float(child(item, "width")[1])
            pts = [xy(item, "start")] + ([xy(item, "mid")] if item[0] == "arc" else []) + [xy(item, "end")]
            for a, b in zip(pts, pts[1:]):
                if math.dist(a, b) > 1e-6:
                    it["tracks"].append((l, a, b, w))
        return fixed

    def _copper_groups(self, net, T, V, vr):
        """Group the copper of one net (tracks T, vias V of radius vr) into
        connected pieces, together with the pads they reach.

        Copper of one net that physically overlaps (by more than 0.02 mm) is
        one conductor, even where a wide track simply lies over a pad
        without ending in it. Returns a list of (pads, cells): the pads of
        each piece that reaches at least one pad, and the grid cells of its
        tracks and vias (starting points for further routing)."""
        pads = self.net_pads.get(net, [])
        if not pads or not (T or V):
            return []
        nodes = [("t", i) for i in range(len(T))] + [("v", i) for i in range(len(V))] + \
                [("p", i) for i in range(len(pads))]
        parent = {n: n for n in nodes}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(x, y):
            parent[find(x)] = find(y)

        ov = 0.02                                  # minimum overlap that counts as a joint, mm
        for i, (l, a, b, w) in enumerate(T):
            for j in range(i):
                l2, c, d, w2 = T[j]
                if l2 == l and seg_seg(a, b, c, d) < (w + w2) / 2 - ov:
                    union(("t", i), ("t", j))
            for j, v in enumerate(V):
                if point_seg_dist(v, a, b) < w / 2 + vr - ov:
                    union(("t", i), ("v", j))
            for j, pd in enumerate(pads):
                if l in self._pad_layers(pd) and seg_poly(a, b, self.polys[id(pd)]) < w / 2 - ov:
                    union(("t", i), ("p", j))
        for i, v in enumerate(V):
            for j, pd in enumerate(pads):
                if seg_poly(v, v, self.polys[id(pd)]) < vr - ov:
                    union(("v", i), ("p", j))
        comps = {}
        for n in nodes:
            comps.setdefault(find(n), []).append(n)
        out = []
        for members in comps.values():
            ps = [pads[i] for k, i in members if k == "p"]
            if not ps or len(members) == len(ps):
                continue                           # floating copper, or a bare pad
            cells = []
            for k, i in members:
                if k == "t":
                    l, a, b, w = T[i]
                    cells += [(l, r, c) for r, c in self.grid.line_cells(a, b)]
                elif k == "v":
                    r, c = self.grid.cell(*V[i])
                    cells += [(l, r, c) for l in range(self.L)]
            out.append((ps, cells))
        return out

    def _net_groups(self, net):
        """Connected pieces of a net as it is now (existing + routed copper).
        Cached until the copper changes."""
        key = (net, self._geom_ver)
        if self._groups_cache.get(net, (None,))[0] != key:
            tracks, vias = self._own_copper(net)
            vr = max(self.fixed.get(net, {}).get("via_size", self.via_size), self.via_size) / 2
            self._groups_cache[net] = (key, self._copper_groups(net, tracks, vias, vr))
        return self._groups_cache[net][1]

    def net_open(self, net):
        """How many connections the net still misses: separate groups of
        pads minus one. Pads that overlap count as joined."""
        pads = self.net_pads.get(net, [])
        if len(pads) < 2:
            return 0
        root = {id(p): id(p) for p in pads}

        def find(x):
            while root[x] != x:
                root[x] = root[root[x]]
                x = root[x]
            return x

        for ps, _ in self._net_groups(net):
            for q in ps[1:]:
                root[find(id(q))] = find(id(ps[0]))
        for p in pads:
            for q in pads:
                if p is not q and inside_poly((p["x"], p["y"]), self.polys[id(q)]):
                    root[find(id(p))] = find(id(q))
        return len({find(id(p)) for p in pads}) - 1

    def _all_items(self):
        """Existing copper first, then what the router has drawn: (net, items)."""
        for net, it in self.fixed.items():
            yield net, it
        for net, it in self.items.items():
            yield net, it

    def _own_copper(self, net):
        """Tracks and vias of one net, existing + routed."""
        fx = self.fixed.get(net, {"tracks": [], "vias": []})
        it = self.items.get(net, {"tracks": [], "vias": []})
        return fx["tracks"] + it["tracks"], fx["vias"] + it["vias"]

    def _link_start(self, net, l, pts):
        """A branch that starts from existing copper starts from a grid cell
        next to it, a few hundredths of a millimetre off the real centreline
        (the user's tracks need not be on our grid). Add the exact point on
        that centreline (or the via centre) in front, so the joint is exact."""
        S = pts[0]
        tracks, vias = self._own_copper(net)
        best = None
        for v in vias:
            d = math.dist(S, v)
            if best is None or d < best[0]:
                best = (d, v)
        for l2, a, b, w in tracks:
            if l2 != l:
                continue
            d2 = (b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2
            k = min(1.0, max(0.0, ((S[0] - a[0]) * (b[0] - a[0]) + (S[1] - a[1]) * (b[1] - a[1])) / d2))
            F = (round(a[0] + (b[0] - a[0]) * k, 6), round(a[1] + (b[1] - a[1]) * k, 6))
            d = math.dist(S, F)
            if best is None or d < best[0] - 1e-9:
                best = (d, F)
        if best and 1e-6 < best[0] <= self.grid.step * 1.1:
            return [best[1]] + pts
        return pts

    def is_power(self, net):
        """Supply net? By its name (+5V, VCC...) or because its rule asks for a
        track clearly wider than the default one."""
        return net in self.power_nets or self.rules.get(net, {}).get("width", 0) >= 1.5 * self.def_w

    def _use_layers_for(self, net):
        """Select the layer costs for this net: on a layer reserved for the
        other kind of net (power / signal) every step costs layer_use_cost
        times more. With no reserved layer nothing changes."""
        kind = "power" if self.is_power(net) else "signal"
        k = float(self.opts.get("layer_use_cost", 4.0))
        if net in self.critical:
            # critical net: the shortest path wins. Any routing layer at its
            # normal price and a cheap via, so a short hop to another layer
            # beats a long detour around a track it has to cross.
            self.costs = self._crit_costs
            # ...except a 'crossings' layer (a ground plane that tracks may
            # cross): a little dearer even here, so the net stays on its own
            # layer, goes down only right at the obstacle and comes back
            # right after (the crossing as short as possible)
            # and a power layer or a supply zone dearer still (a signal across
            # the zone cuts it): critical nets keep to the signal layers when
            # they can
            kxc = float(self.opts.get("crossing_layer_cost_critical", 1.5))
            kpc = {"crossings": kxc, "power": 4.0, "zone": 8.0}
            lc = tuple(c * (1.0 if kind == "power" else kpc.get(u, 1.0)) for c, u in zip(self.lcost, self.use))
        else:
            self.costs = self._base_costs
            # 'crossings': a ground plane that a track may cross only when
            # there is no other way (expensive for everybody, short hops only)
            kx = float(self.opts.get("crossing_layer_cost", 12.0))
            lc = tuple(c * (kx if u == "crossings" else k if u not in ("any", kind) else 1.0)
                       for c, u in zip(self.lcost, self.use))
        # the user's own price of each layer (Layers tab, 1 = normal)
        mult = self.opts.get("layer_mult", {})
        if mult:
            lc = tuple(c * float(mult.get(n, 1.0)) for c, n in zip(lc, self.layers))
        if lc not in self._steps_cache:
            self._steps_cache[lc] = step_table(self.L, self.ldir, list(lc), self.costs)
        self._cur_lcost, self._cur_steps = list(lc), self._steps_cache[lc]

    def _reachable(self, free, via_ok, src, goals, layer_ok, allow_via):
        """Can any goal cell be reached from any source cell at all?

        The free cells of every usable layer are split into connected
        regions (8 neighbours); regions of different layers are joined
        wherever a via fits. If no source region is joined to a goal region
        there is no path, whatever the cost. The test is optimistic (it
        ignores turning rules), so "reachable" still needs the real search,
        but "not reachable" is certain."""
        eight = np.ones((3, 3), dtype=int)
        labs, n_tot = [], 0
        for l in range(self.L):
            if layer_ok[l]:
                lab, n = nd_label(free[l], structure=eight)
                lab[lab > 0] += n_tot
                n_tot += n
            else:
                lab = None
            labs.append(lab)
        parent = list(range(n_tot + 1))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        if allow_via:
            used = [l for l in range(self.L) if labs[l] is not None]
            for i, l in enumerate(used):
                for m in used[i + 1:]:
                    mask = via_ok & (labs[l] > 0) & (labs[m] > 0)
                    if mask.any():
                        # distinct (region on l, region on m) pairs, packed in one integer each
                        keys = np.unique(labs[l][mask].astype(np.int64) * (n_tot + 1) + labs[m][mask])
                        for k in keys.tolist():
                            parent[find(k // (n_tot + 1))] = find(k % (n_tot + 1))
        roots = {find(int(labs[l][r, c])) for l, r, c in src if labs[l] is not None and labs[l][r, c] > 0}
        return any(labs[l] is not None and labs[l][r, c] > 0 and find(int(labs[l][r, c])) in roots
                   for l, r, c in goals)

    def search(self, free, via_ok, src, goals, layer_ok, allow_via, penalty, via_extra=None):
        """A* entry point: compiled engine if Numba is installed, else Python.

        Two stages: a search with a small budget settles the ordinary
        connections. If it runs out, the reachability test decides whether
        the full (expensive) budget is worth spending."""
        full = self.opts["search"]["max_expansions"]
        quick = min(full, self.opts["search"].get("probe_expansions", 150000))

        def run(budget):
            args = (free, via_ok, src, goals, layer_ok, self.ldir, self._cur_lcost, self.costs, allow_via,
                    penalty, budget, self.opts["search"]["heuristic_weight"], via_extra)
            if self.fast is not None:
                return self.fast.search(*args, step_table=self._cur_steps)
            return astar(*args)

        path = run(quick)
        if path or quick >= full:
            return path
        if not src or not goals or not self._reachable(free, via_ok, src, goals, layer_ok, allow_via):
            self.unreachable += 1                  # certain failure, no time wasted
            return None
        return run(full)

    # ---- datasheet constraints -------------------------------------------
    def constraint_pads(self, fp, c):
        """Pads of footprint fp named in a constraint's nets_pins:
        'VCC (pin 8)' by number, 'VCC' / '1PPS' by pin function (VCC_8)."""
        out = []
        for txt in c.get("nets_pins", []):
            nums = []
            for group in re.findall(r"pins?\s+([\d,\s]+)", txt):
                nums += [n.strip() for n in group.split(",") if n.strip()]
            name = re.split(r"[\s(]", txt.strip())[0].upper()
            for p in fp.pads:
                func = p.get("func", "").upper()
                if p["num"] in nums or (name and (func == name or func.startswith(name + "_"))):
                    if p not in out:
                        out.append(p)
        return out

    def _keep_clear(self):
        """Components whose datasheet asks for a solid ground under them
        ('ground' constraints, e.g. 'GND pads completely covered by the ground
        plane'): their body area becomes expensive for foreign tracks and
        forbidden for vias, so the plane below stays whole. Penalties, not
        walls: a net that must reach the module can still enter."""
        st = self.grid.step
        self.keep_pen = [np.zeros((self.grid.ny, self.grid.nx), dtype=np.float32) for _ in range(self.L)]
        self.keep_novia = np.zeros((self.grid.ny, self.grid.nx), dtype=bool)
        self.keep_via_extra = np.zeros((self.grid.ny, self.grid.nx), dtype=np.float32)
        self.keep_nets = {}          # footprint ref -> nets of that component (may enter on its layer)
        self.keep_areas = []
        margin = self.opts.get("keep_clear_margin_mm", 0.5)
        for fp, data in self.components:
            wants = any(c.get("category") == "ground" for c in data.get("constraints", []))
            if not wants:
                continue
            x1, y1, x2, y2 = fp.bbox("body")
            box = (x1 - margin, y1 - margin, x2 + margin, y2 + margin)
            self.keep_areas.append((fp.ref, box))
            cells = self.grid.poly_cells([(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])])
            pad_layer = self.layers.index(fp.side) if fp.side in self.layers else 0
            for r, c in cells:
                self.keep_novia[r, c] = True
                self.keep_via_extra[r, c] = self.opts["costs"].get("keep_clear_via", 60.0)
                for l in range(self.L):
                    # on the component's own layer tracks must reach its pads:
                    # moderate price; on the other layers (the plane): very high
                    self.keep_pen[l][r, c] = max(self.keep_pen[l][r, c],
                                                 self.opts["costs"].get("keep_clear_own_layer", 3.0) if l == pad_layer
                                                 else self.opts["costs"].get("keep_clear_plane", 30.0))
            self.keep_nets[fp.ref] = {p["net"] for p in fp.pads if p["net"]}

    def _keep_pen_for(self, net):
        """Keep-clear penalty seen by one net. Under the component the layer it
        sits on must stay free (ground pour under the module): expensive for
        everybody. The component's own nets pay nothing only in a small zone
        around their own pads, i.e. for the final approach into the pad."""
        if not hasattr(self, "_kp_cache"):
            self._kp_cache = {}
        if net in self._kp_cache:
            return self._kp_cache[net]
        pen = self.keep_pen
        zone = self.opts["costs"].get("keep_clear_pad_zone_mm", 1.2)
        for ref, box in self.keep_areas:
            if net not in self.keep_nets.get(ref, set()):
                continue
            if pen is self.keep_pen:
                pen = [a.copy() for a in self.keep_pen]
            fp = self.fps[ref]
            l = self.layers.index(fp.side) if fp.side in self.layers else 0
            for p in fp.pads:
                if p["net"] != net:
                    continue
                (r0, c0), (r1, c1) = self.grid.cell(p["x"] - zone, p["y"] - zone), \
                    self.grid.cell(p["x"] + zone, p["y"] + zone)
                pen[l][max(r0, 0):r1 + 1, max(c0, 0):c1 + 1] = 0.0
        self._kp_cache[net] = pen
        return pen

    def _escape_corridors(self):
        """Exit corridors of fine-pitch pins.

        A narrow pin of an IC can only be reached straight along its own
        axis, from outside the package. If another net runs across that
        strip first, the pin is fenced in and can no longer be connected.
        So the strip in front of every such pin (from the pad edge outwards,
        as wide as the pad) is made expensive for every OTHER net: a track
        still may cross it when there is no other way, but it will not run
        along the row of pins.

        Fills  self.esc_total[l]  (price map seen by everybody) and
               self.esc_own[net]  (cells a net gets back for free)."""
        price = self.costs.get("pad_escape", 0.0)
        length = self.costs.get("pad_escape_mm", 1.0)
        fine = self.costs.get("pad_escape_max_pad_mm", 0.45)
        self.esc_total = [np.zeros((self.grid.ny, self.grid.nx), dtype=np.float32) for _ in range(self.L)]
        self.esc_own = {}
        if price <= 0:
            return
        for f in self.fps.values():
            if len(f.pads) < 5:
                continue                               # passives: nothing to protect
            # centre of the footprint = mean of its pad centres
            cx = sum(p["x"] for p in f.pads) / len(f.pads)
            cy = sum(p["y"] for p in f.pads) / len(f.pads)
            for p in f.pads:
                net = p["net"]
                if not net or is_ground(net) or is_unconnected(net):
                    continue                           # only pins that will get a track
                poly = self.polys[id(p)]
                xs = [q[0] for q in poly]
                ys = [q[1] for q in poly]
                wx, wy = max(xs) - min(xs), max(ys) - min(ys)   # pad size as drawn on the board
                if min(wx, wy) > fine or abs(wx - wy) < 1e-6:
                    continue                           # not a narrow pin
                if wx > wy:
                    # horizontal pin: leaves to the left or right, away from the centre
                    sx = 1 if p["x"] >= cx else -1
                    x0 = max(xs) if sx > 0 else min(xs)
                    rect = [(x0, min(ys)), (x0 + sx * length, min(ys)),
                            (x0 + sx * length, max(ys)), (x0, max(ys))]
                else:
                    # vertical pin: leaves upwards or downwards
                    sy = 1 if p["y"] >= cy else -1
                    y0 = max(ys) if sy > 0 else min(ys)
                    rect = [(min(xs), y0), (max(xs), y0),
                            (max(xs), y0 + sy * length), (min(xs), y0 + sy * length)]
                cells = self.grid.poly_cells(rect, grow=self.grid.step * 0.5)
                for l in self._pad_layers(p):
                    for r, c in cells:
                        self.esc_total[l][r, c] += price
                        self.esc_own.setdefault(net, []).append((l, r, c))

    def _facing_layers(self, l):
        """Signal layers that 'see' layer l directly, i.e. with no plane layer
        between them. Tracks on such layers couple to each other when they
        run one above the other."""
        out = []
        for step in (-1, 1):
            m = l + step
            while 0 <= m < self.L:
                if self.role[m] == "plane":
                    break                  # a plane shields everything beyond it
                if self.role[m] == "signal":
                    out.append(m)
                m += step
        return out

    def _own_ring(self, net):
        """Per layer, the cells within 0.25 mm OUTSIDE the pads of 'net'
        (None where the net has no pad). Cached: pads never move."""
        cache = self.__dict__.setdefault("_ring_cache", {})
        if net in cache:
            return cache[net]
        g = self.grid
        masks = [None] * self.L
        for pad in self.net_pads.get(net, []):
            for l, r, c in self.pad_cells[id(pad)]:
                if masks[l] is None:
                    masks[l] = np.zeros((g.ny, g.nx), dtype=bool)
                masks[l][r, c] = True
        out = []
        k = int(math.ceil(0.25 / g.step)) + 2            # the ring is only 0.25 mm wide
        for m in masks:
            if m is None:
                out.append(None)
                continue
            # worked out only in the box around the pads (the rest is 0)
            rr, cc = np.nonzero(m)
            a0, a1 = max(rr.min() - k, 0), min(rr.max() + k + 1, g.ny)
            b0, b1 = max(cc.min() - k, 0), min(cc.max() + k + 1, g.nx)
            ring = np.zeros((g.ny, g.nx), dtype=np.float32)
            near = distance_transform_edt(~m[a0:a1, b0:b1]) * g.step
            ring[a0:a1, b0:b1] = ((near > 0) & (near <= 0.25)).astype(np.float32)
            out.append(ring)
        cache[net] = out if any(x is not None for x in out) else None
        return cache[net]

    def _overlap_pen(self, net, base):
        """Penalty maps of one net (see _overlap_pen_all). Inside a search
        window only the window is worked out: the search never leaves it,
        so the prices outside do not matter (much less array work)."""
        win = self._win
        if win is None:
            return self._overlap_pen_all(net, base)
        w0, w1, v0, v1 = win
        sub = [b[w0:w1, v0:v1] for b in base]
        saved = self.grid.owner, self.base_owner
        # the maps of the grid, cut to the window, for the duration of the call
        self.grid.owner = self.grid.owner[:, w0:w1, v0:v1]
        self.base_owner = [bo[w0:w1, v0:v1] for bo in saved[1]]
        self._pen_cut = (w0, w1, v0, v1)
        try:
            part = self._overlap_pen_all(net, sub)
        finally:
            self.grid.owner, self.base_owner = saved
            self._pen_cut = None
        out = [np.zeros_like(b) for b in base]
        for l in range(self.L):
            out[l][w0:w1, v0:v1] = part[l]
        return out

    def _cut(self, a):
        """A full-board map cut to the current penalty window (if any)."""
        c = getattr(self, "_pen_cut", None)
        if c is None or a is None:
            return a
        return a[c[0]:c[1], c[2]:c[3]]

    def _overlap_pen_all(self, net, base):
        """Add the 'parallel overlap' price to the penalty maps `base`.

        Every cell that lies right over/under copper routed for ANOTHER net
        on a facing signal layer costs extra. A perpendicular crossing pays
        it for a couple of steps only; a track running parallel on top of
        another one pays it for its whole length, so the router moves it
        aside or crosses at an angle instead."""
        # exit corridors of fine-pitch pins: everybody pays, except the net
        # the corridor belongs to
        if any(self.esc_any):
            base = [base[l] + self._cut(self.esc_total[l]) for l in range(self.L)]
            own_price = self.costs.get("pad_escape", 0.0)
            cut = getattr(self, "_pen_cut", None)
            for l, r, c in self.esc_own.get(net, []):
                if cut is None:
                    base[l][r, c] -= own_price
                elif cut[0] <= r < cut[1] and cut[2] <= c < cut[3]:
                    base[l][r - cut[0], c - cut[2]] -= own_price
        # a ring just outside every pad of the net itself: a track of the net
        # may END in its pad, but must not run along it or graze its edge
        # (ugly, and it looks like a short to the eye)
        ring = self._own_ring(net)
        if ring:
            gp = self.costs.get("own_pad_graze", 4.0)
            base = [base[l] + self._cut(ring[l]) * gp if ring[l] is not None else base[l] for l in range(self.L)]
        # corridors drawn on the User layer: reserved to one net, every other
        # net pays a lot to enter (it may still cross if there is no other way)
        for a in getattr(self, "user_areas", []):
            if a["kind"] == "corridor" and "mask" in a and \
                    a["net"] not in (net, net.split("/")[-1], net.lstrip("/")):
                pen = self._cut(a["mask"]).astype(np.float32) * self.costs.get("corridor_other", 40.0)
                base = [b + pen for b in base]
        # a supply zone the user drew: only inside its outline the layer is
        # reserved; there every other net pays a lot (it would cut the zone)
        for l, (cov, znet) in self.zone_pen.items():
            if net != znet:
                base = [base[k] + (self._cut(cov).astype(np.float32) * self.costs.get("zone_inside", 8.0) if k == l else 0)
                        for k in range(self.L)]
        # 'not parallel' (datasheet): near the routed copper of the rival nets
        # every step costs extra; crossing pays it for a few steps, running
        # alongside for the whole length, so the router crosses or keeps away
        if net in self.iso:
            base = [b.copy() for b in base]
            st = self.grid.step
            for rivals, excl, _cid, dist in self.iso[net]:
                rids = [self.net_id[r] for r in rivals if r in self.net_id]
                for l in range(self.L):
                    own = self.grid.owner[l]
                    rc = np.isin(own, rids) & (own != self.base_owner[l])      # routed copper only
                    if not rc.any():
                        continue
                    # worked out only in the box around the rival copper (the
                    # band is just dist mm wide): much less work than the board
                    k = int(math.ceil((dist + self.def_w) / st)) + 1
                    rr, cc = np.nonzero(rc)
                    a0, a1 = max(rr.min() - k, 0), min(rr.max() + k + 1, rc.shape[0])
                    b0, b1 = max(cc.min() - k, 0), min(cc.max() + k + 1, rc.shape[1])
                    near = distance_transform_edt(~rc[a0:a1, b0:b1]) * st <= dist + self.def_w
                    near &= ~self._cut(excl)[a0:a1, b0:b1]
                    add = near.astype(np.float32) * self.costs.get("not_parallel", 6.0)
                    for m in [l] + [k2 for k2 in (l - 1, l + 1) if 0 <= k2 < self.L]:   # same and facing layers
                        base[m][a0:a1, b0:b1] += add
        price = self.costs.get("parallel_overlap", 0.0)
        if price <= 0:
            return base
        nid = self.net_id[net]
        out = None
        for l in range(self.L):
            if self.role[l] != "signal":
                continue
            for m in self._facing_layers(l):
                own = self.grid.owner[m]
                # routed copper only: cells that differ from the pads-only map
                routed = (own != self.base_owner[m]) & (own != nid)
                if not routed.any():
                    continue
                if out is None:
                    out = [a.copy() for a in base]
                out[l] += routed.astype(np.float32) * price
        return out if out is not None else base

    # ---- painting --------------------------------------------------------
    def _pad_layers(self, p):
        raw = p.get("rawlayers", p["layers"])
        if "*.Cu" in raw:
            return list(range(self.L))
        return [i for i, n in enumerate(self.layers) if n in raw]

    def _paint_pads(self):
        for p in self.all_pads:
            nid = self.net_id[p["net"]] if p["net"] else BLOCK
            cells = self.grid.poly_cells(self.polys[id(p)], grow=self.grid.step * 0.25) \
                or [self.grid.cell(p["x"], p["y"])]
            own = []
            for l in self._pad_layers(p):
                for r, c in cells:
                    self.grid.owner[l, r, c] = nid
                    own.append((l, r, c))
            self.pad_cells[id(p)] = own

    def _block_antennas(self):
        """Antenna body: reserved for its feed net on every layer."""
        for ref, f in self.fps.items():
            if not re.match(r"^(ANT|AE)\d", ref):
                continue
            x1, y1, x2, y2 = f.bbox("body")
            feed = [p["net"] for p in f.pads if p["net"]]
            val = self.net_id[feed[0]] if feed else BLOCK
            for r, c in self.grid.poly_cells([(x1, y1), (x2, y1), (x2, y2), (x1, y2)]):
                for l in range(self.L):
                    if self.grid.owner[l, r, c] == EMPTY:
                        self.grid.owner[l, r, c] = val

    def _block_edges(self, board):
        """The real edge of the board.

        Every line on Edge.Cuts is a wall. The grid is split by the walls
        into regions; the region that holds the pads is the board, and every
        other region (outside the contour, inside a slot or a hole) is
        blocked on all layers. A band along every wall is blocked too, so
        copper keeps the edge clearance from the outer contour AND from
        every cut-out. The wall segments are kept for the exact check."""
        g = self.grid
        st = g.step
        self.edge_segs = read_edges(board)
        e = np.array([[a[0], a[1], b[0], b[1]] for a, b in self.edge_segs], dtype=float).reshape(-1, 4)
        self.edge_box = np.column_stack([np.minimum(e[:, 0], e[:, 2]), np.minimum(e[:, 1], e[:, 3]),
                                         np.maximum(e[:, 0], e[:, 2]), np.maximum(e[:, 1], e[:, 3])]) \
            if len(e) else np.zeros((0, 4))
        # distance from every cell centre to the nearest wall (exact near the walls)
        dist = np.full((g.ny, g.nx), 1e9)
        reach = max(self.edge_clear, st) + 2 * st
        for a, b in self.edge_segs:
            r0, c0 = g.cell(min(a[0], b[0]) - reach, min(a[1], b[1]) - reach)
            r1, c1 = g.cell(max(a[0], b[0]) + reach, max(a[1], b[1]) + reach)
            r0, c0, r1, c1 = max(r0, 0), max(c0, 0), min(r1 + 1, g.ny), min(c1 + 1, g.nx)
            if r1 <= r0 or c1 <= c0:
                continue
            X = g.x0 + np.arange(c0, c1) * st
            Y = (g.y0 + np.arange(r0, r1) * st)[:, None]
            vx, vy = b[0] - a[0], b[1] - a[1]
            t = np.clip(((X - a[0]) * vx + (Y - a[1]) * vy) / (vx * vx + vy * vy), 0.0, 1.0)
            d = np.hypot(X - a[0] - t * vx, Y - a[1] - t * vy)
            np.minimum(dist[r0:r1, c0:c1], d, out=dist[r0:r1, c0:c1])
        # 1. regions: walls thick enough to be watertight for 4-neighbour filling
        wall = dist <= st * 0.75
        lab, n = nd_label(~wall)
        votes = np.bincount([lab[g.cell(p["x"], p["y"])] for p in self.all_pads
                             if 0 <= g.cell(p["x"], p["y"])[0] < g.ny and 0 <= g.cell(p["x"], p["y"])[1] < g.nx],
                            minlength=n + 1)
        votes[0] = 0
        board_region = int(votes.argmax()) if votes.any() else 0
        outside = (lab != board_region) & ~wall if board_region else np.zeros_like(wall)
        # 2. clearance band: copper edge at least edge_clear from a wall. The
        #    free maps already keep track copper 'clear' away from a blocked
        #    cell, so the band itself is edge_clear - clear wide (one cell at least).
        band = dist <= max(self.edge_clear - self.clear, st * 0.75)
        blocked = outside | band
        # inside the board (not outside, not on a wall): used by the via fence
        self.board_inside = ~outside & ~wall if board_region else None
        n_cut = int((outside & ~band).sum())
        for l in range(self.L):
            o = g.owner[l]
            o[blocked & (o == EMPTY)] = BLOCK
        self.edge_note = (f"Board edge: {len(self.edge_segs)} segments on Edge.Cuts, "
                          f"{n - 1 if board_region else 0} cut-out / outside regions blocked, "
                          f"copper kept {self.edge_clear} mm from every edge")
        if not board_region:
            self.edge_note = "WARNING: the board outline could not be recognised; only its bounding box is used"
        print(self.edge_note)

    def _edge_ok(self, segs, vias, width):
        """Exact check against the board edge and the cut-outs: no track or
        via may touch or cross a line of Edge.Cuts, nor come closer than the
        hard minimum (a pad drawn close to a slot must still be reachable,
        so this is the smaller of the edge clearance and 0.2 mm; the full
        edge clearance is kept by the blocked band of the grid)."""
        if not len(self.edge_box):
            return True
        hard = min(self.edge_clear, max(self.clear, 0.2)) - 1e-6
        eb = self.edge_box
        for l, a, b in segs:
            R = width / 2 + hard
            x0, x1 = min(a[0], b[0]) - R, max(a[0], b[0]) + R
            y0, y1 = min(a[1], b[1]) - R, max(a[1], b[1]) + R
            for i in np.nonzero((eb[:, 0] <= x1) & (eb[:, 2] >= x0) & (eb[:, 1] <= y1) & (eb[:, 3] >= y0))[0]:
                p, q = self.edge_segs[i]
                if seg_seg(a, b, p, q) - width / 2 < hard:
                    return False
        R = self.via_size / 2 + hard
        for vx, vy in vias:
            for i in np.nonzero((eb[:, 0] <= vx + R) & (eb[:, 2] >= vx - R) & (eb[:, 1] <= vy + R) & (eb[:, 3] >= vy - R))[0]:
                p, q = self.edge_segs[i]
                if point_seg_dist((vx, vy), p, q) - self.via_size / 2 < hard:
                    return False
        return True

    def _block_keepouts(self, board):
        """Keep-out areas drawn by the user (KiCad rule areas).

        'No tracks': the cells inside become blocked on the listed layers,
        like the board edge, so no track of any net enters (pads that are
        already there stay as they are). 'No vias': a via must lie
        completely outside, on whatever layer the area is drawn (a via
        crosses them all). The exact outlines are kept for the final
        geometric check as well."""
        self.keepouts = read_keepouts(board, self.layers)
        # areas drawn on a User layer to guide the router (option --user-areas)
        self.user_areas = []
        self.corridor_pen = {}           # net -> penalty mask: the corridors of the OTHER nets
        self.nopour_mask = None
        ul = self.opts.get("user_areas_layer")
        if ul:
            self.user_areas = read_user_areas(board, ul)
            for a in self.user_areas:
                if a["kind"] == "noroute":
                    self.keepouts.append({"layers": list(self.layers), "pts": a["pts"], "tracks": True,
                                          "vias": True, "name": f"noroute ({ul})"})
            for a in self.user_areas:
                if a["kind"] != "noroute":
                    continue
                inside = [f"{f.ref}.{pd['num']}" for f in self.fps.values() for pd in f.pads
                          if pd["net"] and point_in_polygon((pd["x"], pd["y"]), a["pts"])]
                if inside:
                    print(f"WARNING: a no-route area on {ul} holds the pads {', '.join(inside[:12])}: "
                          f"the router cannot reach them (their nets stay open)")
            if self.user_areas:
                kinds = [a["kind"] for a in self.user_areas]
                print(f"Areas on {ul}: {kinds.count('noroute')} no-route, {kinds.count('nopour')} no-pour, "
                      f"{kinds.count('corridor')} corridor(s) " +
                      ", ".join(f"[{a['net']}]" for a in self.user_areas if a["kind"] == "corridor"))
        g = self.grid
        st = g.step
        no_via = np.zeros((g.ny, g.nx), dtype=bool)
        for ko in self.keepouts:
            xs = [q[0] for q in ko["pts"]]
            ys = [q[1] for q in ko["pts"]]
            r0, c0 = g.cell(min(xs), min(ys))
            r1, c1 = g.cell(max(xs), max(ys))
            for r in range(max(r0, 0), min(r1, g.ny - 1) + 1):
                for c in range(max(c0, 0), min(c1, g.nx - 1) + 1):
                    if point_in_polygon(g.world(r, c), ko["pts"]):
                        if ko["vias"]:
                            no_via[r, c] = True
                        if ko["tracks"]:
                            for name in ko["layers"]:
                                l = self.layers.index(name)
                                if g.owner[l, r, c] == EMPTY:
                                    g.owner[l, r, c] = BLOCK
        # corridors and no-pour areas of the User layer, as cell masks
        for a in self.user_areas:
            if a["kind"] == "noroute":
                continue
            m = np.zeros((g.ny, g.nx), dtype=bool)
            xs = [q[0] for q in a["pts"]]
            ys = [q[1] for q in a["pts"]]
            r0, c0 = g.cell(min(xs), min(ys))
            r1, c1 = g.cell(max(xs), max(ys))
            for r in range(max(r0, 0), min(r1, g.ny - 1) + 1):
                for c in range(max(c0, 0), min(c1, g.nx - 1) + 1):
                    if point_in_polygon(g.world(r, c), a["pts"]):
                        m[r, c] = True
            if a["kind"] == "nopour":
                self.nopour_mask = m if self.nopour_mask is None else (self.nopour_mask | m)
            else:
                a["mask"] = m
        # vias: the whole via pad (not only its centre) stays out
        self.via_keep_ok = (distance_transform_edt(~no_via) * st >= self.via_size / 2 + st * 0.25) \
            if no_via.any() else np.ones((g.ny, g.nx), dtype=bool)
        if self.keepouts:
            print(f"Keep-out areas respected: {len(self.keepouts)} "
                  f"({sum(k['tracks'] for k in self.keepouts)} without tracks, "
                  f"{sum(k['vias'] for k in self.keepouts)} without vias)")

    def _keepout_ok(self, segs, vias, width):
        """Exact check against the keep-out outlines: no track closer than
        half its width to a 'no tracks' area on its layer, no via pad
        touching a 'no vias' area."""
        for ko in self.keepouts:
            pts = ko["pts"]
            n = len(pts)
            if ko["tracks"]:
                for l, a, b in segs:
                    if self.layers[l] not in ko["layers"]:
                        continue
                    if point_in_polygon(a, pts) or point_in_polygon(b, pts) or \
                            min(seg_seg(a, b, pts[i], pts[(i + 1) % n]) for i in range(n)) < width / 2 - 1e-6:
                        return False
            if ko["vias"]:
                for v in vias:
                    if point_in_polygon(v, pts) or \
                            min(point_seg_dist(v, pts[i], pts[(i + 1) % n]) for i in range(n)) < self.via_size / 2 - 1e-6:
                        return False
        return True

    def _paint_items(self, net, items):
        """Mark the copper of 'items' in the grid: every free cell within
        half the width of a track centre line, and the square around a via.
        Each track is painted in its own small window."""
        nid = self.net_id[net]
        st = self.grid.step
        g = self.grid
        self._geom_ver += 1                               # exact-check cache is now stale
        for l, a, b, w in items["tracks"]:
            pad = w / 2 + st
            r0, c0 = g.cell(min(a[0], b[0]) - pad, min(a[1], b[1]) - pad)
            r1, c1 = g.cell(max(a[0], b[0]) + pad, max(a[1], b[1]) + pad)
            r0, c0, r1, c1 = max(r0, 0), max(c0, 0), min(r1 + 1, g.ny), min(c1 + 1, g.nx)
            if r1 <= r0 or c1 <= c0:
                continue
            X = g.x0 + np.arange(c0, c1) * st
            Y = (g.y0 + np.arange(r0, r1) * st)[:, None]
            vx, vy = b[0] - a[0], b[1] - a[1]
            L2 = vx * vx + vy * vy
            t = np.clip(((X - a[0]) * vx + (Y - a[1]) * vy) / L2, 0.0, 1.0) if L2 > 1e-12 else 0.0
            d = np.hypot(X - a[0] - t * vx, Y - a[1] - t * vy)     # distance to the centre line
            near = d <= w / 2 + 1e-9
            for r, c in g.line_cells(a, b):               # the centre-line cells always belong
                if r0 <= r < r1 and c0 <= c < c1:
                    near[r - r0, c - c0] = True
            win = g.owner[l, r0:r1, c0:c1]
            grow = near & (win == EMPTY)
            win[grow] = nid
            self._dall_add(l, r0, r1, c0, c1, grow)
        h = items.get("via_size", self.via_size) / 2      # existing vias keep their own size
        for x, y in items["vias"]:
            cells = g.poly_cells([(x - h, y - h), (x + h, y - h), (x + h, y + h), (x - h, y + h)])
            if not cells:
                continue
            r0, r1 = min(r for r, _ in cells), max(r for r, _ in cells) + 1
            c0, c1 = min(c for _, c in cells), max(c for _, c in cells) + 1
            for l in range(self.L):
                grow = np.zeros((r1 - r0, c1 - c0), dtype=bool)
                for r, c in cells:
                    if g.owner[l, r, c] == EMPTY:
                        g.owner[l, r, c] = nid
                        grow[r - r0, c - c0] = True
                self._dall_add(l, r0, r1, c0, c1, grow)

    def _repaint(self):
        """Rebuild the grid from pads + every net still routed (after rip-up)."""
        self.grid.owner[:] = self.base_owner
        self._bulk = True                # many nets at once: one full distance map at the end
        for net, it in self._all_items():
            self._paint_items(net, it)
        self._bulk = False
        self.Dall = None                 # rebuilt on the next request

    # ---- free maps ------------------------------------------------------
    DCAP = 2.0          # distances in self.Dall are capped at this value, mm

    def _dall_full(self):
        """Distance (capped at DCAP) from every cell to the nearest occupied
        cell, per layer, whatever the net. Computed once; afterwards it is
        only updated around newly painted copper."""
        st = self.grid.step
        self.Dall = []
        for l in range(self.L):
            occ = self.grid.owner[l] != EMPTY
            d = distance_transform_edt(~occ) * st if occ.any() else np.full(occ.shape, self.DCAP)
            self.Dall.append(np.minimum(d, self.DCAP).astype(np.float32))

    def _dall_add(self, l, r0, r1, c0, c1, mask):
        """New copper 'mask' was painted in rows r0:r1, cols c0:c1 of layer
        l: lower the cached distances around it (window grown by DCAP)."""
        if self.Dall is None or self._bulk or not mask.any():
            return
        st = self.grid.step
        m = int(math.ceil(self.DCAP / st)) + 1
        R0, R1 = max(r0 - m, 0), min(r1 + m, self.grid.ny)
        C0, C1 = max(c0 - m, 0), min(c1 + m, self.grid.nx)
        sub = np.zeros((R1 - R0, C1 - C0), dtype=bool)
        sub[r0 - R0:r1 - R0, c0 - C0:c1 - C0] = mask
        d = (distance_transform_edt(~sub) * st).astype(np.float32)
        np.minimum(self.Dall[l][R0:R1, C0:C1], d, out=self.Dall[l][R0:R1, C0:C1])

    def _via_pad_ok(self, nid):
        """Where a via of net 'nid' may go as far as the PADS are concerned:
        the full clearance from the pads of the OTHER nets, but from the
        net's own pads only no overlap (0.1 mm of gap, for the solder mask):
        a via may sit right next to a pad of its own net, e.g. between the
        pin of an IC and the inductor it feeds. Cached per net."""
        ok = self._via_pad_cache.get(nid)
        if ok is not None:
            return ok
        st = self.grid.step
        own = np.zeros_like(self._padmask)
        for pd in self.all_pads:
            if self.net_id.get(pd["net"]) == nid:
                for _, r, c in self.pad_cells.get(id(pd), []):
                    own[r, c] = True
        r_other = self.via_size / 2 + self.clear + st * 0.25
        r_own = self.via_size / 2 + 0.1 + st * 0.5
        ok = self.pad_dist >= r_other                     # right everywhere far from the own pads
        if own.any():
            # near the own pads the answer changes: worked out in a box around
            # them (inner), looking at the pads of an outer box (they can matter)
            g = self.grid
            k = int(math.ceil(r_other / st)) + 2
            rr, cc = np.nonzero(own)
            a0, a1 = max(rr.min() - k, 0), min(rr.max() + k + 1, g.ny)
            b0, b1 = max(cc.min() - k, 0), min(cc.max() + k + 1, g.nx)
            A0, A1 = max(a0 - k, 0), min(a1 + k, g.ny)
            B0, B1 = max(b0 - k, 0), min(b1 + k, g.nx)
            own_c = own[A0:A1, B0:B1]
            other_c = self._padmask[A0:A1, B0:B1] & ~own_c
            d_other = distance_transform_edt(~other_c) * st if other_c.any() else np.full(own_c.shape, 1e9)
            d_own = distance_transform_edt(~own_c) * st
            sub = (d_other >= r_other) & (d_own >= r_own)
            ok = ok.copy()
            ok[a0:a1, b0:b1] = sub[a0 - A0:a1 - A0, b0 - B0:b1 - B0]
        self._via_pad_cache[nid] = ok
        return ok

    def _free_maps(self, nid, width, extra=0.0, ignore=None):
        """free[l]: track centre allowed; via_ok: a via fits (all layers,
        never on a pad). 'ignore' = set of net ids treated as empty (probe).

        Fast path: "far enough from ANY copper" comes straight from the
        cached map self.Dall. That is exact everywhere except near the net's
        own copper (which must not count as an obstacle), so only small
        windows around the own copper are recomputed."""
        st = self.grid.step
        thr = width / 2 + self.clear + st * 0.25 + extra
        r_via = self.via_size / 2 + self.clear + st * 0.25 + extra
        if ignore or max(thr, r_via) > self.DCAP - 2 * st:
            return self._free_maps_full(nid, width, extra, ignore)
        if self.Dall is None:
            self._dall_full()
        ny, nx = self.grid.ny, self.grid.nx
        m = int(math.ceil(max(thr, r_via) / st)) + 2      # influence radius in cells
        T = 48                                            # tile size in cells
        free = []
        via_ok = self._via_pad_ok(nid)          # other nets: clearance; own pads: just not touching
        via_ok = via_ok & self.via_keep_ok                                     # never in a no-via area
        # search window (set by _connect): only the box around the two ends is
        # worked out, the rest of the board counts as "no room" (the search
        # stays inside; if it finds nothing, _connect tries the whole board)
        win = self._win
        if win is not None:
            w0, w1, v0, v1 = win
            inside = np.zeros((ny, nx), dtype=bool)
            inside[w0:w1, v0:v1] = True
            via_ok = via_ok & inside
        for l in range(self.L):
            D = self.Dall[l]
            o = self.grid.owner[l]
            if win is None:
                ok = D >= thr
                vok = D >= r_via
                rr, cc = np.nonzero(o == nid)
            else:
                ok = np.zeros((ny, nx), dtype=bool)
                vok = np.zeros((ny, nx), dtype=bool)
                ok[w0:w1, v0:v1] = D[w0:w1, v0:v1] >= thr
                vok[w0:w1, v0:v1] = D[w0:w1, v0:v1] >= r_via
                rr, cc = np.nonzero(o[w0:w1, v0:v1] == nid)
                rr, cc = rr + w0, cc + v0
            if len(rr):
                for tr, tc in set(zip((rr // T).tolist(), (cc // T).tolist())):
                    # inner window: cells whose answer the own copper may change
                    a0, a1 = max(tr * T - m, 0), min((tr + 1) * T + m, ny)
                    b0, b1 = max(tc * T - m, 0), min((tc + 1) * T + m, nx)
                    # outer window: every foreign cell that can matter for them
                    A0, A1 = max(a0 - m, 0), min(a1 + m, ny)
                    B0, B1 = max(b0 - m, 0), min(b1 + m, nx)
                    sub = o[A0:A1, B0:B1]
                    foreign = (sub != EMPTY) & (sub != nid)
                    if foreign.any():
                        d = distance_transform_edt(~foreign)[a0 - A0:a1 - A0, b0 - B0:b1 - B0] * st
                        ok[a0:a1, b0:b1] = d >= thr
                        vok[a0:a1, b0:b1] = d >= r_via
                    else:
                        ok[a0:a1, b0:b1] = True
                        vok[a0:a1, b0:b1] = True
                    if win is not None:          # the tile may stick out of the window
                        if a0 < w0 or a1 > w1 or b0 < v0 or b1 > v1:
                            ok[a0:a1, b0:b1] &= inside[a0:a1, b0:b1]
                            vok[a0:a1, b0:b1] &= inside[a0:a1, b0:b1]
            if self.role[l] != "signal":
                ok[:] = False                             # planes / unused: no tracks
            free.append(ok)
            via_ok = via_ok & vok
        return free, via_ok

    def _free_maps_full(self, nid, width, extra=0.0, ignore=None):
        """Reference implementation: whole-board distance transforms. Used
        for the rip-up probe ('ignore') and for very large clearances."""
        st = self.grid.step
        free, dists = [], []
        for l in range(self.L):
            o = self.grid.owner[l]
            foreign = (o != EMPTY) & (o != nid)
            if ignore:
                # routed copper of the ignored nets disappears; their pads stay
                foreign &= ~(np.isin(o, list(ignore)) & (o != self.base_owner[l]))
            d = distance_transform_edt(~foreign) * st
            dists.append(d)
            ok = d >= width / 2 + self.clear + st * 0.25 + extra
            if self.role[l] != "signal":
                ok[:] = False                         # planes / unused: no tracks
            free.append(ok)
        r_via = self.via_size / 2 + self.clear + st * 0.25 + extra
        via_ok = self._via_pad_ok(nid)          # other nets: clearance; own pads: just not touching
        via_ok = via_ok & self.via_keep_ok                                     # never in a no-via area
        gnd = self.net_id.get(self.opts.get("gnd_net", "GND"))
        # (soft keep-clear: vias under the components are allowed but expensive,
        #  see via_extra passed to the A*)
        for d in dists:
            via_ok = via_ok & (d >= r_via)
        return free, via_ok

    # ---- exact geometric check ------------------------------------------
    def _geom(self):
        """Numpy tables of everything a new track or via must keep clear of:
        pads, tracks and vias (existing + routed). Rebuilt only when copper
        changed. They allow a bounding-box pre-filter, so the exact (slow)
        distance functions run on the few neighbours only."""
        if self._geom_cache is not None and self._geom_cache["ver"] == self._geom_ver:
            return self._geom_cache
        if not hasattr(self, "_pad_tab"):
            # pads never change: bounding box of the outline, net id, layers
            px = [[min(q[0] for q in self.polys[id(pd)]), min(q[1] for q in self.polys[id(pd)]),
                   max(q[0] for q in self.polys[id(pd)]), max(q[1] for q in self.polys[id(pd)])]
                  for pd in self.all_pads]
            lay = np.zeros((len(self.all_pads), self.L), dtype=bool)
            for i, pd in enumerate(self.all_pads):
                lay[i, self._pad_layers(pd)] = True
            self._pad_tab = (np.array(px, dtype=float).reshape(-1, 4), lay,
                             np.array([self.net_id.get(pd["net"], -1) if pd["net"] else -1
                                       for pd in self.all_pads], dtype=np.int64))
        tracks, tbox, tnet, tlay = [], [], [], []
        vias, vnet, vrad = [], [], []
        for net, it in self._all_items():
            nid = self.net_id[net]
            for l, p, q, w in it["tracks"]:
                tracks.append((l, p, q, w))
                tbox.append((min(p[0], q[0]) - w / 2, min(p[1], q[1]) - w / 2,
                             max(p[0], q[0]) + w / 2, max(p[1], q[1]) + w / 2))
                tnet.append(nid)
                tlay.append(l)
            vs = it.get("via_size", self.via_size)
            for v in it["vias"]:
                vias.append(v)
                vnet.append(nid)
                vrad.append(vs / 2)
        self._geom_cache = {
            "ver": self._geom_ver, "tracks": tracks,
            "tbox": np.array(tbox, dtype=float).reshape(-1, 4),
            "tnet": np.array(tnet, dtype=np.int64), "tlay": np.array(tlay, dtype=np.int64),
            "vxy": np.array(vias, dtype=float).reshape(-1, 2),
            "vnet": np.array(vnet, dtype=np.int64), "vrad": np.array(vrad, dtype=float)}
        return self._geom_cache

    def _exact_ok(self, net, segs, vias, width):
        """True if the given track segments [(layer, a, b)] of 'width' and
        vias [(x, y)] keep the clearance from every pad, track and via of
        the other nets (vias: from the vias of ANY net), measured exactly."""
        if self.keepouts and not self._keepout_ok(segs, vias, width):
            return False
        if not self._edge_ok(segs, vias, width):
            return False
        lim = self.clear - 1e-6
        nid = self.net_id[net]
        G = self._geom()
        pbox, play, pnet = self._pad_tab
        tbox, tnet, tlay, tracks = G["tbox"], G["tnet"], G["tlay"], G["tracks"]
        vxy, vnet, vrad = G["vxy"], G["vnet"], G["vrad"]
        for l, a, b in segs:
            R = width / 2 + lim
            x0, x1 = min(a[0], b[0]) - R, max(a[0], b[0]) + R
            y0, y1 = min(a[1], b[1]) - R, max(a[1], b[1]) + R
            # pads of other nets on this layer whose box is within reach
            for i in np.nonzero((pnet != nid) & play[:, l] & (pbox[:, 0] <= x1) & (pbox[:, 2] >= x0)
                                & (pbox[:, 1] <= y1) & (pbox[:, 3] >= y0))[0]:
                if seg_poly(a, b, self.polys[id(self.all_pads[i])]) - width / 2 < lim:
                    return False
            if len(tnet):
                for i in np.nonzero((tnet != nid) & (tlay == l) & (tbox[:, 0] <= x1) & (tbox[:, 2] >= x0)
                                    & (tbox[:, 1] <= y1) & (tbox[:, 3] >= y0))[0]:
                    _, p, q, w = tracks[i]
                    if seg_seg(a, b, p, q) - width / 2 - w / 2 < lim:
                        return False
            if len(vnet):
                for i in np.nonzero((vnet != nid) & (vxy[:, 0] - vrad <= x1) & (vxy[:, 0] + vrad >= x0)
                                    & (vxy[:, 1] - vrad <= y1) & (vxy[:, 1] + vrad >= y0))[0]:
                    if point_seg_dist((vxy[i, 0], vxy[i, 1]), a, b) - width / 2 - vrad[i] < lim:
                        return False
        hv = self.via_size / 2
        for k, (vx, vy) in enumerate(vias):
            for wx, wy in vias[:k]:                         # vias of this same path
                if math.dist((vx, vy), (wx, wy)) - self.via_size < lim:
                    return False
            # vias never overlap or crowd, whatever their net
            if len(vnet) and np.any(np.hypot(vxy[:, 0] - vx, vxy[:, 1] - vy) - hv - vrad < lim):
                return False
            R = hv + lim
            if len(tnet):
                for i in np.nonzero((tnet != nid) & (tbox[:, 0] <= vx + R) & (tbox[:, 2] >= vx - R)
                                    & (tbox[:, 1] <= vy + R) & (tbox[:, 3] >= vy - R))[0]:
                    _, p, q, w = tracks[i]
                    if point_seg_dist((vx, vy), p, q) - w / 2 - hv < lim:
                        return False
            for i in np.nonzero((pnet != nid) & (pbox[:, 0] <= vx + R) & (pbox[:, 2] >= vx - R)
                                & (pbox[:, 1] <= vy + R) & (pbox[:, 3] >= vy - R))[0]:
                if seg_poly((vx, vy), (vx, vy), self.polys[id(self.all_pads[i])]) - hv < lim:
                    return False
        return True

    # ---- turning a cell path into tracks --------------------------------
    def _pad_at(self, net, cell, exclude=None, layer=None):
        """Pad of 'net' covering grid cell (row, col); with 'layer', only a
        pad that has copper on that layer."""
        cell = tuple(cell)
        for pd in self.net_pads.get(net, []):
            if pd is not exclude and any(tuple(c[1:]) == cell and (layer is None or c[0] == layer)
                                         for c in self.pad_cells[id(pd)]):
                return pd
        return None

    def _approach(self, pts, centre, at_end):
        """Join a run of world points to an off-grid pad centre with axis-aligned
        legs only (never an oblique stub): ...-> (x, cy) -> centre, choosing the
        corner that continues the last direction of travel."""
        if pts[-1 if at_end else 0] == centre:
            return pts
        p = pts[-1] if at_end else pts[0]
        q = pts[-2] if at_end and len(pts) > 1 else (pts[1] if not at_end and len(pts) > 1 else p)
        horizontal_arrival = abs(p[1] - q[1]) < 1e-9 and abs(p[0] - q[0]) > 1e-9
        corner = (centre[0], p[1]) if horizontal_arrival else (p[0], centre[1])
        legs = [corner, centre] if at_end else [centre, corner]
        return pts + legs if at_end else legs + pts

    def _tidy(self, pts):
        """Remove repeated points and points in the middle of straight lines."""
        out = [pts[0]]
        for q in pts[1:]:
            if math.dist(q, out[-1]) > 1e-6:
                out.append(q)
        res = [out[0]]
        for k in range(1, len(out) - 1):
            a, b, c = res[-1], out[k], out[k + 1]
            if abs((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])) > 1e-9:
                res.append(b)
        if len(out) > 1:
            res.append(out[-1])
        return res

    # ---- pull-tight optimisation (exact geometry, off-grid) --------------
    def _octi_world(self, a, b):
        """Ways to join two exact points with octilinear segments:
        directly if horizontal / vertical / 45 degrees, otherwise with one
        bend (straight then 45 degrees, or 45 degrees then straight)."""
        dx, dy = b[0] - a[0], b[1] - a[1]
        if abs(dx) < 1e-9 or abs(dy) < 1e-9 or abs(abs(dx) - abs(dy)) < 1e-9:
            return [[a, b]]
        k = min(abs(dx), abs(dy))
        sx, sy = math.copysign(1, dx), math.copysign(1, dy)
        m1 = (a[0] + sx * k, a[1] + sy * k)          # 45 degrees first
        m2 = (b[0] - sx * k, b[1] - sy * k)          # straight first
        return [[a, m2, b], [a, m1, b]]

    def _route_cost(self, l, pts):
        """Length with the wrong-way factor of the layer, plus bend count:
        used to prefer, among clean shortcuts, the one that follows the layer
        direction (e.g. horizontal on top)."""
        c = 0.0
        for i in range(len(pts) - 1):
            dx, dy = pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]
            L = math.hypot(dx, dy)
            horiz, vert = abs(dy) < 1e-9, abs(dx) < 1e-9
            f = 1.0
            if self.ldir[l] == "H" and not horiz:
                f += self.costs["wrong_way"] * (1 if vert else 0.5)
            if self.ldir[l] == "V" and not vert:
                f += self.costs["wrong_way"] * (1 if horiz else 0.5)
            c += L * f
        return c + 0.3 * (len(pts) - 2)

    def _esc_load(self, net, l, pts):
        """How much of a polyline lies in the exit corridors of fine-pitch
        pins of OTHER nets (number of corridor cells crossed)."""
        if not self.esc_any[l]:
            return 0
        key = (net, l)
        if key not in self._esc_own_set:              # the net's own corridor cells, as a set
            self._esc_own_set[key] = {(r, c) for ll, r, c in self.esc_own.get(net, []) if ll == l}
        own = self._esc_own_set[key]
        n = 0
        for k in range(len(pts) - 1):
            for r, c in self.grid.line_cells(pts[k], pts[k + 1]):
                if not (0 <= r < self.grid.ny and 0 <= c < self.grid.nx):
                    continue                   # candidate point outside the board
                if self.esc_total[l][r, c] > 0 and (r, c) not in own:
                    n += 1
        return n

    def _pull_tight(self, net, l, pts, width):
        """Greedy string pulling: from each point jump to the farthest later
        point reachable with an exactly clean octilinear shortcut. A shortcut
        is refused when it would run through the exit corridor of somebody
        else's fine-pitch pin more than the searched path did: the search
        paid to stay out of there, straightening must not undo it."""
        if len(pts) <= 2:
            return pts
        out = [pts[0]]
        i = 0
        while i < len(pts) - 1:
            best = None
            for j in range(len(pts) - 1, i, -1):
                options = []
                load = None
                for cand in self._octi_world(pts[i], pts[j]):
                    segs = [(l, cand[k], cand[k + 1]) for k in range(len(cand) - 1)]
                    if j == i + 1 and cand == [pts[i], pts[j]]:
                        options.append(cand)              # original segment: always kept
                    elif self._exact_ok(net, segs, [], width):
                        if load is None:
                            load = self._esc_load(net, l, pts[i:j + 1])
                        if self._esc_load(net, l, cand) <= load and \
                                self._graze(net, l, cand, width) <= self._graze(net, l, pts[i:j + 1], width):
                            options.append(cand)
                if options:
                    best = (j, min(options, key=lambda c: self._route_cost(l, c)))
                    break
            j, cand = best if best else (i + 1, [pts[i], pts[i + 1]])
            out += cand[1:]
            i = j
        return self._tidy(out)

    def _graze(self, net, l, pts, width):
        """How many pads of the net itself the polyline touches WITHOUT
        entering them (a track running along a pad edge). Entering a pad
        (a vertex inside it) is the normal way and does not count."""
        def sd(a, b, c, d):
            """distance between segments ab and cd"""
            def ps(p, q, r):
                vx, vy = r[0] - q[0], r[1] - q[1]
                L2 = vx * vx + vy * vy
                t = 0.0 if L2 < 1e-12 else max(0.0, min(1.0, ((p[0] - q[0]) * vx + (p[1] - q[1]) * vy) / L2))
                return math.dist(p, (q[0] + t * vx, q[1] + t * vy))
            return min(ps(a, c, d), ps(b, c, d), ps(c, a, b), ps(d, a, b))
        n = 0
        for pad in self.net_pads.get(net, []):
            if l not in self._pad_layers(pad):
                continue
            poly = self.polys[id(pad)]
            if any(inside_poly(q, poly) for q in pts):
                continue
            edges = list(zip(poly, poly[1:] + poly[:1]))
            if any(sd(a, b, c, d) < width / 2 + 0.05 for a, b in zip(pts, pts[1:]) for c, d in edges):
                n += 1
        return n

    @staticmethod
    def _right_angles(pts):
        """Indexes of the vertices where the polyline turns by exactly 90 degrees."""
        out = []
        for k in range(1, len(pts) - 1):
            u = (pts[k][0] - pts[k - 1][0], pts[k][1] - pts[k - 1][1])
            v = (pts[k + 1][0] - pts[k][0], pts[k + 1][1] - pts[k][1])
            if abs(u[0] * v[0] + u[1] * v[1]) < 1e-9 and math.hypot(*u) > 1e-9 and math.hypot(*v) > 1e-9:
                out.append(k)
        return out

    def _no_micro_jog(self, net, l, pts, width, short=0.3):
        """Remove the tiny right-angle steps (a leg shorter than 'short' mm
        that turns by 90 degrees). They come from joining a grid-aligned run
        to a diagonal that aims at an off-grid pad centre. The step and its
        neighbour are replaced by a direct octilinear join of the points
        around them, if that is clean and leaves fewer right angles."""
        for _ in range(8):                               # a few passes are plenty
            bad = [k for k in self._right_angles(pts)
                   if min(math.dist(pts[k - 1], pts[k]), math.dist(pts[k], pts[k + 1])) < short]
            done = False
            for k in bad:
                for i, j in ((k - 1, k + 2), (k - 2, k + 1), (k - 1, k + 1)):
                    if i < 0 or j > len(pts) - 1:
                        continue
                    for cand in self._octi_world(pts[i], pts[j]):
                        new = self._tidy(pts[:i] + cand + pts[j + 1:])
                        if len(self._right_angles(new)) >= len(self._right_angles(pts)) or self._has_sharp(new):
                            continue
                        segs = [(l, cand[m], cand[m + 1]) for m in range(len(cand) - 1)]
                        if self._exact_ok(net, segs, [], width):
                            pts, done = new, True
                            break
                    if done:
                        break
                if done:
                    break
            if not done:
                break
        return pts

    def _has_sharp(self, pts):
        """True if the polyline turns by more than 90 degrees anywhere."""
        for i in range(1, len(pts) - 1):
            a, b, c = pts[i - 1], pts[i], pts[i + 1]
            u = (b[0] - a[0], b[1] - a[1])
            v = (c[0] - b[0], c[1] - b[1])
            if u[0] * v[0] + u[1] * v[1] < -1e-9:
                return True
        return False

    def _chamfer(self, net, l, pts, width):
        """Replace each 90-degree (or sharper) corner B of A-B-C with two
        points on A-B and B-C, so the corner becomes a 45-degree cut. The cut
        is as long as possible (up to 'chamfer_mm') while staying clean; the
        corner is kept only if not even a small cut fits."""
        if len(pts) < 3:
            return pts
        max_cut = self.opts.get("chamfer_mm", 1.0)
        # Only the narrow pins of an IC must stay free of bends; on a wide pad
        # a 45-degree cut is welcome (it replaces a right angle beside it).
        end_polys = [self.polys[id(pd)] for pd in (self._pad_centred_at(net, pts[0]),
                                                    self._pad_centred_at(net, pts[-1]))
                     if pd and not self._is_wide(pd, width)]
        out = [pts[0]]
        for k in range(1, len(pts) - 1):
            A, B, C = pts[k - 1], pts[k], pts[k + 1]      # original neighbours
            la, lc = math.dist(A, B), math.dist(B, C)
            if la < 1e-6 or lc < 1e-6:
                out.append(B)
                continue
            u = ((B[0] - A[0]) / la, (B[1] - A[1]) / la)
            v = ((C[0] - B[0]) / lc, (C[1] - B[1]) / lc)
            if abs(u[0] * v[0] + u[1] * v[1]) > 1e-6:  # only exact right angles are cut
                out.append(B)
                continue
            A = out[-1]                                   # check against what is already drawn
            done = False
            for cut in (max_cut, max_cut * 0.6, max_cut * 0.35, 0.2):
                # never eat more than half of a segment shared with another corner
                c = min(cut, la * 0.5 if k > 1 else la * 0.9, lc * 0.5 if k < len(pts) - 2 else lc * 0.9)
                if c < 0.1:
                    continue
                P = (round(B[0] - u[0] * c, 6), round(B[1] - u[1] * c, 6))
                Q = (round(B[0] + v[0] * c, 6), round(B[1] + v[1] * c, 6))
                # never move a corner that sits on a pad centre
                if self._pad_centred_at(net, B):
                    break
                # the cut must not put a bend on top of the end pads
                if any(inside_poly(P, ep) or inside_poly(Q, ep) for ep in end_polys):
                    continue
                if self._exact_ok(net, [(l, A, P), (l, P, Q), (l, Q, C)], [], width):
                    out += [P, Q]
                    done = True
                    break
            if not done:
                out.append(B)
        out.append(pts[-1])
        return self._tidy(out)

    @staticmethod
    def _is_wide(pad, width):
        """A pad wide enough to take a 45-degree bend of a track of this
        width: its smaller side is at least twice the track width and at
        least 0.5 mm (passives, test points, SOT/SOIC pins - not fine pitch)."""
        return pad is not None and min(pad["w"], pad["h"]) >= max(2 * width, 0.5)

    def _pad_centred_at(self, net, pt):
        """The pad of 'net' whose centre is exactly at pt (or None)."""
        for pd in self.net_pads.get(net, []):
            if math.dist((pd["x"], pd["y"]), pt) < 1e-4:
                return pd
        return None

    def _axial_end(self, net, l, pts, width, at_end):
        """If the leg touching the pad centre is not horizontal/vertical,
        rebuild the end of the path so the last leg is: from an earlier point
        P, octilinear to a point Y on a horizontal or vertical line through
        the centre C, then straight into C. Keeps the first clean solution
        that replaces the fewest points."""
        if len(pts) < 2:
            return pts
        seq = pts if at_end else pts[::-1]          # work as if at the end
        C, B = seq[-1], seq[-2]
        pad = self._pad_centred_at(net, C)
        poly = self.polys[id(pad)] if pad else None

        def edge_dist(ax, ay):
            # distance from the centre to the pad edge along this axis
            if not poly:
                return 0.0
            d = 0.0
            while inside_poly((C[0] + ax * (d + 0.01), C[1] + ay * (d + 0.01)), poly) and d < 10:
                d += 0.01
            return d

        def jog_inside_pad(route):
            # every bend of the final approach must lie OUTSIDE the pad copper
            return poly is not None and any(inside_poly(q, poly) for q in route[1:-1])

        round_pad = pad is not None and pad.get("shape") == "circle"

        def straight_in(a, b):
            # axial, or (for round pads) exactly 45 degrees
            dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
            return dx < 1e-9 or dy < 1e-9 or (round_pad and abs(dx - dy) < 1e-9)

        def has_zigzag(route):
            # any turn sharper than 90 degrees, or more than two bends = a squiggle
            if len(route) > 4:
                return True
            for i in range(1, len(route) - 1):
                a, b, c = route[i - 1], route[i], route[i + 1]
                u = (b[0] - a[0], b[1] - a[1])
                v = (c[0] - b[0], c[1] - b[1])
                if u[0] * v[0] + u[1] * v[1] < -1e-9:
                    return True
            return False

        # Wide pads (passives, test points, connectors - not fine-pitch pins):
        # the track may reach the centre along an axis or at exactly 45
        # degrees, and the last bend may sit on the pad as long as it is a
        # gentle 45-degree one. This is how a designer draws it by hand:
        # the diagonal runs up to the pad and a short straight stub ends in
        # the centre. Forcing the bend outside the pad here would need a
        # right-angle dog-leg, which is worse.
        wide_pad = self._is_wide(pad, width)
        if wide_pad:
            dx, dy = abs(C[0] - B[0]), abs(C[1] - B[1])
            octi = dx < 1e-9 or dy < 1e-9 or abs(dx - dy) < 1e-9
            gentle = True
            if len(seq) > 2:
                A = seq[-3]
                u = (B[0] - A[0], B[1] - A[1])
                v = (C[0] - B[0], C[1] - B[1])
                nu, nv = math.hypot(*u), math.hypot(*v)
                # turn at B of 45 degrees at most (cosine >= 0.707)
                gentle = nu > 1e-9 and nv > 1e-9 and (u[0] * v[0] + u[1] * v[1]) / (nu * nv) > 0.70
            if octi and gentle:
                return pts
        # Already straight into the centre, with no bend on the pad? keep it
        if straight_in(B, C) and not jog_inside_pad(seq[-3:] if len(seq) > 2 else seq):
            return pts
        axes = [(0, -1), (0, 1), (-1, 0), (1, 0)]    # up, down, left, right
        # 45-degree final legs: natural for round pads; for the others only as
        # a fallback (extra cost), still with the bend OUTSIDE the pad
        h = math.sqrt(0.5)
        diag_axes = [(h, h), (h, -h), (-h, h), (-h, -h)]
        axes += diag_axes
        # Candidate restart points P: the last few vertices AND points along
        # the segments before them, so a long straight run can bend exactly
        # where a clean entry starts (not at an awkward existing vertex).
        anchor = max(0, len(seq) - 8)
        cands = []
        for k in range(len(seq) - 2, anchor - 1, -1):
            cands.append((k, seq[k], seq[:k]))
            if k > 0:
                A, Bk = seq[k - 1], seq[k]
                L = math.dist(A, Bk)
                t = 0.5
                while t < min(L, 6.0):
                    P = (round(Bk[0] + (A[0] - Bk[0]) * t / L, 6), round(Bk[1] + (A[1] - Bk[1]) * t / L, 6))
                    cands.append((k, P, seq[:k]))
                    t += 0.5
        # The OTHER end of this run may be a pad too: if a candidate restarts
        # from it, its first leg must also enter that pad straight with the
        # bend outside, otherwise fixing one end just breaks the other.
        far_pad = self._pad_centred_at(net, seq[0])
        far_poly = self.polys[id(far_pad)] if far_pad else None
        far_round = far_pad is not None and far_pad.get("shape") == "circle"

        def far_ok(route):
            if far_pad is None or len(route) < 2 or math.dist(route[0], seq[0]) > 1e-6:
                return True
            a, b = route[0], route[1]
            dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
            if not (dx < 1e-9 or dy < 1e-9 or abs(dx - dy) < 1e-9):
                return False                  # leaving the far pad: straight or exactly 45
            return len(route) < 3 or not inside_poly(route[1], far_poly)

        best = None
        # corridor cells of other pins crossed by the path as it was searched:
        # a rebuilt entry may not cross more of them
        base_load = self._esc_load(net, l, seq)
        for k, P, prefix in cands:
            if poly and inside_poly(P, poly):
                continue                             # restart only from a point OUTSIDE the pad
            routes = []
            dxp, dyp = abs(C[0] - P[0]), abs(C[1] - P[1])
            if straight_in(P, C) or abs(dxp - dyp) < 1e-9:
                routes.append([P, C])          # one straight line (45 degrees costs a little)
            for ax, ay in axes:
                # the straight final leg starts beyond the pad edge
                d0 = edge_dist(ax, ay) + width / 2 + 0.05
                for d in [d0 + e for e in (0.0, 0.2, 0.5, 1.0, 1.5, 2.0, 3.0)]:
                    Y = (round(C[0] + ax * d, 6), round(C[1] + ay * d, 6))
                    for cand in self._octi_world(P, Y):
                        routes.append(cand + [C])
            for route in routes:
                route_t = self._tidy(route)
                if has_zigzag(route_t) or jog_inside_pad(route_t):
                    continue
                tail = self._tidy(prefix[anchor:] + route_t)
                if self._has_sharp(tail) or not far_ok(self._tidy(prefix + route_t)):
                    continue
                if self._esc_load(net, l, prefix + route_t) > base_load:
                    continue                         # would fence in somebody else's pin
                # compare whole tails from the same anchor: length with layer
                # direction, plus a price per bend (fewer bends = cleaner)
                cost = self._route_cost(l, tail) + 1.5 * (len(tail) - 2)
                last = route_t[-2], route_t[-1]
                if not round_pad and abs(last[0][0] - last[1][0]) > 1e-9 and abs(last[0][1] - last[1][1]) > 1e-9:
                    # 45-degree entry into a square pad: fine when it really
                    # shortens the track; free on length-critical (RF) nets
                    cost += 0.0 if net in self.rf_nets else 1.0
                if best is not None and cost >= best[0]:
                    continue
                segs = [(l, route_t[i], route_t[i + 1]) for i in range(len(route_t) - 1)]
                if self._exact_ok(net, segs, [], width):
                    best = (cost, self._tidy(prefix + route_t))
        if best:
            return best[1] if at_end else best[1][::-1]
        return pts

    # ---- one connection -------------------------------------------------
    def _layer_ok(self, src_cells, goals, allow_via):
        if allow_via:
            return [self.role[l] == "signal" for l in range(self.L)]
        common = {l for l, _, _ in src_cells} & {l for l, _, _ in goals}
        return [l in common and self.role[l] == "signal" for l in range(self.L)]

    def _connect(self, net, src_cells, dst_pad, width, max_vias, extra):
        """Returns covered cells, None (no path) or False (path not clean).
        First inside a box around the two ends (fast: most links are short),
        then, if no path is found there, on the whole board."""
        g = self.grid
        cells = list(src_cells) + list(self.pad_cells[id(dst_pad)])
        if cells and self.opts.get("search_window", True) and not os.environ.get("NO_WIN"):
            rs = [c[1] for c in cells]
            cs = [c[2] for c in cells]
            span = max(max(rs) - min(rs), max(cs) - min(cs))
            mrg = max(int(8.0 / g.step), span)               # at least 8 mm around, the length of the link for long ones
            win = (max(min(rs) - mrg, 0), min(max(rs) + mrg + 1, g.ny),
                   max(min(cs) - mrg, 0), min(max(cs) + mrg + 1, g.nx))
            if (win[1] - win[0]) * (win[3] - win[2]) < 0.7 * g.ny * g.nx:
                self._win = win
                try:
                    res = self._connect_in(net, src_cells, dst_pad, width, max_vias, extra)
                finally:
                    self._win = None
                if res is not None:
                    return res
        return self._connect_in(net, src_cells, dst_pad, width, max_vias, extra)

    def _connect_in(self, net, src_cells, dst_pad, width, max_vias, extra):
        """One attempt of _connect (inside the current search window)."""
        nid = self.net_id[net]
        self._use_layers_for(net)
        free, via_ok = self._free_maps(nid, width, extra)
        if self._neck:
            # neck-down zones: around fine-pitch pads the narrow width is allowed,
            # everywhere else the track keeps the rule width
            wn, zones = self._neck
            free_n, _ = self._free_maps(nid, wn, extra)
            yy, xx = np.mgrid[0:self.grid.ny, 0:self.grid.nx]
            X = self.grid.x0 + xx * self.grid.step
            Y = self.grid.y0 + yy * self.grid.step
            Z = np.zeros((self.grid.ny, self.grid.nx), dtype=bool)
            for zx, zy, zr in zones:
                Z |= (X - zx) ** 2 + (Y - zy) ** 2 <= zr * zr
            free = [np.where(Z, free_n[l], free[l]) for l in range(self.L)]
        goals = {g for g in self.pad_cells[id(dst_pad)] if free[g[0]][g[1], g[2]]}
        src = [s for s in src_cells if free[s[0]][s[1], s[2]]]
        if not goals or not src:
            return None
        allow_via = max_vias is None or max_vias > 0
        path = self.search(free, via_ok, src, goals, self._layer_ok(src, goals, allow_via),
                           allow_via, self._overlap_pen(net, self._keep_pen_for(net)),
                           self.keep_via_extra)
        if not path:
            return None
        return self._commit(net, path, dst_pad, width)

    def _commit(self, net, path, dst_pad, width):
        """Cell path -> runs of world points with exact pad centres -> checked
        -> painted and stored."""
        # the pad the path starts from, if any: it must have copper on the
        # layer the path starts on (a track that starts on the bottom layer
        # under a top-side SMD pad does NOT start from that pad)
        sp = self._pad_at(net, path[0][1:], exclude=dst_pad, layer=path[0][0])
        runs, cur = [], [path[0]]
        for cell in path[1:]:
            if cell[0] != cur[-1][0]:
                runs.append(cur)
                cur = [cell]
            else:
                cur.append(cell)
        runs.append(cur)
        clean = [[run[0][0], [self.grid.world(r, c) for _, r, c in run]] for run in runs]
        clean[-1][1] = self._approach(clean[-1][1], (dst_pad["x"], dst_pad["y"]), at_end=True)
        if sp:
            clean[0][1] = self._approach(clean[0][1], (sp["x"], sp["y"]), at_end=False)
        clean = [(l, self._tidy(pts)) for l, pts in clean]
        if not sp:
            clean[0] = (clean[0][0], self._link_start(net, clean[0][0], clean[0][1]))
        full_w = width
        if self._neck:
            width = self._neck[0]        # geometry clean-up checked with the narrow width;
                                         # the real widths are verified after the split below
        # Pull tight: replace detours with the most direct octilinear route
        # that is still clean (centre to centre whenever possible)
        clean = [(l, self._pull_tight(net, l, pts, width)) for l, pts in clean]
        # Enter / leave pads straight (vertical or horizontal into the centre)
        # whenever there is room, instead of a short 45-degree stub
        clean[-1] = (clean[-1][0], self._axial_end(net, clean[-1][0], clean[-1][1], width, True))
        if sp:
            clean[0] = (clean[0][0], self._axial_end(net, clean[0][0], clean[0][1], width, False))
        # No 90-degree corners: cut every right angle with a 45-degree chamfer
        clean = [(l, self._chamfer(net, l, pts, width)) for l, pts in clean]
        # ... and no tiny right-angle steps either
        clean = [(l, self._no_micro_jog(net, l, pts, width)) for l, pts in clean]
        # Last guard: a turn sharper than 90 degrees (a squiggle) is never kept:
        # pull the run tight again and re-do the straight pad entries
        fixed = []
        for idx, (l, pts) in enumerate(clean):
            if self._has_sharp(pts):
                pts = self._pull_tight(net, l, pts, width)
                if idx == len(clean) - 1:
                    pts = self._axial_end(net, l, pts, width, True)
                if idx == 0 and sp:
                    pts = self._axial_end(net, l, pts, width, False)
            fixed.append((l, pts))
        clean = fixed
        segs = [(l, pts[i], pts[i + 1]) for l, pts in clean for i in range(len(pts) - 1)]
        vias = [pts[0] for _, pts in clean[1:]]
        # Widths per piece: narrow only inside the neck zones, rule width elsewhere
        pieces = []
        for l, a, b in segs:
            for u, v, w in self._split_neck(a, b, full_w):
                pieces.append((l, u, v, w))
        # short wide pieces sandwiched between narrow ones (along the whole
        # path, across segment boundaries) become narrow: no wide blobs
        if self._neck:
            minw = self.opts.get("neck_min_wide_mm", 1.0)
            wn = self._neck[0]
            i = 0
            while i < len(pieces):
                if pieces[i][3] == full_w:
                    j = i
                    run_len = 0.0
                    while j < len(pieces) and pieces[j][3] == full_w and pieces[j][0] == pieces[i][0]:
                        run_len += math.dist(pieces[j][1], pieces[j][2])
                        j += 1
                    narrow_before = i > 0 and pieces[i - 1][3] == wn
                    narrow_after = j < len(pieces) and pieces[j][3] == wn
                    if run_len < minw and (narrow_before or narrow_after):
                        for k in range(i, j):
                            pieces[k] = (pieces[k][0], pieces[k][1], pieces[k][2], wn)
                    i = j
                else:
                    i += 1
        for w in sorted({p[3] for p in pieces}):
            group = [(l, u, v) for l, u, v, ww in pieces if ww == w]
            if not self._exact_ok(net, group, vias if w == min(p[3] for p in pieces) else [], w):
                return False
        it = self.items.setdefault(net, {"tracks": [], "vias": []})
        def trim(l, a, b, w0):
            """Cut away the parts of a-b that lie on same-net copper already
            drawn on this layer (collinear overlap): no doubled tracks."""
            pieces = [(a, b)]
            for l2, p, q, w in it["tracks"]:
                if l2 != l:
                    continue
                nxt = []
                for u, v in pieces:
                    L = math.dist(u, v)
                    if L < 1e-6 or point_seg_dist(p, u, v) > 1e-3 and point_seg_dist(q, u, v) > 1e-3 \
                            and point_seg_dist(u, p, q) > 1e-3 and point_seg_dist(v, p, q) > 1e-3:
                        nxt.append((u, v))
                        continue
                    # collinear? both ends of the old segment on the line u-v
                    dx, dy = (v[0] - u[0]) / L, (v[1] - u[1]) / L
                    def off(pt):
                        return abs((pt[0] - u[0]) * dy - (pt[1] - u[1]) * dx)
                    if off(p) > 1e-3 or off(q) > 1e-3:
                        nxt.append((u, v))
                        continue
                    t = lambda pt: (pt[0] - u[0]) * dx + (pt[1] - u[1]) * dy
                    lo, hi = sorted((t(p), t(q)))
                    at = lambda k: (round(u[0] + dx * k, 6), round(u[1] + dy * k, 6))
                    if lo > 1e-6:
                        nxt.append((u, at(min(lo, L))))
                    if hi < L - 1e-6:
                        nxt.append((at(max(hi, 0)), v))
                pieces = nxt
            return [(l, u, v, w0) for u, v in pieces if math.dist(u, v) > 1e-6]
        # start the branch from the last point where it touches its own net
        own_t, own_v = self._own_copper(net)             # existing + routed copper of this net
        pieces, vias = self._drop_redundant_start(net, own_t, own_v, pieces, vias,
                                                  start=(clean[0][0], clean[0][1][0]))
        # ... and end it at the first point where it reaches the copper the
        # destination pad already has
        pieces, vias = self._drop_redundant_end(net, own_t, own_v, pieces, vias)
        # the joints just made may leave a tiny right-angle step: straighten
        # every stretch of pieces that share layer and width
        tidy, k = [], 0
        while k < len(pieces):
            j = k
            while j + 1 < len(pieces) and pieces[j + 1][0] == pieces[k][0] and \
                    abs(pieces[j + 1][3] - pieces[k][3]) < 1e-9 and math.dist(pieces[j][2], pieces[j + 1][1]) < 1e-6:
                j += 1
            l, w0 = pieces[k][0], pieces[k][3]
            pts = [pieces[k][1]] + [q[2] for q in pieces[k:j + 1]]
            if j > k:
                pts = self._no_micro_jog(net, l, pts, w0)
            tidy += [(l, pts[m], pts[m + 1], w0) for m in range(len(pts) - 1)]
            k = j + 1
        pieces = tidy
        new = {"tracks": [], "vias": vias}
        for l, a, b, w0 in pieces:
            if a != b:
                new["tracks"] += trim(l, a, b, w0)
        # a track running straight over the centre of another pad of its net
        # is split there: every pad it serves gets a track end of its own
        cut = []
        for l, a, b, w0 in new["tracks"]:
            L = math.dist(a, b)
            stops = sorted((math.dist(a, (q["x"], q["y"])), (q["x"], q["y"]))
                           for q in self.net_pads.get(net, [])
                           if l in self._pad_layers(q) and point_seg_dist((q["x"], q["y"]), a, b) < 1e-4
                           and 1e-4 < math.dist(a, (q["x"], q["y"])) < L - 1e-4)
            pts = [a] + [c for _, c in stops] + [b]
            cut += [(l, pts[i], pts[i + 1], w0) for i in range(len(pts) - 1)]
        new["tracks"] = cut
        it["tracks"] += new["tracks"]
        it["vias"] += new["vias"]
        self._paint_items(net, new)
        self.sync()                                # show the new copper to the listener
        # cells really covered by the copper that was kept (sources of later branches)
        covered = [(l, r, c) for l, a, b, _ in pieces for r, c in self.grid.line_cells(a, b)
                   if point_seg_dist(self.grid.world(r, c), a, b) < 1e-3]
        return covered + list(self.pad_cells[id(dst_pad)])

    @staticmethod
    def _touch_param(u, v, p, q, eps=1e-4, side=0.05):
        """Largest position (0..1) along segment u-v where it touches segment
        p-q, or None if the two segments do not touch at all."""
        ux, uy = v[0] - u[0], v[1] - u[1]
        px, py = q[0] - p[0], q[1] - p[1]
        L = math.hypot(ux, uy)
        if L < 1e-9:
            return None
        den = ux * py - uy * px
        if abs(den) > 1e-12:
            # not parallel: one crossing point at most
            t = ((p[0] - u[0]) * py - (p[1] - u[1]) * px) / den
            k = ((p[0] - u[0]) * uy - (p[1] - u[1]) * ux) / den
            tol_t, tol_k = eps / L, eps / max(math.hypot(px, py), 1e-9)
            if -tol_t <= t <= 1 + tol_t and -tol_k <= k <= 1 + tol_k:
                return min(max(t, 0.0), 1.0)
            return None
        # parallel: they touch if they lie on the same line and overlap. Two
        # tracks less than 'side' mm apart are one on top of the other for
        # all practical purposes (pad centres a few microns off each other),
        # so they count as the same line too.
        if abs((p[0] - u[0]) * uy - (p[1] - u[1]) * ux) / L > side:
            return None
        tp = ((p[0] - u[0]) * ux + (p[1] - u[1]) * uy) / (L * L)
        tq = ((q[0] - u[0]) * ux + (q[1] - u[1]) * uy) / (L * L)
        lo, hi = min(tp, tq), max(tp, tq)
        if hi < -eps / L or lo > 1 + eps / L:
            return None
        return min(max(hi, 0.0), 1.0)

    def _linked_tracks(self, net, old_tracks, old_vias, l0, S):
        """The tracks of a net that are connected (through each other, vias and
        through-hole pads) to point S on layer l0."""
        eps = 1e-4
        # points where copper of different layers is joined: vias and
        # through-hole pads of this net
        joints = list(old_vias) + [(q["x"], q["y"]) for q in self.net_pads.get(net, [])
                                   if len(self._pad_layers(q)) > 1]
        n = len(old_tracks)
        on_joint = [[j for j, J in enumerate(joints) if point_seg_dist(J, t[1], t[2]) < eps]
                    for t in old_tracks]
        seeds = [i for i, t in enumerate(old_tracks)
                 if point_seg_dist(S, t[1], t[2]) < eps and
                 (t[0] == l0 or any(math.dist(S, joints[j]) < eps for j in on_joint[i]))]
        linked, stack = set(seeds), list(seeds)
        while stack:
            i = stack.pop()
            ti = old_tracks[i]
            for k in range(n):
                if k in linked:
                    continue
                tk = old_tracks[k]
                same_layer = ti[0] == tk[0] and self._touch_param(ti[1], ti[2], tk[1], tk[2], side=eps) is not None
                if same_layer or set(on_joint[i]) & set(on_joint[k]):
                    linked.add(k)
                    stack.append(k)
        return [old_tracks[i] for i in sorted(linked)]

    def _drop_redundant_end(self, net, old_tracks, old_vias, pieces, vias):
        """Mirror image of _drop_redundant_start. The pad a branch is heading
        for may already have copper of its own (a short hop to a neighbour):
        as soon as the new branch touches that copper the connection is made,
        and whatever follows - up to the pad centre - would only lie on top
        of it. The branch is cut at that FIRST touch and ends there with a
        T-junction."""
        if not pieces or not old_tracks:
            return pieces, vias
        l_end, E = pieces[-1][0], pieces[-1][2]
        island = self._linked_tracks(net, old_tracks, old_vias, l_end, E)
        if not island:
            return pieces, vias
        for i, (l, a, b, w) in enumerate(pieces):
            best, best_old = None, None
            for l2, p, q, _ in island:
                if l2 != l:
                    continue
                # (parallel copper closer than 3/4 of the width overlaps: it counts as a touch)
                t = self._touch_param(b, a, p, q, side=0.75 * w)   # seen from the far end ...
                if t is not None and (best is None or 1 - t < best):
                    best, best_old = 1 - t, (p, q)         # ... = first touch from the near end
            if best is None:
                continue
            if i == len(pieces) - 1 and (1 - best) * math.dist(a, b) < 1e-6:
                return pieces, vias            # touches only at its very end: nothing to cut
            X = (round(a[0] + (b[0] - a[0]) * best, 6), round(a[1] + (b[1] - a[1]) * best, 6))
            kept = pieces[:i] + ([(l, a, X, w)] if math.dist(a, X) > 1e-6 else [])
            # exact joint on the centreline of the copper that was reached
            p, q = best_old
            d2 = (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2
            k = 0.0 if d2 < 1e-12 else min(1.0, max(0.0, ((X[0] - p[0]) * (q[0] - p[0]) +
                                                          (X[1] - p[1]) * (q[1] - p[1])) / d2))
            F = (round(p[0] + (q[0] - p[0]) * k, 6), round(p[1] + (q[1] - p[1]) * k, 6))
            d = math.dist(F, X)
            if d > 1e-6:
                La = math.dist(a, X)
                # leave the branch a little earlier and reach the joint at
                # 45 degrees; a square step only if that does not fit
                Xp = (round(X[0] - (X[0] - a[0]) / La * d, 6), round(X[1] - (X[1] - a[1]) / La * d, 6)) \
                    if La > d + 1e-6 else None
                if Xp and self._exact_ok(net, [(l, a, Xp), (l, Xp, F)], [], w):
                    kept = pieces[:i] + [(l, a, Xp, w), (l, Xp, F, w)]
                else:
                    kept = kept + [(l, X, F, w)]
            if not kept:
                # The branch reaches the destination's copper at its very first
                # point. If it got there through a via, that via IS the whole
                # connection: keep it alone and drop the rest.
                first_via = [v for v in vias if math.dist(v, X) < 1e-6]
                if first_via:
                    return [], first_via
                return pieces, vias            # no via there: leave the branch alone
            ends = {pt for _, u, v, _ in kept for pt in (u, v)} - {X, F}
            return kept, [v for v in vias if any(math.dist(v, e) < 1e-6 for e in ends)]
        return pieces, vias

    def _drop_redundant_start(self, net, old_tracks, old_vias, pieces, vias, start=None):
        """A new branch of a net may leave a pad next to copper the net already
        has there, and cross that copper a little further on: two tracks on
        top of each other. Everything before the LAST point where the new
        branch touches the existing copper of its own net adds nothing, so it
        is cut away and the branch starts there, as a clean T-junction.

        Only copper that is really connected to the starting point counts: a
        net can still have separate islands (short hops routed earlier), and
        touching one of those on the way is a useful connection, not a
        redundant one.

        pieces: ordered [(layer, a, b, width)] from the source to the new pad.
        Returns the shortened (pieces, vias)."""
        if not pieces or not old_tracks:
            return pieces, vias
        # 'start' = (layer, point) where the path really begins; it differs
        # from the first piece when the path opens with a via
        l_s, p_s = start if start else (pieces[0][0], pieces[0][1])
        old_tracks = self._linked_tracks(net, old_tracks, old_vias, l_s, p_s)
        for i in range(len(pieces) - 1, -1, -1):
            l, a, b, w = pieces[i]
            best, best_old = None, None
            for l2, p, q, _ in old_tracks:
                if l2 != l:
                    continue
                t = self._touch_param(a, b, p, q, side=0.75 * w)
                if t is not None and (best is None or t > best):
                    best, best_old = t, (p, q)
            if best is None:
                continue
            if i == 0 and best * math.dist(a, b) < 1e-6:
                return pieces, vias            # touches only at its start: nothing to cut
            X = (round(a[0] + (b[0] - a[0]) * best, 6), round(a[1] + (b[1] - a[1]) * best, 6))
            kept = ([(l, X, b, w)] if math.dist(X, b) > 1e-6 else []) + pieces[i + 1:]
            # X may lie a few microns beside the old track (almost-overlapping
            # case): a tiny link to the old centreline keeps the joint exact
            p, q = best_old
            d2 = (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2
            k = 0.0 if d2 < 1e-12 else min(1.0, max(0.0, ((X[0] - p[0]) * (q[0] - p[0]) +
                                                          (X[1] - p[1]) * (q[1] - p[1])) / d2))
            F = (round(p[0] + (q[0] - p[0]) * k, 6), round(p[1] + (q[1] - p[1]) * k, 6))
            d = math.dist(F, X)
            if kept and d > 1e-6:
                Lb = math.dist(X, b)
                Xp = (round(X[0] + (b[0] - X[0]) / Lb * d, 6), round(X[1] + (b[1] - X[1]) / Lb * d, 6)) \
                    if Lb > d + 1e-6 else None
                if Xp and self._exact_ok(net, [(l, F, Xp), (l, Xp, b)], [], w):
                    kept = [(l, F, Xp, w), (l, Xp, b, w)] + kept[1:]     # 45-degree link
                else:
                    kept = [(l, F, X, w)] + kept                           # square step
            elif not kept and d > 1e-6:
                # The whole branch ran beside copper the net already has, but
                # its last point (the pad centre it was heading for) is not ON
                # that copper: keep the short link from the old centre line to
                # it. Without this the pad would look served and stay open.
                kept = [(l, F, X, w)]
            # keep only the vias that still join two kept pieces
            ends = {pt for _, u, v, _ in kept for pt in (u, v)} - {X}
            keep_v = [v for v in vias if any(math.dist(v, e) < 1e-6 for e in ends)]
            return kept, keep_v
        return pieces, vias

    def _split_neck(self, a, b, full_w):
        """Split segment a-b where it crosses the neck-zone circles: pieces
        inside a zone get the narrow width, the others the rule width."""
        if not self._neck:
            return [(a, b, full_w)]
        wn, zones = self._neck
        L = math.dist(a, b)
        if L < 1e-9:
            return [(a, b, full_w)]
        ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
        ts = {0.0, L}
        for zx, zy, zr in zones:
            # intersections of the line with the circle
            fx, fy = a[0] - zx, a[1] - zy
            bq = fx * ux + fy * uy
            cq = fx * fx + fy * fy - zr * zr
            disc = bq * bq - cq
            if disc > 0:
                for t in (-bq - math.sqrt(disc), -bq + math.sqrt(disc)):
                    if 0 < t < L:
                        ts.add(t)
        ts = sorted(ts)
        out = []
        for t0, t1 in zip(ts, ts[1:]):
            if t1 - t0 < 1e-6:
                continue
            tm = (t0 + t1) / 2
            mx, my = a[0] + ux * tm, a[1] + uy * tm
            inside = any((mx - zx) ** 2 + (my - zy) ** 2 <= zr * zr for zx, zy, zr in zones)
            p0 = (round(a[0] + ux * t0, 6), round(a[1] + uy * t0, 6)) if t0 > 0 else a
            p1 = (round(a[0] + ux * t1, 6), round(a[1] + uy * t1, 6)) if t1 < L else b
            w = wn if inside else full_w
            if out and out[-1][2] == w:
                out[-1] = (out[-1][0], p1, w)          # merge equal-width neighbours
            else:
                out.append((p0, p1, w))
        # a wide piece shorter than 'neck_min_wide_mm' between two narrow ones
        # is just a blob: make it narrow too (electrically irrelevant at that length)
        minw = self.opts.get("neck_min_wide_mm", 1.0)
        res = []
        for u, v, w in out:
            if w == full_w and math.dist(u, v) < minw and len(out) > 1:
                w = wn
            if res and res[-1][2] == w:
                res[-1] = (res[-1][0], v, w)
            else:
                res.append((u, v, w))
        return res

    def connect(self, net, src_cells, dst_pad, width, max_vias):
        """Normal search first; if it runs out of iterations (long, twisty
        connection), one greedier search (heuristic weight 2.5) that explores
        far fewer cells. Then the usual retries with extra clearance margin."""
        # a branch must not start from the copper hugging one of the net's own
        # pads (it would leave along the pad edge): start from the pad itself
        # or from the tracks further away
        ring = self._own_ring(net)
        if ring:
            kept = [x for x in src_cells if ring[x[0]] is None or not ring[x[0]][x[1], x[2]]]
            if kept:
                src_cells = kept
        h0 = self.opts["search"]["heuristic_weight"]
        m0 = self.opts["search"]["max_expansions"]
        # second attempt: greedier AND allowed to search longer (long nets)
        for h, m in ((h0, m0), (max(h0, 2.5), m0 * self.opts["search"].get("retry_factor", 4))):
            self.opts["search"]["heuristic_weight"] = h
            self.opts["search"]["max_expansions"] = m
            try:
                for extra in (0.0, self.grid.step * 0.5, self.grid.step):
                    res = self._connect(net, src_cells, dst_pad, width, max_vias, extra)
                    if res is None:
                        break
                    if res is not False:
                        return res
            finally:
                self.opts["search"]["heuristic_weight"] = h0
                self.opts["search"]["max_expansions"] = m0
        return None

    def connect_neck(self, net, src_cells, src_pad, dst_pad, width, max_vias):
        """Rule width first; then narrower (neck-down) at fine-pitch pads."""
        path = self.connect(net, src_cells, dst_pad, width, max_vias)
        if path:
            return path
        pads = [dst_pad] + ([src_pad] if src_pad else [])
        # every pad of this net too small for the rule width gets a neck zone
        # (also the start pad when the connection starts from the routed tree)
        small = [p for p in self.net_pads.get(net, []) if min(p["w"], p["h"]) < width]
        neck = min(min(p["w"], p["h"]) for p in pads)
        widths = [w for w in sorted({max(min(neck, width), self.def_w),
                                     max(min(neck, width) / 2, self.def_w), self.def_w}, reverse=True)
                  if w < width]
        # 1) neck-down only near the small pads: the rule width everywhere else
        if small:
            zones = [(p["x"], p["y"], max(p["w"], p["h"]) / 2 + self.opts.get("neck_length_mm", 0.5))
                     for p in small]
            for w in widths:
                self._neck = (w, zones)
                try:
                    path = self.connect(net, src_cells, dst_pad, width, max_vias)
                finally:
                    self._neck = None
                if path:
                    self.necks.append((net, w, "near pads only"))
                    return path
        # 2) last resort: the whole connection narrower
        for w in widths:
            path = self.connect(net, src_cells, dst_pad, w, max_vias)
            if path:
                self.necks.append((net, w, "whole connection"))
                return path
        return None

    # ---- rip-up probe ---------------------------------------------------
    def blockers(self, net, src_cells, dst_pad, width, max_vias):
        """Which non-protected nets stand in the way? Route once pretending
        they are not there (but paying a penalty to cross them) and collect
        the nets whose copper the path would collide with."""
        nid = self.net_id[net]
        # no ping-pong: a net already ripped twice stays where it is
        ripable = {self.net_id[n] for n in self.items
                   if n not in self.protected and n != net and n not in self._busy
                   and self.ripped_log.count(n) < self.opts["rip_up"].get("max_per_net", 6)}
        if not ripable:
            return set()
        free, via_ok = self._free_maps(nid, width, 0.0, ignore=ripable)
        self._use_layers_for(net)
        real, via_real = self._free_maps(nid, width)
        # crossing movable copper is expensive: the probe should disturb as few nets as it can
        penalty = [np.where(real[l], 0.0, 50.0) + self.keep_pen[l] for l in range(self.L)]
        goals = {g for g in self.pad_cells[id(dst_pad)] if free[g[0]][g[1], g[2]]}
        src = [s for s in src_cells if free[s[0]][s[1], s[2]]]
        allow_via = max_vias is None or max_vias > 0
        h0 = self.opts["search"]["heuristic_weight"]
        self.opts["search"]["heuristic_weight"] = max(h0, 1.6)    # a feasibility probe: a bit greedy
        try:
            # Searched from the pad outwards: the crowded part is next to the
            # pad, so the expensive cells are paid at once and the rest is a
            # straight run. (From the other end the search would have to
            # flood the board before affording them.)
            path = self.search(free, via_ok, list(goals), set(src), self._layer_ok(src, goals, allow_via),
                               allow_via, penalty, self.keep_via_extra)
        finally:
            self.opts["search"]["heuristic_weight"] = h0
        if not path:
            return set()
        # Only the places where the probe path is NOT allowed on the real
        # board matter: there, the movable copper closer than the needed
        # distance is what stands in the way. (Looking all along the path
        # would also name every innocent neighbour.)
        hit = set()
        st = self.grid.step
        # exactly the distance the free maps use, measured as a circle
        need_t = width / 2 + self.clear + st * 0.25
        need_v = self.via_size / 2 + self.clear + st * 0.25
        rad_t = int(math.ceil(need_t / st))
        rad_v = int(math.ceil(need_v / st))
        for k, (l, r, c) in enumerate(path):
            spots = []
            if not real[l][r, c]:
                spots.append((l, rad_t))
            if k > 0 and path[k - 1][0] != l and not via_real[r, c]:
                # a layer change here: the via must fit on every layer
                spots += [(m, rad_v) for m in range(self.L)]
            for m, rad in spots:
                need = need_t if rad == rad_t else need_v
                ra, rb = max(r - rad, 0), min(r + rad + 1, self.grid.ny)
                ca, cb = max(c - rad, 0), min(c + rad + 1, self.grid.nx)
                win = self.grid.owner[m, ra:rb, ca:cb]
                yy, xx = np.ogrid[ra - r:rb - r, ca - c:cb - c]
                close = (yy * yy + xx * xx) * st * st < need * need      # cells really too close
                for v in np.unique(win[close]):
                    if v in ripable and self.base_owner[m][ra:rb, ca:cb][close & (win == v)].tolist() != \
                            win[close & (win == v)].tolist():
                        hit.add(self.net_name[v])            # routed copper (not just a pad) of v
        return hit

    def rip(self, nets):
        for n in nets:
            self.items.pop(n, None)
            self.prehops.pop(n, None)      # its short hops are gone with it
        self._repaint()
        self.sync()
        self.ripped_log += list(nets)

    # ---- stage 0: short hops ---------------------------------------------
    # ---- holes in the planes under sensitive pins (datasheet 'plane_cutout') ---
    def plane_cutouts(self):
        """Rectangles where no zone may be poured (on every copper layer):
        under the pins a 'plane_cutout' constraint names, grown by 0.25 mm,
        but never over another pad of the same part (the exposed GND pad
        under the IC keeps its copper). Returns [(ref, pin, (x1, y1, x2, y2))]."""
        out = []
        for fp, data in self.components:
            for c in data.get("constraints", []):
                if c.get("category") != "plane_cutout":
                    continue
                for pad in self.constraint_pads(fp, c):
                    xs = [x for x, _ in self.polys[id(pad)]]
                    ys = [y for _, y in self.polys[id(pad)]]
                    x1, y1, x2, y2 = min(xs) - 0.25, min(ys) - 0.25, max(xs) + 0.25, max(ys) + 0.25
                    cx, cy = pad["x"], pad["y"]
                    for q in fp.pads:                  # do not eat the neighbours (EP, other pins)
                        if q is pad or q in self.constraint_pads(fp, c):
                            continue
                        qx = [x for x, _ in self.polys[id(q)]]
                        qy = [y for _, y in self.polys[id(q)]]
                        if min(qx) < x2 and max(qx) > x1 and min(qy) < y2 and max(qy) > y1:
                            # clip the side of the rectangle that faces q
                            if q["x"] > cx and min(qx) - 0.1 > cx:
                                x2 = min(x2, min(qx) - 0.1)
                            elif q["x"] < cx and max(qx) + 0.1 < cx:
                                x1 = max(x1, max(qx) + 0.1)
                            elif q["y"] > cy:
                                y2 = min(y2, min(qy) - 0.1)
                            else:
                                y1 = max(y1, max(qy) + 0.1)
                    out.append((fp.ref, pad["num"], (x1, y1, x2, y2), c.get("id", "?")))
        return out

    # ---- supply nets as zones -----------------------------------------------
    def _drop_via(self, net, pad, width, lz=None, reach=3.0):
        """A short track from 'pad' down to the plane: either to the nearest
        place (within 'reach' mm) where a new via fits, or to a via of the net
        that is already there (then no new via, and no track doubled on
        another). True if done."""
        nid = self.net_id[net]
        g = self.grid
        pl = self._pad_layers(pad)[0]
        free, via_ok = self._free_maps(nid, width)
        r0, c0 = g.cell(pad["x"], pad["y"])
        R = int(reach / g.step)
        goals = set()
        for r in range(max(r0 - R, 0), min(r0 + R + 1, g.ny)):
            for c in range(max(c0 - R, 0), min(c0 + R + 1, g.nx)):
                if via_ok[r, c] and free[pl][r, c] and (self._cover_now is None or self._cover_now[r, c]):
                    goals.add((pl, r, c))
        # vias of the net already joined to the plane are goals too
        old_vias = {}
        for v in self._own_copper(net)[1]:          # existing vias of the net too
            rc = g.cell(*v)
            if math.dist(v, (pad["x"], pad["y"])) <= reach and \
                    (self._cover_now is None or self._cover_now[rc[0], rc[1]]):
                goals.add((pl, rc[0], rc[1]))
                old_vias[(pl, rc[0], rc[1])] = v
        src = [x for x in self.pad_cells[id(pad)] if x[0] == pl and free[pl][x[1], x[2]]]
        if not src or not goals:
            return False
        path = self.search(free, via_ok, src, goals, [l == pl for l in range(self.L)], False,
                           self._overlap_pen(net, self._keep_pen_for(net)), None)
        if not path:
            return False
        end = path[-1]
        reuse = old_vias.get(tuple(end))
        pts = self._tidy([(pad["x"], pad["y"])] + [g.world(r, c) for _, r, c in path[:-1]]
                         + [reuse if reuse else g.world(end[1], end[2])])
        via = reuse or pts[-1]
        # only 0 / 45 / 90 degree pieces: the straight or one-bend octilinear
        # link pad centre -> via is preferred when it is clean; else the
        # searched path, pulled tight
        segs = None
        for route in self._octi_world((pad["x"], pad["y"]), via):
            cand = [(pl, a, b) for a, b in zip(route, route[1:]) if math.dist(a, b) > 1e-6]
            if self._exact_ok(net, cand, [] if reuse else [via], width):
                segs = cand
                break
        if segs is None:
            pts = self._pull_tight(net, pl, pts, width)
            segs = [(pl, a, b) for a, b in zip(pts, pts[1:]) if math.dist(a, b) > 1e-6]
            ang_ok = all(abs(b[0] - a[0]) < 1e-6 or abs(b[1] - a[1]) < 1e-6 or
                         abs(abs(b[0] - a[0]) - abs(b[1] - a[1])) < 1e-6 for _, a, b in segs)
            if not ang_ok or not self._exact_ok(net, segs, [] if reuse else [via], width):
                return False
        new = {"tracks": [(pl, a, b, width) for _, a, b in segs], "vias": [] if reuse else [via]}
        it = self.items.setdefault(net, {"tracks": [], "vias": []})
        it["tracks"] += new["tracks"]
        it["vias"] += new["vias"]
        self._paint_items(net, new)
        return True

    def _in_pad_vias(self, net, pad):
        """Vias INSIDE a large pad (the exposed thermal pad under an IC): up to
        a 3 x 3 grid that fits in the pad with the via fully on the copper.
        This is how such a pad is joined to a plane (and cooled). True if at
        least one via was placed."""
        poly = self.polys[id(pad)]
        xs, ys = [x for x, _ in poly], [y for _, y in poly]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        d = self.via_size
        # only the exposed pad of an IC: the biggest pad of a footprint with
        # 5 pads or more, at least 1.5 mm2 (never the pad of a capacitor)
        fp = self.fps.get(pad["ref"])
        if not fp or len(fp.pads) < 5 or w * h < 1.5 or min(w, h) < d + 0.3:
            return False
        area = lambda q: (max(x for x, _ in self.polys[id(q)]) - min(x for x, _ in self.polys[id(q)])) * \
            (max(y for _, y in self.polys[id(q)]) - min(y for _, y in self.polys[id(q)]))
        if any(area(q) > w * h + 1e-6 for q in fp.pads if id(q) in self.polys):
            return False
        cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
        pitch = d + max(self.clear, 0.3)
        nx = max(1, min(3, int((w - 0.2) // pitch)))
        ny = max(1, min(3, int((h - 0.2) // pitch)))
        placed = []
        for i in range(nx):
            for j in range(ny):
                v = (cx + (i - (nx - 1) / 2) * pitch, cy + (j - (ny - 1) / 2) * pitch)
                rc = self.grid.cell(*v)
                if self._cover_now is not None and not self._cover_now[rc[0], rc[1]]:
                    continue
                if self._exact_ok(net, [], [v], 0):
                    placed.append(v)
        if not placed:
            return False
        new = {"tracks": [], "vias": placed}
        self.items.setdefault(net, {"tracks": [], "vias": []})["vias"] += placed
        self._paint_items(net, new)
        return True

    def _note_drop(self, net, pad, lz, t0, v0):
        """Remember the copper a pad's drop added, so it can be taken away and
        made again elsewhere if it blocks another net (see rescue_drops)."""
        it = self.items.get(net, {"tracks": [], "vias": []})
        self.drops[id(pad)] = (net, pad, lz, set(it["tracks"]) - t0, set(it["vias"]) - v0)

    def rescue_drops(self, net):
        """A net left open, with nothing movable in the way: the short tracks
        and vias that join nearby pads to a plane may be what blocks it. Take
        those near the open pads away, route the net, then join those pads to
        the plane again. Kept only if the net and every pad end up joined.
        Returns True if the net was completed."""
        if self.net_open(net) == 0:
            return True
        # the open pads: every pad outside the biggest connected piece (a pad
        # with no copper at all is in no piece)
        groups = sorted(self._net_groups(net), key=lambda g: len(g[0]), reverse=True)
        main = {id(q) for q in groups[0][0]} if groups else set()
        open_pads = [q for q in self.net_pads[net] if id(q) not in main]
        near = [d for d in self.drops.values()
                if any(math.dist((d[1]["x"], d[1]["y"]), (q["x"], q["y"])) <= 5.0 for q in open_pads)]
        if not near:
            return False
        snap = self._snapshot()
        saved = dict(self.drops)
        for gnet, pad, lz, tr, vi in near:            # take the drops away
            it = self.items.get(gnet, {"tracks": [], "vias": []})
            it["tracks"] = [t for t in it["tracks"] if t not in tr]
            it["vias"] = [v for v in it["vias"] if v not in vi]
            self.drops.pop(id(pad), None)
        self._repaint()
        self.route_net(net)
        ok = self.net_open(net) == 0
        if ok:                                        # the pads join their plane again
            for gnet, pad, lz, tr, vi in near:
                self._cover_now = self._reach_mask(gnet, lz)
                w = self.rules.get(gnet, {}).get("width", self.def_w)
                ws = sorted({w, max(self.opts.get("min_track_mm", 0.15), min(w, 0.25))}, reverse=True)
                it = self.items.get(gnet, {"tracks": [], "vias": []})
                t0, v0 = set(it["tracks"]), set(it["vias"])
                if self._in_pad_vias(gnet, pad) or any(self._drop_via(gnet, pad, x, lz) for x in ws):
                    self._note_drop(gnet, pad, lz, t0, v0)
                else:
                    ok = False
                    break
        ok = ok and self.net_open(net) == 0       # final word, after the drops are back
        if not ok:
            self._restore(snap)
            self.drops = saved
        return ok

    def plane_mask(self, polys, margin=0.5):
        """Cells inside the outline of a zone, at least 'margin' mm from its
        border (a via there surely lands on the filled copper).
        Pure numpy (no extra package): for every cell centre, a ray to the
        right crosses the outline an odd number of times when it is inside."""
        g = self.grid
        xs = g.x0 + np.arange(g.nx) * g.step                 # cell centres, x
        ys = g.y0 + np.arange(g.ny) * g.step                 # cell centres, y
        inside = np.zeros((g.ny, g.nx), dtype=bool)
        for pts in polys:
            mine = np.zeros((g.ny, g.nx), dtype=bool)
            for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
                if y1 == y2:
                    continue                                 # horizontal edge: never crossed
                rows = (ys >= min(y1, y2)) & (ys < max(y1, y2))   # rows this edge spans
                if not rows.any():
                    continue
                yr = ys[rows]
                xc = x1 + (yr - y1) * (x2 - x1) / (y2 - y1)  # where the edge cuts each row
                # cells to the left of the crossing see one more crossing
                mine[rows] ^= xs[None, :] < xc[:, None]
            inside |= mine
        if margin <= 0:
            return inside                  # the outline itself (">= 0" would be every cell)
        return distance_transform_edt(inside) * g.step >= margin

    def _short_link(self, net, q, pad, width):
        """Track from pad q to 'pad', kept only if it is short (at most twice
        the straight distance + 2 mm): a long detour is worse than a via."""
        snap = self._snapshot()
        before = sum(math.dist(a, b) for _, a, b, _ in self.items.get(net, {}).get("tracks", []))
        if not self.connect_neck(net, self.pad_cells[id(q)], q, pad, width, None):
            return False
        added = sum(math.dist(a, b) for _, a, b, _ in self.items.get(net, {}).get("tracks", [])) - before
        if added > 2 * math.dist((q["x"], q["y"]), (pad["x"], pad["y"])) + 2.0:
            self._restore(snap)
            return False
        return True

    def _pads_on_vias(self, net):
        """Ids of the pads of 'net' already joined by copper (existing or
        routed tracks) to a via of the net, or with a via inside: they reach
        the plane already (e.g. a board routed before and routed again)."""
        tracks, vias = self._own_copper(net)
        if not vias:
            return set()
        rnd = lambda q: (round(q[0], 3), round(q[1], 3))
        parent = {}

        def find(x):
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def join(a, b):
            parent[find(a)] = find(b)
        for l, a, b, w in tracks:
            join(rnd(a), rnd(b))
        hv = self.via_size / 2
        for v in vias:
            find(("v", rnd(v)))
            for l, a, b, w in tracks:
                if point_seg(v, a, b) < w / 2 + hv - 0.02:
                    join(("v", rnd(v)), rnd(a))
        via_roots = {find(("v", rnd(v))) for v in vias}
        out = set()
        for pad in self.net_pads.get(net, []):
            poly = self.polys[id(pad)]
            if any(inside_poly(tuple(v[:2]), poly) for v in vias):
                out.add(id(pad))
                continue
            for l, a, b, w in tracks:
                if l in self._pad_layers(pad) and (inside_poly(a, poly) or inside_poly(b, poly)):
                    if find(rnd(a)) in via_roots:
                        out.add(id(pad))
                        break
        return out

    def _reach_mask(self, net, lz):
        """Where a via of 'net' really lands on the fill of its zone on layer
        lz: inside the zone outline (plane_cover) AND within a via radius of
        cells the fill reaches with the zone's own clearance (_zone_gap) on a
        big piece of fill (>= 4 mm², small islands are removed by KiCad).
        None = no outline known (no limit)."""
        g = self.grid
        st = g.step
        cov = self.plane_cover.get(net)
        nid = self.net_id[net]
        o = g.owner[lz]
        blocked = (o != EMPTY) & (o != nid)
        fill = distance_transform_edt(~blocked) * st >= self._zone_gap(net)
        if cov is not None:
            fill &= cov
        lab, n = nd_label(fill)
        if n:
            sizes = np.bincount(lab.ravel())
            big = sizes * st * st >= 4.0
            big[0] = False
            fill = big[lab]
        # a via a little away from the fill still touches it: within its radius
        near = distance_transform_edt(~fill) * st <= self.via_size / 2
        return near if cov is None else (near & cov)

    def plane_drops(self, net, lz=None):
        """Join every pad of a zone net to its zone.

        A pad already on the zone layer (through-hole, or SMD on that side) is
        joined by the zone itself. Capacitors and the other parts get a short
        track and a via. A supply pin of an IC is joined to its decoupling
        capacitor with a track (the via goes at the capacitor, not at the pin:
        the current flows pin -> capacitor -> zone). Only when there is no
        capacitor nearby does the pin get a via of its own.
        'lz' = layer of the zone (default: the zone of a supply net); for GND
        it is an inner ground plane.
        Returns (vias placed, [pads left unjoined])."""
        lz = self.zone_nets[net] if lz is None else lz
        # only where the zone fill (with its own clearance) really reaches
        self._cover_now = self._reach_mask(net, lz)
        width = self.rules.get(net, {}).get("width", self.def_w)
        widths = sorted({width, max(self.opts.get("min_track_mm", 0.15), min(width, 0.25))}, reverse=True)
        is_ic = lambda q: bool(re.match(r"(U|IC)\d", q["ref"] or ""))
        pads = sorted(self.net_pads[net], key=is_ic)          # capacitors and the rest first
        joined, placed, failed = [], 0, []
        def own():
            """Current copper of the net, as sets (to see what a step added)."""
            it = self.items.get(net, {"tracks": [], "vias": []})
            return set(it["tracks"]), set(it["vias"])
        pour = getattr(self, "pour_cover", {}).get(net, {})   # {layer: mask} of the net's outer pours
        already = self._pads_on_vias(net)          # joined to a via before this step (board routed before)
        for pad in pads:
            t0, v0 = own()
            if id(pad) in already:
                joined.append(pad)                 # nothing to add: no track doubled on the old one
                continue
            self._drop_pad_start = (t0, v0)
            # a pad inside a pour of its own net on its own layer (e.g. GND
            # pads on F.Cu inside the F.Cu ground pour) is joined by the pour:
            # no via, no track, nothing at the pad
            pr, pc = self.grid.cell(pad["x"], pad["y"])
            if any(m[pr, pc] for li, m in pour.items() if li in self._pad_layers(pad)
                   and 0 <= pr < m.shape[0] and 0 <= pc < m.shape[1]):
                joined.append(pad)
                self.pour_joined = getattr(self, "pour_joined", 0) + 1
                continue
            if lz in self._pad_layers(pad):
                # on the zone layer, but the zone only joins it when the pad
                # is INSIDE the zone outline (e.g. a mounting hole H1 out at
                # the edge of the board, beyond a partial plane, is not)
                cov = self._cover_now
                r, c = self.grid.cell(pad["x"], pad["y"])
                holes = getattr(self, "cutout_holes", None)      # a cut-out is not "outside"
                if cov is None or not (0 <= r < cov.shape[0] and 0 <= c < cov.shape[1]) or cov[r, c] \
                        or (holes is not None and holes[r, c]):
                    joined.append(pad)
                    continue
            if is_ic(pad):
                caps = sorted((q for q in joined if (q["ref"] or "").startswith("C")
                               and math.dist((q["x"], q["y"]), (pad["x"], pad["y"])) <= 6.0),
                              key=lambda q: math.dist((q["x"], q["y"]), (pad["x"], pad["y"])))
                done = False
                for q in caps[:2]:
                    if self._short_link(net, q, pad, width):
                        done = True
                        break
                if done:
                    joined.append(pad)
                    self._note_drop(net, pad, lz, t0, v0)
                    continue
            if self._in_pad_vias(net, pad) or any(self._drop_via(net, pad, w, lz, reach)
                                                   for reach in (3.0, 6.0) for w in widths):
                placed += 1
                joined.append(pad)
                self._note_drop(net, pad, lz, t0, v0)
            else:
                failed.append(pad)
        # a pad without a via of its own: a track to the nearest joined pad
        for pad in list(failed):
            near = sorted(joined, key=lambda q: math.dist((q["x"], q["y"]), (pad["x"], pad["y"])))[:3]
            if not near:
                break                      # nothing joined yet to link to
            if any(self._short_link(net, q, pad, width) for q in near) or \
                    self.connect_neck(net, self.pad_cells[id(near[0])], near[0], pad, width, None):
                failed.remove(pad)
                joined.append(pad)
        self.sync()
        return placed, failed

    def _gnd_via_area(self, net, masks, need=2, parts=True):
        """Cells where a ground via of 'net' may go: a via fits with the
        clearances, at least 'need' of the plane masks lie on top of each
        other there (a via joining fewer planes ties nothing), and it is not
        in a plane cut-out, a no-via or no-pour area, nor (parts=True) inside
        a component (its courtyard, or its pads + 0.5 mm): between the pins of
        a connector the fill breaks into small pieces that KiCad removes, and
        the via would be left alone. Returns (mask, track width of the net)."""
        g = self.grid
        nid = self.net_id[net]
        width = self.rules.get(net, {}).get("width", self.def_w)
        free, via_ok = self._free_maps(nid, width)
        count = np.zeros((g.ny, g.nx), dtype=np.int8)
        for m in masks:
            count += m.astype(np.int8)
        good = via_ok & (count >= need)
        holes = getattr(self, "cutout_holes", None)
        if holes is not None:
            good &= ~holes                       # never in a plane cut-out
        good &= ~self.keep_novia                 # nor under parts that want a solid ground
        if self.nopour_mask is not None:
            good &= ~self.nopour_mask            # nor in a no-pour area drawn by the user
        if parts:
            for f in self.fps.values():
                if not f.pads:
                    continue
                # the courtyard (or the pads when there is none) and 0.3 mm more;
                # the pads + 0.5 mm are always covered too
                xs = [pd["x"] for pd in f.pads]
                ys = [pd["y"] for pd in f.pads]
                hw = max(max(pd["w"], pd["h"]) for pd in f.pads) / 2 + 0.5
                bx1, by1, bx2, by2 = min(xs) - hw, min(ys) - hw, max(xs) + hw, max(ys) + hw
                try:
                    cx1, cy1, cx2, cy2 = f.bbox("outline")
                    bx1, by1 = min(bx1, cx1 - 0.3), min(by1, cy1 - 0.3)
                    bx2, by2 = max(bx2, cx2 + 0.3), max(by2, cy2 + 0.3)
                except Exception:
                    pass
                r1, c1 = g.cell(bx1, by1)
                r2, c2 = g.cell(bx2, by2)
                good[max(min(r1, r2), 0):max(r1, r2) + 1, max(min(c1, c2), 0):max(c1, c2) + 1] = False
        return good, width

    def _place_via_near(self, net, pt, good, width, far):
        """Put one via of 'net' on the free cell of 'good' nearest to the point
        pt (at most 'far' cells away), checked exactly. Returns the via or None."""
        g = self.grid
        r0, c0 = g.cell(*pt)
        cand = sorted(((r, c) for r in range(max(r0 - far, 0), min(r0 + far + 1, g.ny))
                       for c in range(max(c0 - far, 0), min(c0 + far + 1, g.nx)) if good[r, c]),
                      key=lambda rc: (rc[0] - r0) ** 2 + (rc[1] - c0) ** 2)
        for r, c in cand[:12]:
            v = g.world(r, c)
            if self._exact_ok(net, [], [v], width):
                it = self.items.setdefault(net, {"tracks": [], "vias": []})
                it["vias"].append(v)
                self._paint_items(net, {"tracks": [], "vias": [v]})
                # the cells around the new via are no longer free for the next one
                k = int(math.ceil((self.via_size + self.clear) / g.step))
                good[max(r - k, 0):r + k + 1, max(c - k, 0):c + k + 1] = False
                return v
        return None

    def stitch_vias(self, net, spacing, masks):
        """Vias on a square grid ('spacing' mm) that tie the ground planes
        together, all over the board, NEVER at the pads: a point is used
        only where at least two ground planes (inner planes and outer pours)
        lie on top of each other, and a via fits there with the clearances.
        If the exact grid point is taken, a free spot nearby (up to a quarter
        of the spacing) is used. Returns the number of vias placed."""
        g = self.grid
        good, width = self._gnd_via_area(net, masks)
        far = max(1, int(spacing / 4 / g.step))
        x1, y1 = g.x0, g.y0
        x2, y2 = g.x0 + (g.nx - 1) * g.step, g.y0 + (g.ny - 1) * g.step
        placed = 0
        y = y1 + spacing / 2
        while y < y2:
            x = x1 + spacing / 2
            while x < x2:
                placed += self._place_via_near(net, (x, y), good, width, far) is not None
                x += spacing
            y += spacing
        self.sync()
        return placed

    def edge_fence(self, net, spacing, masks, inset=1.0):
        """A row of ground vias all along the board edge (and around the
        cut-outs), 'inset' mm from the edge, one every 'spacing' mm: it keeps
        the fields inside the board (less radiation from the edge). Same
        places as the stitching vias: never at the pads or inside parts,
        never in cut-outs or no-pour areas, only where two planes overlap.
        Returns the number of vias placed."""
        g = self.grid
        st = g.step
        if getattr(self, "board_inside", None) is None:
            return 0
        good, width = self._gnd_via_area(net, masks)
        d = distance_transform_edt(self.board_inside) * st       # mm from the nearest edge
        ring = (np.abs(d - inset) <= st * 0.75) & self.board_inside
        rr, cc = np.nonzero(ring)
        if not len(rr):
            return 0
        # walk the ring by angle around its centre: neighbouring points come
        # one after the other, then keep one point every 'spacing' mm
        cy, cx = rr.mean(), cc.mean()
        order = np.argsort(np.arctan2(rr - cy, cc - cx))
        picked = []
        far = max(1, int(spacing / 4 / st))
        for i in order:
            p = g.world(int(rr[i]), int(cc[i]))
            # far enough from every fence via already placed (also those of
            # the ring around a cut-out, which the angle order mixes in)
            if picked:
                P = np.asarray(picked)
                if (np.hypot(P[:, 0] - p[0], P[:, 1] - p[1]) < spacing * 0.95).any():
                    continue
            v = self._place_via_near(net, p, good, width, far)
            if v is not None:
                picked.append(v)
        self.sync()
        return len(picked)

    def return_vias(self, net, masks, reach=1.5, signals=None):
        """Next to every via of a signal net, a via of the ground net 'net'
        (within 'reach' mm): the return current of the signal changes plane
        together with the signal instead of making a long detour (a cleaner
        return path, less noise). Only where at least two planes overlap.
        signals: the nets to serve (None = every net except grounds,
        supplies and zones). Returns the number of vias placed."""
        g = self.grid
        good, width = self._gnd_via_area(net, masks, parts=False)
        far = max(1, int(reach / g.step))
        n = 0
        for sn, it in list(self.items.items()):
            if sn == net or is_ground(sn) or is_supply(sn) or sn in self.zone_nets:
                continue
            if signals is not None and sn not in signals:
                continue
            for v in list(it.get("vias", [])):
                # already a ground via close enough: nothing to add
                if any(math.dist(v, q) <= reach for q in self.items.get(net, {}).get("vias", [])):
                    continue
                n += self._place_via_near(net, v, good, width, far) is not None
        self.sync()
        return n

    def pair_guard_vias(self, net, masks, spacing=3.0):
        """Ground vias on both sides of the coupled part of every differential
        pair, one every 'spacing' mm, just outside the two tracks: the pair
        keeps a solid, close return path and is screened from its neighbours.
        Only where at least two ground planes overlap; never at pads or inside
        parts. Returns the number of vias placed."""
        g = self.grid
        good, width = self._gnd_via_area(net, masks)
        rnd = lambda q: (round(q[0], 3), round(q[1], 3))
        n = 0
        for pos, neg, runs, half, w in self.pair_centres:
            # the coupled part may have been taken back later: use it only if
            # the positive net still has a track along it
            tr = self.items.get(pos, {}).get("tracks", [])
            for lay, pts in runs:
                if len(pts) < 2:
                    continue
                probe = self._offset(pts, half)[len(pts) // 2] if len(pts) > 2 else None
                if not any(l2 == lay and (probe is None or point_seg(probe, a, b) < half + w)
                           for l2, a, b, _w in tr):
                    continue
                off = half + w / 2 + self.clear + self.via_size / 2 + 0.05   # just outside the tracks
                # walk the centre line, one station every 'spacing' mm
                tot = sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))
                k = spacing / 2
                while k < tot:
                    # the point at distance k along the line and its direction
                    acc = 0.0
                    for a, b in zip(pts, pts[1:]):
                        L = math.dist(a, b)
                        if acc + L >= k and L > 1e-6:
                            t = (k - acc) / L
                            q = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
                            nx_, ny_ = -(b[1] - a[1]) / L, (b[0] - a[0]) / L
                            break
                        acc += L
                    else:
                        break
                    for sd in (1, -1):
                        # right beside the tracks if there is room, else a
                        # little further out (up to 0.9 mm more)
                        for extra in (0.0, 0.3, 0.6, 0.9):
                            v = (q[0] + nx_ * (off + extra) * sd, q[1] + ny_ * (off + extra) * sd)
                            if self._place_via_near(net, v, good, width, 1) is not None:
                                n += 1
                                break
                    k += spacing
        self.sync()
        return n

    def thermal_vias(self, net, masks, pitch=1.2):
        """Vias inside the exposed (thermal) pad of the ICs: the big pad in
        the middle of a QFN/DFN/SO-PowerPAD that belongs to 'net'. A grid of
        vias ('pitch' mm) carries the heat and the current down to the plane
        under it. Only pads of parts with 6 or more pins, at least 1.5 x 1.5
        mm, near the middle of the part, with a plane of the net under them.
        Returns (vias placed, number of pads served)."""
        g = self.grid
        width = self.rules.get(net, {}).get("width", self.def_w)
        rv = self.via_size / 2
        n = npads = 0
        for f in self.fps.values():
            if len(f.pads) < 6:
                continue
            cx = sum(pd["x"] for pd in f.pads) / len(f.pads)
            cy = sum(pd["y"] for pd in f.pads) / len(f.pads)
            span = max(max(pd["x"] for pd in f.pads) - min(pd["x"] for pd in f.pads),
                       max(pd["y"] for pd in f.pads) - min(pd["y"] for pd in f.pads), 1e-3)
            for pd in f.pads:
                if pd["net"] != net or pd.get("kind") != "smd" or min(pd["w"], pd["h"]) < 1.5:
                    continue
                if math.dist((pd["x"], pd["y"]), (cx, cy)) > 0.25 * span:
                    continue                     # not the pad in the middle
                w, h = pd["w"], pd["h"]
                if int(round(pd.get("ang", 0) or 0)) % 180 == 90:
                    w, h = h, w
                # the vias stay inside the pad, 0.1 mm from its edge
                ax = w / 2 - rv - 0.1
                ay = h / 2 - rv - 0.1
                if ax < 0 or ay < 0:
                    continue
                nx_ = max(1, int(2 * ax / pitch) + 1)
                ny_ = max(1, int(2 * ay / pitch) + 1)
                got = 0
                for i in range(nx_):
                    for j in range(ny_):
                        x = pd["x"] - ax + (2 * ax * i / (nx_ - 1) if nx_ > 1 else ax)
                        y = pd["y"] - ay + (2 * ay * j / (ny_ - 1) if ny_ > 1 else ay)
                        r, c = g.cell(x, y)
                        if not (0 <= r < g.ny and 0 <= c < g.nx):
                            continue
                        # a plane of the net must be under the pad on another layer
                        if not any(m[r, c] for m in masks):
                            continue
                        v = (round(x, 4), round(y, 4))
                        if self._exact_ok(net, [], [v], width):
                            it = self.items.setdefault(net, {"tracks": [], "vias": []})
                            it["vias"].append(v)
                            self._paint_items(net, {"tracks": [], "vias": [v]})
                            got += 1
                n += got
                npads += got > 0
        self.sync()
        return n, npads

    # ---- tidy the vias: move each one where its tracks get straight ---------

    @staticmethod
    def _octi(a, b):
        """The two ways to go from a to b with 0/45/90-degree segments only:
        [[a, b]] when a straight line does it, else [a, knee, b] diagonal
        first or straight first."""
        dx, dy = b[0] - a[0], b[1] - a[1]
        ax, ay = abs(dx), abs(dy)
        if ax < 1e-6 or ay < 1e-6 or abs(ax - ay) < 1e-6:
            return [[a, b]]
        sx, sy = math.copysign(1, dx), math.copysign(1, dy)
        d = min(ax, ay)
        k1 = (a[0] + sx * d, a[1] + sy * d)                 # diagonal first
        k2 = (b[0] - sx * d, b[1] - sy * d)                 # straight first
        return [[a, k1, b], [a, k2, b]]

    def _in_own_pad(self, net, l, pt):
        """True when pt lies on a pad of 'net' on layer l (a chain must stop
        there: the pad has to stay joined)."""
        for pd in self.net_pads.get(net, []):
            if l in self._pad_layers(pd):
                r = max(pd["w"], pd["h"]) / 2 + 0.05
                if abs(pd["x"] - pt[0]) <= r and abs(pd["y"] - pt[1]) <= r:
                    return True
        return False

    def _split_tees(self, net):
        """A track that ends in the MIDDLE of another one (a T) or a via in
        the middle of a track: the long track is cut in two there, so that
        every joint is a segment end (tidy_vias follows the tracks by their
        ends and must see every branch)."""
        it = self.items.get(net)
        if not it:
            return
        pts = {}
        for l, a, b, w in it["tracks"]:
            pts.setdefault(l, set()).update([a, b])
        for v in it["vias"]:
            for l in range(self.L):
                pts.setdefault(l, set()).add(tuple(v))
        out = []
        for l, a, b, w in it["tracks"]:
            L2 = math.dist(a, b)
            cut = []
            for q in pts.get(l, ()):
                if L2 < 1e-6:
                    break
                t = ((q[0] - a[0]) * (b[0] - a[0]) + (q[1] - a[1]) * (b[1] - a[1])) / (L2 * L2)
                if 1e-4 < t < 1 - 1e-4:
                    px, py = a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])
                    if math.dist((px, py), q) < 1e-3:
                        cut.append((t, q))
            prev = a
            for _, q in sorted(cut):
                out.append((l, prev, q, w))
                prev = q
            out.append((l, prev, b, w))
        it["tracks"] = out

    def tidy_vias(self, net, reach=1.5):
        """Move each via of 'net' to the nearby spot (up to 'reach' mm) where
        the tracks on its two sides become shorter and with fewer bends, e.g.
        a via in line with the pin it comes from instead of a dogleg beside
        the pad. From the via, each track is followed up to its first 'anchor'
        (a pad, a branch, another via, or 4 mm); the anchors are joined to
        the new spot with 0/45/90-degree segments. Every new piece must keep
        the exact clearances; otherwise the via stays where it is.
        Returns how many vias were moved."""
        it = self.items.get(net)
        if not it or not it["vias"]:
            return 0
        rnd = lambda q: (round(q[0], 4), round(q[1], 4))
        bend = 0.5                               # one bend costs like 0.5 mm of track
        moved = 0
        nid = self.net_id[net]
        width0 = self.rules.get(net, {}).get("width", self.def_w)
        _, via_ok = self._free_maps(nid, width0)
        g = self.grid
        self._split_tees(net)
        for v in list(it["vias"]):
            tracks = it["tracks"]
            vset = {rnd(x) for x in it["vias"]}
            deg = {}
            for t in tracks:
                for q in (t[1], t[2]):
                    deg[(t[0], rnd(q))] = deg.get((t[0], rnd(q)), 0) + 1
            chains = []                          # (layer, width, [segments], anchor point)
            used = set()
            ok = True

            def follow(l, start_seg, frm):
                """From point 'frm' along track start_seg and on, while the
                track is plain: returns ([segment indexes], anchor point)."""
                t = tracks[start_seg]
                segs = [start_seg]
                used.add(start_seg)
                cur = t[2] if rnd(t[1]) == rnd(frm) else t[1]
                length = math.dist(t[1], t[2])
                while length < 4.0 and deg.get((l, rnd(cur)), 0) == 2 and rnd(cur) not in vset \
                        and not self._in_own_pad(net, l, cur):
                    nxt = [j for j, u in enumerate(tracks) if j not in used and u[0] == l and
                           (rnd(u[1]) == rnd(cur) or rnd(u[2]) == rnd(cur))]
                    if len(nxt) != 1:
                        break
                    j = nxt[0]
                    u = tracks[j]
                    used.add(j)
                    segs.append(j)
                    cur = u[2] if rnd(u[1]) == rnd(cur) else u[1]
                    length += math.dist(u[1], u[2])
                return segs, cur

            for ti, t in enumerate(tracks):
                if ti in used or rnd(v) not in (rnd(t[1]), rnd(t[2])):
                    continue
                l, w = t[0], t[3]
                segs, an = follow(l, ti, v)
                # the chain stops at a nearby branch (a T a little away from
                # the via): the via can take the branch's place, so the
                # branches beyond it become chains of their own
                if deg.get((l, rnd(an)), 0) == 3 and math.dist(an, v) < 1.5 and rnd(an) not in vset \
                        and not self._in_own_pad(net, l, an):
                    more = [j for j, u in enumerate(tracks) if j not in used and u[0] == l and
                            rnd(an) in (rnd(u[1]), rnd(u[2]))]
                    if len(more) == 2:
                        for j in more:
                            s2, a2 = follow(l, j, an)
                            chains.append((l, tracks[j][3], segs + s2, a2))
                            segs = []            # the stub to the branch belongs to the first one only
                        continue
                chains.append((l, w, segs, an))
            if not chains or not ok:
                continue

            def cost(pts_list):
                return sum(math.dist(a, b) for pts in pts_list for a, b in zip(pts, pts[1:])) + \
                    bend * sum(len(pts) - 2 for pts in pts_list)
            old = [[tracks[j][1] for j in segs] for _, _, segs, _ in chains]   # rough: lengths only
            old_cost = sum(sum(math.dist(tracks[j][1], tracks[j][2]) for j in segs) for _, _, segs, _ in chains) + \
                bend * sum(max(len(segs) - 1, 0) for _, _, segs, _ in chains)
            # candidate spots: a small grid around the via plus the points in
            # line (same x / same y / 45 degrees) with each anchor
            cands = set()
            st = g.step * 2
            n = int(reach / st)
            for i in range(-n, n + 1):
                for j in range(-n, n + 1):
                    cands.add((round(v[0] + i * st, 4), round(v[1] + j * st, 4)))
            for _, _, _, an in chains:
                for t in [x * st for x in range(-n, n + 1)]:
                    cands |= {(round(an[0], 4), round(v[1] + t, 4)), (round(v[0] + t, 4), round(an[1], 4))}
            best = None
            for c in cands:
                if math.dist(c, v) > reach + 1e-6:
                    continue
                r, cc = g.cell(*c)
                if not (0 <= r < g.ny and 0 <= cc < g.nx) or not via_ok[r, cc]:
                    continue
                paths = []
                for l, w, _, an in chains:
                    opts = self._octi(an, c)
                    paths.append(min(opts, key=lambda pts: cost([pts])))
                cst = cost(paths)
                if cst < old_cost - 0.15 and (best is None or cst < best[0]):
                    best = (cst, c, paths)
            if best is None or math.dist(best[1], v) < 1e-6:
                continue                         # already the best place
            # take the old via and chains away, check the new ones exactly
            drop = {j for _, _, segs, _ in chains for j in segs}
            keep_t = [t for j, t in enumerate(tracks) if j not in drop]
            old_t, old_v = list(tracks), list(it["vias"])
            it["tracks"] = keep_t
            it["vias"] = [x for x in old_v if rnd(x) != rnd(v)]
            self._geom_ver += 1
            done = False
            # try the best spot first, then a few more
            # a via that also reaches the net's zone or plane must stay
            # where that zone is (moving it out of the outline would cut
            # the pads behind it off the zone)
            cov = self.plane_cover.get(net)
            rv, cv = g.cell(*v)
            keep_in = cov is not None and 0 <= rv < g.ny and 0 <= cv < g.nx and bool(cov[rv, cv])

            def fits(c):
                r, cc = g.cell(*c)
                return 0 <= r < g.ny and 0 <= cc < g.nx and via_ok[r, cc] and (not keep_in or bool(cov[r, cc]))
            tries = sorted(((cost([min(self._octi(an, c), key=lambda pts: cost([pts])) for _, _, _, an in chains]), c)
                            for c in cands if math.dist(c, v) <= reach + 1e-6 and fits(c)), key=lambda x: x[0])
            for cst, c in tries[:25]:
                if cst >= old_cost - 0.15:
                    break
                if math.dist(c, v) < 1e-6:
                    continue                     # the same place is not a move
                r, cc = g.cell(*c)
                if not (0 <= r < g.ny and 0 <= cc < g.nx) or not via_ok[r, cc]:
                    continue
                for variant in range(2):
                    new_t = []
                    for l, w, _, an in chains:
                        o = self._octi(an, c)
                        pts = o[min(variant, len(o) - 1)]
                        new_t += [(l, a, b, w) for a, b in zip(pts, pts[1:]) if math.dist(a, b) > 1e-6]
                    w_max = max(w for _, w, _, _ in chains)
                    if all(self._exact_ok(net, [(l, a, b)], [], w) for l, a, b, w in new_t) and \
                            self._exact_ok(net, [], [c], w_max):
                        it["tracks"] = keep_t + new_t
                        it["vias"].append(c)
                        self._paint_items(net, {"tracks": new_t, "vias": [c]})
                        done = True
                        break
                if done:
                    break
            if done:
                moved += 1
            else:
                it["tracks"], it["vias"] = old_t, old_v       # nothing better: as it was
            self._geom_ver += 1
        return moved

    def net_pads_by_ref(self, ref):
        """All the pads (of any net) of the footprint 'ref'."""
        f = self.fps.get(ref)
        return [pd for pd in (f.pads if f is not None else []) if pd.get("net")]

    # ---- optimization: route every net again with the whole board done ----
    def net_cost(self, net):
        """How 'expensive' the copper of a net is: length in mm, plus 3 mm for
        every via, plus 0.3 mm for every bend (a straighter track is
        better). Used to decide if a new route of the net is an improvement."""
        it = self.items.get(net, {"tracks": [], "vias": []})
        length = sum(math.dist(a, b) for _l, a, b, _w in it["tracks"])
        # a bend = two tracks of the net on the same layer meeting at an angle
        ends = {}
        for l, a, b, _w in it["tracks"]:
            d = math.atan2(b[1] - a[1], b[0] - a[0])
            for q, dd in ((a, d), (b, d + math.pi)):
                ends.setdefault((l, round(q[0], 3), round(q[1], 3)), []).append(dd % (2 * math.pi))
        bends = 0
        for dirs in ends.values():
            if len(dirs) == 2:
                diff = abs(dirs[0] - dirs[1]) % (2 * math.pi)
                if abs(diff - math.pi) > 0.05:           # not straight on
                    bends += 1
        return length + 3.0 * len(it["vias"]) + 0.3 * bends

    def optimize(self, rounds=2, seconds=60.0, skip=()):
        """With the whole board routed, each net is taken away and routed
        again: now it 'sees' where all the others went, and the space it had
        avoided may have stayed free. The new route is kept only if the net is
        still complete and it costs at least 2 % less (net_cost); otherwise
        the board goes back exactly as it was. Nets never touched: the
        critical ones, the pairs, the zones and planes, those with tracks of
        the user, and 'skip'. No other net is moved while doing it (no
        rip-up). Longest nets first; several rounds while it improves;
        stops at the time limit or on Stop. Returns (nets improved, mm and
        vias saved)."""
        t_end = time.time() + seconds
        ru = self.opts["rip_up"]
        old_rip = ru["enabled"]
        ru["enabled"] = False                    # optimizing must never move other nets
        log_len = len(self.ripped_log)
        better = 0
        saved_mm = 0.0
        saved_vias = 0
        try:
            for _round in range(max(1, rounds)):
                gain_round = 0
                nets = [n for n in self.items
                        if n not in self.critical and n not in skip and n not in self.zone_nets
                        and n not in self.fixed and not is_ground(n) and not is_supply(n)
                        and self.items[n]["tracks"]]
                nets.sort(key=self.net_cost, reverse=True)
                for net in nets:
                    if self.stop_requested() or time.time() > t_end:
                        return better, saved_mm, saved_vias
                    before = self.net_cost(net)
                    it0 = self.items[net]
                    len0 = sum(math.dist(a, b) for _l, a, b, _w in it0["tracks"])
                    v0 = len(it0["vias"])
                    snap = self._snapshot()
                    self.rip([net])
                    try:
                        st, _w, _nv, _ = self.route_net(net)
                    except Exception:
                        st = "error"
                    after = self.net_cost(net) if net in self.items else 1e9
                    if st == "ok" and after < before * 0.98:
                        it1 = self.items[net]
                        saved_mm += len0 - sum(math.dist(a, b) for _l, a, b, _w in it1["tracks"])
                        saved_vias += v0 - len(it1["vias"])
                        better += 1
                        gain_round += 1
                        self._geom_ver += 1
                    else:
                        self._restore(snap)
                if not gain_round:
                    break                        # a round without gains: done
        finally:
            ru["enabled"] = old_rip
            del self.ripped_log[log_len:]        # these are not rip-ups to report
        return better, saved_mm, saved_vias

    def smooth_net(self, net):
        """Final straightening of a net with the whole board known. The
        tracks of each layer are cut into chains between 'fixed' points
        (vias, pads, T-junctions, ends); every chain is pulled tight again
        (_pull_tight: exact clearances, no worse along fine-pitch pins or own
        pads). Pieces of the net laid at different times become one straight
        line when there is room. A chain is replaced only if the new one is
        shorter or has fewer bends; the 'not parallel' rule is respected.
        Returns the mm saved."""
        it = self.items.get(net)
        if not it or len(it["tracks"]) < 2:
            return 0.0
        self._split_tees(net)                    # a branch ending mid-track becomes a joint point
        it = self.items[net]
        rnd = lambda q: (round(q[0], 3), round(q[1], 3))
        vset = {rnd(v) for v in it["vias"]}
        saved = 0.0
        for l in sorted({t[0] for t in it["tracks"]}):
            tr = [t for t in it["tracks"] if t[0] == l]
            width = max(t[3] for t in tr)
            if any(abs(t[3] - width) > 1e-6 for t in tr):
                continue                         # mixed widths on this layer: leave it
            # graph: point -> tracks touching it
            touch = {}
            for t in tr:
                for q in (t[1], t[2]):
                    touch.setdefault(rnd(q), []).append(t)
            pad_pts = set()
            for q in touch:
                for pad in self.net_pads.get(net, []):
                    if l in self._pad_layers(pad) and inside_poly(q, self.polys[id(pad)]):
                        pad_pts.add(q)
                        break
            fixed = {q for q, ts in touch.items() if len(ts) != 2 or q in vset or q in pad_pts}
            used = set()
            for start in [q for q in touch if q in fixed]:
                for t0 in touch[start]:
                    if id(t0) in used:
                        continue
                    # walk the chain from 'start' along t0 until a fixed point
                    chain, pts, q, t = [], [start], start, t0
                    while True:
                        used.add(id(t))
                        chain.append(t)
                        nxt = rnd(t[2]) if rnd(t[1]) == q else rnd(t[1])
                        pts.append(t[2] if rnd(t[1]) == q else t[1])
                        q = nxt
                        if q in fixed:
                            break
                        others = [u for u in touch[q] if u is not t]
                        if not others or id(others[0]) in used:
                            break
                        t = others[0]
                    if len(pts) < 3:
                        continue
                    # the exact start point, not the rounded key: a track
                    # moved by 0.0005 mm is no longer joined to the others
                    pts[0] = chain[0][1] if rnd(chain[0][1]) == start else chain[0][2]
                    old_len = sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))
                    new = self._pull_tight(net, l, pts, width)
                    new_len = sum(math.dist(a, b) for a, b in zip(new, new[1:]))
                    if not (new_len < old_len - 0.05 or (len(new) < len(pts) and new_len <= old_len + 1e-6)):
                        continue
                    if net in self.iso and not all(self._iso_ok(net, l, a, b, width) for a, b in zip(new, new[1:])):
                        continue
                    # a chain that joins a pad only by passing over it (a big
                    # round test point, say) must still touch it afterwards
                    if not self._own_touched(net, l, pts, width, chain) <= self._own_touched(net, l, new, width, chain):
                        continue
                    for c in chain:
                        it["tracks"].remove(c)
                    add = [(l, a, b, width) for a, b in zip(new, new[1:]) if math.dist(a, b) > 1e-6]
                    it["tracks"] += add
                    self._paint_items(net, {"tracks": add, "vias": []})
                    saved += old_len - new_len
        if saved:
            self._geom_ver += 1
        return saved

    # ---- point 3 of the optimization: useless bends and staircases ----
    def _own_touched(self, net, l, pts, width, skip=()):
        """What of the net's own copper the polyline on layer l touches: its
        pads (a vertex inside or a segment passing over them), its other
        tracks on the layer (not those in 'skip', the ones being replaced)
        and its vias. Straightening must keep every one of these joints: a
        chain may join a big round test point just by passing over it, or a
        branch may end in the MIDDLE of one of its segments."""
        out = set()
        for pad in self.net_pads.get(net, []):
            if l not in self._pad_layers(pad):
                continue
            poly = self.polys[id(pad)]
            if any(seg_poly(a, b, poly) <= width / 2 + 1e-6 for a, b in zip(pts, pts[1:])):
                out.add(("pad", id(pad)))
        it = self.items.get(net, {"tracks": [], "vias": []})
        skip_ids = {id(t) for t in skip}
        for k, t in enumerate(it["tracks"]):
            if t[0] != l or id(t) in skip_ids:
                continue
            if any(seg_seg(a, b, t[1], t[2]) < (width + t[3]) / 2 - 0.02 for a, b in zip(pts, pts[1:])):
                out.add(("track", (round(t[1][0], 4), round(t[1][1], 4), round(t[2][0], 4), round(t[2][1], 4))))
        hv = self.via_size / 2
        for v in it["vias"]:
            if any(point_seg_dist(v, a, b) < width / 2 + hv - 0.02 for a, b in zip(pts, pts[1:])):
                out.add(("via", (round(v[0], 4), round(v[1], 4))))
        return out

    def _stacked_len(self, net, l, pts, width):
        """mm of the polyline that run right above / below a track of
        ANOTHER net on a facing layer (same direction, the two widths
        overlapping). Decision of Ugo: tracks of two layers must not run
        parallel one over the other, so a cleanup may never add any."""
        facing = self._facing_layers(l)
        if not facing:
            return 0.0
        G = self._geom()
        tnet, tlay, tracks = G["tnet"], G["tlay"], G["tracks"]
        if not len(tnet):
            return 0.0
        nid = self.net_id[net]
        tot = 0.0
        for a, b in zip(pts, pts[1:]):
            L = math.dist(a, b)
            if L < 1e-6:
                continue
            ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L       # direction of our segment
            for i in np.nonzero((tnet != nid) & np.isin(tlay, facing))[0]:
                _, p, q, w = tracks[i]
                M = math.dist(p, q)
                if M < 1e-6:
                    continue
                # parallel (or anti-parallel) only
                if abs(abs(ux * (q[0] - p[0]) / M + uy * (q[1] - p[1]) / M) - 1.0) > 1e-3:
                    continue
                # side distance between the two lines
                side = abs((p[0] - a[0]) * uy - (p[1] - a[1]) * ux)
                if side >= (width + w) / 2:
                    continue
                # length of the common part along our direction
                t1 = (p[0] - a[0]) * ux + (p[1] - a[1]) * uy
                t2 = (q[0] - a[0]) * ux + (q[1] - a[1]) * uy
                lo, hi = max(0.0, min(t1, t2)), min(L, max(t1, t2))
                if hi > lo:
                    tot += hi - lo
        return tot

    @staticmethod
    def _dir45(a, b):
        """Direction of the segment a->b in steps of 45 degrees (0..7)."""
        return int(round(math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) / 45.0)) % 8

    @staticmethod
    def _bend_count(pts):
        """(number of 45-degree bends, number of 90-degree bends, sharper
        than 90 degrees?) of an octilinear polyline."""
        n45 = n90 = 0
        sharp = False
        dirs = [Router._dir45(a, b) for a, b in zip(pts, pts[1:]) if math.dist(a, b) > 1e-6]
        for d0, d1 in zip(dirs, dirs[1:]):
            t = min((d1 - d0) % 8, (d0 - d1) % 8)          # turn in steps of 45 degrees
            if t == 1:
                n45 += 1
            elif t == 2:
                n90 += 1
            elif t > 2:
                sharp = True
        return n45, n90, sharp

    def _net_chains(self, net):
        """The tracks of 'net' cut into chains, layer by layer: a chain runs
        between two 'fixed' points (a via, the CENTRE of a pad of the net,
        a T-junction or a free end) through points where exactly two tracks
        meet. A bend somewhere else inside a pad is not fixed: those are the
        tiny steps made while aiming at the pad centre, and they are just
        what the cleanup removes. A via or pad centre with exactly two
        tracks on the layer does not cut the chain: it becomes a 'pin' the
        new chain must still go through. Returns [(layer, [tracks],
        [points], {indexes of the pins})]."""
        it = self.items.get(net)
        if not it:
            return []
        rnd = lambda q: (round(q[0], 3), round(q[1], 3))
        vset = {rnd(v) for v in it["vias"]}
        out = []
        for l in sorted({t[0] for t in it["tracks"]}):
            tr = [t for t in it["tracks"] if t[0] == l]
            touch = {}                                     # point -> tracks touching it
            for t in tr:
                for q in (t[1], t[2]):
                    touch.setdefault(rnd(q), []).append(t)
            pad_pts = set()
            for q in touch:
                for pad in self.net_pads.get(net, []):
                    if l in self._pad_layers(pad) and math.dist(q, (pad["x"], pad["y"])) < 0.02:
                        pad_pts.add(q)
                        break
            # a via or a pad centre crossed by a run of exactly two tracks is
            # not an end of the chain: it is a 'pin', a point that the new
            # chain must still pass through (so a jog next to it can go)
            pins_at = {q for q in touch if q in vset or q in pad_pts}
            fixed = {q for q, ts in touch.items() if len(ts) != 2}
            if not fixed:                                  # a closed loop: start at a pin
                fixed = set(list(pins_at)[:1]) or set(list(touch)[:1])
            used = set()
            for start in [q for q in touch if q in fixed]:
                for t0 in touch[start]:
                    if id(t0) in used:
                        continue
                    # walk from 'start' along t0 until the next fixed point
                    chain, pts, q, t = [], [start], start, t0
                    while True:
                        used.add(id(t))
                        chain.append(t)
                        far = t[2] if rnd(t[1]) == q else t[1]
                        pts.append(far)
                        q = rnd(far)
                        if q in fixed:
                            break
                        others = [u for u in touch[q] if u is not t]
                        if not others or id(others[0]) in used:
                            break
                        t = others[0]
                    pts[0] = chain[0][1] if rnd(chain[0][1]) == start else chain[0][2]   # exact start point
                    pins = {k for k in range(1, len(pts) - 1) if rnd(pts[k]) in pins_at}
                    out.append((l, chain, pts, pins))
        return out

    def _chain_ok(self, net, l, pts, new, chain, width, max_longer, old_touch, fewer=True, keep_pad_dir=True, extra_bends=0):
        """All the checks a rebuilt chain 'new' must pass to replace the old
        one 'pts' (same ends, same layer, same width):
        - fewer bends (or, with fewer=False, not more), no new 90-degree
          corner, nothing sharper than 90;
        - at most 'max_longer' mm longer;
        - exact clearances for every segment that is new;
        - no more: exit corridors of fine-pitch pins of other nets
          (_esc_load), grazing of own pads (_graze), stretches over tracks of
          other layers (_stacked_len), bends inside own pads;
        - the 'not parallel' rules (_iso_ok);
        - narrow (fine-pitch) pads keep the direction their track enters with,
          at the ends and where the chain crosses a pad centre;
        - every pad, branch and via of the net touched before is touched still."""
        b45, b90, _ = self._bend_count(pts)
        n45, n90, sh = self._bend_count(new)
        # fewer=True (cleanup): it must lose bends; fewer=False (centring):
        # it may keep the same bends, never gain any
        # extra_bends: how many bends more are allowed (the straight exit
        # from a narrow pad may need one more 45-degree bend)
        if sh or n90 > b90 or (n45 + n90 >= b45 + b90 if fewer else n45 + n90 > b45 + b90 + extra_bends):
            return False
        if math.dist(new[0], pts[0]) > 1e-6 or math.dist(new[-1], pts[-1]) > 1e-6:
            return False
        old_len = sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))
        new_len = sum(math.dist(a, b) for a, b in zip(new, new[1:]))
        if new_len > old_len + max_longer:
            return False
        rk = lambda a, b: (round(a[0], 4), round(a[1], 4), round(b[0], 4), round(b[1], 4))
        old_segs = {rk(a, b) for a, b in zip(pts, pts[1:])} | {rk(b, a) for a, b in zip(pts, pts[1:])}
        fresh = [(l, a, b) for a, b in zip(new, new[1:]) if rk(a, b) not in old_segs and math.dist(a, b) > 1e-6]
        if fresh and not self._exact_ok(net, fresh, [], width):
            return False
        if self._esc_load(net, l, new) > self._esc_load(net, l, pts):
            return False
        if self._graze(net, l, new, width) > self._graze(net, l, pts, width):
            return False
        if self._stacked_len(net, l, new, width) > self._stacked_len(net, l, pts, width) + 0.05:
            return False
        if net in self.iso and not all(self._iso_ok(net, l, a, b, width) for _l, a, b in fresh):
            return False

        def bends_in_pads(q):
            return sum(1 for v in q[1:-1] for pad in self.net_pads.get(net, [])
                       if l in self._pad_layers(pad) and inside_poly(v, self.polys[id(pad)]))
        if bends_in_pads(new) > bends_in_pads(pts):
            return False
        # narrow pads: same entry direction at the ends ...
        for end, nxt, nnew in ((pts[0], pts[1], new[1]), (pts[-1], pts[-2], new[-2])):
            pad = self._pad_centred_at(net, end)
            if keep_pad_dir and pad is not None and l in self._pad_layers(pad) and not self._is_wide(pad, width) \
                    and self._dir45(end, nxt) != self._dir45(end, nnew):
                return False
        # no more side-by-side running next to other signals (3W rule)
        if self.xtalk_on(net) and self._xtalk_len(net, l, new, width) > self._xtalk_len(net, l, pts, width) + 0.05:
            return False
        # ... and through the pad centres crossed in the middle
        for k in range(1, len(pts) - 1):
            pad = self._pad_centred_at(net, pts[k])
            if pad is None or l not in self._pad_layers(pad):
                continue
            # the centre must still be ON the new chain (as a vertex, or in
            # the middle of a straight segment once _tidy merged the two)
            on = [x for x, (a, b) in enumerate(zip(new, new[1:])) if point_seg_dist(pts[k], a, b) < 1e-6]
            if not on:
                return False                               # a crossed pad centre must stay on the chain
            if not self._is_wide(pad, width):
                # same directions in and out of a narrow pad
                d_in, d_out = self._dir45(pts[k - 1], pts[k]), self._dir45(pts[k], pts[k + 1])
                x = on[0]
                at_vertex = math.dist(new[x + 1], pts[k]) < 1e-6 and x + 2 < len(new)
                n_in = self._dir45(new[x], new[x + 1])
                n_out = self._dir45(new[x + 1], new[x + 2]) if at_vertex else n_in
                if math.dist(new[x], pts[k]) < 1e-6 and x > 0:      # centre at the start vertex
                    n_in, n_out = self._dir45(new[x - 1], new[x]), self._dir45(new[x], new[x + 1])
                if (d_in, d_out) != (n_in, n_out):
                    return False
        # every via of the net on the old chain must still be exactly on it
        for v in self.items.get(net, {}).get("vias", []):
            if any(point_seg_dist(v, a, b) < 1e-6 for a, b in zip(pts, pts[1:])) and \
                    not any(point_seg_dist(v, a, b) < 1e-6 for a, b in zip(new, new[1:])):
                return False
        if not old_touch <= self._own_touched(net, l, new, width, chain):
            return False                                   # it would leave a pad, a branch or a via
        return True

    def _align_jogs(self, net, l, q, pins_xy, width):
        """Candidate versions of the polyline q without one of its small
        jogs. A 'jog' is a short leg (< 0.5 mm) between two runs that go in
        the same direction, offset by a little (typically the 0.05 mm by
        which a pin centre is off the routing grid). Instead of the jog, one
        of the two runs is moved sideways onto the line of the other; the
        leg before (or after) the moved run is re-joined with an octilinear
        knee if it is no longer at 0/45/90 degrees. Points that may not move:
        the two ends and the 'pins' (vias, pad centres)."""
        out = []
        n = len(q)
        dirs = [self._dir45(a, b) for a, b in zip(q, q[1:])]
        fixed = lambda k: k <= 0 or k >= n - 1 or any(math.dist(q[k], p) < 1e-6 for p in pins_xy)

        def octi_ok(a, b):
            dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
            return dx < 1e-6 or dy < 1e-6 or abs(dx - dy) < 1e-6

        for k in range(1, n - 2):
            if math.dist(q[k], q[k + 1]) > 0.5 or dirs[k - 1] != dirs[k + 1] or dirs[k] == dirs[k - 1]:
                continue
            d = dirs[k - 1]
            ux, uy = math.cos(d * math.pi / 4), math.sin(d * math.pi / 4)
            jx, jy = q[k + 1][0] - q[k][0], q[k + 1][1] - q[k][1]
            along = jx * ux + jy * uy
            dlt = (jx - along * ux, jy - along * uy)       # sideways part of the jog
            # A: move the run before the jog onto the line of the run after it
            if not fixed(k - 1) and not fixed(k):          # q[k] disappears
                p1 = (q[k - 1][0] + dlt[0], q[k - 1][1] + dlt[1])
                head = q[:k - 1]
                for join in ([[head[-1], p1]] if octi_ok(head[-1], p1) else self._octi_world(head[-1], p1)):
                    out.append(self._tidy(head[:-1] + join + q[k + 1:]))
            # B: move the run after the jog onto the line of the run before it
            if not fixed(k + 2) and not fixed(k + 1):      # q[k+1] disappears
                p2 = (q[k + 2][0] - dlt[0], q[k + 2][1] - dlt[1])
                tail = q[k + 3:]
                for join in ([[p2, tail[0]]] if octi_ok(p2, tail[0]) else self._octi_world(p2, tail[0])):
                    out.append(self._tidy(q[:k + 1] + join + tail[1:]))
        return out

    def _margin(self, net, segs, width, levels=(0.6, 0.45, 0.3, 0.2, 0.15, 0.1, 0.05)):
        """Extra room (mm) the segments have beyond the clearance on BOTH
        sides: the largest value m of 'levels' for which they are still
        clean when made 2*m wider. 0 if none (only the plain clearance)."""
        for m in levels:
            if self._exact_ok(net, segs, [], width + 2 * m):
                return m
        return 0.0

    @staticmethod
    def _line_cross(p, d, q, e):
        """Crossing point of the line through p with direction d and the
        line through q with direction e (None if parallel)."""
        den = d[0] * e[1] - d[1] * e[0]
        if abs(den) < 1e-9:
            return None
        t = ((q[0] - p[0]) * e[1] - (q[1] - p[1]) * e[0]) / den
        return (p[0] + d[0] * t, p[1] + d[1] * t)

    def center_net(self, net, step=0.05, reach=1.0, min_run=1.0, max_longer=0.3):
        """Point 2 of the optimization: tracks in the middle of their
        corridor. Each straight run of a chain (not touching a chain end, a
        via or a pad centre, at least 'min_run' mm long) is pushed sideways,
        in steps of 'step' mm up to 'reach' mm, like dragging it in KiCad:
        the two legs beside it keep their direction and get longer or
        shorter, so no angle changes. The run goes where its room to the
        nearest copper of other nets is the most equal on both sides (the
        largest margin, see _margin); ties go to the smallest move. Kept
        only if the margin grows by at least 0.05 mm and _chain_ok passes
        (same checks as the cleanup, with no bend added).
        Returns (runs moved, total margin gained in mm)."""
        it = self.items.get(net)
        if not it or len(it["tracks"]) < 3:
            return 0, 0.0
        self._split_tees(net)
        it = self.items[net]
        moved, gained = 0, 0.0
        for l, chain, pts, pins in self._net_chains(net):
            if len(pts) < 4 or any(t not in it["tracks"] for t in chain):
                continue
            width = chain[0][3]
            if any(abs(t[3] - width) > 1e-6 for t in chain):
                continue                                   # neck-down: leave it
            old_touch = self._own_touched(net, l, pts, width, chain)
            cur = list(pts)
            pinned = set(pins) | {0, len(pts) - 1}
            changed = False
            for k in range(1, len(cur) - 2):               # run = cur[k] -> cur[k+1]
                if k in pinned or k + 1 in pinned:
                    continue
                a, b = cur[k], cur[k + 1]
                L = math.dist(a, b)
                if L < min_run:
                    continue
                d = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
                nrm = (-d[1], d[0])                        # sideways direction
                p0, p3 = cur[k - 1], cur[k + 2]
                e0 = (a[0] - p0[0], a[1] - p0[1])          # leg before the run
                e1 = (p3[0] - b[0], p3[1] - b[1])          # leg after the run
                if math.hypot(*e0) < 1e-6 or math.hypot(*e1) < 1e-6:
                    continue
                here = self._margin(net, [(l, a, b)], width)
                best = (here, 0.0, None)
                for i in range(1, int(reach / step + 1e-9) + 1):
                    for sgn in (1, -1):
                        o = sgn * i * step
                        q = (a[0] + nrm[0] * o, a[1] + nrm[1] * o)
                        a2 = self._line_cross(p0, e0, q, d)
                        b2 = self._line_cross(p3, e1, q, d)
                        if a2 is None or b2 is None:
                            continue                       # a leg parallel to the run: cannot drag
                        # the legs must keep their direction (not flip) and the run its own
                        if (a2[0] - p0[0]) * e0[0] + (a2[1] - p0[1]) * e0[1] <= 1e-6:
                            continue
                        if (p3[0] - b2[0]) * e1[0] + (p3[1] - b2[1]) * e1[1] <= 1e-6:
                            continue
                        if (b2[0] - a2[0]) * d[0] + (b2[1] - a2[1]) * d[1] <= 0.2:
                            continue
                        m = self._margin(net, [(l, a2, b2)], width)
                        if m > best[0] + 1e-9 or (abs(m - best[0]) < 1e-9 and best[2] is not None
                                                   and abs(o) < abs(best[1])):
                            best = (m, o, (a2, b2))
                m, o, ab = best
                if ab is None or m < here + 0.05 - 1e-9:
                    continue
                cand = cur[:k] + [ab[0], ab[1]] + cur[k + 2:]
                if not self._chain_ok(net, l, pts, cand, chain, width, max_longer, old_touch, fewer=False):
                    continue
                cur = cand
                changed = True
                moved += 1
                gained += m - here
            if not changed:
                continue
            for t in chain:
                it["tracks"].remove(t)
            add = [(l, a, b, width) for a, b in zip(cur, cur[1:]) if math.dist(a, b) > 1e-6]
            it["tracks"] += add
            self._paint_items(net, {"tracks": add, "vias": []})
            self._geom_ver += 1
        return moved, gained

    # ---- point 5 of the optimization: tracks leave narrow pads straight ----
    def pad_exit_net(self, net):
        """A track that bends INSIDE a narrow (fine-pitch) pad of its own net
        is rebuilt so that it leaves the pad centre along the pad's axis and
        bends only once outside the copper: centre -> just past the pad edge
        -> octilinear to a later point of the chain. Wide pads are left as
        they are (a 45-degree bend on a wide pad is allowed). Same checks as
        the cleanup (_chain_ok, no bend added), except that the exit
        direction of that pad may change. Returns the chains changed."""
        it = self.items.get(net)
        if not it or not it["tracks"]:
            return 0
        self._split_tees(net)
        it = self.items[net]
        changed = 0
        for l, chain, pts, pins in self._net_chains(net):
            if len(pts) < 3 or any(t not in it["tracks"] for t in chain):
                continue
            width = chain[0][3]
            if any(abs(t[3] - width) > 1e-6 for t in chain):
                continue
            best = None
            for at_end in (False, True):
                seq = pts[::-1] if at_end else list(pts)  # work as if the pad is at the start
                pad = self._pad_centred_at(net, seq[0])
                if pad is None or l not in self._pad_layers(pad) or self._is_wide(pad, width):
                    continue
                poly = self.polys[id(pad)]
                inside = [k for k in range(1, len(seq) - 1) if inside_poly(seq[k], poly)]
                if not inside:
                    continue                           # no bend inside this pad
                C = seq[0]
                # axis directions of the pad (from its polygon: the edge directions)
                axes = set()
                for a, b in zip(poly, poly[1:] + poly[:1]):
                    L = math.dist(a, b)
                    if L > 1e-6:
                        ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
                        axes.add((round(ux, 4), round(uy, 4)))
                        axes.add((round(-ux, 4), round(-uy, 4)))
                for ux, uy in axes:
                    if abs(ux) > 1e-3 and abs(uy) > 1e-3 and abs(abs(ux) - abs(uy)) > 1e-3:
                        continue                       # a pad turned by an odd angle: skip that axis
                    # distance from the centre to the pad edge along the axis
                    d = 0.0
                    while inside_poly((C[0] + ux * (d + 0.01), C[1] + uy * (d + 0.01)), poly) and d < 10:
                        d += 0.01
                    E = (C[0] + ux * (d + width / 2 + 0.02), C[1] + uy * (d + width / 2 + 0.02))
                    for j in range(max(inside) + 1, min(len(seq), max(inside) + 5)):
                        if any(0 < k < j for k in range(1, len(seq) - 1) if seq[k] in [pts[x] for x in pins]):
                            break                      # a via / pad centre on the way may not be skipped
                        for tail in self._octi_world(E, seq[j]):
                            cand = self._tidy([C] + tail + seq[j + 1:])
                            new = cand[::-1] if at_end else cand
                            if any(inside_poly(v, poly) for v in cand[1:-1]):
                                continue               # still a bend inside the pad
                            if not self._chain_ok(net, l, pts, new, chain, width, 0.3,
                                                  self._own_touched(net, l, pts, width, chain),
                                                  fewer=False, keep_pad_dir=False, extra_bends=1):
                                continue
                            ln = sum(math.dist(a, b) for a, b in zip(new, new[1:]))
                            if best is None or ln < best[0]:
                                best = (ln, new)
            if best is None:
                continue
            new = best[1]
            for t in chain:
                it["tracks"].remove(t)
            add = [(l, a, b, width) for a, b in zip(new, new[1:]) if math.dist(a, b) > 1e-6]
            it["tracks"] += add
            self._paint_items(net, {"tracks": add, "vias": []})
            self._geom_ver += 1
            changed += 1
        return changed

    # ---- point 4 of the optimization: signals not side by side (3W) ----
    def xtalk_on(self, net):
        """True if the 3W rule applies to this net: a signal (not ground, not
        a supply, not a zone net) and the option is on."""
        return (self.opts.get("xtalk_len", 5.0) or 0) > 0 and net not in self.zone_nets \
            and not is_ground(net) and not is_supply(net)

    def _xtalk_len(self, net, l, pts, width):
        """mm of the polyline that run side by side with a track of ANOTHER
        signal net on the same layer closer than the 3W rule (centre to
        centre less than 3 times the wider of the two tracks, i.e. an edge
        gap under 2W). Coupled pairs count only towards other nets."""
        G = self._geom()
        tnet, tlay, tracks = G["tnet"], G["tlay"], G["tracks"]
        if not len(tnet):
            return 0.0
        nid = self.net_id[net]
        partner = getattr(self, "pair_of", {}).get(net)   # the other track of its coupled pair
        tot = 0.0
        same = (tnet != nid) & (tlay == l)
        tbox = G["tbox"]
        for a, b in zip(pts, pts[1:]):
            L = math.dist(a, b)
            if L < 1e-6:
                continue
            ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
            # only the tracks whose box comes within reach of this segment
            r = 3.0 * max(width, 0.5) + 0.5
            near = same & (tbox[:, 0] < max(a[0], b[0]) + r) & (tbox[:, 2] > min(a[0], b[0]) - r) & \
                (tbox[:, 1] < max(a[1], b[1]) + r) & (tbox[:, 3] > min(a[1], b[1]) - r)
            for i in np.nonzero(near)[0]:
                _l, p, q, w = tracks[i]
                onet = self.net_name[tnet[i]]
                if onet == partner or not self.xtalk_on(onet):
                    continue
                M = math.dist(p, q)
                if M < 1e-6:
                    continue
                if abs(abs(ux * (q[0] - p[0]) / M + uy * (q[1] - p[1]) / M) - 1.0) > 1e-3:
                    continue                           # not parallel
                side = abs((p[0] - a[0]) * uy - (p[1] - a[1]) * ux)   # centre to centre
                if side >= 3.0 * max(width, w) - 1e-6:
                    continue                           # 3W respected
                t1 = (p[0] - a[0]) * ux + (p[1] - a[1]) * uy
                t2 = (q[0] - a[0]) * ux + (q[1] - a[1]) * uy
                lo, hi = max(0.0, min(t1, t2)), min(L, max(t1, t2))
                if hi > lo:
                    tot += hi - lo
        return tot

    def spread_net(self, net, step=0.05, reach=1.0, run_min=None):
        """Moves runs of the net away from other signals they run beside
        closer than 3W. A straight run whose side-by-side length is at least
        'xtalk_len' mm ('run_min' for nets already known to run beside
        another one for 'xtalk_len' mm in total over several runs) is
        dragged sideways, in steps of 'step' mm up to 'reach' mm, to the
        nearest place where that length is gone (or smallest):
        - an end of the run in the middle of the chain: the leg beside it
          keeps its angle and gets longer or shorter (like dragging in KiCad);
        - an end on a fixed point (pad centre, via, junction): the point
          stays and a short 45-degree jog joins it to the moved run (up to
          two bends more: separating the signals is worth it).
        Every check of the cleanup must pass (_chain_ok).
        Returns (runs moved, mm of side-by-side running removed)."""
        min_len = float(self.opts.get("xtalk_len", 5.0) or 0)
        if min_len <= 0 or not self.xtalk_on(net):
            return 0, 0.0
        need = min_len if run_min is None else run_min
        it = self.items.get(net)
        if not it or not it["tracks"]:
            return 0, 0.0
        self._split_tees(net)
        it = self.items[net]
        moved, gone = 0, 0.0
        for l, chain, pts, pins in self._net_chains(net):
            if len(pts) < 2 or any(t not in it["tracks"] for t in chain):
                continue
            width = chain[0][3]
            if any(abs(t[3] - width) > 1e-6 for t in chain):
                continue
            old_touch = self._own_touched(net, l, pts, width, chain)
            fixed_xy = [pts[0], pts[-1]] + [pts[k] for k in pins]
            is_fixed = lambda q: any(math.dist(q, f) < 1e-6 for f in fixed_xy)
            cur = list(pts)
            changed = False
            done_runs = set()
            for _try in range(12):                     # a few runs per chain at most
                pick = None
                for k in range(len(cur) - 1):
                    a, b = cur[k], cur[k + 1]
                    key = (round(a[0], 3), round(a[1], 3), round(b[0], 3), round(b[1], 3))
                    if key in done_runs or math.dist(a, b) < 1.0:
                        continue
                    if self._xtalk_len(net, l, [a, b], width) >= need:
                        pick = k
                        done_runs.add(key)
                        break
                if pick is None:
                    break
                k = pick
                a, b = cur[k], cur[k + 1]
                L = math.dist(a, b)
                d = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
                nrm = (-d[1], d[0])
                before = self._xtalk_len(net, l, cur, width)
                best = None
                for i in range(1, int(reach / step + 1e-9) + 1):
                    for sgn in (1, -1):
                        o = sgn * i * step
                        q = (a[0] + nrm[0] * o, a[1] + nrm[1] * o)
                        # start of the moved run
                        if k > 0 and not is_fixed(a):
                            p0 = cur[k - 1]
                            e0 = (a[0] - p0[0], a[1] - p0[1])
                            a2 = self._line_cross(p0, e0, q, d) if math.hypot(*e0) > 1e-6 else None
                            if a2 is None or (a2[0] - p0[0]) * e0[0] + (a2[1] - p0[1]) * e0[1] <= 1e-6:
                                continue
                            head = cur[:k] + [a2]
                        else:
                            # fixed start: stay there, 45-degree jog onto the new line
                            a2 = (q[0] + d[0] * abs(o), q[1] + d[1] * abs(o))
                            head = cur[:k + 1] + [a2]
                        # end of the moved run
                        if k + 1 < len(cur) - 1 and not is_fixed(b):
                            p3 = cur[k + 2]
                            e1 = (p3[0] - b[0], p3[1] - b[1])
                            qb = (b[0] + nrm[0] * o, b[1] + nrm[1] * o)
                            b2 = self._line_cross(p3, e1, qb, d) if math.hypot(*e1) > 1e-6 else None
                            if b2 is None or (p3[0] - b2[0]) * e1[0] + (p3[1] - b2[1]) * e1[1] <= 1e-6:
                                continue
                            tail = [b2] + cur[k + 2:]
                        else:
                            b2 = (b[0] + nrm[0] * o - d[0] * abs(o), b[1] + nrm[1] * o - d[1] * abs(o))
                            tail = [b2] + cur[k + 1:]
                        if (b2[0] - a2[0]) * d[0] + (b2[1] - a2[1]) * d[1] <= 0.2:
                            continue                   # the run would vanish or flip
                        cand = self._tidy(head + tail)
                        x = self._xtalk_len(net, l, cand, width)
                        if x > before - 0.5:
                            continue                   # not a real gain
                        rk = lambda u, v: (round(u[0], 4), round(u[1], 4), round(v[0], 4), round(v[1], 4))
                        olds = {rk(u, v) for u, v in zip(cur, cur[1:])}
                        fresh = [(l, u, v) for u, v in zip(cand, cand[1:]) if rk(u, v) not in olds]
                        if fresh and not self._exact_ok(net, fresh, [], width):
                            continue
                        if best is None or (x, abs(o)) < (best[0], abs(best[1])):
                            best = (x, o, cand)
                    if best is not None and best[0] < 0.05:
                        break                          # nearest place with no side-by-side left
                if best is None:
                    continue
                x, o, cand = best
                if not self._chain_ok(net, l, pts, cand, chain, width, 0.5, old_touch, fewer=False,
                                      extra_bends=2 + (self._bend_count(cur)[0] + self._bend_count(cur)[1]
                                                       - self._bend_count(pts)[0] - self._bend_count(pts)[1])):
                    continue
                cur = cand
                changed = True
                moved += 1
                gone += before - x
            if not changed:
                continue
            for t in chain:
                it["tracks"].remove(t)
            add = [(l, a, b, width) for a, b in zip(cur, cur[1:]) if math.dist(a, b) > 1e-6]
            it["tracks"] += add
            self._paint_items(net, {"tracks": add, "vias": []})
            self._geom_ver += 1
        return moved, gone

    def xtalk_report(self, min_len):
        """Pairs of signal nets still running side by side closer than 3W
        for at least 'min_len' mm in total: [(mm, net A, net B, layer)]."""
        G = self._geom()
        out = {}
        tracks = G["tracks"]
        pair_of = getattr(self, "pair_of", {})
        for i, (_la, p, q, w) in enumerate(tracks):
            na = self.net_name[G["tnet"][i]]
            if not self.xtalk_on(na):
                continue
            L = math.dist(p, q)
            if L < 1e-6:
                continue
            ux, uy = (q[0] - p[0]) / L, (q[1] - p[1]) / L
            la = G["tlay"][i]
            for j in range(i + 1, len(tracks)):
                _lb, r, t, w2 = tracks[j]
                nb = self.net_name[G["tnet"][j]]
                if nb == na or G["tlay"][j] != la or not self.xtalk_on(nb) or pair_of.get(na) == nb:
                    continue
                M = math.dist(r, t)
                if M < 1e-6 or abs(abs(ux * (t[0] - r[0]) / M + uy * (t[1] - r[1]) / M) - 1.0) > 1e-3:
                    continue
                if abs((r[0] - p[0]) * uy - (r[1] - p[1]) * ux) >= 3.0 * max(w, w2) - 1e-6:
                    continue
                t1 = (r[0] - p[0]) * ux + (r[1] - p[1]) * uy
                t2 = (t[0] - p[0]) * ux + (t[1] - p[1]) * uy
                lo, hi = max(0.0, min(t1, t2)), min(L, max(t1, t2))
                if hi > lo:
                    key = (min(na, nb), max(na, nb), int(la))
                    out[key] = out.get(key, 0.0) + hi - lo
        return sorted(((mm, a, b, l) for (a, b, l), mm in out.items() if mm >= min_len), reverse=True)

    def unbend_net(self, net, bend_mm=0.6, right_mm=2.0, max_longer=0.3):
        """Removes useless bends and staircases from the finished tracks of
        a net, chain by chain (see _net_chains), in two steps:
        1. the chain is rebuilt as the cheapest path through its own points,
           where any two points may be joined by an octilinear shortcut
           (straight + 45 degrees, also 'keep going, then turn') when that is
           exactly clean. Cost = length + 'bend_mm' for every 45-degree bend
           + 'right_mm' for every 90-degree bend; nothing sharper than 90.
           Solved exactly with dynamic programming (state = point reached +
           last direction), so a zigzag in the middle of a long run goes
           even where the greedy straightening could not see it. Vias and
           pad centres on the chain are never skipped.
        2. the small jogs left (two runs in the same direction, offset by a
           little) are removed by moving one run onto the line of the other
           (_align_jogs), as long as it fits.
        A chain is replaced only when it gets FEWER bends and passes every
        check of _chain_ok. Returns (chains changed, bends removed)."""
        it = self.items.get(net)
        if not it or len(it["tracks"]) < 2:
            return 0, 0
        self._split_tees(net)                    # a branch ending mid-track becomes a joint point
        it = self.items[net]
        changed = removed = 0
        for l, chain, pts, pins in self._net_chains(net):
            if len(pts) < 4:                               # fewer than 2 bends: nothing to gain
                continue
            if any(t not in it["tracks"] for t in chain):
                continue                                   # already replaced in this call
            width = chain[0][3]
            if any(abs(t[3] - width) > 1e-6 for t in chain):
                continue                                   # a neck-down inside the chain: leave it
            b45, b90, sharp = self._bend_count(pts)
            if b45 + b90 < 2 or sharp:
                continue
            n = len(pts)
            old_touch = self._own_touched(net, l, pts, width, chain)
            pins_xy = [pts[k] for k in pins]
            # cache of the clean shortcuts: (i, j) -> list of polylines
            short = {}

            def links(i, j):
                """Clean ways from point i to point j of the chain."""
                if (i, j) in short:
                    return short[(i, j)]
                res = []
                if j == i + 1:
                    res = [[pts[i], pts[j]]]               # the original segment: always kept
                else:
                    piece = pts[i:j + 1]
                    load = graze = stacked = None
                    cands = list(self._octi_world(pts[i], pts[j]))
                    # two-knee shapes too: first keep going in the direction
                    # the chain leaves point i with, then turn towards j. This
                    # lets a jog slide along a run to a place where it fits
                    # (or where it merges with another bend)
                    a0, a1 = pts[i], pts[i + 1]
                    L0 = math.dist(a0, a1)
                    if L0 > 1e-6:
                        ux, uy = (a1[0] - a0[0]) / L0, (a1[1] - a0[1]) / L0
                        reach = (pts[j][0] - a0[0]) * ux + (pts[j][1] - a0[1]) * uy
                        for f in (0.25, 0.5, 0.75, 1.0):
                            t = reach * f
                            if t <= 1e-3:
                                continue
                            q = (a0[0] + ux * t, a0[1] + uy * t)
                            for tail in self._octi_world(q, pts[j]):
                                cands.append([a0] + tail)
                    for cand in cands:
                        cand = self._tidy(cand)
                        if len(cand) < 2 or self._bend_count(cand)[2]:
                            continue                       # degenerate, or a turn sharper than 90
                        segs = [(l, cand[k], cand[k + 1]) for k in range(len(cand) - 1)]
                        if not self._exact_ok(net, segs, [], width):
                            continue
                        if load is None:                   # measured once, only when needed
                            load = self._esc_load(net, l, piece)
                            graze = self._graze(net, l, piece, width)
                            stacked = self._stacked_len(net, l, piece, width)
                        if self._esc_load(net, l, cand) > load:
                            continue
                        if self._graze(net, l, cand, width) > graze:
                            continue
                        if self._stacked_len(net, l, cand, width) > stacked + 0.05:
                            continue
                        if net in self.iso and not all(self._iso_ok(net, l, a, b, width)
                                                       for a, b in zip(cand, cand[1:])):
                            continue
                        res.append(cand)
                short[(i, j)] = res
                return res

            def turn_cost(d0, d1):
                """Price of turning from direction d0 to d1 (None = start)."""
                if d0 is None:
                    return 0.0
                t = min((d1 - d0) % 8, (d0 - d1) % 8)
                return (0.0, bend_mm, right_mm)[t] if t <= 2 else math.inf

            # ---- step 1: dynamic programming over the chain's points ----
            # best[(j, last direction)] = (cost, previous state, polyline)
            best = {(0, None): (0.0, None, None)}
            for i in range(n - 1):
                states = [(k, v) for k, v in best.items() if k[0] == i]
                if not states:
                    continue
                for j in range(i + 1, n):
                    if any(i < k < j for k in pins):
                        break                              # a via / pad centre may not be skipped
                    for cand in links(i, j):
                        segs = [(a, b) for a, b in zip(cand, cand[1:]) if math.dist(a, b) > 1e-6]
                        if not segs:
                            continue
                        dirs = [self._dir45(a, b) for a, b in segs]
                        inner = sum(turn_cost(d0, d1) for d0, d1 in zip(dirs, dirs[1:]))
                        length = sum(math.dist(a, b) for a, b in segs)
                        for (k, d_in), (c0, _p, _c) in states:
                            c = c0 + turn_cost(d_in, dirs[0]) + inner + length
                            key = (j, dirs[-1])
                            if c < best.get(key, (math.inf,))[0]:
                                best[key] = (c, (k, d_in), cand)
            cur = pts                                      # the best version found so far
            ends = [(v[0], k) for k, v in best.items() if k[0] == n - 1]
            if ends:
                _c, key = min(ends)
                new = []
                while key is not None and best[key][2] is not None:
                    _cc, prev, cand = best[key]
                    new = cand[1:] + new if new else cand[1:]
                    key = prev
                new = self._tidy([pts[0]] + new)
                if self._chain_ok(net, l, pts, new, chain, width, max_longer, old_touch):
                    cur = new
            # ---- step 2: small jogs moved onto one line ----
            for _ in range(10):                            # a few jogs per chain at most
                better = None
                for cand in self._align_jogs(net, l, cur, pins_xy, width):
                    if self._bend_count(cand)[0] + self._bend_count(cand)[1] >= sum(self._bend_count(cur)[:2]):
                        continue
                    if self._chain_ok(net, l, pts, cand, chain, width, max_longer, old_touch):
                        better = cand
                        break
                if better is None:
                    break
                cur = better
            if cur is pts:
                continue
            n45, n90, _ = self._bend_count(cur)
            # vias and pad centres crossed by a straight segment become
            # vertices again, so every joint stays a segment end
            for pin in pins_xy:
                for x in range(len(cur) - 1):
                    a, b = cur[x], cur[x + 1]
                    if point_seg_dist(pin, a, b) < 1e-6 and math.dist(pin, a) > 1e-6 and math.dist(pin, b) > 1e-6:
                        cur = cur[:x + 1] + [pin] + cur[x + 1:]
                        break
            for t in chain:
                it["tracks"].remove(t)
            add = [(l, a, b, width) for a, b in zip(cur, cur[1:]) if math.dist(a, b) > 1e-6]
            it["tracks"] += add
            self._paint_items(net, {"tracks": add, "vias": []})
            self._geom_ver += 1                            # exact checks must see the new copper
            changed += 1
            removed += (b45 + b90) - (n45 + n90)
        return changed, removed

    def lift_inner(self, net):
        """An inner-layer stretch that only joins two vias of 'net', where both
        vias also have a track of the net on the SAME other layer (usually the
        outer one), goes back up to that layer when there it fits with the
        exact clearances (and, for the 'not parallel' nets, away from the rival
        copper). Typical case: the router dived onto the inner layer one via
        too early; after the lift that via changes no layer and
        drop_useless_vias takes it away. Returns how many stretches were lifted."""
        it = self.items.get(net)
        if not it or len(it["vias"]) < 2:
            return 0
        rnd = lambda q: (round(q[0], 3), round(q[1], 3))
        vset = {rnd(v) for v in it["vias"]}
        lifted = 0
        for t in list(it["tracks"]):
            l, a, b, w = t
            if l in (0, self.L - 1):
                continue                         # already outer
            if rnd(a) not in vset or rnd(b) not in vset:
                continue                         # not a via-to-via stretch
            # layers of the other tracks of the net touching each via
            at = lambda v: {u[0] for u in it["tracks"] if u is not t and
                            point_seg(v, u[1], u[2]) < self.via_size / 2 + u[3] / 2 - 1e-3}
            la, lb = at(a), at(b)
            for m in sorted((la & lb) - {l}):
                # worth it only if afterwards at least one of the two vias
                # has tracks on one layer alone (so it can be removed)
                if la != {m} and lb != {m}:
                    continue
                if not self._exact_ok(net, [(m, a, b)], [], w):
                    continue
                if net in self.iso and not self._iso_ok(net, m, a, b, w):
                    continue
                it["tracks"].remove(t)
                new = (m, a, b, w)
                it["tracks"].append(new)
                self._paint_items(net, {"tracks": [new], "vias": []})
                self._geom_ver += 1
                lifted += 1
                break
        return lifted

    def _iso_ok(self, net, li, a, b, w):
        """True if a segment of 'net' on layer li stays away from the routed
        copper of its 'not parallel' rivals (same and facing layers), outside
        the excluded area around the part."""
        g = self.grid
        n = max(2, int(math.dist(a, b) / (g.step / 2)) + 1)
        for rivals, excl, _cid, dist in self.iso.get(net, []):
            rids = [self.net_id[r] for r in rivals if r in self.net_id]
            reach = int(math.ceil((dist + w) / g.step))
            for k in range(n + 1):
                x = a[0] + (b[0] - a[0]) * k / n
                y = a[1] + (b[1] - a[1]) * k / n
                r, c = g.cell(x, y)
                if not (0 <= r < g.ny and 0 <= c < g.nx) or excl[r, c]:
                    continue
                win = (slice(max(r - reach, 0), r + reach + 1), slice(max(c - reach, 0), c + reach + 1))
                for m in [li] + [q for q in (li - 1, li + 1) if 0 <= q < self.L]:
                    own = g.owner[m][win]
                    if (np.isin(own, rids) & (own != self.base_owner[m][win])).any():
                        return False
        return True

    def spoke_count(self, pad, li, gap=0.5, spoke=0.5):
        """How many of the 4 thermal spokes (right, left, down, up along the
        pad's axes) of 'pad' on layer li have room: a strip 'spoke' wide that
        leaves the pad and runs across the thermal gap into the zone fill,
        with the clearance from the copper of the other nets. KiCad's DRC
        wants at least 2 (min_resolved_spokes); a strip touched by other copper counts
        as blocked: a little stricter than KiCad, on purpose (a looser count
        missed pads that KiCad's DRC reported)."""
        g = self.grid
        st = g.step
        nid = self.net_id[pad["net"]]
        o = g.owner[li]
        a = math.radians(pad.get("ang", 0.0) or 0.0)
        ca, sa = math.cos(a), math.sin(a)
        half = (pad["w"] / 2, pad["h"] / 2)
        sw = min(spoke, pad["w"], pad["h"])             # KiCad clamps the spoke to the pad size
        reach = gap + max(0.25, sw / 2) + self.clear      # across the gap and into the fill
        side = sw / 2 + self.clear                        # the copper beside the spoke
        n = 0
        for ux, uy, ext in ((1, 0, half[0]), (-1, 0, half[0]), (0, 1, half[1]), (0, -1, half[1])):
            free = True
            # sample the strip: along it every half grid step, across it 3 lines
            t = ext
            while t <= ext + reach and free:
                for k in (-1, 0, 1):
                    lx = ux * t + (0 if ux else k * side)
                    ly = uy * t + (0 if uy else k * side)
                    x = pad["x"] + lx * ca - ly * sa   # the pad's axes turned with its angle
                    y = pad["y"] + lx * sa + ly * ca
                    r, c = g.cell(x, y)
                    if not (0 <= r < g.ny and 0 <= c < g.nx) or (o[r, c] != EMPTY and o[r, c] != nid):
                        free = False
                        break
                t += st / 2
            n += free
        return n

    def drop_useless_vias(self, net, good_fill=None):
        """A via whose tracks are all on ONE layer, with no zone fill of the
        net reaching it on another layer, changes no layer: it joins
        nothing and only takes room. It is taken away, and so is any track
        left hanging after that (an end touching no pad, track or via),
        repeatedly. good_fill: {layer: mask of the useful zone fill} or None.
        Returns (vias removed, segments removed)."""
        it = self.items.get(net)
        if not it or not it["vias"]:
            return 0, 0
        rnd = lambda q: (round(q[0], 3), round(q[1], 3))
        g = self.grid
        k = max(1, int(math.ceil(self.via_size / 2 / g.step)))
        nv = 0
        for v in list(it["vias"]):
            # every track that touches the via (an end on it, or passing over it)
            lays = {l for l, a, b, w in it["tracks"] if point_seg(v, a, b) < self.via_size / 2 + w / 2 - 1e-3}
            if len(lays) >= 2:
                continue
            reached = False
            if good_fill:
                r, c = g.cell(v[0], v[1])
                win = (slice(max(r - k, 0), r + k + 1), slice(max(c - k, 0), c + k + 1))
                reached = any(m[win].any() for li, m in good_fill.items() if li not in lays)
            # a through-hole pad of the net right there also joins the layers
            if not reached and not any(pd.get("kind") == "thru_hole" and
                                       math.dist((pd["x"], pd["y"]), v) < max(pd["w"], pd["h"]) / 2
                                       for pd in self.net_pads.get(net, [])):
                it["vias"].remove(v)
                nv += 1
        # tracks left hanging
        ns = 0
        while True:
            ends = {}
            for l, a, b, w in it["tracks"]:
                for q in (a, b):
                    ends[(l, rnd(q))] = ends.get((l, rnd(q)), 0) + 1
            vset = {rnd(v) for v in it["vias"]}
            hang = [t for t in it["tracks"]
                    if any(ends[(t[0], rnd(q))] == 1 and rnd(q) not in vset and not self._in_own_pad(net, t[0], q)
                           for q in (t[1], t[2]))]
            # keep a track that touches another of the net in its middle (a T)
            hang = [t for t in hang if not any(
                u is not t and u[0] == t[0] and any(point_seg(q, u[1], u[2]) < 1e-3 for q in (t[1], t[2])
                                                    if ends[(t[0], rnd(q))] == 1)
                for u in it["tracks"])]
            if not hang or nv == 0:
                break
            for t in hang:
                it["tracks"].remove(t)
                ns += 1
        return nv, ns

    def _zone_gap(self, net):
        """Distance from the copper of other nets beyond which the zone of
        'net' really has fill: the zone's clearance (read from the board:
        often 0.5 mm, more than the tracks' clearance) plus half the zone's
        minimum width, plus half a grid cell so that a neck the grid sees as
        just wide enough is not taken for fill that KiCad would not make."""
        zc = max(self.clear, getattr(self, "zone_clear", {}).get(net, 0.0))
        zw = getattr(self, "zone_min_w", {}).get(net, 0.25)
        return zc + zw / 2 + self.grid.step / 2

    def island_vias(self, net, cover_by_layer, min_area=1.5):
        """Pieces of a ground zone that are left with NO copper of their net
        (no pad, track or via of the net touches them), typically a patch of
        the outer pour closed in by tracks: KiCad removes them as islands and
        the board is left without ground there. Each such piece bigger than
        'min_area' mm² gets one via of the net in its most inner point (as
        far as possible from the other copper), so that it is tied to the
        ground planes and stays. Places are looked for first outside the
        parts; if the piece lies all inside a part (e.g. under the body of a
        module) the via may go there too, never on pads and always with the
        clearances. cover_by_layer: {layer index: mask of the zone outline}.
        Returns (pieces joined, pieces left without a place)."""
        g = self.grid
        st = g.step
        nid = self.net_id[net]
        masks = list(cover_by_layer.values())
        if len(masks) < 2:
            return 0, 0                          # one layer only: a via would tie nothing
        good_out, width = self._gnd_via_area(net, masks)            # outside the parts
        good_any, _ = self._gnd_via_area(net, masks, parts=False)   # also under parts
        joined = missed = 0
        for li, cov in cover_by_layer.items():
            o = g.owner[li]
            blocked = (o != EMPTY) & (o != nid)
            dist = distance_transform_edt(~blocked) * st
            fill = (dist >= self._zone_gap(net)) & cov     # with the zone's own clearance
            lab, n = nd_label(fill)
            if n == 0:
                continue
            # pieces touched by copper of the net (its pads, tracks, vias)
            own = (o == nid)
            touched = set(np.unique(lab[own & (lab > 0)]).tolist())
            # also the pads of the net on this layer (their cells may be owned
            # by the pad table rather than painted)
            for pad in self.net_pads.get(net, []):
                for l_, r, c in self.pad_cells.get(id(pad), []):
                    if l_ == li and 0 <= r < g.ny and 0 <= c < g.nx and lab[r, c]:
                        touched.add(int(lab[r, c]))
            sizes = np.bincount(lab.ravel())
            for k in range(1, n + 1):
                if k in touched or sizes[k] * st * st < min_area:
                    continue
                piece = lab == k
                v = None
                for good in (good_out, good_any):
                    cand = piece & good
                    if not cand.any():
                        continue
                    # the most inner free point of the piece
                    d = np.where(cand, dist, -1.0)
                    r, c = np.unravel_index(int(np.argmax(d)), d.shape)
                    v = self._place_via_near(net, g.world(int(r), int(c)), cand.copy(), width, 3)
                    if v is not None:
                        break
                if v is not None:
                    joined += 1
                    good_out[piece] = False      # one via per piece
                    good_any[piece] = False
                else:
                    missed += 1
        self.sync()
        return joined, missed

    def prune_dead_vias(self, net, cover_by_layer):
        """Vias of 'net' that only the zones join (no track ends there, e.g.
        the stitching vias) but where, on EVERY layer, the zone fill does not
        really reach them: the other copper around takes the room (clearance),
        or they fall on a small piece of fill cut off from the rest, which
        KiCad removes as an island. Such a via would be left unconnected
        (KiCad's DRC: 'Missing connection ... Via / Zone'). They are taken
        away. cover_by_layer: {layer index: mask of the zone outline there}.
        Returns the number of vias removed."""
        g = self.grid
        st = g.step
        nid = self.net_id[net]
        it = self.items.get(net)
        if not it or not it["vias"]:
            return 0
        ends = {(round(a[0], 3), round(a[1], 3)) for _, a, b, _w in it["tracks"]} | \
               {(round(b[0], 3), round(b[1], 3)) for _, a, b, _w in it["tracks"]}
        good = {}                                # layer -> mask of the fill pieces that count
        for li, cov in cover_by_layer.items():
            o = g.owner[li]
            blocked = (o != EMPTY) & (o != nid)
            # the zone's own clearance (often bigger than the tracks' one)
            fill = (distance_transform_edt(~blocked) * st >= self._zone_gap(net)) & cov
            lab, n = nd_label(fill)
            if n == 0:
                continue
            sizes = np.bincount(lab.ravel())
            sizes[0] = 0
            keep = {int(np.argmax(sizes))}       # the main piece of this layer...
            for pad in self.net_pads[net]:       # ...and every piece that holds a pad of the net
                if li in self._pad_layers(pad):
                    r, c = g.cell(pad["x"], pad["y"])
                    if 0 <= r < g.ny and 0 <= c < g.nx and lab[r, c]:
                        keep.add(int(lab[r, c]))
            good[li] = np.isin(lab, list(keep))
        k = max(1, int(math.ceil(self.via_size / 2 / st)))
        dead = []
        for v in it["vias"]:
            if (round(v[0], 3), round(v[1], 3)) in ends:
                continue                         # a track ends there: joined anyway
            r, c = g.cell(v[0], v[1])
            win = (slice(max(r - k, 0), r + k + 1), slice(max(c - k, 0), c + k + 1))
            if not any(m[win].any() for m in good.values()):
                dead.append(v)
        for v in dead:
            it["vias"].remove(v)
        return len(dead)

    def join_plane_pieces(self, net, lz, zone_polys):
        """A ground plane drawn as SEVERAL zones (e.g. a big one plus a small
        one beside it) that only touch at their border: KiCad fills them as
        separate pieces, so the pads joined to the small piece are cut off
        from the rest. Here every piece with pads is joined to the biggest
        one with a track (nearest pads first). Returns [(piece, joined?)]."""
        masks = [self.plane_mask([pp], margin=0.0) for pp in zone_polys]
        # zones that really overlap (share area, not just a border) are one piece
        piece = list(range(len(masks)))
        def root(i):
            while piece[i] != i:
                i = piece[i]
            return i
        for i in range(len(masks)):
            for j in range(i):
                if (masks[i] & masks[j]).sum() > 4:
                    piece[root(i)] = root(j)
        def where(x, y):
            r, c = self.grid.cell(x, y)
            for i, m in enumerate(masks):
                if 0 <= r < m.shape[0] and 0 <= c < m.shape[1] and m[r, c]:
                    return root(i)
            return None
        groups = {}
        for pad in self.net_pads[net]:
            d = self.drops.get(id(pad))
            if d and d[4]:                       # joined by its own via: the via decides
                x, y = next(iter(d[4]))[:2]
            elif lz in self._pad_layers(pad):
                x, y = pad["x"], pad["y"]
            else:
                continue                         # joined some other way (track to a capacitor)
            k = where(x, y)
            if k is not None:
                groups.setdefault(k, []).append(pad)
        if len(groups) < 2:
            return []
        main = max(groups, key=lambda k: len(groups[k]))
        width = self.rules.get(net, {}).get("width", self.def_w)
        out = []
        for k, pads in groups.items():
            if k == main:
                continue
            pairs = sorted(((a, b) for a in pads for b in groups[main]),
                           key=lambda ab: math.dist((ab[0]["x"], ab[0]["y"]), (ab[1]["x"], ab[1]["y"])))[:6]
            ok = False
            for a, b in pairs:
                if self.connect_neck(net, self.pad_cells[id(b)], b, a, width, None):
                    ok = True
                    break
            out.append((k, ok))
        self.sync()
        return out

    def plane_islands(self, net):
        """Pieces the zone of 'net' falls into once the other copper on its
        layer is cut out (with the clearance): [[pads joined by one piece]].
        One piece = the zone joins everything."""
        lz = self.zone_nets[net]
        nid = self.net_id[net]
        st = self.grid.step
        o = self.grid.owner[lz]
        blocked = (o != EMPTY) & (o != nid)
        fill = distance_transform_edt(~blocked) * st >= self.clear + 0.125   # zone min thickness 0.25
        cov = self.plane_cover.get(net)
        if cov is not None:
            fill &= cov                          # only where the zone may go (user outline, rule areas)
        lab, _ = nd_label(fill)
        groups = {}
        tracks_all, vias = self._own_copper(net)    # existing copper of the net counts too
        # which vias each pad reaches through the tracks of the net (pads,
        # track ends and vias joined when they touch)
        rnd = lambda q: (round(q[0], 3), round(q[1], 3))
        parent = {}

        def find(x):
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def join(a, b):
            parent[find(a)] = find(b)
        tracks = tracks_all
        for l, a, b, w in tracks:
            join(("p", rnd(a)), ("p", rnd(b)))
        for v in vias:
            for l, a, b, w in tracks:
                if point_seg(v, a, b) < w / 2 + 1e-3:
                    join(("v", rnd(v)), ("p", rnd(a)))
        for pad in self.net_pads[net]:
            r_ = max(pad["w"], pad["h"]) / 2
            for l, a, b, w in tracks:
                if l in self._pad_layers(pad) and (math.dist(a, (pad["x"], pad["y"])) <= r_ or
                                                   math.dist(b, (pad["x"], pad["y"])) <= r_):
                    join(("pad", id(pad)), ("p", rnd(a)))
        for pad in self.net_pads[net]:
            pts = [(pad["x"], pad["y"])] if lz in self._pad_layers(pad) else []
            root = find(("pad", id(pad)))
            pts += [tuple(v[:2]) for v in vias if find(("v", rnd(v))) == root]
            if not pts:
                groups.setdefault(("alone", id(pad)), []).append(pad)
                continue
            ids = set()
            for x, y in pts:
                r, c = self.grid.cell(x, y)
                for dr in (-1, 0, 1):
                    for dc in (-1, 0, 1):
                        if 0 <= r + dr < self.grid.ny and 0 <= c + dc < self.grid.nx and lab[r + dr, c + dc]:
                            ids.add(int(lab[r + dr, c + dc]))
            # outside every piece of the zone (e.g. beyond the outline the
            # user drew): a group of its own, so that it gets joined
            key = min(ids) if ids else ("alone", id(pad))
            groups.setdefault(key, []).append(pad)
        return list(groups.values())

    def join_islands(self, net):
        """If the zone is cut into pieces, join each piece to the biggest one
        with an ordinary track (on any layer). Returns the pieces left apart."""
        parts = self.plane_islands(net)
        if len(parts) <= 1:
            return []
        parts.sort(key=len, reverse=True)
        main, left = parts[0], []
        width = self.rules.get(net, {}).get("width", self.def_w)
        vias = self.items.get(net, {}).get("vias", [])
        for part in parts[1:]:
            src = []
            for pad in part:
                # start from the pads of the piece only (the nearest via of
                # the net may belong to ANOTHER piece: starting there would
                # "join" nothing)
                src += self.pad_cells[id(pad)]
            dst = min(main, key=lambda q: min(math.dist((q["x"], q["y"]), (p["x"], p["y"])) for p in part))
            if not self.connect_neck(net, src, None, dst, width, None):
                left.append(part)
        self.sync()
        return left

    # ---- differential pairs -----------------------------------------------
    def _pair_free(self, nids, W):
        """Cells where the centre line of the pair fits: a band W wide clear
        of every foreign copper (the two nets of the pair are not obstacles)."""
        st = self.grid.step
        free = []
        for l in range(self.L):
            o = self.grid.owner[l]
            foreign = (o != EMPTY)
            for nid in nids:
                foreign &= (o != nid)
            # tracks and vias the pair already has are obstacles too (the band
            # holds BOTH tracks: the positive one must not land on negative
            # copper); only the pads of the pair are not
            foreign |= np.isin(o, list(nids)) & (o != self.base_owner[l])
            d = distance_transform_edt(~foreign) * st
            ok = d >= W / 2 + self.clear + st * 0.25
            if self.role[l] != "signal" or self.use[l] in ("power", "zone"):
                ok[:] = False                    # pairs are signals: never on planes or power layers
            if self.pair_layers is not None and l not in self.pair_layers:
                ok[:] = False                    # sized for a target impedance on other layers
            free.append(ok)
        return free

    @staticmethod
    def _offset(pts, d):
        """The polyline moved sideways by d (left of the direction of travel
        for d > 0), corners joined by intersecting the moved segments."""
        def unit(a, b):
            L = math.dist(a, b)
            return ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
        dirs = [unit(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
        nrm = [(-uy, ux) for ux, uy in dirs]          # left normal (y grows downwards on a board: still consistent)
        out = [(pts[0][0] + nrm[0][0] * d, pts[0][1] + nrm[0][1] * d)]
        for i in range(1, len(pts) - 1):
            n1, n2 = nrm[i - 1], nrm[i]
            m = (n1[0] + n2[0], n1[1] + n2[1])
            k = d / (1 + n1[0] * n2[0] + n1[1] * n2[1])   # miter length for the bisector
            out.append((pts[i][0] + m[0] * k, pts[i][1] + m[1] * k))
        out.append((pts[-1][0] + nrm[-1][0] * d, pts[-1][1] + nrm[-1][1] * d))
        return out

    def _pair_stations(self, pos, neg):
        """Where the pair stops: each pad of 'pos' with the nearest free pad of
        'neg' (at most 3 mm away), e.g. USB connector pins A6/A7, the two
        series resistors, the two ESD capacitors. Pads without a partner are
        left out (joined later as ordinary connections). The stations are put
        in the order that makes the path through them shortest."""
        pp, pn = list(self.net_pads.get(pos, [])), list(self.net_pads.get(neg, []))
        pairs = sorted(((math.dist((a["x"], a["y"]), (b["x"], b["y"])), i, j)
                        for i, a in enumerate(pp) for j, b in enumerate(pn)))
        used_p, used_n, st = set(), set(), []
        for d, i, j in pairs:
            if d <= 3.0 and i not in used_p and j not in used_n:
                used_p.add(i)
                used_n.add(j)
                st.append((pp[i], pn[j]))
        if len(st) < 2:
            return st
        mid = [((a["x"] + b["x"]) / 2, (a["y"] + b["y"]) / 2) for a, b in st]
        best = None
        if len(st) <= 7:                               # few stations: try every order
            for order in itertools.permutations(range(len(st))):
                if order[0] > order[-1]:
                    continue                           # the same path backwards
                L = sum(math.dist(mid[order[k]], mid[order[k + 1]]) for k in range(len(order) - 1))
                if best is None or L < best[0]:
                    best = (L, order)
            order = best[1]
        else:                                          # many: nearest neighbour
            order, left = [0], set(range(1, len(st)))
            while left:
                k = min(left, key=lambda q: math.dist(mid[order[-1]], mid[q]))
                order.append(k)
                left.discard(k)
        return [st[k] for k in order]

    def _pair_segment(self, pos, neg, A, B, w, gap, free):
        """Coupled tracks between two stations A and B (each = positive pad,
        negative pad). Returns (coupled length, layer) or a text saying why not."""
        g = self.grid
        mid = [((A[0]["x"] + A[1]["x"]) / 2, (A[0]["y"] + A[1]["y"]) / 2),
               ((B[0]["x"] + B[1]["x"]) / 2, (B[0]["y"] + B[1]["y"]) / 2)]
        if math.dist(*mid) < 2.0:
            return "the two stops are too close to need coupling"
        half = (w + gap) / 2
        path = None
        for radius in (1.0, 1.8, 2.6):                # start / end areas, wider each time
            radius = min(radius, math.dist(*mid) / 3)

            def cells_near(pt):
                r0, c0 = g.cell(pt[0] - radius, pt[1] - radius)
                r1, c1 = g.cell(pt[0] + radius, pt[1] + radius)
                out = []
                for l in range(self.L):
                    for r in range(max(r0, 0), min(r1 + 1, g.ny)):
                        for c in range(max(c0, 0), min(c1 + 1, g.nx)):
                            if free[l][r, c] and math.dist(g.world(r, c), pt) <= radius:
                                out.append((l, r, c))
                return out
            src, goals = cells_near(mid[0]), set(cells_near(mid[1]))
            if not src or not goals:
                continue
            path = self.search(free, np.zeros((g.ny, g.nx), dtype=bool), src, goals,
                               self._layer_ok(src, goals, False), False,
                               self._overlap_pen(pos, self._keep_pen_for(pos)), None)
            if path:
                break
        # nothing on one layer: the pair may change layer TOGETHER, with two
        # vias side by side (a 'via pair') where a via pair has room
        pvia = None
        if os.environ.get("PAIR_FORCE_VIA"):
            path = None                          # debug: test the layer change of the pair
        if not path:
            pvia = self._pair_via_ok(pos, neg, w)
            if pvia is not None and pvia.any():
                for radius in (1.0, 1.8, 2.6):
                    radius = min(radius, math.dist(*mid) / 3)
                    # the same start / end areas as above, any layer
                    def near_all(pt, lays):
                        """Free cells around pt on the layers 'lays' (those of the
                        station's pads: the coupled part must start and end on
                        the layer where its pads are)."""
                        r0, c0 = g.cell(pt[0] - radius, pt[1] - radius)
                        r1, c1 = g.cell(pt[0] + radius, pt[1] + radius)
                        return [(l2, r, c) for l2 in lays
                                for r in range(max(r0, 0), min(r1 + 1, g.ny))
                                for c in range(max(c0, 0), min(c1 + 1, g.nx))
                                if free[l2][r, c] and math.dist(g.world(r, c), pt) <= radius]
                    la = set(self._pad_layers(A[0])) & set(self._pad_layers(A[1])) or set(range(self.L))
                    lb = set(self._pad_layers(B[0])) & set(self._pad_layers(B[1])) or set(range(self.L))
                    src, goals = near_all(mid[0], sorted(la)), set(near_all(mid[1], sorted(lb)))
                    if not src or not goals:
                        continue
                    path = self.search(free, pvia, src, goals, self._layer_ok(src, goals, True), True,
                                       self._overlap_pen(pos, self._keep_pen_for(pos)), None)
                    if path:
                        break
        if not path:
            return "no room for the two tracks side by side"
        # the centre line split into runs, one per layer (one run = no via)
        runs = []
        for lay, r, c in path:
            if not runs or runs[-1][0] != lay:
                runs.append((lay, []))
            runs[-1][1].append(g.world(r, c))
        runs = [(lay, self._tidy(pts)) for lay, pts in runs]
        if len(runs) > 1:
            res = self._pair_runs(pos, neg, A, B, w, gap, runs)
            if os.environ.get("PAIR_FORCE_VIA"):
                print(f"DEBUG pair {pos} runs {[(self.layers[l2], len(p2)) for l2, p2 in runs]} -> {res}")
            return res
        l = path[0][0]
        centre = runs[0][1]
        if len(centre) < 2 or math.dist(centre[0], centre[-1]) < 0.5:
            return "the two stops are too close to need coupling"

        # which side the positive track takes: the one whose start is nearer
        # to the positive pad (then the two short legs do not cross); at the
        # other end the same side must also be the nearer one
        L_, R_ = self._offset(centre, half), self._offset(centre, -half)
        dp = lambda pad, pt: math.dist((pad["x"], pad["y"]), pt)
        pos_left = dp(A[0], L_[0]) + dp(A[1], R_[0]) < dp(A[0], R_[0]) + dp(A[1], L_[0])
        end_left = dp(B[0], L_[-1]) + dp(B[1], R_[-1]) < dp(B[0], R_[-1]) + dp(B[1], L_[-1])
        if end_left != pos_left:
            return "polarity crossed between these stops (+ and - swap sides)"
        tracks = {pos: self._offset(centre, half if pos_left else -half),
                  neg: self._offset(centre, -half if pos_left else half)}
        snap = self._snapshot()
        for net in (pos, neg):
            segs = [(l, a, b) for a, b in zip(tracks[net], tracks[net][1:])]
            if not self._exact_ok(net, segs, [], w):
                self._restore(snap)
                return "the two tracks do not keep the clearance"
            new = {"tracks": [(l, a, b, w) for _, a, b in segs], "vias": []}
            self.items.setdefault(net, {"tracks": [], "vias": []})["tracks"] += new["tracks"]
            self._paint_items(net, new)
        # the four legs: each pad to the END of its track (not to any point
        # of the net: the coupled tracks must be the path, not a side branch)
        for net, pad_a, pad_b in ((pos, A[0], B[0]), (neg, A[1], B[1])):
            pts = tracks[net]
            for pad, seg in ((pad_a, (pts[0], pts[1])), (pad_b, (pts[-2], pts[-1]))):
                cells = self.grid.line_cells(*seg)
                end = seg[0] if pad is pad_a else seg[1]
                # the cells of the last 0.6 mm of the track, at the end facing the pad
                src = [(l, r, c) for r, c in cells if math.dist(self.grid.world(r, c), end) <= 0.6]
                if not src:
                    src = [(l, r, c) for r, c in cells[:3]]
                if inside_poly(end, self.polys[id(pad)]):
                    continue                       # the track already ends on the pad
                if not self.connect_neck(net, src, None, pad, w, None):
                    self._restore(snap)
                    return f"a pad could not be joined to its track ({pad['ref']}.{pad['num']})"
        self.sync()
        self.pair_centres.append((pos, neg, [(l, centre)], half, w))
        return sum(math.dist(a, b) for a, b in zip(centre, centre[1:])), l

    def _pair_via_ok(self, pos, neg, w):
        """Cells where the centre of a 'via pair' fits: two vias, one of each
        net, side by side at (via size + clearance) from each other. Kept
        simple and safe: room for a via all around the centre at half that
        distance plus a via radius. None if there is no room at all."""
        p = (self.via_size + self.clear) / 2 + 0.03
        try:
            _, ok_p = self._free_maps(self.net_id[pos], w, extra=p)
            _, ok_n = self._free_maps(self.net_id[neg], w, extra=p)
        except Exception:
            return None
        return ok_p & ok_n

    def _pair_runs(self, pos, neg, A, B, w, gap, runs):
        """The coupled part when it changes layer: each run (one layer) becomes
        two tracks side by side; at every change of layer the two nets get a
        via each, side by side across the direction of travel (the same side
        as their track, so the polarity never swaps), joined to the tracks
        with short 45-degree pieces. Everything is checked exactly; on any
        clash the pair goes back as it was. Returns (coupled length, first
        layer) or a text saying why not."""
        half = (w + gap) / 2
        p = (self.via_size + self.clear) / 2 + 0.03  # half the distance between the two vias (a hair more
        #                                              than the clearance: the rounding must not make them clash)
        dp = lambda pad, pt: math.dist((pad["x"], pad["y"]), pt)
        first, last = runs[0][1], runs[-1][1]
        if len(first) < 2 or len(last) < 2:
            return "the two stops are too close to need coupling"
        L0, R0 = self._offset(first, half), self._offset(first, -half)
        L1, R1 = self._offset(last, half), self._offset(last, -half)
        pos_left = dp(A[0], L0[0]) + dp(A[1], R0[0]) < dp(A[0], R0[0]) + dp(A[1], L0[0])
        end_left = dp(B[0], L1[-1]) + dp(B[1], R1[-1]) < dp(B[0], R1[-1]) + dp(B[1], L1[-1])
        if end_left != pos_left:
            return "polarity crossed between these stops (+ and - swap sides)"
        sgn = {pos: 1 if pos_left else -1, neg: -1 if pos_left else 1}
        segs = {pos: [], neg: []}
        vias = {pos: [], neg: []}
        prev_end = {pos: None, neg: None}           # where the last via of each net is
        D = p + self.via_size / 2 + self.clear     # the tracks stop this far before a via pair

        def trim(line, d, at_start):
            """The polyline shortened by d mm at its start or its end (kept
            at least 0.1 mm long)."""
            pts2 = list(line) if not at_start else list(reversed(line))
            while len(pts2) > 1 and d > 0:
                a, b = pts2[-2], pts2[-1]
                L = math.dist(a, b)
                if L - d > 0.1:
                    t = (L - d) / L
                    pts2[-1] = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
                    d = 0
                elif len(pts2) > 2:
                    pts2.pop()
                    d -= L
                else:
                    break
            return pts2 if not at_start else list(reversed(pts2))

        for k, (lay, pts) in enumerate(runs):
            if len(pts) < 2:
                pts = [pts[0], pts[0]]
            for net in (pos, neg):
                line = self._offset(pts, sgn[net] * half) if math.dist(pts[0], pts[-1]) > 1e-6 else pts
                if k > 0:
                    line = trim(line, D, True)       # leave room for the via pair at the start
                if k < len(runs) - 1:
                    line = trim(line, D, False)      # and at the end
                if prev_end[net] is not None:
                    # from the via to the start of this run's track
                    for opt in self._octi(prev_end[net], line[0])[:1]:
                        segs[net] += [(lay, a, b) for a, b in zip(opt, opt[1:]) if math.dist(a, b) > 1e-6]
                segs[net] += [(lay, a, b) for a, b in zip(line, line[1:]) if math.dist(a, b) > 1e-6]
                if k < len(runs) - 1:
                    # a via at the end of the run, on this net's side
                    e = pts[-1]
                    # direction in (this run) and out (next run): the two vias
                    # stand across their average, so both tracks reach them
                    # from their own side also when the pair turns there
                    d0 = pts[-2] if len(pts) > 1 and math.dist(pts[-2], e) > 1e-6 else e
                    nxt = runs[k + 1][1]
                    d1 = nxt[1] if len(nxt) > 1 else e
                    ui = (e[0] - d0[0], e[1] - d0[1])
                    uo = (d1[0] - e[0], d1[1] - e[1])
                    li_, lo_ = math.hypot(*ui) or 1.0, math.hypot(*uo) or 1.0
                    ux, uy = ui[0] / li_ + uo[0] / lo_, ui[1] / li_ + uo[1] / lo_
                    Lu = math.hypot(ux, uy) or 1.0
                    nx_, ny_ = -uy / Lu, ux / Lu         # left normal of the average direction
                    v = (round(e[0] + nx_ * sgn[net] * p, 4), round(e[1] + ny_ * sgn[net] * p, 4))
                    for opt in self._octi(line[-1], v)[:1]:
                        segs[net] += [(lay, a, b) for a, b in zip(opt, opt[1:]) if math.dist(a, b) > 1e-6]
                    vias[net].append(v)
                    prev_end[net] = v
        snap = self._snapshot()
        for net in (pos, neg):
            if not self._exact_ok(net, segs[net], vias[net], w):
                if os.environ.get("PAIR_FORCE_VIA"):
                    bad = [sg for sg in segs[net] if not self._exact_ok(net, [sg], [], w)]
                    badv = [v for v in vias[net] if not self._exact_ok(net, [], [v], w)]
                    print("DEBUG clash", net, "segs", [(self.layers[b[0]], tuple(round(x, 2) for x in b[1]),
                                                       tuple(round(x, 2) for x in b[2])) for b in bad][:4],
                          "vias", badv, "all vias", vias[net])
                self._restore(snap)
                return "the two tracks do not keep the clearance (with a layer change)"
            new = {"tracks": [(l2, a, b, w) for l2, a, b in segs[net]], "vias": list(vias[net])}
            it = self.items.setdefault(net, {"tracks": [], "vias": []})
            it["tracks"] += new["tracks"]
            it["vias"] += new["vias"]
            self._paint_items(net, new)
        # the legs from the pads to the two ends of each track
        for net, pad_a, pad_b in ((pos, A[0], B[0]), (neg, A[1], B[1])):
            ss = segs[net]
            for pad, seg, end in ((pad_a, ss[0], ss[0][1]), (pad_b, ss[-1], ss[-1][2])):
                l2 = seg[0]
                cells = self.grid.line_cells(seg[1], seg[2])
                src = [(l2, r, c) for r, c in cells if math.dist(self.grid.world(r, c), end) <= 0.6] or \
                      [(l2, r, c) for r, c in cells[:3]]
                if inside_poly(end, self.polys[id(pad)]):
                    continue
                if not self.connect_neck(net, src, None, pad, w, None):
                    if os.environ.get("PAIR_FORCE_VIA"):
                        print("DEBUG leg", net, pad["ref"], pad["num"], (pad["x"], pad["y"]), pad["layers"],
                              "end", end, self.layers[l2], "runs", [(self.layers[a], b) for a, b in runs])
                    self._restore(snap)
                    return f"a pad could not be joined to its track ({pad['ref']}.{pad['num']})"
        self.sync()
        self.pair_centres.append((pos, neg, [(lay, pts) for lay, pts in runs], half, w))
        return sum(math.dist(a, b) for _, pts in runs for a, b in zip(pts, pts[1:])), runs[0][0]

    def route_pair(self, pos, neg, w, gap):
        """Route a pair, first on the layer of its finest SMD pads (a USB
        connector on F.Cu: the coupled part on F.Cu needs no via next to the
        fine-pitch pins, where there is no room for one), then, if that does not couple it or leaves the two tracks
        very different in length, on any layer allowed."""
        pads = self.net_pads.get(pos, []) + self.net_pads.get(neg, [])
        lays = {tuple(self._pad_layers(q)) for q in pads}
        first = None
        smd = [q for q in pads if len(self._pad_layers(q)) == 1]
        if smd:
            # the layer of the finest pads (a connector's pins): there a via
            # has no room, while near bigger parts (resistors) it has
            fine = min(smd, key=lambda q: min(q["w"], q["h"]))
            l0 = self._pad_layers(fine)[0]
            if self.pair_layers is None or l0 in self.pair_layers:
                first = l0
        if first is None:
            return self._route_pair(pos, neg, w, gap)

        def score(res):
            """Which result is better: coupled with a small length difference
            first, then any small difference, then coupled at all."""
            m = re.search(r"difference ([\d.]+) mm", res)
            d = float(m.group(1)) if m else 1e9
            c = re.match(r"coupled for ([\d.]+) mm", res)
            cl = float(c.group(1)) if c else 0.0
            return (d <= 3.0 and cl > 0, d <= 3.0, cl, -d)
        snap = self._snapshot()
        saved = self.pair_layers
        self.pair_layers = {first}
        try:
            res1 = self._route_pair(pos, neg, w, gap)
        finally:
            self.pair_layers = saved
        if score(res1)[0]:
            return res1                          # coupled and equal enough: done
        after1 = self._snapshot()
        self._restore(snap)
        res2 = self._route_pair(pos, neg, w, gap)
        if score(res2) >= score(res1):
            return res2
        self._restore(after1)                    # the first try was better after all
        return res1 + " (kept: the tracks are equally long, the coupled try was not)"

    def _route_pair(self, pos, neg, w, gap):
        """Route a differential pair as two coupled tracks.

        The pair goes through 'stations' (a pad of each net side by side: a
        connector's two pins, two series resistors...). Between consecutive
        stations the centre line of the pair is searched as one track
        2w+gap wide on one layer, then turned into two tracks of width w at
        distance 'gap' (edge to edge). The short legs from the pads to the
        tracks, and anything that could not be coupled, are routed as usual.
        If the nets cannot be completed, everything of the pair is taken
        back. Returns a text for the log."""
        st = self._pair_stations(pos, neg)
        if len(st) < 2:
            return "not coupled: no two places where the pads of the pair stand side by side"
        snap = self._snapshot()
        # first the pads of the same net that are very close (e.g. the A and
        # B pins of a USB-C connector): joined right there, so they do not
        # need a long leg of their own later
        self.short_hops(only={pos, neg})
        self._use_layers_for(pos)
        free = self._pair_free((self.net_id[pos], self.net_id[neg]), 2 * w + gap)
        coupled, notes, layers = 0.0, [], set()
        pp, pn = self.net_pads[pos], self.net_pads[neg]

        def variants(X):
            """The station X and the other ways to pick a + and a - pad around
            it (within 3 mm): on a USB-C connector D+ and D- appear twice,
            interleaved, and only one choice keeps the polarity straight."""
            m = ((X[0]["x"] + X[1]["x"]) / 2, (X[0]["y"] + X[1]["y"]) / 2)
            near = lambda q: math.dist((q["x"], q["y"]), m) <= 3.0
            return [X] + [(a, b) for a in pp if near(a) for b in pn if near(b) and (a, b) != X
                          and math.dist((a["x"], a["y"]), (b["x"], b["y"])) <= 3.0]
        for A, B in zip(st, st[1:]):
            res = None
            for A2 in variants(A):
                for B2 in variants(B):
                    res = self._pair_segment(pos, neg, A2, B2, w, gap, free)
                    if not (isinstance(res, str) and res.startswith("polarity")):
                        break
                if not (isinstance(res, str) and res.startswith("polarity")):
                    break
            name = f"{A[0]['ref']}-{B[0]['ref']}"
            if isinstance(res, str):
                notes.append(f"{name}: {res}")
            else:
                coupled += res[0]
                layers.add(self.layers[res[1]])
                free = self._pair_free((self.net_id[pos], self.net_id[neg]), 2 * w + gap)
        # the legs, and whatever was not coupled
        for net in (pos, neg):
            self.route_net(net)
            if self.net_open(net):
                self._restore(snap)
                return "not coupled: with the coupled part in place a pad could not be reached"
        Lp = sum(math.dist(a, b) for _, a, b, _ in self.items[pos]["tracks"])
        Ln = sum(math.dist(a, b) for _, a, b, _ in self.items[neg]["tracks"])
        head = (f"coupled for {coupled:.1f} mm on {', '.join(sorted(layers))}, width {w} gap {gap}"
                if coupled else "not coupled")
        return (f"{head}; lengths {Lp:.2f} / {Ln:.2f} mm (difference {abs(Lp - Ln):.2f} mm)"
                + ("; " + "; ".join(notes) if notes else ""))

    def short_hops(self, only=None):
        """Join the pad pairs that are very close to each other, for every net,
        before any long connection is routed.

        A pin 1.5 mm away from its resistor needs a tiny direct track; if a
        long track of another net is laid through that gap first, the pin is
        cut off for good. Routing all the short hops first (shortest first)
        fixes the obvious local wiring, and the long nets then flow around it.
        Only the edges of each net's minimum spanning tree are used, so no
        redundant connection is made. 'only' = set of nets to limit it to.
        Returns how many hops were routed."""
        limit = self.costs.get("short_hop_mm", 0.0)
        if limit <= 0:
            return 0
        edges = []
        for net, pads in self.net_pads.items():
            if is_ground(net) or is_unconnected(net) or len(pads) < 2 or (only and net not in only) \
                    or net in self.zone_nets:
                continue
            # minimum spanning tree over the pad centres (Prim's algorithm)
            inside, left = [pads[0]], list(pads[1:])
            while left:
                d, a, b = min(((math.hypot(u["x"] - v["x"], u["y"] - v["y"]), u, v)
                               for u in inside for v in left), key=lambda e: e[0])
                inside.append(b)
                left = [q for q in left if q is not b]
                if d <= limit:
                    edges.append((d, net, a, b))
        n = 0
        for d, net, a, b in sorted(edges, key=lambda e: e[0]):
            # pads that overlap are already joined by their own copper
            if inside_poly((b["x"], b["y"]), self.polys[id(a)]) or \
                    inside_poly((a["x"], a["y"]), self.polys[id(b)]):
                continue
            # already joined by existing copper or by an earlier hop
            g = self._hop_groups(net).get(id(a))
            if g and any(q is b for q in g[0]):
                continue
            # start from everything pad a is already joined to
            src = self.pad_cells[id(a)] + (g[1] if g else [])
            rule = self.rules.get(net, {})
            cov = self.connect_neck(net, src, a if not g else None, b,
                                    rule.get("width", self.def_w), rule.get("max_vias"))
            if cov:
                self.prehops.setdefault(net, []).append((a, b, cov))
                n += 1
        return n

    def _hop_groups(self, net):
        """Pads already joined by copper: {id(pad): (pads, cells)} where
        'pads' is the whole group the pad belongs to and 'cells' the grid
        cells of the tracks and vias joining them."""
        return {id(q): (ps, cells) for ps, cells in self._net_groups(net) for q in ps}

    # ---- rip-up transactions ----------------------------------------------
    def _snapshot(self):
        """Everything a rip-up attempt may change, to put it back if it fails."""
        return ({n: {"tracks": list(it["tracks"]), "vias": list(it["vias"])} for n, it in self.items.items()},
                {n: list(h) for n, h in self.prehops.items()},
                len(self.necks), len(self.soft_breaks), dict(self.fail_count))

    def _restore(self, snap):
        """Back to a snapshot: routed copper, short hops, notes; grid repainted."""
        items, hops, n_necks, n_soft, fails = snap
        self.items = {n: {"tracks": list(it["tracks"]), "vias": list(it["vias"])} for n, it in items.items()}
        self.prehops = {n: list(h) for n, h in hops.items()}
        del self.necks[n_necks:]
        del self.soft_breaks[n_soft:]
        self.fail_count = dict(fails)
        self._repaint()
        self.sync()

    def _rip_transaction(self, net, src_cells, src_pad, p, width, max_vias, depth):
        """Last resort for a connection that does not fit: take away the nets
        standing in its way, make the connection, then route those nets
        again, all of them, at once. The change is kept only if every one of
        them comes back at least as complete as it was; otherwise the board
        returns exactly to how it was. A rip-up can therefore never leave
        another net worse off. Returns the covered cells, or None."""
        ru = self.opts["rip_up"]
        # self.effort grows with every pass over the open nets: the later
        # passes may move more nets at once and go one level deeper
        max_depth = min(ru.get("max_depth", 2) + self.effort, 3)
        max_nets = ru.get("max_nets_at_once", 4) + 2 * self.effort
        if not ru["enabled"] or depth >= max_depth or self.rip_tries >= ru["max_rip_ups"]:
            return None
        victims = self.blockers(net, src_cells, p, width, max_vias)
        if not victims or len(victims) > max_nets:
            # nothing movable in the way (pads, existing or protected copper),
            # or too many nets to move at once
            self.rip_skipped.append((net, f"{p['ref']}.{p['num']}", len(victims)))
            return None
        snap = self._snapshot()
        before = {v: self.fail_count.get(v, 0) for v in victims}
        by_size = sorted(victims, key=lambda n: len(self.net_pads.get(n, [])))
        # The order in which the moved nets are put back matters: smallest
        # first is the usual winner; on later passes the opposite is tried too.
        orders = [by_size] + ([by_size[::-1]] if self.effort and len(by_size) > 1 else [])
        for order in orders:
            self.rip_tries += 1
            self.rip(victims)
            cov = self.connect_neck(net, src_cells, src_pad, p, width, max_vias)
            ok = cov is not None
            if ok:
                self._busy.append(net)             # nobody may rip the net we are working for
                try:
                    for v in order:
                        st = self.route_net(v, None, depth + 1)[0]
                        if st != "ok" and self.fail_count.get(v, 0) > before[v]:
                            ok = False
                            break
                finally:
                    self._busy.pop()
            if ok:
                self.rip_done.append((net, sorted(victims)))
                return cov
            self._restore(snap)                    # exactly as it was, then maybe another order
        return None

    def _last_resort(self, net, src_cells, src_pad, p, width, max_vias):
        """A connection that fits neither as it is nor after moving other
        nets: allow the narrowest track the user accepts (option
        last_resort.min_track_mm) within a short distance of the two pads,
        the normal width everywhere else. Reported, so it can be reviewed."""
        lr = self.opts.get("last_resort", {})
        wmin = lr.get("min_track_mm", 0)
        if not lr.get("enabled", True) or wmin <= 0 or wmin >= min(width, self.def_w) - 1e-9:
            return None
        rad = lr.get("radius_mm", 2.0)
        zones = [(q["x"], q["y"], rad) for q in ([p] + ([src_pad] if src_pad else []))]
        self._neck = (wmin, zones)
        try:
            cov = self.connect(net, src_cells, p, width, max_vias)
        finally:
            self._neck = None
        if cov:
            self.necks.append((net, wmin, f"LAST RESORT near {p['ref']}.{p['num']}"))
        return cov

    def route_net(self, net, order=None, depth=0):
        """Chain 'order' first (decoupling), then the remaining pads join the
        copper already routed, nearest first. Overlapping same-net pads are
        connected by their own copper."""
        pads = self.net_pads.get(net, [])
        if len(pads) < 2:
            return "skip", 0, 0, set()
        rule = self.rules.get(net, {})
        width = rule.get("width", self.def_w)
        max_vias = rule.get("max_vias")
        if net in self.critical and max_vias is not None and rule.get("max_vias_soft"):
            # A critical net must be SHORT. An interpreted "no vias" limit
            # (e.g. "keep parasitic capacitance low") would force a long
            # detour, and a long track adds far more capacitance than a via.
            # Explicit datasheet limits (max_vias_soft False) still hold.
            max_vias = None
            if net not in self.crit_relaxed:
                self.crit_relaxed.append(net)
        vias_before = len(self.items.get(net, {}).get("vias", []))
        failed, wanted = 0, set()
        tree, done = [], []

        def try_connect(src_cells, src_pad, p):
            nonlocal failed
            if self.stop_requested():              # stop asked: start nothing new
                failed += 1
                return None
            cov = self.connect_neck(net, src_cells, src_pad, p, width, max_vias)
            if cov is None:
                cov = self._rip_transaction(net, src_cells, src_pad, p, width, max_vias, depth)
            if cov is None:
                cov = self._last_resort(net, src_cells, src_pad, p, width, max_vias)
            if cov is None and max_vias is not None and rule.get("max_vias_soft"):
                # warning-level via limit (interpreted value): try without it
                cov = self.connect_neck(net, src_cells, src_pad, p, width, None)
                if cov is not None:
                    self.soft_breaks.append((net, max_vias))
            if cov is None:
                failed += 1
            return cov

        groups = self._hop_groups(net)     # pads already joined by the short hops

        def absorb(p):
            """Everything a short hop already joined to pad p becomes part of
            the routed tree: those pads need no second connection."""
            nonlocal todo
            g = groups.get(id(p))
            if not g:
                return
            tree.extend(g[1])
            for q in g[0]:
                if all(q is not d for d in done):
                    done.append(q)
                    tree.extend(self.pad_cells[id(q)])
            todo = [q for q in todo if all(q is not d for d in g[0])]

        todo = []
        if order:
            for a, b in zip(order, order[1:]):
                ga = groups.get(id(a))
                if ga and any(q is b for q in ga[0]):
                    continue                           # already joined by a short hop
                cov = try_connect(self.pad_cells[id(a)], a, b)
                if cov:
                    tree += cov
            tree += self.pad_cells[id(order[0])]
            done = list(order)
            todo = [p for p in pads if all(p is not o for o in order)]
            for o in order:
                absorb(o)
        else:
            # start from the pad whose piece of copper is the biggest (e.g. the
            # long coupled part of a pair): the other pads then join it where
            # it is nearest, instead of a second long track from a lone pad
            first = max(pads, key=lambda q: len(groups.get(id(q), ((), []))[1]))
            tree = list(self.pad_cells[id(first)])
            done = [first]
            todo = [q for q in pads if q is not first]
            absorb(first)
        while todo:
            ov = [p for p in todo if any(o is not p and inside_poly((p["x"], p["y"]), self.polys[id(o)])
                                         for o in done)]
            for p in ov:
                todo.remove(p)
                done.append(p)
                tree += self.pad_cells[id(p)]
            if not todo:
                break
            tx = [self.grid.world(r, c) for _, r, c in tree[:: max(1, len(tree) // 60)]]
            todo.sort(key=lambda p: min(math.hypot(p["x"] - x, p["y"] - y) for x, y in tx))
            p = todo.pop(0)
            cov = try_connect(tree, None, p)
            if cov:
                tree += cov
                done.append(p)
                absorb(p)
        nv = len(self.items.get(net, {}).get("vias", [])) - vias_before
        failed = self.net_open(net)                # measured on the copper, not counted
        self.fail_count[net] = failed              # how incomplete the net is now
        return ("ok" if not failed else f"{failed} failed"), width, nv, wanted

    # ---- plan -----------------------------------------------------------
    def plan(self):
        """Critical nets first (protected from rip-up), then the rest."""
        nets = {n: ps for n, ps in self.net_pads.items()
                if not is_ground(n) and not is_unconnected(n) and len(ps) >= 2 and n not in self.zone_nets}
        plan = []
        rf = []
        mods = self.components or ([(self.module, {"constraints": []})] if self.module else [])
        # Every other IC (5 pads or more) gets the generic treatment too: its
        # supply pins are connected to their decoupling capacitors BEFORE the
        # signals, so a signal can never fence a supply pin in.
        listed = {fp.ref for fp, _ in mods}
        mods = list(mods) + [(f, {"constraints": [], "_generic": True})
                             for r, f in self.fps.items()
                             if r not in listed and len(f.pads) >= 5 and re.match(r"(U|IC)\d", r)]
        for fp, data in mods:
            cons = data.get("constraints", [])
            # (a) RF chain from the component's RF_IN pin
            rf_pad = next((p for p in fp.pads if "RF_IN" in p["net"].upper()), None)
            if rf_pad:
                chain, _ = rf_chain(self.fps, fp, rf_pad["net"])
                for n in chain:
                    if n in nets and n not in rf:
                        rf.append(n)
                        plan.append((n, None, f"RF {fp.ref}"))
            # (b) decoupling chains: pins named by 'decoupling' constraints;
            #     without constraints, every supply-looking pin (fallback)
            dec = [c for c in cons if c.get("category") == "decoupling"]
            pins = [p for c in dec for p in self.constraint_pads(fp, c)] if dec else list(fp.pads)
            for p in pins:
                n = p["net"]
                if n not in nets or n in rf or any(x[0] == n for x in plan):
                    continue
                if data.get("_generic") and not is_supply(n):
                    continue                   # generic ICs: supply nets only
                caps, tvs = [], []
                for ref, f in self.fps.items():
                    q = next((x for x in f.pads if x["net"] == n), None)
                    if not q or not any(is_ground(x["net"]) for x in f.pads) or is_dnp(f):
                        continue
                    if ref.startswith("C") and parse_value(f.value) and \
                            math.hypot(q["x"] - p["x"], q["y"] - p["y"]) <= 15:
                        caps.append((parse_value(f.value), q))
                    elif ref.startswith("D"):
                        tvs.append(q)
                if caps:
                    plan.append((n, [p] + [q for _, q in sorted(caps, key=lambda x: x[0])] + tvs[:1],
                                 f"decoupling {fp.ref}"))
            # (c) every other net named by a routing_rule constraint: early
            for c in cons:
                if c.get("phase") != "routing_rule":
                    continue
                for p in self.constraint_pads(fp, c):
                    n = p["net"]
                    if n in nets and not any(x[0] == n for x in plan):
                        plan.append((n, None, f"datasheet {fp.ref}"))
        # only RF and decoupling chains are untouchable; other datasheet nets
        # go early but may be ripped up and rerouted if they block something
        self.protected = {x[0] for x in plan if x[2].startswith(("RF", "decoupling"))}
        self.rf_nets = {x[0] for x in plan if x[2].startswith("RF")}
        done = {x[0] for x in plan}              # every net appears once in the plan
        rest = [n for n in nets if n not in done]

        def size(n):
            xs = [p["x"] for p in nets[n]]
            ys = [p["y"] for p in nets[n]]
            return (max(xs) - min(xs)) + (max(ys) - min(ys))
        limited = sorted([n for n in rest if "max_vias" in self.rules.get(n, {})], key=size)
        plan += [(n, None, "via limit") for n in limited]
        plan += [(n, None, "normal") for n in sorted([n for n in rest if n not in limited], key=size)]
        if self.opts.get("priority", "signal_first") == "signal_first":
            # Signals own the board: they take the short, direct paths and the
            # supply nets go around them afterwards. The datasheet signal
            # nets become the untouchable ones; supply nets may be ripped up.
            def rank(entry):
                n, _, kind = entry
                if kind.startswith("RF"):
                    return 0
                if kind.startswith("datasheet") and not is_supply(n):
                    return 1
                if kind.startswith("decoupling") or is_supply(n):
                    return 4                       # supply: after every signal
                return 2 if kind == "via limit" else 3
            plan.sort(key=rank)                    # stable: keeps the order inside each group
            self.protected = {x[0] for x in plan if rank(x) <= 1}
        # nets chosen as critical by the user: before everything, never moved
        order = {n: i for i, n in enumerate(self.critical_order)}
        crit_part = sorted((x for x in plan if x[0] in self.critical), key=lambda x: order.get(x[0], 10 ** 6))
        plan = [(n, o, "critical") for n, o, k in crit_part] + \
               [x for x in plan if x[0] not in self.critical]
        self.protected |= {x[0] for x in plan if x[0] in self.critical}
        return plan

    # ---- ground guard along RF tracks (from 'ground' constraints) ----------
    def guard_stitch(self):
        """GND vias on both sides of the RF tracks, at the pitch the datasheet
        constraint gives (max_stitching_via_pitch_mm), default 3 mm."""
        gnd = self.opts["gnd_net"]
        if gnd not in self.net_id:
            return 0
        placed = 0
        for fp, data in self.components:
            for c in data.get("constraints", []):
                txt = (c.get("description", "") + " " + " ".join(c.get("nets_pins", []))).lower()
                if c.get("category") != "ground" or "rf" not in re.findall(r"[a-z_]+", txt):
                    continue
                pitch = (c.get("value") or {}).get("max_stitching_via_pitch_mm", 3.0)
                rf_pad = next((p for p in fp.pads if "RF_IN" in p["net"].upper()), None)
                if not rf_pad:
                    continue
                chain, _ = rf_chain(self.fps, fp, rf_pad["net"])
                for net in chain:
                    for l, a, b, w in self.items.get(net, {}).get("tracks", []):
                        L = math.dist(a, b)
                        if L < 1e-6:
                            continue
                        ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
                        off = w / 2 + self.clear + self.via_size / 2 + 0.05
                        k = pitch / 2
                        while k < L:
                            for side in (1, -1):
                                x = round(a[0] + ux * k - uy * off * side, 4)
                                y = round(a[1] + uy * k + ux * off * side, 4)
                                r, cc = self.grid.cell(x, y)
                                if not (0 <= r < self.grid.ny and 0 <= cc < self.grid.nx):
                                    continue
                                if self.pad_dist[r, cc] < self.via_size / 2 + self.clear:
                                    continue
                                if self._exact_ok(gnd, [], [(x, y)], 0) and \
                                        all(self.grid.owner[ll, r, cc] in (EMPTY, self.net_id[gnd])
                                            for ll in range(self.L)):
                                    g = self.items.setdefault(gnd, {"tracks": [], "vias": []})
                                    g["vias"].append((x, y))
                                    self._paint_items(gnd, {"tracks": [], "vias": [(x, y)]})
                                    placed += 1
                            k += pitch
        return placed

    # ---- stitching vias ---------------------------------------------------
    def stitch(self):
        """A GND via close to every signal via (return current path)."""
        gnd = self.opts["gnd_net"]
        if gnd not in self.net_id:
            return 0
        gid = self.net_id[gnd]
        free, via_ok = self._free_maps(gid, self.via_size)
        placed = []
        for net, it in list(self.items.items()):
            if net == gnd:
                continue
            for vx, vy in it["vias"]:
                # already served by a GND via close enough? then nothing to add
                if any(math.dist((vx, vy), g) <= self.opts.get("stitch_max_mm", 2.0)
                       for g in self._own_copper(gnd)[1]):
                    continue
                r0, c0 = self.grid.cell(vx, vy)
                best = None
                for rad in range(int(0.8 / self.grid.step), int(2.0 / self.grid.step) + 1):
                    for dr in range(-rad, rad + 1):
                        for dc in (-rad, rad) if abs(dr) != rad else range(-rad, rad + 1):
                            r, c = r0 + dr, c0 + dc
                            if 0 <= r < self.grid.ny and 0 <= c < self.grid.nx and via_ok[r, c] \
                                    and self._exact_ok(gnd, [], [self.grid.world(r, c)], 0):
                                best = (r, c)
                                break
                        if best:
                            break
                    if best:
                        break
                if best:
                    x, y = self.grid.world(*best)
                    if self._exact_ok(gnd, [], [(x, y)], 0):
                        g = self.items.setdefault(gnd, {"tracks": [], "vias": []})
                        g["vias"].append((x, y))
                        self._paint_items(gnd, {"tracks": [], "vias": [(x, y)]})
                        free, via_ok = self._free_maps(gid, self.via_size)
                        placed.append((x, y))
        return len(placed)


def rf_report(router, board, opts):
    """For every RF net: total length of track narrower than the rule width
    (neck-downs at small pads). A narrow piece longer than a fraction of the
    wavelength (default lambda/20) is no longer negligible: reported as a
    WARNING with the estimated impedance and mismatch loss.
    The frequency comes from the datasheet constraints (largest *frequency_mhz*
    value, e.g. the GNSS antenna band), or from the option rf_frequency_mhz."""
    try:
        from generate_rules import read_stackup, cpwg_z0
    except ImportError:
        return
    freq = opts.get("rf_frequency_mhz")
    for fp, data in router.components:
        for c in data.get("constraints", []):
            for k, v in (c.get("value") or {}).items():
                if "frequency_mhz" in k and isinstance(v, (int, float)):
                    freq = max(freq or 0, v)
    if not freq or not router.rf_nets:
        return
    h, er, _ = read_stackup(board)
    gap = opts.get("rf_ground_gap_mm", 0.15)
    frac = opts.get("rf_neck_max_fraction", 0.05)
    for net in sorted(router.rf_nets):
        W = router.rules.get(net, {}).get("width")
        if not W:
            continue
        narrow = [(math.dist(a, b), w) for l, a, b, w in router.items.get(net, {}).get("tracks", [])
                  if w < W - 1e-6]
        if not narrow:
            continue
        L = sum(x for x, _ in narrow)
        wn = min(w for _, w in narrow)
        z_n, e_n = cpwg_z0(wn, gap, h, er)
        lam = 299792.458 / freq / math.sqrt(cpwg_z0(W, gap, h, er)[1])   # mm
        # short narrow piece = series inductance; mismatch loss vs 50 ohm
        X = 2 * math.pi * freq * 1e6 * z_n * (L * 1e-3) / (299792458 / math.sqrt(e_n))
        G = X / math.hypot(100.0, X)
        loss = -10 * math.log10(1 - G * G)
        tag = "WARNING" if L > frac * lam else "RF ok  "
        print(f"{tag} {net.split('/')[-1]}: {L:.1f} mm narrower than {W} mm (min {wn} mm, "
              f"~{z_n:.0f} ohm); limit {frac * lam:.1f} mm = lambda/{1 / frac:.0f} at {freq:.0f} MHz; "
              f"mismatch ~{loss:.3f} dB")


# ===========================================================================
# 5. Writing the routed copy
# ===========================================================================

def parallel_report(router):
    """Check of the 'output not parallel to the inputs' constraints on the
    final copper: every stretch where a track of an output net runs
    parallel (within 6 degrees) to a track of an input net of the same part,
    closer than the limit edge to edge, on the same or a facing layer,
    outside the excluded area around the parts. Returns [(text)]."""
    out = []
    g = router.grid
    for ref, cid, outs, ins, excl, dist in getattr(router, "iso_groups", []):
        found = 0
        for n1 in outs:
            for l1, a1, b1, w1 in router.items.get(n1, {}).get("tracks", []):
                d1 = (b1[0] - a1[0], b1[1] - a1[1])
                L1 = math.hypot(*d1)
                if L1 < 1e-6:
                    continue
                u = (d1[0] / L1, d1[1] / L1)
                for n2 in ins:
                    for l2, a2, b2, w2 in router.items.get(n2, {}).get("tracks", []):
                        if abs(l1 - l2) > 1:
                            continue
                        d2 = (b2[0] - a2[0], b2[1] - a2[1])
                        L2 = math.hypot(*d2)
                        if L2 < 1e-6 or abs(u[0] * d2[1] / L2 - u[1] * d2[0] / L2) > 0.1:
                            continue             # not parallel
                        # stretch where they run side by side (projection on track 1)
                        t1 = (a2[0] - a1[0]) * u[0] + (a2[1] - a1[1]) * u[1]
                        t2 = (b2[0] - a1[0]) * u[0] + (b2[1] - a1[1]) * u[1]
                        lo, hi = max(0.0, min(t1, t2)), min(L1, max(t1, t2))
                        if hi - lo < 0.05:
                            continue
                        side = abs((a2[0] - a1[0]) * u[1] - (a2[1] - a1[1]) * u[0])
                        gap = side - w1 / 2 - w2 / 2 if l1 == l2 else max(0.0, side - w1 / 2 - w2 / 2)
                        if gap >= dist:
                            continue
                        mx, my = a1[0] + u[0] * (lo + hi) / 2, a1[1] + u[1] * (lo + hi) / 2
                        r, c = g.cell(mx, my)
                        if 0 <= r < g.ny and 0 <= c < g.nx and excl[r, c]:
                            continue             # right at the part: by design
                        found += 1
                        out.append(f"PARALLEL {ref} ({cid}): {n1.split('/')[-1]} runs along "
                                   f"{n2.split('/')[-1]} for {hi - lo:.2f} mm, {gap:.2f} mm apart, "
                                   f"{router.layers[l1]}/{router.layers[l2]} at ({mx:.2f}, {my:.2f})")
        if not found:
            out.append(f"NOT-PARALLEL {ref} ({cid}): respected, no output track runs along an input track "
                       f"closer than {dist} mm")
    return out


def drop_doubled(router):
    """Remove a track segment lying entirely on another segment of the same
    net, layer and width or wider (it adds no copper and the DRC dislikes it).
    Returns how many were removed."""
    def on(pt, a, b):
        vx, vy = b[0] - a[0], b[1] - a[1]
        L2 = vx * vx + vy * vy
        t = 0.0 if L2 < 1e-12 else max(0.0, min(1.0, ((pt[0] - a[0]) * vx + (pt[1] - a[1]) * vy) / L2))
        return math.dist(pt, (a[0] + t * vx, a[1] + t * vy)) <= 1e-3
    n = 0
    for net, it in router.items.items():
        keep = []
        tr = sorted(it["tracks"], key=lambda t: -math.dist(t[1], t[2]))     # longest first
        for t in tr:
            if any(k[0] == t[0] and k[3] >= t[3] and on(t[1], k[1], k[2]) and on(t[2], k[1], k[2]) for k in keep):
                n += 1
                continue
            keep.append(t)
        it["tracks"] = keep
    return n


def merge_overlaps(router):
    """Two segments of the same net, layer and width on the same line that
    OVERLAP (share a stretch, not just an end) become one segment covering
    both (KiCad's DRC and our check dislike overlapping copper). Segments
    that only touch end to end are left as they are. The end points kept
    are always original ones (no rounding). Returns merges done."""
    n = 0
    for net, it in router.items.items():
        groups = {}
        for l, a, b, w in it["tracks"]:
            dx, dy = b[0] - a[0], b[1] - a[1]
            L = math.hypot(dx, dy)
            if L < 1e-6:
                continue                         # a zero-length piece adds nothing
            ux, uy = dx / L, dy / L
            if ux < -1e-9 or (abs(ux) < 1e-9 and uy < 0):
                ux, uy = -ux, -uy                # one direction per line
            off = round(-uy * a[0] + ux * a[1], 3)          # where the line is
            key = (l, w, round(ux, 4), round(uy, 4), off)
            pa, pb = a[0] * ux + a[1] * uy, b[0] * ux + b[1] * uy
            lo, hi = ((pa, a), (pb, b)) if pa <= pb else ((pb, b), (pa, a))
            groups.setdefault(key, []).append((lo, hi))
        out = []
        for (l, w, *_), segs in groups.items():
            segs.sort(key=lambda q: q[0][0])
            lo, hi = segs[0]
            for lo2, hi2 in segs[1:]:
                if lo2[0] < hi[0] - 1e-3:        # overlaps: one longer segment
                    if hi2[0] > hi[0]:
                        hi = hi2
                    n += 1
                else:
                    out.append((l, lo[1], hi[1], w))
                    lo, hi = lo2, hi2
            out.append((l, lo[1], hi[1], w))
        it["tracks"] = out
    return n


def set_solid_pads(text, pads):
    """Give the pads [(ref, number)] a solid connection to the zones:
    '(zone_connect 2)' inside their (pad ...) block in the board text."""
    if not pads:
        return text
    want = {}
    for ref, num in pads:
        want.setdefault(ref, set()).add(str(num))
    # walk the footprints with balanced parentheses
    pos = 0
    res = []
    while True:
        k = text.find("\n\t(footprint ", pos)
        if k < 0:
            res.append(text[pos:])
            break
        res.append(text[pos:k])
        depth, j = 0, k + 1
        while j < len(text):
            if text[j] == "(":
                depth += 1
            elif text[j] == ")":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        fp = text[k:j + 1]
        m_ref = re.search(r'\(property "Reference" "([^"]+)"', fp)
        if m_ref and m_ref.group(1) in want:
            nums = want[m_ref.group(1)]
            # each (pad "N" ...) block, again with balanced parentheses
            q, parts = 0, []
            while True:
                a = fp.find("(pad ", q)
                if a < 0:
                    parts.append(fp[q:])
                    break
                parts.append(fp[q:a])
                d, b = 0, a
                while b < len(fp):
                    if fp[b] == "(":
                        d += 1
                    elif fp[b] == ")":
                        d -= 1
                        if d == 0:
                            break
                    b += 1
                blk = fp[a:b + 1]
                m_n = re.match(r'\(pad "([^"]*)"', blk)
                if m_n and m_n.group(1) in nums:
                    blk = re.sub(r"\s*\(zone_connect \d\)", "", blk)
                    blk = blk[:-1].rstrip() + "\n\t\t\t(zone_connect 2)\n\t\t)"
                parts.append(blk)
                q = b + 1
            fp = "".join(parts)
        res.append(fp)
        pos = j + 1
    return "".join(res)


def write_board(src, dst, router, zone_layers, box, extra_zones=()):
    text = Path(src).read_text(encoding="utf-8").rstrip()
    text = set_solid_pads(text, getattr(router, "solid_pads", []))
    out = []
    for net, it in router.items.items():
        for l, (x1, y1), (x2, y2), w in it["tracks"]:
            out.append(f'\t(segment\n\t\t(start {x1:.4f} {y1:.4f})\n\t\t(end {x2:.4f} {y2:.4f})\n'
                       f'\t\t(width {w})\n\t\t(layer "{router.layers[l]}")\n\t\t(net "{net}")\n'
                       f'\t\t(uuid "{uuid.uuid4()}")\n\t)')
        for x, y in it["vias"]:
            out.append(f'\t(via\n\t\t(at {x:.4f} {y:.4f})\n\t\t(size {router.via_size})\n'
                       f'\t\t(drill {router.via_drill})\n\t\t(layers "{router.layers[0]}" "{router.layers[-1]}")\n'
                       f'\t\t(net "{net}")\n\t\t(uuid "{uuid.uuid4()}")\n\t)')
    zones = ([(router.opts["gnd_net"], list(zone_layers), "GND autorouter")] if zone_layers else []) + \
        [(n, [l], f"{n.split('/')[-1]} autorouter") for n, l in extra_zones]
    # a supply zone must win over a zone of another net the user already has
    # on that layer (KiCad fills the higher priority first)
    top = {}
    for z in re.findall(r"\n\t\(zone\b(.*?)\n\t\)", text, re.S):
        m_l = re.search(r"\(layers? ([^)]*)\)", z)
        m_p = re.search(r"\(priority (\d+)\)", z)
        for l in re.findall(r'"([^"]+)"', m_l.group(1)) if m_l else []:
            top[l] = max(top.get(l, 0), int(m_p.group(1)) if m_p else 0)
    for k, (ref, pin, (x1, y1, x2, y2), cid) in enumerate(getattr(router, "cutouts", [])):
        lays = " ".join(f'"{n}"' for n in router.layers)
        out.append(f'''\t(zone
\t\t(net 0)
\t\t(net_name "")
\t\t(layers {lays})
\t\t(uuid "{uuid.uuid4()}")
\t\t(name "plane cut-out {ref}.{pin} ({cid})")
\t\t(hatch edge 0.5)
\t\t(connect_pads
\t\t\t(clearance 0)
\t\t)
\t\t(min_thickness 0.25)
\t\t(filled_areas_thickness no)
\t\t(keepout
\t\t\t(tracks allowed)
\t\t\t(vias allowed)
\t\t\t(pads allowed)
\t\t\t(copperpour not_allowed)
\t\t\t(footprints allowed)
\t\t)
\t\t(fill
\t\t\t(thermal_gap 0.5)
\t\t\t(thermal_bridge_width 0.5)
\t\t)
\t\t(polygon
\t\t\t(pts
\t\t\t\t(xy {x1:.4f} {y1:.4f}) (xy {x2:.4f} {y1:.4f}) (xy {x2:.4f} {y2:.4f}) (xy {x1:.4f} {y2:.4f})
\t\t\t)
\t\t)
\t)''')
    for k, a in enumerate(a for a in getattr(router, "user_areas", []) if a["kind"] == "nopour"):
        lays = " ".join(f'"{n}"' for n in router.layers)
        pts = " ".join(f"(xy {x:.4f} {y:.4f})" for x, y in a["pts"])
        out.append(f'''\t(zone
\t\t(net 0)
\t\t(net_name "")
\t\t(layers {lays})
\t\t(uuid "{uuid.uuid4()}")
\t\t(name "no pour {k + 1} ({router.opts.get('user_areas_layer')})")
\t\t(hatch edge 0.5)
\t\t(connect_pads
\t\t\t(clearance 0)
\t\t)
\t\t(min_thickness 0.25)
\t\t(filled_areas_thickness no)
\t\t(keepout
\t\t\t(tracks allowed)
\t\t\t(vias allowed)
\t\t\t(pads allowed)
\t\t\t(copperpour not_allowed)
\t\t\t(footprints allowed)
\t\t)
\t\t(fill
\t\t\t(thermal_gap 0.5)
\t\t\t(thermal_bridge_width 0.5)
\t\t)
\t\t(polygon
\t\t\t(pts
\t\t\t\t{pts}
\t\t\t)
\t\t)
\t)''')
    for znet, zlays, zname in zones:
        prio = (max(top.get(l, 0) for l in zlays) + 1) if zname != "GND autorouter" else 0
        router.zone_prio[znet] = prio
        x1, y1, x2, y2 = box
        lays = " ".join(f'"{n}"' for n in zlays)
        out.append(f'''\t(zone
\t\t(net "{znet}")
\t\t(layers {lays})
\t\t(uuid "{uuid.uuid4()}")
\t\t(name "{zname}")
\t\t(priority {prio})
\t\t(hatch edge 0.5)
\t\t(connect_pads
\t\t\t(clearance {router.clear})
\t\t)
\t\t(min_thickness 0.25)
\t\t(filled_areas_thickness no)
\t\t(fill
\t\t\t(thermal_gap 0.3)
\t\t\t(thermal_bridge_width 0.3)
\t\t)
\t\t(polygon
\t\t\t(pts
\t\t\t\t(xy {x1} {y1}) (xy {x2} {y1}) (xy {x2} {y2}) (xy {x1} {y2})
\t\t\t)
\t\t)
\t)''')
    Path(dst).write_text(text[:-1].rstrip() + "\n" + "\n".join(out) + "\n)\n", encoding="utf-8")


# ===========================================================================
# 6. Main
# ===========================================================================

def main():
    ap = argparse.ArgumentParser(description="Datasheet-aware autorouter (prototype v2)")
    ap.add_argument("board")
    ap.add_argument("rules", nargs="?")
    ap.add_argument("--ref", default=None, help="reference of the main module (critical nets)")
    ap.add_argument("--project", default=None, metavar="FILE.kicad_pro",
                    help="KiCad project with the net classes (found automatically next to the board)")
    ap.add_argument("--constraints", action="append", default=[], metavar="REF=FILE.json",
                    help="datasheet constraints of a component, e.g. U2=cache/LC76G.json (repeatable)")
    ap.add_argument("--layer-use", action="append", default=[], metavar="LAYER=power|signal|any",
                    help="what a copper layer is for: power, signal, any, or ground (a plane: no tracks), "
                         "e.g. B.Cu=power (repeatable; saved in the options file)")
    ap.add_argument("--critical", action="append", default=[], metavar="NET",
                    help="net to make as short as possible: routed first, never moved, cheap layer change "
                         "(repeatable)")
    ap.add_argument("--zone", action="append", default=[], metavar="LAYER=NET",
                    help="make NET a copper zone on LAYER (pads joined with short tracks and vias; repeatable)")
    ap.add_argument("--current", action="append", default=[], metavar="NET=AMPS",
                    help="current of a supply net: its tracks are made wide enough (IPC-2221, 10 C rise; repeatable)")
    ap.add_argument("--pair", action="append", default=[], metavar="POS,NEG",
                    help="differential pair to route as two coupled tracks, e.g. USB_D+,USB_D- (repeatable)")
    ap.add_argument("--diff-pairs", action="store_true",
                    help="route as coupled pairs all the nets named like a pair (X+ / X-, X_P / X_N)")
    ap.add_argument("--user-areas", default=None, metavar="LAYER",
                    help="User layer (e.g. User.1) whose closed shapes guide the router: no text = no route, "
                         "text 'nopour' = no copper pour, text 'net NAME' = corridor of that net")
    ap.add_argument("--layer-cost", action="append", default=[], metavar="LAYER=X",
                    help="price of a layer for the router, 1 = normal (e.g. In2.Cu=3: only if really needed)")
    ap.add_argument("--stitch", type=float, default=0.0, metavar="MM",
                    help="stitching vias on a square grid of MM mm that tie the ground planes together "
                         "(0 = none)")
    ap.add_argument("--edge-fence", type=float, default=0.0, metavar="MM",
                    help="ground vias along the board edge, one every MM (0 = none)")
    ap.add_argument("--edge-inset", type=float, default=1.0, metavar="MM",
                    help="distance of the edge via fence from the edge (default 1 mm)")
    ap.add_argument("--return-vias", action="store_true",
                    help="a ground via next to every signal via (return current)")
    ap.add_argument("--thermal-vias", action="store_true",
                    help="vias inside the exposed pads of the ICs (heat and current to the plane)")
    ap.add_argument("--pair-gnd-vias", type=float, default=0.0, metavar="MM",
                    help="ground vias on both sides of the coupled pairs, one every MM (0 = none)")
    ap.add_argument("--no-pad-exit", action="store_true",
                    help="do not straighten the exits from narrow pads at the end")
    ap.add_argument("--xtalk-len", type=float, default=None, metavar="MM",
                    help="3W rule: signals side by side closer than 3 track widths for at least MM "
                         "are moved apart at the end (default 5, 0 = off)")
    ap.add_argument("--no-center", action="store_true",
                    help="do not move the tracks to the middle of their corridor at the end")
    ap.add_argument("--no-unbend", action="store_true",
                    help="do not remove the useless bends and staircases at the end")
    ap.add_argument("--no-smooth", action="store_true",
                    help="skip the final straightening of the tracks")
    ap.add_argument("--optimize", type=int, default=0, metavar="N",
                    help="after routing, route every net again up to N rounds, keep the better ones (0 = no)")
    ap.add_argument("--optimize-time", type=float, default=60.0, metavar="S",
                    help="time limit of the optimization in seconds (default 60)")
    ap.add_argument("--pair-impedance", type=float, default=0.0, metavar="OHM",
                    help="differential impedance of the pairs: width and gap from the board stack-up (0 = net class)")
    ap.add_argument("--only", action="append", default=[], metavar="NET",
                    help="route only these nets (repeatable); the others are left as they are")
    ap.add_argument("--no-datasheet-critical", action="store_true",
                    help="do not add the datasheet 'short' nets to the critical ones by itself "
                         "(the plugin passes them in the user's order with --critical)")
    ap.add_argument("--list-datasheet-critical", default=None, metavar="FILE",
                    help="only write the datasheet 'short' nets to FILE (JSON [[net, id], ...]) and stop")
    ap.add_argument("--critical-class", action="append", default=[], metavar="CLASS",
                    help="every net of this KiCad net class is critical (repeatable)")
    ap.add_argument("--priority", choices=["signal_first", "power_first"], default=None,
                    help="which nets get the best paths (saved in the options file)")
    ap.add_argument("--passes", type=int, default=None, help="how many passes over the open nets")
    ap.add_argument("--events", default=None, metavar="FILE",
                    help="append progress events (JSON lines) to this file, for a live preview")
    ap.add_argument("--stop-file", default=None, metavar="FILE",
                    help="the router stops cleanly as soon as this file exists")
    ap.add_argument("--copper-json", default=None, metavar="FILE",
                    help="also write the new tracks, vias and zones as JSON (used by the KiCad plugin)")
    args = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

    layers = board_copper_layers(args.board)
    project = read_project(find_project(args.board, args.project))
    if project is None:
        print("NOTE no KiCad project file (.kicad_pro) found next to the board: net classes, clearance and "
              "edge clearance are the router's own defaults, not yours")
    opts, opath = load_options(args.board, layers, project)
    for item in args.layer_use:                    # layer purposes given on the command line
        name, _, use = item.partition("=")
        if name not in opts["layers"] or use not in ("power", "signal", "any", "ground", "crossings"):
            sys.exit(f"--layer-use expects LAYER=power|signal|any|ground|crossings with a copper layer of this board, "
                     f"got: {item}")
        lay = opts["layers"][name]
        if use == "ground":                        # a ground plane: no tracks on it
            lay["role"], lay["use"] = "plane", "any"
        else:
            lay["role"] = "signal" if lay["role"] == "plane" else lay["role"]
            lay["use"] = use
    for item in args.zone:
        name, _, znet = item.partition("=")
        if name not in opts["layers"] or not znet:
            sys.exit(f"--zone expects LAYER=NET with a copper layer of this board, got: {item}")
        opts["layers"][name]["zone_net"] = znet
    if args.zone:
        for name, lay in opts["layers"].items():      # layers not named: no zone
            if name not in [z.partition("=")[0] for z in args.zone]:
                lay.pop("zone_net", None)
    if args.priority:
        opts["priority"] = args.priority
    if args.passes:
        opts["passes"] = max(1, args.passes)
    if args.xtalk_len is not None:
        opts["xtalk_len"] = max(0.0, args.xtalk_len)      # 3W rule threshold (0 = off)
    # areas drawn on a User layer, and the user's price of each layer (not
    # saved in the options file: they come with every run)
    opts["user_areas_layer"] = args.user_areas or None
    opts["layer_mult"] = {}
    for item in args.layer_cost:
        name, _, val = item.partition("=")
        try:
            opts["layer_mult"][name] = max(0.1, float(val))
        except ValueError:
            sys.exit(f"--layer-cost expects LAYER=NUMBER, got: {item}")
    if opts["layer_mult"]:
        print("Layer prices: " + ", ".join(f"{n} x{v:g}" for n, v in opts["layer_mult"].items()))
    if args.layer_use or args.priority or args.passes or args.zone:
        Path(opath).write_text(json.dumps(opts, indent=2), encoding="utf-8")
    print("Layers: " + ", ".join(f"{n} [{opts['layers'][n]['role']}, {opts['layers'][n]['direction']}]"
                                 for n in layers))
    comps = []
    for item in args.constraints:
        cref, _, path = item.partition("=")
        comps.append((cref, json.loads(Path(path).read_text(encoding="utf-8"))))
    rules = read_rules(args.rules)
    # what the generated .kicad_dru decided (it already contains the user's
    # choices, e.g. "keep my existing width"): never overridden below
    from_dru = {(n, k) for n, r in rules.items() for k in r}
    if project:
        # width of every net from its net class, unless a datasheet rule
        # (.kicad_dru) already decided it
        fps0 = load_board(args.board)[0]
        nets = {q["net"] for f in fps0.values() for q in f.pads if q["net"]}
        supplies = supply_nets(fps0)                   # by net name or by supply pin name
        # A project may define a power class without assigning nets to it
        # (the assignment then lives in the schematic, which we do not read).
        # In that case the nets with a supply name get that class.
        power = next((k for k in project["classes"] if re.match(r"(power|pwr|supply)", k, re.I)), None)
        unassigned = not project["assign"] and not project["patterns"]
        for n in nets:
            cls = power if (power and unassigned and n in supplies) else class_of(n, project)
            w = project["classes"].get(cls, {}).get("track_width", 0)
            if w > 0 and "width" not in rules.get(n, {}):
                rules.setdefault(n, {})["width"] = w
    router = Router(args.board, rules, args.ref, opts, comps)
    # each ground zone's own clearance and minimum width (the fill keeps that
    # far from the other copper: often 0.5 mm, more than the tracks' clearance)
    router.zone_clear, router.zone_min_w = {}, {}
    for _z in re.findall(r"\n\t\(zone\b(.*?)\n\t\)", Path(args.board).read_text(encoding="utf-8"), re.S):
        _mn = re.search(r'\((?:net_name|net) "([^"]+)"\)', _z)
        _mc = re.search(r"\(connect_pads[^()]*(?:\([^()]*\)[^()]*)*\(clearance ([\d.]+)\)", _z)
        _mw = re.search(r"\(min_thickness ([\d.]+)\)", _z)
        if _mn and "keepout" not in _z:
            if _mc:
                router.zone_clear[_mn.group(1)] = max(router.zone_clear.get(_mn.group(1), 0.0), float(_mc.group(1)))
            if _mw:
                router.zone_min_w[_mn.group(1)] = max(router.zone_min_w.get(_mn.group(1), 0.0), float(_mw.group(1)))
    # Datasheet constraints that name pins: 'via' (max_vias) and 'width'
    # (min_width_mm) become rules of the nets on those pins. Interpreted
    # values are soft limits (reported, not enforced as errors). A constraint
    # with a 'scope' covers only part of a net and is left to the planner.
    for fp, data in router.components:
        for c in data.get("constraints", []):
            val = c.get("value") or {}
            if c.get("phase") != "routing_rule" or "scope" in val:
                continue
            for pad in router.constraint_pads(fp, c):
                n = pad["net"]
                if not n or is_ground(n):
                    continue
                r = router.rules.setdefault(n, {})
                if c.get("category") == "via" and "max_vias" in val and (n, "max_vias") not in from_dru:
                    r["max_vias"] = min(r.get("max_vias", 99), int(val["max_vias"]))
                    r["max_vias_soft"] = c.get("origin") != "explicit"
                if c.get("category") == "width" and "min_width_mm" in val and (n, "width") not in from_dru:
                    r["width"] = max(r.get("width", 0), float(val["min_width_mm"]))
    # Datasheet "keep it short" constraints (category 'length' with no number,
    # e.g. ADA4817 'connect FB to -IN with a short, wide trace'): those nets
    # become critical (first, as short as possible). "wide" has no number in
    # the datasheet: it is INTERPRETED as the Signal class width, at least
    # 0.3 mm, and said so in the log.
    ds_short = []                 # (net, constraint id)
    sig_w = float((project or {}).get("classes", {}).get("Signal", {}).get("track_width", 0) or 0)
    wide_w = max(0.3, sig_w)
    for fp, data in router.components:
        for c in data.get("constraints", []):
            val = c.get("value") or {}
            if c.get("category") != "length" or any(k in val for k in ("max_mm", "max_length_mm", "length_mm")):
                continue
            desc = (c.get("description") or "").lower()
            if "short" not in desc:
                continue
            for pad in router.constraint_pads(fp, c):
                n = pad["net"]
                if not n or is_ground(n) or is_supply(n) or len(router.net_pads.get(n, [])) < 2:
                    continue
                if n not in [x[0] for x in ds_short]:
                    ds_short.append((n, c.get("id", "?")))
                if "wide" in desc:
                    r = router.rules.setdefault(n, {})
                    if r.get("width", router.def_w) < wide_w:
                        r["width"] = wide_w
                        print(f"INTERPRETED {n.split('/')[-1]}: '{c.get('id')}' asks for a wide trace "
                              f"(no number in the datasheet): {wide_w} mm used")
    router.datasheet_short = ds_short
    # 'output not parallel to the inputs' (category isolation): the output
    # net(s) and the input nets of each part keep apart. The datasheet gives
    # no distance: 1 mm between the edges is used (INTERPRETED); no parallel
    # stretch is allowed at all. Pads and the copper right around the part
    # and around the parts that join an output to an input (the feedback
    # resistor) are left out: there they meet by design.
    router.iso_groups = []
    ISO_DIST = 1.0
    for fp, data in router.components:
        for c in data.get("constraints", []):
            if c.get("category") != "isolation" or "parallel" not in (c.get("description") or "").lower():
                continue
            outs, ins = set(), set()
            for entry in c.get("nets_pins", []):
                kind = outs if "out" in entry.lower() else ins
                for pad in router.constraint_pads(fp, {"nets_pins": [entry]}):
                    if pad["net"] and not is_ground(pad["net"]) and not is_supply(pad["net"]):
                        kind.add(pad["net"])
            ins -= outs
            if not outs or not ins:
                continue
            # exclusion: around this part and around every part touching an output AND an input
            excl_parts = [fp]
            for f in router.fps.values():
                nets = {pd["net"] for pd in f.pads}
                if nets & outs and nets & ins:
                    excl_parts.append(f)
            g = router.grid
            excl = np.zeros((g.ny, g.nx), dtype=bool)

            def pad_box(pd, m=0.6):
                """Box around a pad plus m mm; a pad turned by 90/270 degrees
                has width and height swapped."""
                w, h = pd["w"], pd["h"]
                if int(round(pd.get("ang", 0) or 0)) % 180 == 90:
                    w, h = h, w
                return (pd["x"] - w / 2 - m, pd["y"] - h / 2 - m, pd["x"] + w / 2 + m, pd["y"] + h / 2 + m)

            def mark(box):
                """Set the exclusion on the grid cells of a box (x0, y0, x1, y1)."""
                r1, c1 = g.cell(box[0], box[1])
                r2, c2 = g.cell(box[2], box[3])
                excl[max(min(r1, r2), 0):max(r1, r2) + 1, max(min(c1, c2), 0):max(c1, c2) + 1] = True

            for f in excl_parts:
                for pd in f.pads:
                    mark(pad_box(pd))
            # the whole region between the part and each feedback part is where
            # output and input meet by design (feedback loop): no rule there.
            # Box = the feedback part's pads together with the part's own
            # output/input pads.
            own = [pd for pd in fp.pads if pd["net"] in outs | ins]
            for f in excl_parts[1:]:
                boxes = [pad_box(pd, 0.3) for pd in list(f.pads) + own]
                mark((min(b[0] for b in boxes), min(b[1] for b in boxes),
                      max(b[2] for b in boxes), max(b[3] for b in boxes)))
            ref = getattr(fp, "ref", "?")
            router.iso_groups.append((ref, c.get("id", "?"), outs, ins, excl, ISO_DIST))
            for n in outs:
                router.iso.setdefault(n, []).append((ins, excl, c.get("id"), ISO_DIST))
            for n in ins:
                router.iso.setdefault(n, []).append((outs, excl, c.get("id"), ISO_DIST))
            print(f"INTERPRETED {ref} ({c.get('id')}): output {', '.join(sorted(outs))} not parallel to inputs "
                  f"{', '.join(sorted(ins))}: no parallel stretch closer than {ISO_DIST} mm (edge to edge), "
                  f"same or facing layer; pads and the parts around excluded")
    if args.list_datasheet_critical:
        # list mode (used by the plugin window): the nets and the constraint
        # behind each one, then stop before any routing
        Path(args.list_datasheet_critical).write_text(json.dumps(ds_short), encoding="utf-8")
        print(f"{len(ds_short)} datasheet critical nets written to {args.list_datasheet_critical}")
        sys.exit(0)
    # holes in the planes under the sensitive pins: computed now, so that no
    # via down to a plane or a supply zone is ever placed there
    router.cutouts = router.plane_cutouts()
    router.cutout_holes = None
    for ref, pin, (x1, y1, x2, y2), cid in router.cutouts:
        print(f"PLANE CUT-OUT under {ref}.{pin} ({cid}): {x1:.2f},{y1:.2f} - {x2:.2f},{y2:.2f}")
    if router.cutouts:
        h = router.plane_mask([[(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
                               for _, _, (x1, y1, x2, y2), _ in router.cutouts], margin=0.0)
        router.cutout_holes = distance_transform_edt(~h) * router.grid.step < 0.4     # plus a margin
        for znet in router.zone_nets:
            router.plane_cover[znet] = ~router.cutout_holes
    # Supply zones: where the zone may go. If the user has drawn a zone of
    # that net on that layer (even empty), its OUTLINE is used and no new
    # zone is written; otherwise the whole board. Rule areas that forbid the
    # copper pour on that layer are taken out in both cases.
    from check_placement import read_zone_outlines as _rzo
    _outl = _rzo(args.board)
    _brd = Path(args.board).read_text(encoding="utf-8")
    no_pour = []                                 # (layers, polygons) of rule areas without copper pour
    for z in re.findall(r"\n\t\(zone\b(.*?)\n\t\)", _brd, re.S):
        if "(copperpour not_allowed)" not in z:
            continue
        m_l = re.search(r"\(layers? ([^)]*)\)", z)
        lays = set(re.findall(r'"([^"]+)"', m_l.group(1))) if m_l else set()
        if "*.Cu" in lays or "F&B.Cu" in lays:
            lays |= set(router.layers)
        pts = [(float(a), float(b)) for a, b in re.findall(r"\(xy ([-\d.]+) ([-\d.]+)\)",
                                                          z.split("(polygon", 1)[-1].split("(filled_polygon")[0])]
        if len(pts) >= 3:
            no_pour.append((lays, pts))
    router.zone_user = {}                        # net -> True when the user drew its zone
    for znet, lz in router.zone_nets.items():
        lname = router.layers[lz]
        polys = [pp for zn, zl, ps in _outl if zn == znet and lname in zl for pp in ps]
        if polys:
            router.zone_user[znet] = True
            cov = router.plane_mask(polys, margin=0.5)
            print(f"ZONE {znet.split('/')[-1]}: your zone outline on {lname} is used (no new zone written)")
        else:
            cov = np.ones((router.grid.ny, router.grid.nx), dtype=bool)
        cut = [pts for lays, pts in no_pour if lname in lays]
        if cut:
            cov &= ~router.plane_mask(cut, margin=0.0)
            print(f"ZONE {znet.split('/')[-1]}: {len(cut)} rule area(s) without copper pour kept free on {lname}")
        if router.cutout_holes is not None:
            cov &= ~router.cutout_holes
        if router.nopour_mask is not None:
            cov &= ~router.nopour_mask           # no-pour areas of the User layer
        router.plane_cover[znet] = cov
        if polys:
            # outside the user's outline the layer goes back to its own use:
            # the other nets may route there
            router.use[lz] = router.use_orig[lz] if router.use_orig[lz] != "zone" else "power"
            router.zone_pen[lz] = (router.plane_mask(polys, margin=0.0), znet)
            print(f"ZONE {znet.split('/')[-1]}: {lname} outside your zone is usable by the other nets "
                  f"(as a '{router.use[lz]}' layer)")
    print("Search engine: " + ("compiled (Numba)" if router.fast else "pure Python (pip install numba for speed)"))
    for ref, box in router.keep_areas:
        print(f"Keep-clear (solid ground) under {ref}: {box[0]:.1f},{box[1]:.1f} – {box[2]:.1f},{box[3]:.1f} mm")
    router.events_open(args.events, args.stop_file)
    # supply currents: each net gets at least the IPC-2221 width for its current
    widths_for_current = []
    for item in args.current:
        cnet, _, amps = item.partition("=")
        try:
            amps = float(amps.replace(",", "."))
        except ValueError:
            continue
        if cnet in router.net_pads and amps > 0:
            need = round(ipc2221_width(amps, opts.get("temp_rise_c", 10.0), opts.get("copper_um", 35.0)) + 0.005, 2)
            rule = router.rules.setdefault(cnet, {})
            old = rule.get("width", router.def_w)
            rule["width"] = max(old, need)
            widths_for_current.append((cnet, amps, need, old, rule["width"]))
    for cnet, amps, need, old, new in widths_for_current:
        print(f"CURRENT {cnet.split('/')[-1]}: {amps} A needs {need} mm (outer layer, 10 C rise); "
              f"track width {old} -> {new} mm")
    # critical nets: named ones, plus every net of the named net classes
    crit = set(args.critical)
    if args.critical_class:
        if project is None:
            print("NOTE --critical-class needs the KiCad project file (.kicad_pro): ignored")
        else:
            crit |= {n for n in router.net_pads if class_of(n, project) in args.critical_class}
    unknown = sorted(n for n in crit if n not in router.net_pads)
    if unknown:
        print("NOTE critical nets not on the board: " + ", ".join(unknown))
    router.critical = {n for n in crit if n in router.net_pads and len(router.net_pads[n]) >= 2}
    seen_c = set()
    router.critical_order = [n for n in args.critical if n in router.critical and not (n in seen_c or seen_c.add(n))]
    # the datasheet "short" nets come after the ones the user chose
    for n, cid in ([] if args.no_datasheet_critical else getattr(router, "datasheet_short", [])):
        if n not in router.critical:
            router.critical.add(n)
            router.critical_order.append(n)
            print(f"Critical from the datasheet ({cid}): {n.split('/')[-1]}")
    if router.critical:
        print("Critical nets (first, never moved, cheap layer change): "
              + ", ".join(sorted(n.split('/')[-1] for n in router.critical)))
    # differential pairs: named ones, plus every pair found by name if asked
    pairs = []
    for item in args.pair:
        a, _, b = item.partition(",")
        pairs.append((a.strip(), b.strip()))
    if args.diff_pairs:
        pairs += [x for x in find_diff_pairs(router.net_pads) if x not in pairs]
    pairs = [(a, b) for a, b in pairs if a in router.net_pads and b in router.net_pads]

    def class_pair_size(net):
        """Width and gap of a pair from its net class (KiCad's defaults otherwise)."""
        c = (project or {}).get("classes", {}).get(class_of(net, project) if project else "Default", {})
        d = (project or {}).get("default", {})
        return (float(c.get("diff_pair_width", d.get("diff_pair_width", 0.2))),
                float(c.get("diff_pair_gap", d.get("diff_pair_gap", 0.25))))

    # a target impedance: width and gap worked out from the stack-up of the
    # board, on the outer layers (the pairs then stay there: an inner layer
    # would need another width for the same impedance)
    imp_size = None
    if args.pair_impedance and pairs:
        from impedance import read_stackup, geometry, solve
        stack = read_stackup(args.board)
        outer = [n for n in (layers[0], layers[-1]) if router.role[layers.index(n)] == "signal"]
        sol = {}
        for n in outer:
            geo = geometry(stack, n)
            if geo is None:
                continue
            gmin = max(router.clear, 0.1)
            res = solve(args.pair_impedance, geo, gmin, w_min=max(0.1, router.rules.get("min_width", 0.1)))
            if res:
                sol[n] = (res, geo)
        if sol:
            ref = sol.get("F.Cu") or next(iter(sol.values()))
            (w_i, g_i, z_i), geo = ref
            imp_size = (w_i, g_i)
            allowed = {n for n, ((w2, g2, _), _g) in sol.items() if abs(w2 - w_i) <= 0.01 and abs(g2 - g_i) <= 0.01}
            router.pair_layers = {layers.index(n) for n in allowed}
            kind, h, t, er = geo
            print(f"IMPEDANCE pairs {args.pair_impedance:g} ohm: width {w_i} mm, gap {g_i} mm -> {z_i:.1f} ohm "
                  f"({kind}, dielectric {h:.3f} mm, er {er:.2f}, copper {t:.3f} mm) on {', '.join(sorted(allowed))}"
                  f" - CALCULATED with closed-form formulas: check with your PCB maker's impedance table")
        else:
            print(f"IMPEDANCE pairs {args.pair_impedance:g} ohm: NO stack-up in the board (KiCad: Board Setup > "
                  f"Board Stackup) or no width reaches it: the net class width and gap are used")

    def pair_size(net):
        """Width and gap of a pair: from the target impedance when given,
        else from its net class."""
        return imp_size if imp_size else class_pair_size(net)
    # the pairs are routed first, so they are protected like critical nets
    router.critical |= {n for pr in pairs for n in pr}
    queue = router.plan()
    # only some nets asked (--only): the others are left as they are (their
    # pads and copper stay obstacles), nothing is drawn for them
    only = set(args.only) if args.only else None
    if only:
        miss = [n for n in only if n not in router.net_pads]
        only |= {"/" + n for n in miss if "/" + n in router.net_pads}
        queue = [q for q in queue if q[0] in only]          # items: (net, order, kind)
        pairs = [(a, b) for a, b in pairs if a in only and b in only]
        # supply zones of nets not asked are not drawn either
        router.zone_nets = {n: l for n, l in router.zone_nets.items() if n in only}
        print(f"Only these nets are routed ({len(queue)}): " + ", ".join(q[0].split('/')[-1] for q in queue[:30]))
    total = len(queue)

    def tell(net, kind, pas):
        """Progress line for the listener: what is being routed, how far we are."""
        router.sync(force=True)
        router.emit({"t": "net", "net": net, "kind": kind, "pass": pas,
                     "done": sum(1 for n in status if router.fail_count.get(n, 0) == 0), "total": total})
    print(f"Grid {router.grid.nx} x {router.grid.ny} x {router.L} layers, {len(queue)} nets")
    if router.fixed:
        ft = sum(len(it["tracks"]) for it in router.fixed.values())
        fv = sum(len(it["vias"]) for it in router.fixed.values())
        print(f"Existing copper kept as it is: {ft} track segments and {fv} vias on {len(router.fixed)} nets")
    print()

    status = {}
    pair_nets = {n for pr in pairs for n in pr}
    # critical nets go even before the short hops: the board is still empty
    # (the nets of differential pairs wait: they come right after the hops)
    waiting = []
    while queue and queue[0][2] == "critical" and not router.stop_requested():
        net, order, kind = queue.pop(0)
        if net in pair_nets:
            waiting.append((net, order, kind))
            continue
        tell(net, kind, 1)
        st, w, nv, _ = router.route_net(net, order)
        status[net] = (kind, st, w)
        L_mm = sum(math.dist(a, b) for l, a, b, _ in router.items.get(net, {}).get("tracks", []))
        print(f"{st:10} {kind:12} {net.split('/')[-1]:26} w={w}  vias={nv}  length={L_mm:.1f} mm")
    # supply nets made as zones: a short track and a via from each pad to the zone
    for znet, zl in list(router.zone_nets.items()) if not only else \
            [(n, l) for n, l in router.zone_nets.items() if n in only]:
        nv_z, bad = router.plane_drops(znet)
        print(f"ZONE {znet.split('/')[-1]} on {router.layers[zl]}: {nv_z} vias down to the zone"
              + (f"; NO place for a via at {', '.join(p['ref'] + '.' + p['num'] for p in bad)}" if bad else ""))
        status[znet] = ("zone", "ok" if not bad else f"{len(bad)} failed", router.rules.get(znet, {}).get("width", router.def_w))
    # short hops first: the tiny local links (a pin to the resistor next to
    # it) are made before the pairs, which then flow around them
    nh = router.short_hops(only=only)
    print(f"Short hops routed first: {nh}\n")
    # nets with a pad in the same pin row as a pair, right beside its pads
    # (e.g. the CC pins of a USB-C connector between D+ and D-): routed before
    # the pair, otherwise the pair's tracks and vias can close them in
    trapped = []
    for a, b in pairs:
        ppads = router.net_pads.get(a, []) + router.net_pads.get(b, [])
        # only where a net of the pair has two pads on the same part (a USB-C
        # connector: D+ and D- twice): there the pair loops between its own
        # pins and can close the neighbours in
        refs = [pp["ref"] for pp in ppads]
        loop_refs = {r for r in refs if sum(1 for pp in router.net_pads.get(a, []) if pp["ref"] == r) > 1
                     or sum(1 for pp in router.net_pads.get(b, []) if pp["ref"] == r) > 1}
        for pp in [q for q in ppads if q["ref"] in loop_refs]:
            for pd in router.net_pads_by_ref(pp["ref"]):
                n = pd["net"]
                if not n or n in (a, b) or n in pair_nets or n in trapped or n in router.zone_nets \
                        or is_ground(n) or is_supply(n) or is_unconnected(n) or n in status \
                        or len(router.net_pads.get(n, [])) < 2:     # one pad alone: nothing to join
                    continue
                if only and n not in only:
                    continue
                if math.dist((pd["x"], pd["y"]), (pp["x"], pp["y"])) <= 1.6 and \
                        set(router._pad_layers(pd)) & set(router._pad_layers(pp)):
                    trapped.append(n)
    for n in trapped:
        if router.stop_requested():
            break
        st, w, nv, _ = router.route_net(n)
        status[n] = ("beside pair", st, w)
        print(f"{st:10} {'beside pair':12} {n.split('/')[-1]:26} w={w}  vias={nv}  (pad between the pins of a pair)")
    # differential pairs
    for a, b in pairs:
        if router.stop_requested():
            break
        w_p, g_p = pair_size(a)
        tell(a, "diff pair", 1)
        res = router.route_pair(a, b, w_p, g_p)
        router.pair_log.append((a, b, res))
        print(f"PAIR {a.split('/')[-1]} / {b.split('/')[-1]}: {res}")
        if res.startswith("coupled"):
            for n in (a, b):
                status[n] = ("diff pair", "ok", w_p)
        else:
            router.protected -= {a, b}            # routed next as ordinary critical nets
    queue = [q for q in waiting if q[0] not in status] + queue
    router.sync(force=True)
    seen = 0
    while queue and seen < len(queue) + 200 and not router.stop_requested():
        net, order, kind = queue.pop(0)
        seen += 1
        tell(net, kind, 1)
        before = len(router.items.get(net, {}).get("tracks", [])) + len(router.items.get(net, {}).get("vias", []))
        st, w, nv, ripped = router.route_net(net, order)
        after = len(router.items.get(net, {}).get("tracks", [])) + len(router.items.get(net, {}).get("vias", []))
        if st == "ok" and after == before and net in router.fixed and kind != "rerouted":
            kind = "kept"                                 # already complete: nothing added
        status[net] = (kind, st, w)
        for r in ripped:                                  # ripped nets go back in the queue
            status.pop(r, None)
            queue.append((r, None, "rerouted"))
        print(f"{st:10} {kind:12} {net.split('/')[-1]:26} w={w}  vias={nv}"
              + (f"  ripped: {', '.join(x.split('/')[-1] for x in ripped)}" if ripped else ""))

    if any(router.net_open(n) > 0 for n in status if n not in router.zone_nets):
        router.emit({"t": "phase", "name": "Retries on open nets"})   # shown in the plugin window
    # ---- further passes over the nets that are still open -------------------
    # The board has changed since they were tried: a net continues from the
    # copper it already has. Order reversed every pass; stop when a pass
    # closes nothing.
    for pas in range(2, int(opts.get("passes", 4)) + 1):
        todo = [n for n in status if router.net_open(n) > 0 and n not in router.zone_nets]
        if not todo or router.stop_requested():
            break
        before = sum(router.net_open(n) for n in todo)
        router.effort = pas - 1                    # each pass tries harder than the one before
        print(f"\nPass {pas}: {len(todo)} nets still open ({before} connections)")
        for net in (todo if pas % 2 == 0 else todo[::-1]):
            if router.stop_requested():
                break
            tell(net, "pass " + str(pas), pas)
            st, w, nv, _ = router.route_net(net)
            status[net] = (status[net][0], st, w)
            print(f"{st:10} {'pass ' + str(pas):12} {net.split('/')[-1]:26} w={w}  vias={nv}")
    # (no early stop: a pass that closes nothing is followed by a harder one)

    router.emit({"t": "phase", "name": "Ground: pads to the planes"})   # shown in the plugin window
    # GND (done AFTER the routing, so the signals keep the room they need):
    # when the board has an inner ground plane, every GND pad that is
    # not through-hole gets a short track and a via down to it (an IC ground
    # pin through its decoupling capacitor). A GND pour on an outer layer is
    # NOT trusted to join the pads: the tracks cut it into islands, which
    # KiCad then removes.
    gnd = opts["gnd_net"]
    # ground nets and their inner plane: the main ground on the plane layers,
    # any other ground net (PGND, AGND...) on an inner layer where the board
    # already has a zone of it
    planes_of = {}
    gp = [i for i, n in enumerate(layers) if router.role[i] == "plane"]
    if only and not any(is_ground(n) for n in only):
        gp = []                                  # the ground was not asked: no drops, no stitching
    if gnd in router.net_pads and gp:
        planes_of[gnd] = gp
    for z in re.findall(r"\n\t\(zone\b(.*?)\n\t\)", Path(args.board).read_text(encoding="utf-8"), re.S):
        m_n = re.search(r'\((?:net_name|net) "([^"]+)"\)', z)
        m_l = re.search(r"\(layers? ([^)]*)\)", z)
        if m_n and m_l and is_ground(m_n.group(1)) and m_n.group(1) in router.net_pads and "keepout" not in z:
            inner = [layers.index(l) for l in re.findall(r'"(In\d+\.Cu)"', m_l.group(1)) if l in layers]
            if inner and (not only or m_n.group(1) in only):
                planes_of.setdefault(m_n.group(1), [])
                planes_of[m_n.group(1)] += [i for i in inner if i not in planes_of[m_n.group(1)]]
    # where each ground plane really is: the outline of the user's zones on
    # the inner layers (a plane may cover only part of the board, e.g. not
    # under a high-voltage input). A plane the router adds covers everything.
    from check_placement import read_zone_outlines
    outl = read_zone_outlines(args.board)
    for gnet in planes_of:
        polys = [pp for zn, zl, ps in outl if zn == gnet and any(l.startswith("In") for l in zl) for pp in ps]
        router.plane_cover[gnet] = router.plane_mask(polys) if polys else None
    holes = router.cutout_holes
    if holes is not None:
        for gnet in planes_of:
            cov = router.plane_cover.get(gnet)
            router.plane_cover[gnet] = (cov if cov is not None else np.ones_like(holes)) & ~holes
    # outer pours of each ground net (F.Cu / B.Cu): pads inside them need nothing
    router.pour_cover = {}
    for gnet in planes_of:
        for zn, zl, ps in outl:
            if zn != gnet:
                continue
            for lname in zl:
                if lname in ("F.Cu", "B.Cu") and lname in layers:
                    li = layers.index(lname)
                    m = router.plane_mask(ps, margin=0.3)
                    old = router.pour_cover.setdefault(gnet, {}).get(li)
                    router.pour_cover[gnet][li] = m if old is None else (old | m)
    router.gnd_drop_report = {}
    for gnet, gl in planes_of.items():
        if not opts.get("gnd_vias", True) or router.stop_requested():
            break
        nv_g, bad_g = router.plane_drops(gnet, gl[0])
        router.gnd_drop_report[gnet] = (nv_g, bad_g)
        if getattr(router, "pour_joined", 0):
            print(f"GND {gnet.split('/')[-1]}: {router.pour_joined} pads joined by the pour of their layer "
                  f"(no via at the pad)")
            router.pour_joined = 0
        print(f"GND {gnet.split('/')[-1]}: {nv_g} vias from the pads down to the plane "
              f"({', '.join(layers[i] for i in gl)})"
              + (f"; NO place for a via at {', '.join(p['ref'] + '.' + p['num'] for p in bad_g)}" if bad_g else ""))
    if (args.stitch and args.stitch > 0) or getattr(args, "edge_fence", 0) or getattr(args, "return_vias", False) \
            or getattr(args, "thermal_vias", False):
        router.emit({"t": "phase", "name": "Ground: stitching and fence vias"})   # shown in the plugin window
    # ---- stitching vias: a square grid that ties the ground planes together ---
    if args.stitch and args.stitch > 0:
        for gnet, gl in planes_of.items():
            if router.stop_requested():
                break
            masks = [router.plane_mask(ps, margin=0.5)
                     for zn, zl, ps in outl if zn == gnet for lname in zl if lname in layers]
            n = router.stitch_vias(gnet, args.stitch, masks)
            print(f"STITCH {gnet.split('/')[-1]}: {n} vias on a {args.stitch:g} mm grid tie the ground planes "
                  f"together (never at the pads)")
    # ---- the other ground vias the user asked for --------------------------
    for gnet, gl in planes_of.items():
        if router.stop_requested():
            break
        masks = [router.plane_mask(ps, margin=0.5)
                 for zn, zl, ps in outl if zn == gnet for lname in zl if lname in layers]
        if not masks:
            continue
        if getattr(args, "thermal_vias", False):
            # the plane under the pad: no margin, the pad sits right on it
            m0 = [router.plane_mask(ps, margin=0.0)
                  for zn, zl, ps in outl if zn == gnet for lname in zl if lname in layers]
            nv, npd = router.thermal_vias(gnet, m0)
            print(f"THERMAL {gnet.split('/')[-1]}: {nv} vias inside {npd} exposed pads (heat and current "
                  f"down to the plane)")
        if getattr(args, "edge_fence", 0) and args.edge_fence > 0:
            n = router.edge_fence(gnet, args.edge_fence, masks, inset=args.edge_inset)
            print(f"FENCE {gnet.split('/')[-1]}: {n} vias along the board edge, one every "
                  f"{args.edge_fence:g} mm, {args.edge_inset:g} mm from the edge")
        if getattr(args, "pair_gnd_vias", 0) and args.pair_gnd_vias > 0 and router.pair_centres:
            n = router.pair_guard_vias(gnet, masks, args.pair_gnd_vias)
            print(f"PAIR GND {gnet.split('/')[-1]}: {n} ground vias along the coupled pairs, one every "
                  f"{args.pair_gnd_vias:g} mm on each side")
        if getattr(args, "return_vias", False):
            n = router.return_vias(gnet, masks)
            print(f"RETURN {gnet.split('/')[-1]}: {n} ground vias next to the signal vias "
                  f"(the return current changes plane with the signal)")

    # ---- a ground plane made of zones that only touch: join the pieces -------
    for gnet, gl in planes_of.items():
        zpolys = [ps for zn, zl, ps in outl if zn == gnet and layers[gl[0]] in zl]
        if len(zpolys) > 1 and not router.stop_requested():
            for k, ok in router.join_plane_pieces(gnet, gl[0], [pp for ps in zpolys for pp in ps]):
                print(f"GND {gnet.split('/')[-1]}: plane piece {k} on {layers[gl[0]]} only touches the others "
                      f"(KiCad fills it apart): " + ("joined with a track" if ok else "COULD NOT be joined"))

    # ---- a net blocked by the pad-to-plane drops: move the drops ------------
    for net in [n for n in status if router.net_open(n) > 0 and n not in router.zone_nets]:
        if router.stop_requested():
            break
        if router.rescue_drops(net):
            status[net] = (status[net][0], "ok", status[net][2])
            print(f"RESCUED {net.split('/')[-1]}: plane drops nearby moved to make room")

    # ---- last chance: a net blocked only by a differential pair -------------
    # Pairs are never moved by the rip-up. If a net is still open, try once:
    # take the pair away, route the net, route the pair again (coupled if it
    # still fits, else as two ordinary nets). Kept only if everything is
    # complete, otherwise the board goes back as it was.
    coupled_pairs = [(a, b) for a, b, res in router.pair_log if res.startswith("coupled")]
    for net in [n for n in status if router.net_open(n) > 0 and n not in router.zone_nets]:
        if router.stop_requested() or not coupled_pairs:
            break
        for a, b in list(coupled_pairs):
            snap = router._snapshot()
            prot = set(router.protected)
            router.rip([a, b])
            router.protected -= {a, b}
            router.route_net(net)
            ok = router.net_open(net) == 0
            res = ""
            if ok:
                router.protected |= {a, b}
                w_p, g_p = pair_size(a)
                res = router.route_pair(a, b, w_p, g_p)
                if router.net_open(a) or router.net_open(b):
                    router.protected -= {a, b}
                    router.route_net(a)
                    router.route_net(b)
                    res = "routed as two ordinary nets to make room for " + net.split("/")[-1]
                ok = not (router.net_open(a) or router.net_open(b))
            if ok:
                print(f"PAIR {a.split('/')[-1]} / {b.split('/')[-1]} moved to free {net.split('/')[-1]}: {res}")
                router.pair_log.append((a, b, "moved: " + res))
                status[net] = (status[net][0], "ok", status[net][2])
                if not res.startswith("coupled"):
                    coupled_pairs.remove((a, b))
                break
            router._restore(snap)
            router.protected = prot
    stopped = router.stop_requested()
    for net, _, kind in queue:                    # stopped early: nets never tried
        status.setdefault(net, (kind, "", router.rules.get(net, {}).get("width", router.def_w)))
    router.sync(force=True)
    zone_report = {}
    for znet in router.zone_nets:                 # a zone cut in pieces: join the pieces with tracks
        left = router.join_islands(znet) if not router.stop_requested() else router.plane_islands(znet)[1:]
        zone_report[znet] = left
        if left:
            print(f"ZONE {znet.split('/')[-1]}: still {len(left)} separate pieces: "
                  + "; ".join(", ".join(p['ref'] + '.' + p['num'] for p in part) for part in left))
        else:
            print(f"ZONE {znet.split('/')[-1]}: one piece, every pad joined")
    for net in list(status):                      # final word: what the copper really joins
        k, _, w = status[net]
        if net in router.zone_nets:
            nbad = len(zone_report.get(net, [])) + (0 if status[net][1] == "ok" else 1)
            status[net] = (k, "ok" if nbad == 0 else f"{nbad} failed", w)
            continue
        n_open = router.net_open(net)
        status[net] = (k, "ok" if n_open == 0 else f"{n_open} failed", w)

    ngu = 0 if stopped else router.guard_stitch()
    if ngu:
        print(f"RF ground guard: {ngu} GND vias along the RF tracks")
    nst = router.stitch() if opts["stitching_vias"] and not stopped else 0
    router.sync(force=True)
    planes = [n for n in layers if opts["layers"][n]["role"] == "plane"]
    zone_layers = planes or ([n for n in layers if opts["layers"][n]["role"] == "signal"]
                             if opts["gnd_zones"] == "planes_or_all" else [])
    # layers where the board already has a ground zone keep the user's zone
    have = set()
    for z in re.findall(r"\n\t\(zone\b(.*?)\n\t\)", Path(args.board).read_text(encoding="utf-8"), re.S):
        if re.search(r'\(net_name "%s"\)|\(net "%s"\)' % (re.escape(opts["gnd_net"]), re.escape(opts["gnd_net"])), z):
            m_l = re.search(r"\(layers? ([^)]*)\)", z)
            have |= set(re.findall(r'"([^"]+)"', m_l.group(1))) if m_l else set()
    zone_layers = [n for n in zone_layers if n not in have]
    # a layer carrying a supply zone gets no ground zone on top of it
    zone_layers = [n for n in zone_layers if layers.index(n) not in router.zone_nets.values()]
    box = board_outline(args.board)
    m = 0.5
    out = Path(args.board).with_name(Path(args.board).stem + "_routed.kicad_pcb")
    zbox = (box[0] + m, box[1] + m, box[2] - m, box[3] - m)
    drop_doubled(router)
    if pair_nets:
        router.emit({"t": "phase", "name": "Pairs: length matching"})   # shown in the plugin window
    # differential pairs: the two tracks equally long (skew). The shorter
    # one gets small serpentines where they fit (usually on its separate legs
    # near the pads: inside the coupled part the partner is in the way)
    skew_tol = float(router.opts.get("pair_skew_tolerance", 0.1))
    from tune_lengths import tune_net as _tune
    for a, b, res in router.pair_log:
        if not str(res).startswith("coupled"):
            continue
        La = sum(math.dist(p_, q_) for l, p_, q_, w in router.items.get(a, {}).get("tracks", []))
        Lb = sum(math.dist(p_, q_) for l, p_, q_, w in router.items.get(b, {}).get("tracks", []))
        short, d = (a, Lb - La) if La < Lb else (b, La - Lb)
        if d <= skew_tol:
            print(f"PAIR {a.split('/')[-1]} / {b.split('/')[-1]}: lengths {La:.2f} / {Lb:.2f} mm, "
                  f"skew {d:.2f} mm within {skew_tol} mm")
            continue
        if d > float(router.opts.get("pair_skew_max_fix", 3.0)):
            # a big difference is not a skew to tune away with serpentines:
            # one track took a long detour (or the net has branches). Said in
            # the report, nothing added
            print(f"PAIR {a.split('/')[-1]} / {b.split('/')[-1]}: lengths {La:.2f} / {Lb:.2f} mm - difference "
                  f"{d:.2f} mm too large to tune with serpentines (a detour, or branches of the net): NOT tuned, "
                  f"check the pair")
            continue
        _, added, done = _tune(router, short, d, skew_tol, store=router.items, a_max=1.0)
        left = d - done
        router._paint_items(short, {"tracks": added, "vias": []})
        print(f"PAIR {a.split('/')[-1]} / {b.split('/')[-1]}: lengths {La:.2f} / {Lb:.2f} mm, "
              f"{short.split('/')[-1]} lengthened by {done:.2f} mm" +
              (f" - skew now {abs(left):.2f} mm" if abs(left) > skew_tol else " - skew matched")
              + ("" if abs(left) <= skew_tol else " (NO room for more serpentines)"))

    if getattr(args, "optimize", 0) and args.optimize > 0:
        router.emit({"t": "phase", "name": "Optimization: routing nets again"})   # shown in the plugin window
    # optimization: every net routed again with the whole board known; the
    # new route is kept only when shorter / fewer vias / fewer bends
    if getattr(args, "optimize", 0) and args.optimize > 0 and not router.stop_requested():
        nb, mm, nv = router.optimize(args.optimize, args.optimize_time, skip=pair_nets)
        print(f"OPTIMIZE: {nb} nets routed again better, {mm:.1f} mm of track and {nv} vias saved "
              f"({args.optimize} round(s) at most, {args.optimize_time:g} s at most)")
    router.emit({"t": "phase", "name": "Cleanup: straightening the tracks"})   # shown in the plugin window
    # final straightening of every track with the whole board known (not
    # the coupled pairs: their two tracks must stay side by side)
    if not getattr(args, "no_smooth", False):
        mm_s = 0.0
        n_s = 0
        for net in list(router.items):
            if router.stop_requested():
                break
            if net in pair_nets:
                continue
            d = router.smooth_net(net)
            if d > 0:
                mm_s += d
                n_s += 1
        router.sync()
        print(f"SMOOTH: {n_s} nets straightened, {mm_s:.1f} mm of track saved")
    # inner stretches between two vias that fit on the outer layer go back up
    # there (the via left on one layer is removed later as useless)
    n_lift = 0
    for net in list(router.items):
        if router.stop_requested():
            break
        n_lift += router.lift_inner(net)
    if n_lift:
        print(f"Inner-layer stretches moved back to the outer layer: {n_lift}")
    router.emit({"t": "phase", "name": "Cleanup: tidying the vias"})   # shown in the plugin window
    # tidy the vias: in line with their tracks, fewer doglegs
    n_tidy = 0
    for net in list(router.items):
        if router.stop_requested():
            break
        n_tidy += router.tidy_vias(net)
    if n_tidy:
        print(f"Vias moved to straighten their tracks: {n_tidy}")
        drop_doubled(router)
        merge_overlaps(router)
    # pads joined only by the pour of their layer: KiCad wants at least 2
    # thermal spokes; where the tracks around leave room for fewer, the pad
    # gets a SOLID connection to the zone (no spokes at all, the pad is
    # simply inside the fill): electrically better, no 'starved thermal'
    router.solid_pads = []
    _txt = Path(args.board).read_text(encoding="utf-8")
    m_g = re.search(r"\(thermal_gap ([\d.]+)\)", _txt)
    m_b = re.search(r"\(thermal_bridge_width ([\d.]+)\)", _txt)
    t_gap = float(m_g.group(1)) if m_g else 0.5
    t_bridge = float(m_b.group(1)) if m_b else 0.5
    for gnet in planes_of:
        pour = router.pour_cover.get(gnet, {})
        for pad in router.net_pads.get(gnet, []):
            if pad.get("kind") != "smd":
                continue                         # through-hole pads are joined on the inner planes too
            for li, m in pour.items():
                if li not in router._pad_layers(pad):
                    continue
                r, c = router.grid.cell(pad["x"], pad["y"])
                if not (0 <= r < m.shape[0] and 0 <= c < m.shape[1] and m[r, c]):
                    continue
                # a track or via of the net at the pad joins it anyway
                if any(math.dist(a, (pad["x"], pad["y"])) < max(pad["w"], pad["h"]) / 2
                       or math.dist(b, (pad["x"], pad["y"])) < max(pad["w"], pad["h"]) / 2
                       for l, a, b, w in router.items.get(gnet, {}).get("tracks", []) if l == li):
                    continue
                n_sp = router.spoke_count(pad, li, t_gap, t_bridge)
                if n_sp < 2:
                    router.solid_pads.append((pad["ref"], pad["num"]))
    if router.solid_pads:
        print(f"GND: {len(router.solid_pads)} pads get a SOLID connection to the pour (the tracks around leave "
              f"room for fewer than 2 thermal spokes): " +
              ", ".join(f"{r}.{n}" for r, n in router.solid_pads[:20]))

    # pieces of the ground pours closed in by tracks, with no copper of their
    # net: one via each, otherwise KiCad removes them as islands
    for gnet in planes_of:
        if router.stop_requested():
            break
        cover = {}
        for zn, zl, ps in outl:
            if zn == gnet:
                for lname in zl:
                    if lname in layers:
                        li = layers.index(lname)
                        m = router.plane_mask(ps, margin=0.0)
                        cover[li] = m if li not in cover else (cover[li] | m)
        if len(cover) >= 2:
            router.emit({"t": "phase", "name": "Ground: vias for isolated pieces of the pour"})
            nj, nm = router.island_vias(gnet, cover)
            if nj or nm:
                print(f"ISLANDS {gnet.split('/')[-1]}: {nj} isolated pieces of the pour tied to the planes with a "
                      f"via" + (f"; {nm} pieces without room for a via (KiCad will remove them)" if nm else ""))
    # vias joined only by the ground zones where the fill cannot reach them
    cover_all = {}
    for gnet in planes_of:
        cover = {}
        for zn, zl, ps in outl:
            if zn == gnet:
                for lname in zl:
                    if lname in layers:
                        li = layers.index(lname)
                        m = router.plane_mask(ps, margin=0.0)
                        cover[li] = m if li not in cover else (cover[li] | m)
        n = router.prune_dead_vias(gnet, cover) if cover else 0
        cover_all[gnet] = cover
        if n:
            print(f"GND {gnet.split('/')[-1]}: {n} vias removed: the zone fill could not reach them "
                  f"on any layer (they would be left unconnected)")
    # the 'output not parallel to the inputs' constraints on the final copper
    for line in parallel_report(router):
        print(line)
    # vias that change no layer (tracks on one layer only, no zone there)
    tot_v = tot_s = 0
    for net in list(router.items):
        good = None
        if net in cover_all:
            good = {li: m for li, m in cover_all[net].items()}
        elif net in router.zone_nets:
            good = {router.zone_nets[net]: router.plane_cover.get(net) if router.plane_cover.get(net) is not None
                    else np.ones((router.grid.ny, router.grid.nx), dtype=bool)}
        a, b = router.drop_useless_vias(net, good)
        tot_v += a
        tot_s += b
    if tot_v:
        print(f"Vias that changed no layer removed: {tot_v} (and {tot_s} track pieces left hanging)")
    router.emit({"t": "phase", "name": "Cleanup: removing useless bends"})   # shown in the plugin window
    # useless bends and staircases (point 3 of the optimization): every
    # chain of track rebuilt as its cheapest clean version; not the coupled
    # pairs and the nets with tracks of the user
    if not getattr(args, "no_unbend", False):
        n_ch = n_b = 0
        for net in list(router.items):
            if router.stop_requested():
                break
            if net in pair_nets or net in router.fixed:
                continue
            # a critical net may lose bends but never get longer
            c, b = router.unbend_net(net, max_longer=0.0 if net in router.critical else 0.3)
            n_ch += c
            n_b += b
        drop_doubled(router)
        merge_overlaps(router)
        router.sync()
        print(f"UNBEND: {n_b} useless bends removed in {n_ch} pieces of track")
    # tracks out of narrow pads along the pad axis (point 5 of the optimization)
    router.pair_of = {}
    for a_, b_ in pairs:
        router.pair_of[a_] = b_
        router.pair_of[b_] = a_
    if not getattr(args, "no_pad_exit", False):
        router.emit({"t": "phase", "name": "Cleanup: straight exits from narrow pads"})
        n_px = 0
        for net in list(router.items):
            if router.stop_requested():
                break
            if net in pair_nets or net in router.fixed:
                continue
            n_px += router.pad_exit_net(net)
        print(f"PAD EXIT: {n_px} tracks now leave their narrow pad straight")
    # signals not side by side closer than 3W (point 4 of the optimization)
    xt_len = float(router.opts.get("xtalk_len", 5.0) or 0)
    if xt_len > 0:
        router.emit({"t": "phase", "name": "Cleanup: signals apart (3W rule)"})
        n_sp, mm_sp = 0, 0.0
        for _pass in range(2):
            # the nets that run beside another signal for xtalk_len mm or more
            # in total (possibly over several short runs)
            offenders = set()
            for _mm, a_, b_, _l in router.xtalk_report(xt_len):
                offenders.update((a_, b_))
            if not offenders:
                break
            for net in list(router.items):
                if router.stop_requested():
                    break
                if net not in offenders or net in pair_nets or net in router.fixed or net in router.critical:
                    continue
                r_, g_ = router.spread_net(net, run_min=0.5)
                n_sp += r_
                mm_sp += g_
        drop_doubled(router)
        merge_overlaps(router)
        router.sync()
        print(f"3W: {n_sp} runs moved away from other signals ({mm_sp:.1f} mm of side-by-side running removed)")
    router.emit({"t": "phase", "name": "Cleanup: tracks to the middle of their corridor"})   # shown in the plugin window
    # tracks in the middle of their corridor (point 2 of the optimization):
    # not the pairs, the critical nets and the nets with tracks of the user
    if not getattr(args, "no_center", False):
        n_r, n_mm = 0, 0.0
        for _pass in range(2):                     # a run moved can make room for another
            for net in list(router.items):
                if router.stop_requested():
                    break
                if net in pair_nets or net in router.fixed or net in router.critical:
                    continue
                r, g = router.center_net(net)
                n_r += r
                n_mm += g
        drop_doubled(router)
        merge_overlaps(router)
        router.sync()
        print(f"CENTER: {n_r} runs moved to the middle of their corridor (+{n_mm:.2f} mm of room in total)")
    if xt_len > 0:
        left_xt = router.xtalk_report(xt_len)
        print(f"3W CHECK: {len(left_xt)} pairs of signals still side by side closer than 3W for {xt_len:g} mm or more")
        for mm, a_, b_, l_ in left_xt[:20]:
            print(f"   {mm:6.1f} mm  {a_.split('/')[-1]}  /  {b_.split('/')[-1]}  on {router.layers[l_]}")
    # a supply zone the user drew is already on the board: not written again
    extra_zones = [(n, layers[l]) for n, l in router.zone_nets.items() if not router.zone_user.get(n)]
    write_board(args.board, out, router, zone_layers, zbox, extra_zones)
    if args.copper_json:
        # the same copper as plain data: the plugin adds it to the open board
        Path(args.copper_json).write_text(json.dumps({
            "tracks": [{"net": n, "layer": layers[l], "x1": a[0], "y1": a[1], "x2": b[0], "y2": b[1], "width": w}
                       for n, it in router.items.items() for l, a, b, w in it["tracks"]],
            "vias": [{"net": n, "x": v[0], "y": v[1], "size": router.via_size, "drill": router.via_drill,
                      "layers": [layers[0], layers[-1]]}
                     for n, it in router.items.items() for v in it["vias"]],
            "zones": [{"net": opts["gnd_net"], "layer": zl, "box": list(zbox), "clearance": router.clear}
                      for zl in zone_layers] +
                     [{"net": n, "layer": zl, "box": list(zbox), "clearance": router.clear,
                       "priority": router.zone_prio.get(n, 0)}
                      for n, zl in extra_zones],
            "solid_pads": [[r, n] for r, n in getattr(router, "solid_pads", [])],
            "nopour": [{"name": f"no pour {k + 1} ({router.opts.get('user_areas_layer')})",
                        "layers": list(layers), "pts": [list(q) for q in a["pts"]]}
                       for k, a in enumerate(a for a in getattr(router, "user_areas", []) if a["kind"] == "nopour")],
            "cutouts": [{"name": f"plane cut-out {ref}.{pin} ({cid})", "layers": list(layers),
                         "box": [x1, y1, x2, y2]}
                        for ref, pin, (x1, y1, x2, y2), cid in getattr(router, "cutouts", [])]},
            indent=1, default=_plain), encoding="utf-8")

    ok = sum(1 for k, s, w in status.values() if s == "ok")
    ntr = sum(len(it["tracks"]) for it in router.items.values())
    nvi = sum(len(it["vias"]) for n, it in router.items.items() if n != opts["gnd_net"])
    per_layer = {n: 0.0 for n in layers}
    for net, it in router.items.items():
        for l, a, b, w in it["tracks"]:
            per_layer[layers[l]] += math.dist(a, b)
    for ref, box in router.keep_areas:
        inside = lambda x, y: box[0] <= x <= box[2] and box[1] <= y <= box[3]
        own = router.keep_nets.get(ref, set())
        fp_layer = router.fps[ref].side
        for net, it in router.items.items():
            if net == opts["gnd_net"]:
                continue
            L_in = sum(math.dist(a, b) for l, a, b, w in it["tracks"]
                       if (inside(*a) or inside(*b)) and not (net in own and layers[l] == fp_layer))
            v_in = sum(1 for x, y in it["vias"] if inside(x, y))
            if L_in > 0.05 or v_in:
                print(f"UNDER {ref}: {net.split('/')[-1]} {L_in:.1f} mm of track, {v_in} via(s) (allowed: no other way)")
    # ---- RF check: narrow (necked-down) length must stay electrically short --
    rf_report(router, args.board, opts)
    for net, lim in router.soft_breaks:
        print(f"NOTE {net.split('/')[-1]}: more than {lim} vias (warning-level datasheet limit, no other way)")
    for net, w, where in router.necks:
        print(f"NOTE neck-down to {w} mm on {net.split('/')[-1]} ({where})")
    kept = sum(1 for k, s_, w in status.values() if k == "kept")
    if stopped:
        print("\nSTOPPED by the user: the nets below are as far as the router got")
    router.emit({"t": "end", "routed": ok, "total": len(status), "stopped": stopped})
    print(f"\nRouted {ok}/{len(status)} nets" + (f" ({kept} already complete, left untouched)" if kept else "")
          + f", {ntr} new segments, {nvi} new signal vias, {nst} GND stitching vias, "
          f"{len(router.rip_done)} rip-ups kept of {router.rip_tries} tried")
    for net, pad, n in router.rip_skipped:
        print(f"NOTE {net.split('/')[-1]} -> {pad}: no rip-up possible ("
              + ("nothing movable in the way" if n == 0 else f"{n} nets in the way, too many") + ")")
    for net, moved in router.rip_done:
        print(f"NOTE {net.split('/')[-1]} made room by moving: {', '.join(m.split('/')[-1] for m in moved)}")
    for net in router.crit_relaxed:
        print(f"NOTE {net.split('/')[-1]}: critical net, the interpreted datasheet limit on vias was lifted "
              f"(a short track with a via adds less capacitance than a long detour)")
    for net in sorted(router.critical):
        L_mm = sum(math.dist(a, b) for l, a, b, _ in router.items.get(net, {}).get("tracks", []))
        nv_c = len(router.items.get(net, {}).get("vias", []))
        print(f"CRITICAL {net.split('/')[-1]}: {L_mm:.1f} mm, {nv_c} vias")
    print("Track length per layer: " + ", ".join(f"{n} {v:.0f} mm" for n, v in per_layer.items()))
    print(f"Options: {opath.name}\nOutput:  {out.name}  (press B in KiCad to fill the zones, then DRC)")


if __name__ == "__main__":
    main()
