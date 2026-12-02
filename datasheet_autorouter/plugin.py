"""
plugin.py - the KiCad side of the plugin (pcbnew.ActionPlugin, "old type").

It only does three things with KiCad:
  1. asks which board is open and lists its components
  2. shows the window (dialog.py); the routing itself runs outside KiCad,
     on a copy of the board file
  3. if the user confirms, adds the new tracks and vias to the open board

Tracks already on the board are never changed or removed.
"""
import json
import os
import re
import traceback

import pcbnew
import wx

HERE = os.path.dirname(os.path.abspath(__file__))
TITLE = "Datasheet Autorouter for KiCad"

# KiCad layer type names <-> pcbnew constants (names as in the .kicad_pcb file)
LAYER_TYPES = {"signal": "LT_SIGNAL", "power": "LT_POWER", "mixed": "LT_MIXED", "jumper": "LT_JUMPER"}


def _tr(text, **values):
    """Text in the language chosen in the window (English if i18n is missing)."""
    try:
        from . import i18n, runner
        i18n.set_language(runner.load_json(runner.SETTINGS).get("language", "en"))
        return i18n.tr(text, **values)
    except Exception:
        return text.format(**values) if values else text


def log_error(text):
    """Keep the last error in a file of the plugin folder (useful for support)."""
    try:
        with open(os.path.join(HERE, "last_error.txt"), "w", encoding="utf-8") as f:
            f.write(text)
    except Exception:
        pass


def board_components(board):
    """[(reference, value, number of pads)] in natural order (U2 before U10)."""
    out = []
    for fp in board.GetFootprints():
        try:
            pads = sum(1 for _ in fp.Pads())
        except Exception:
            pads = 0
        out.append((str(fp.GetReference()), str(fp.GetValue()), pads))

    def natural(item):
        return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", item[0])]
    return sorted(out, key=natural)


def copper_layers(board):
    """[(name, KiCad type)] of the open board, top to bottom (None if this
    KiCad version does not tell: the window then reads the saved file)."""
    try:
        ids = list(board.GetEnabledLayers().CuStack())
        out = []
        for lid in ids:
            t = board.GetLayerType(lid)
            name = next((k for k, c in LAYER_TYPES.items() if getattr(pcbnew, c, None) == t), "signal")
            out.append((str(board.GetLayerName(lid)), name))
        return out or None
    except Exception:
        return None


def set_layer_types(board, types):
    """Set the KiCad layer types on the open board: {layer name: type}.
    Returns None, or the text of the problem."""
    try:
        for name, t in types.items():
            lid = board.GetLayerID(name)
            if lid < 0:
                return f"layer not found: {name}"
            board.SetLayerType(lid, getattr(pcbnew, LAYER_TYPES[t]))
        try:
            board.SetModified()            # KiCad asks to save on close
        except Exception:
            pass
        pcbnew.Refresh()
        return None
    except Exception as err:
        return str(err)


def net_classes(board):
    """{class: [nets]} as KiCad knows them (None if this KiCad version does
    not tell: the window then reads the project file)."""
    out = {}
    try:
        for name, net in board.GetNetsByName().items():
            name = str(name)
            if not name:
                continue
            cls = None
            for get in (lambda: net.GetNetClassName(), lambda: net.GetNetClass().GetName()):
                try:
                    cls = str(get())
                    break
                except Exception:
                    pass
            # KiCad may report several classes joined with commas: take the first
            cls = (cls or "Default").split(",")[0].strip() or "Default"
            out.setdefault(cls, []).append(name)
    except Exception:
        return None
    return {c: sorted(v) for c, v in out.items()} or None


def _mm(x, y):
    """A point given in millimetres, in KiCad's internal units."""
    return pcbnew.VECTOR2I(pcbnew.FromMM(float(x)), pcbnew.FromMM(float(y)))


def apply_copper(board, path):
    """Add the tracks, vias and ground zones listed in the JSON written by
    the router to the board that is open in the editor.

    Returns (tracks added, vias added, zones added, [problems], [items added]).
    The items are kept by the window, so that 'Undo the last Apply' can take
    them away again (the window is not modal: KiCad's Ctrl+Z does not see
    changes made outside a plugin run)."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    problems = []
    nets, layers = {}, {}

    def net_of(name):
        """Net object by name (None, with a note, if the board has no such net)."""
        if name not in nets:
            nets[name] = board.FindNet(name)
            if nets[name] is None:
                problems.append(f"net not found on the board: {name}")
        return nets[name]

    def layer_of(name):
        """Layer id by name (None, with a note, if the board has no such layer)."""
        if name not in layers:
            lid = board.GetLayerID(name)
            layers[name] = lid if lid >= 0 else None
            if layers[name] is None:
                problems.append(f"layer not found on the board: {name}")
        return layers[name]

    added = []

    def add(item):
        """Put one item on the board and remember it (for the undo button)."""
        board.Add(item)
        try:
            added.append(item.m_Uuid.AsString())   # by id: a deleted item is never touched again
        except Exception:
            pass

    n_t = n_v = n_z = 0
    for t in data.get("tracks", []):
        net, lid = net_of(t["net"]), layer_of(t["layer"])
        if net is None or lid is None:
            continue
        seg = pcbnew.PCB_TRACK(board)
        seg.SetStart(_mm(t["x1"], t["y1"]))
        seg.SetEnd(_mm(t["x2"], t["y2"]))
        seg.SetWidth(pcbnew.FromMM(float(t["width"])))
        seg.SetLayer(lid)
        seg.SetNet(net)
        add(seg)
        n_t += 1
    for v in data.get("vias", []):
        net = net_of(v["net"])
        top, bottom = layer_of(v["layers"][0]), layer_of(v["layers"][1])
        if net is None or top is None or bottom is None:
            continue
        via = pcbnew.PCB_VIA(board)
        via.SetPosition(_mm(v["x"], v["y"]))
        via.SetViaType(pcbnew.VIATYPE_THROUGH)
        via.SetLayerPair(top, bottom)
        via.SetDrill(pcbnew.FromMM(float(v["drill"])))
        size = pcbnew.FromMM(float(v["size"]))
        try:
            via.SetWidth(top, size)            # KiCad 9 and later: the size is per layer
        except TypeError:
            via.SetWidth(size)                 # older KiCad
        via.SetNet(net)
        add(via)
        n_v += 1
    for z in data.get("zones", []):            # ground planes and supply zones made by the router
        try:
            net, lid = net_of(z["net"]), layer_of(z["layer"])
            if net is None or lid is None:
                continue
            zone = pcbnew.ZONE(board)
            zone.SetLayer(lid)
            zone.SetNet(net)
            zone.SetZoneName(f"{z['net'].split('/')[-1]} autorouter")
            if z.get("priority"):
                try:
                    zone.SetAssignedPriority(int(z["priority"]))   # wins over the user's zones on that layer
                except Exception:
                    problems.append(f"priority of the zone {z['net']} not set: set it by hand (Zone Properties)")
            outline = zone.Outline()
            outline.NewOutline()
            x1, y1, x2, y2 = z["box"]
            for x, y in ((x1, y1), (x2, y1), (x2, y2), (x1, y2)):
                outline.Append(pcbnew.FromMM(float(x)), pcbnew.FromMM(float(y)))
            add(zone)
            n_z += 1
        except Exception as err:
            problems.append(f"ground zone on {z.get('layer')} not created ({err}): draw it by hand")
    # pads where the tracks leave room for fewer than 2 thermal spokes:
    # solid connection to the zone (no 'starved thermal' in the DRC)
    for ref, num in data.get("solid_pads", []):
        try:
            fp = board.FindFootprintByReference(ref)
            pad = fp.FindPadByNumber(str(num)) if fp else None
            if pad is None:
                raise ValueError("pad not found")
            if hasattr(pad, "GetLocalZoneConnection"):     # KiCad 9/10
                old = pad.GetLocalZoneConnection()
                pad.SetLocalZoneConnection(pcbnew.ZONE_CONNECTION_FULL)
            else:                                          # older names
                old = pad.GetZoneConnection()
                pad.SetZoneConnection(pcbnew.ZONE_CONNECTION_FULL)
            added.append(("pad", ref, str(num), old))      # for the undo button
        except Exception as err:
            problems.append(f"pad {ref}.{num}: solid zone connection not set ({err}): set it by hand "
                            f"(Pad Properties > Connection to zones: Solid)")
    # holes in the planes under sensitive pins (datasheet) and the no-pour
    # areas drawn on the User layer: rule areas that forbid only the pour
    for k in data.get("cutouts", []) + data.get("nopour", []):
        try:
            area = pcbnew.ZONE(board)
            area.SetIsRuleArea(True)
            area.SetDoNotAllowCopperPour(True)     # only the pour is forbidden there
            area.SetDoNotAllowTracks(False)
            area.SetDoNotAllowVias(False)
            area.SetDoNotAllowPads(False)
            area.SetDoNotAllowFootprints(False)
            lset = pcbnew.LSET()
            for name in k["layers"]:
                lid = layer_of(name)
                if lid is not None:
                    lset.AddLayer(lid)
            area.SetLayerSet(lset)
            try:
                area.SetZoneName(k["name"])
            except Exception:
                pass
            outline = area.Outline()
            outline.NewOutline()
            if "pts" in k:
                corners = k["pts"]                 # any polygon (User-layer area)
            else:
                x1, y1, x2, y2 = k["box"]
                corners = ((x1, y1), (x2, y1), (x2, y2), (x1, y2))
            for x, y in corners:
                outline.Append(pcbnew.FromMM(float(x)), pcbnew.FromMM(float(y)))
            add(area)
            n_z += 1
        except Exception as err:
            problems.append(f"rule area {k.get('name')} not created ({err}): draw it by hand")
    try:
        board.BuildConnectivity()              # the ratsnest follows the new copper
    except Exception:
        pass
    return n_t, n_v, n_z, problems, added


def remove_items(board, uuids):
    """Take away the items added by apply_copper (the 'Undo the last Apply'
    button), found again by their id. Items already deleted by hand are
    simply not found. Returns how many were removed."""
    restore_pads(board, [u for u in uuids if isinstance(u, tuple) and u[0] == "pad"])
    restore_segments(board, [u for u in uuids if isinstance(u, tuple) and u[0] == "seg"])
    want = {u for u in uuids if isinstance(u, str)}
    gone = [it for it in list(board.GetTracks()) + list(board.Zones()) if it.m_Uuid.AsString() in want]
    for it in gone:
        board.Remove(it)
    try:
        board.BuildConnectivity()
    except Exception:
        pass
    return len(gone)


def restore_segments(board, segs):
    """Put back the straight track pieces a length tuning replaced."""
    lid = {board.GetLayerName(i): i for i in range(pcbnew.PCB_LAYER_ID_COUNT)}
    for _, lname, x1, y1, x2, y2, w, net in segs:
        try:
            seg = pcbnew.PCB_TRACK(board)
            seg.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(x1), pcbnew.FromMM(y1)))
            seg.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(x2), pcbnew.FromMM(y2)))
            seg.SetWidth(pcbnew.FromMM(w))
            seg.SetLayer(lid[lname])
            n = board.FindNet(net)
            if n is not None:
                seg.SetNet(n)
            board.Add(seg)
        except Exception:
            pass                                   # cannot put it back: the user redraws it


def restore_pads(board, changes):
    """Give back the zone connection the pads had before an Apply."""
    for _, ref, num, old in changes:
        try:
            pad = board.FindFootprintByReference(ref).FindPadByNumber(num)
            if hasattr(pad, "SetLocalZoneConnection"):
                pad.SetLocalZoneConnection(old)
            else:
                pad.SetZoneConnection(old)
        except Exception:
            pass                                   # the part was deleted meanwhile


def board_state(board):
    """What the routing depends on, to see whether the board changed:
    {"fp": {ref: (x, y, angle, layer)}, "nets": [names], "tracks": count}."""
    fps = {}
    for fp in board.GetFootprints():
        pos = fp.GetPosition()
        try:
            angle = round(fp.GetOrientationDegrees(), 1)
        except Exception:
            angle = 0.0
        fps[str(fp.GetReference())] = (round(pcbnew.ToMM(pos.x), 3), round(pcbnew.ToMM(pos.y), 3),
                                       angle, str(fp.GetLayerName()))
    try:
        nets = sorted(str(board.FindNet(i).GetNetname()) for i in range(1, board.GetNetCount())
                      if board.FindNet(i) is not None)
    except Exception:
        nets = []                              # cannot read them: not compared
    return {"fp": fps, "nets": nets, "tracks": len(board.GetTracks())}


def state_changes(old, new):
    """Readable list of the differences between two board_state() results."""
    out = []
    for ref in sorted(set(old["fp"]) | set(new["fp"])):
        a, b = old["fp"].get(ref), new["fp"].get(ref)
        if a is None:
            out.append(_tr("{ref} added", ref=ref))
        elif b is None:
            out.append(_tr("{ref} removed", ref=ref))
        elif a[:2] != b[:2]:
            out.append(_tr("{ref} moved", ref=ref))
        elif a[2:] != b[2:]:
            out.append(_tr("{ref} rotated or flipped", ref=ref))
    if old["nets"] != new["nets"]:
        out.append(_tr("nets changed (schematic updated?)"))
    if old["tracks"] != new["tracks"]:
        out.append(_tr("tracks or vias added or deleted by hand"))
    return out


class Host:
    """What the (non-modal) window asks of KiCad: the window lives on while
    you work in the editor, and calls these when it needs the open board."""

    def __init__(self, path):
        self.path = path
        self.last_added = []                   # items of the last Apply (for the undo button)

    @staticmethod
    def board():
        return pcbnew.GetBoard()               # always the board open now

    def state(self):
        try:
            return board_state(self.board())
        except Exception:
            return None                        # cannot read: no check is made

    def file_changes(self):
        """Differences between the open board and the file saved on disk
        (the router reads the file): [] = nothing unsaved that matters."""
        try:
            saved = pcbnew.LoadBoard(self.path)
            return state_changes(board_state(saved), self.state())
        except Exception:
            return []                          # cannot tell: no question asked

    def changes_since(self, old):
        new = self.state()
        return state_changes(old, new) if old and new else []

    def apply(self, json_path):
        """Add the router's copper to the open board. Returns (text, problems?)."""
        board = self.board()
        n_t, n_v, n_z, problems, added = apply_copper(board, json_path)
        self.last_added = added
        filled = fill_zones(board)                 # like pressing B: the new zones get their copper
        pcbnew.Refresh()
        text = _tr("Added to the board: {t} track segments, {v} vias", t=n_t, v=n_v) + \
            (_tr(", {z} zones", z=n_z) if n_z else "")
        if filled:
            text += _tr(".\n\nZones refilled. Run the DRC. Nothing has been saved yet.\n"
                        "To take it all away again: 'Undo the last Apply' (KiCad's Ctrl+Z does not see it).")
        else:
            text += _tr(".\n\nPress B to refill the zones, then run the DRC. Nothing has been saved yet.\n"
                        "To take it all away again: 'Undo the last Apply' (KiCad's Ctrl+Z does not see it).")
        if problems:
            text += _tr("\n\nNOT added:\n") + "\n".join(sorted(set(problems))[:15])
        return text, bool(problems)

    def apply_tuning(self, res):
        """Serpentines on the open board: each replaced straight piece is
        taken away (and remembered, so Undo puts it back), the new pieces are
        added. Returns (text, problems?)."""
        board = self.board()
        added, problems = [], []
        lid = {board.GetLayerName(i): i for i in range(pcbnew.PCB_LAYER_ID_COUNT)}
        mm = lambda v: pcbnew.FromMM(float(v))
        for lname, x1, y1, x2, y2, w, net in res.get("remove", []):
            hit = None
            for t in board.GetTracks():
                if t.GetClass() not in ("PCB_TRACK", "TRACK") or t.GetLayer() != lid.get(lname):
                    continue
                if str(t.GetNetname()) != net:
                    continue
                a, b = t.GetStart(), t.GetEnd()
                pa = (round(pcbnew.ToMM(a.x), 3), round(pcbnew.ToMM(a.y), 3))
                pb = (round(pcbnew.ToMM(b.x), 3), round(pcbnew.ToMM(b.y), 3))
                want = {(round(x1, 3), round(y1, 3)), (round(x2, 3), round(y2, 3))}
                if {pa, pb} == want:
                    hit = t
                    break
            if hit is None:
                problems.append(f"{net}: a track piece to replace was not found (moved since?)")
                continue
            added.append(("seg", lname, x1, y1, x2, y2, w, net))     # Undo puts it back
            board.Remove(hit)
        netinfo = board.GetNetInfo()
        for lname, x1, y1, x2, y2, w, net in res.get("add", []):
            seg = pcbnew.PCB_TRACK(board)
            seg.SetStart(pcbnew.VECTOR2I(mm(x1), mm(y1)))
            seg.SetEnd(pcbnew.VECTOR2I(mm(x2), mm(y2)))
            seg.SetWidth(mm(w))
            seg.SetLayer(lid[lname])
            n = board.FindNet(net)
            if n is not None:
                seg.SetNet(n)
            board.Add(seg)
            added.append(seg.m_Uuid.AsString())
        self.last_added = added
        try:
            board.BuildConnectivity()
        except Exception:
            pass
        pcbnew.Refresh()
        nets = res.get("nets", {})
        text = _tr("Serpentines added. Target {t} mm:", t=res.get("target")) + "\n" + "\n".join(
            f"  {n}: {i['before']:.2f} -> {i['after']:.2f} mm" + ("" if i["ok"] else "  (!)") for n, i in nets.items())
        text += _tr("\n\nNothing has been saved yet. 'Undo' takes it away again.")
        if problems:
            text += "\n\n" + "\n".join(problems[:10])
        return text, bool(problems) or not all(i["ok"] for i in nets.values())

    def undo(self):
        """Take away what the last Apply added. Returns how many items."""
        n = remove_items(self.board(), self.last_added)
        self.last_added = []
        fill_zones(self.board())                   # the zones follow what is left
        pcbnew.Refresh()
        return n

    def net_classes(self):
        return net_classes(self.board())

    def connected_nets(self):
        """Nets already complete on the open board. First asked to KiCad's
        connectivity (ratsnest); when KiCad's Python API does not answer
        (it changes between versions), worked out here from the copper
        itself (_connected_by_geometry). None only if both fail (then the
        window shows '?' and the reason in the tooltip)."""
        self._open_detail = ""
        done = self._connected_by_ratsnest()
        if done is not None:
            return done
        why = getattr(self, "_why_unknown", "")
        try:
            det = {}
            done = _connected_by_geometry(self.board(), det)
            self._why_unknown = ""
            # shown in the tooltip of the status row: why a net counts as open
            self._open_detail = "\n".join(list(det.values())[:6])
            return done
        except Exception as e:
            self._why_unknown = f"{why}; geometry: {e}"
            return None

    def _connected_by_ratsnest(self):
        """Complete nets according to KiCad's ratsnest, or None."""
        try:
            board = self.board()
            conn = board.GetConnectivity()
            conn.RecalculateRatsnest()
        except Exception as e:
            self._why_unknown = f"connectivity: {e}"
            return None
        # the nets with their codes: two ways, the Python API changed between versions
        nets = []
        try:
            for code, ni in board.GetNetInfo().NetsByNetcode().items():
                nets.append((int(code), str(ni.GetNetname())))
        except Exception:
            try:
                for name, ni in board.GetNetsByName().items():
                    nets.append((int(ni.GetNetCode()), str(name)))
            except Exception as e:
                self._why_unknown = f"net list: {e}"
                return None
        # per net, the missing connections: the ratsnest edges if KiCad gives
        # them, otherwise the count of unconnected items of the net
        done = set()
        for code, name in nets:
            if code <= 0 or not name:
                continue
            left = None
            try:
                rn = conn.GetRatsnestForNet(code)
                left = len(rn.GetEdges()) if rn is not None else 0
            except Exception:
                try:
                    left = sum(1 for e in conn.GetRatsnestForNet(code).GetEdges())
                except Exception:
                    left = None
            if left is None:
                try:
                    # KiCad 9/10: the unconnected (ratsnest) items for this net
                    left = len([1 for it in conn.GetNetItems(code, [pcbnew.PCB_PAD_T])
                                if conn.GetConnectedItems(it, [pcbnew.PCB_PAD_T]).__len__() + 1
                                < len(conn.GetNetItems(code, [pcbnew.PCB_PAD_T]))])
                except Exception as e:
                    self._why_unknown = f"ratsnest: {e}"
                    return None
            if left == 0:
                done.add(name)
        return done

    def selected_nets(self):
        """Nets of what is selected in the editor (tracks, vias, pads, whole
        footprints), in board order, without repeats and without no-net."""
        out = []

        def add(item):
            try:
                n = str(item.GetNetname())
            except Exception:
                return
            if n and n not in out:
                out.append(n)
        board = self.board()
        for t in board.GetTracks():
            if t.IsSelected():
                add(t)
        for fp in board.GetFootprints():
            whole = fp.IsSelected()
            for pad in fp.Pads():
                if whole or pad.IsSelected():
                    add(pad)
        return out

    def components(self):
        return board_components(self.board())



def fill_zones(board):
    """Refill all the copper zones of the board, as KiCad does with the key B.
    True if it worked (on some KiCad versions the filler is not reachable
    from Python: then the user presses B)."""
    try:
        zones = board.Zones()
        filler = pcbnew.ZONE_FILLER(board)
        filler.Fill(zones)
        return True
    except Exception:
        return False


def _is_pth(pad):
    """True for a plated through-hole pad (copper on every layer)."""
    try:
        return pad.GetAttribute() == pcbnew.PAD_ATTRIB_PTH
    except Exception:
        return False


def _connected_by_geometry(board, detail=None):
    """Nets whose pads are all joined by copper, worked out from the board
    in memory without KiCad's connectivity API: pads, tracks, arcs, vias and
    filled zones of each net are joined when they touch on a common copper
    layer (a track end inside a pad or a via, on another track, or inside
    the filled area of a zone). A net is complete when all its pads end up
    in one group. Nets with fewer than two pads count as complete.
    'detail' (a dict), if given, receives for every net NOT complete a
    short text with its separate groups of pads (for the tooltip)."""
    by_net = {}                                   # net code -> {"pads": [], "tracks": [], "vias": [], "zones": []}

    def slot(code):
        return by_net.setdefault(code, {"pads": [], "tracks": [], "vias": [], "zones": []})

    names = {}
    for fp in board.GetFootprints():
        for pad in fp.Pads():
            code = pad.GetNetCode()
            if code > 0:
                slot(code)["pads"].append(pad)
                names[code] = str(pad.GetNetname())
    for t in board.GetTracks():
        code = t.GetNetCode()
        if code <= 0:
            continue
        if t.Type() == pcbnew.PCB_VIA_T:
            slot(code)["vias"].append(t)
        else:
            slot(code)["tracks"].append(t)        # straight tracks and arcs
    for z in board.Zones():
        try:
            if z.GetIsRuleArea():
                continue
        except Exception:
            pass
        code = z.GetNetCode()
        if code > 0:
            slot(code)["zones"].append(z)

    # all the copper layers of the board (for plated through holes)
    cu_all = list(board.GetEnabledLayers().CuStack())
    done = set()
    for code, it in by_net.items():
        pads = it["pads"]
        if code not in names:
            continue
        if len(pads) < 2:
            done.add(names[code])
            continue
        # nodes: pads, tracks, vias, (zone, layer); union-find on their indexes
        nodes = [("pad", p) for p in pads] + [("trk", t) for t in it["tracks"]] + \
                [("via", v) for v in it["vias"]]
        zl = []
        for z in it["zones"]:
            for lay in z.GetLayerSet().CuStack():
                zl.append((z, lay))
        nodes += [("zone", x) for x in zl]
        parent = list(range(len(nodes)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def join(i, j):
            a, b = find(i), find(j)
            if a != b:
                parent[a] = b

        def on_layer(kind, obj, layer):
            """Is the item copper on 'layer'? A plated through-hole pad counts
            on EVERY copper layer: KiCad 10 may report its inner layers as
            'not flashed' (unused pads removed), yet a zone that reaches the
            hole still joins it (that is how the GND pour on F.Cu reaches the
            inner planes through mounting holes and leaded parts)."""
            if kind == "pad" and _is_pth(obj):
                return layer in cu_all
            return obj.IsOnLayer(layer)

        def touches(kind, obj, pos, layer):
            """True if the copper item covers point 'pos' on 'layer'."""
            if kind == "pad":
                return on_layer(kind, obj, layer) and obj.HitTest(pos)
            if kind == "via":
                return obj.IsOnLayer(layer) and obj.HitTest(pos)
            if kind == "trk":
                return obj.GetLayer() == layer and obj.HitTest(pos, 0)
            z, zlay = obj
            return zlay == layer and zone_covers(z, layer, pos)

        # the points every item 'brings' to be tested against the others
        def anchors(kind, obj):
            if kind == "trk":
                return [(obj.GetStart(), obj.GetLayer()), (obj.GetEnd(), obj.GetLayer())]
            if kind == "via":
                return [(obj.GetPosition(), lay) for lay in obj.GetLayerSet().CuStack()]
            if kind == "pad":
                lays = cu_all if _is_pth(obj) else list(obj.GetLayerSet().CuStack())
                return [(obj.GetPosition(), lay) for lay in lays]
            return []                                  # zones only receive

        def ring(kind, obj):
            """Points just around a pad or via, in 8 directions, for the zones:
            with thermal reliefs the zone does not cover the pad itself, only
            the spokes that leave its sides (or corners)."""
            if kind not in ("pad", "via"):
                return []
            c = obj.GetPosition()
            box = obj.GetBoundingBox()
            hx, hy = box.GetWidth() / 2.0, box.GetHeight() / 2.0
            out = []
            for d in (0.2, 0.4, 0.6, 0.8, 1.0):
                g = pcbnew.FromMM(d)
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
                    out.append(pcbnew.VECTOR2I(int(c.x + dx * (hx + g)), int(c.y + dy * (hy + g))))
            return out

        zone_ids = [j for j, (k, _o) in enumerate(nodes) if k == "zone"]

        # two zones of the net on the same layer whose filled areas overlap
        # or touch are ONE piece of copper for KiCad (e.g. a small GND zone
        # that overlaps the big plane by a fraction of a millimetre): a corner
        # of one filled outline inside the filled area of the other joins them
        def fill_corners(z, lay):
            out = []
            try:
                ps = z.GetFilledPolysList(lay)
                for o in range(ps.OutlineCount()):
                    line = ps.COutline(o)
                    for k in range(line.PointCount()):
                        out.append(line.CPoint(k))
            except Exception:
                pass
            return out

        def zone_covers(z, lay, pos, tol=0):
            """Point inside the zone's copper. A zone not filled yet (just added,
            B not pressed) counts with its whole outline: it will be filled."""
            try:
                if z.IsFilled():
                    return z.HitTestFilledArea(lay, pos, tol)
            except Exception:
                pass
            try:
                return z.Outline().Contains(pos)
            except Exception:
                return False

        tol = pcbnew.FromMM(0.02)                      # 'touching' tolerance
        for a in range(len(zone_ids)):
            for b in range(a + 1, len(zone_ids)):
                ia, ib = zone_ids[a], zone_ids[b]
                za, la = nodes[ia][1]
                zb, lb = nodes[ib][1]
                if la != lb or za is zb or find(ia) == find(ib):
                    continue
                if any(zone_covers(zb, la, q, tol) for q in fill_corners(za, la)) or \
                        any(zone_covers(za, la, q, tol) for q in fill_corners(zb, la)):
                    join(ia, ib)
        for i, (ki, oi) in enumerate(nodes):
            for pos, lay in anchors(ki, oi):
                for j, (kj, oj) in enumerate(nodes):
                    if i != j and find(i) != find(j) and touches(kj, oj, pos, lay):
                        join(i, j)
            # pads and vias reached by a zone only through its thermal spokes
            if zone_ids and ki in ("pad", "via"):
                pts = ring(ki, oi)
                for j in zone_ids:
                    if find(i) == find(j):
                        continue
                    z, zlay = nodes[j][1]
                    if not on_layer(ki, oi, zlay):
                        continue
                    if any(zone_covers(z, zlay, q) for q in pts):
                        join(i, j)
        if len({find(i) for i in range(len(pads))}) == 1:
            done.add(names[code])
        elif detail is not None:
            # which pads stay apart, and whether their group reaches a zone
            groups = {}
            for i in range(len(pads)):
                groups.setdefault(find(i), []).append(i)
            zroots = {find(j) for j in zone_ids}
            parts = []
            for root, idx in sorted(groups.items(), key=lambda g: len(g[1])):
                tags = []
                for i in idx[:6]:
                    pd = pads[i]
                    tags.append(f"{pd.GetParentFootprint().GetReference()}.{pd.GetNumber()}")
                more = f" +{len(idx) - 6}" if len(idx) > 6 else ""
                parts.append(", ".join(tags) + more + (" [zone]" if root in zroots else ""))
            zinfo = []
            for z in it["zones"]:
                try:
                    filled = z.IsFilled()
                except Exception:
                    filled = "?"
                zinfo.append(f"{board.GetLayerName(z.GetLayer())} filled={filled}")
            detail[names[code]] = (f"{names[code]}: {len(groups)} groups: " + "  |  ".join(parts[:4]) +
                                   (f"  (zones: {', '.join(zinfo)})" if zinfo else "  (no zones)"))
    return done

_WINDOW = None                                 # the open window (one at a time)


class AutorouterPlugin(pcbnew.ActionPlugin):
    """Toolbar button and menu entry (Tools > External Plugins)."""

    def defaults(self):
        self.name = TITLE
        self.category = "Routing"
        self.description = "Routes the board following the layout constraints of the datasheets"
        self.show_toolbar_button = True
        self.icon_file_name = os.path.join(HERE, "icon.png")

    def Run(self):
        try:
            self._run()
        except Exception:
            text = traceback.format_exc()
            log_error(text)
            wx.MessageBox(_tr("The plugin stopped with an error. Your board was not saved or changed on disk.\n\n")
                          + text[-1500:], TITLE, wx.OK | wx.ICON_ERROR)

    def _run(self):
        from .dialog import AutorouterDialog, ID_RESTART   # imported here: an error shows in a window
        board = pcbnew.GetBoard()
        path = board.GetFileName() if board else ""
        if not path or not os.path.isfile(path):
            wx.MessageBox(_tr("Open a board and save it first: the router reads the saved file."), TITLE,
                          wx.OK | wx.ICON_INFORMATION)
            return
        # the PCB editor window is the parent, so the dialog stays in front of it
        # (found by its internal name, which does not depend on KiCad's language)
        parent = wx.FindWindowByName("PcbFrame")
        if parent is None:
            parent = next((w for w in wx.GetTopLevelWindows() if "pcb" in w.GetTitle().lower()), None)
        global _WINDOW
        # already open (maybe behind the editor): bring it to the front
        try:
            if _WINDOW is not None and _WINDOW.IsShown():
                if _WINDOW.board_path != __import__("pathlib").Path(path):
                    wx.MessageBox(_tr("The window is open for another board: close it first."), TITLE,
                                  wx.OK | wx.ICON_INFORMATION)
                _WINDOW.Iconize(False)
                _WINDOW.Raise()
                return
        except RuntimeError:                   # the C++ window is already gone
            pass
        _WINDOW = None
        host = Host(path)

        def open_window():
            """Create and show the window (again, after a change of language)."""
            global _WINDOW
            b = pcbnew.GetBoard()
            _WINDOW = AutorouterDialog(parent, path, board_components(b), layers=copper_layers(b),
                                       net_classes=net_classes(b),
                                       set_layer_types=lambda types: set_layer_types(pcbnew.GetBoard(), types),
                                       host=host)
            _WINDOW.on_restart = lambda: wx.CallAfter(open_window)
            _WINDOW.Show()                     # NOT modal: KiCad stays usable
        open_window()
