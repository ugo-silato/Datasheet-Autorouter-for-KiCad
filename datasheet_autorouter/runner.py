"""
runner.py - everything the plugin window needs that is NOT user interface.

  * finding a Python interpreter that can run the routing engine
    (KiCad's own Python or one installed on the computer), and checking
    whether it has numpy, scipy and Numba
  * installing the missing packages into a folder of the plugin
  * preparing the work folder (the router always works on a COPY of the board)
  * starting / stopping the engine as a separate process
  * reading the progress events the engine writes, and keeping the picture
    of the board that the preview draws

Nothing here imports wx or pcbnew, so this file can be tested outside KiCad.
"""
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENGINE = HERE / "engine"              # the standalone scripts (autoroute.py, route_board.py ...)
DEPS = HERE / "_deps"                 # packages installed by the plugin (one folder per Python version)
SETTINGS = HERE / "settings.json"     # choices that are the same for every board
WORK_NAME = "autorouter_work"         # folder created next to the board

# no black console window flashing on Windows when a process is started
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# what the probe prints: one JSON line with the versions it could import
PROBE = ("import json,sys\n"
         "r={'version':'%d.%d'%sys.version_info[:2],'exe':sys.executable}\n"
         "for m in('numpy','scipy','numba'):\n"
         "    try: r[m]=__import__(m).__version__\n"
         "    except Exception: r[m]=None\n"
         "print('PROBE'+json.dumps(r))\n")


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------

def load_json(path, default=None):
    """Read a JSON file; the default if it is missing or damaged."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {} if default is None else default


def save_json(path, data):
    """Write a JSON file (errors are ignored: settings are a convenience)."""
    try:
        Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Python interpreters
# ---------------------------------------------------------------------------

def _is_python(path):
    """True if the file name looks like a Python interpreter (not kicad.exe)."""
    return bool(path) and os.path.isfile(path) and \
        os.path.basename(path).lower().startswith("python")


def candidate_pythons():
    """Interpreters worth trying, best first: [(label, path, is_kicad)].

    Inside KiCad on Windows sys.executable is the KiCad program itself, so
    KiCad's Python is looked for next to it; on Linux it is the system one."""
    out, seen = [], set()

    def add(label, path, kicad):
        if not _is_python(path):
            return
        key = os.path.normcase(os.path.realpath(path))
        if key not in seen:
            seen.add(key)
            out.append((label, path, kicad))

    exe = "python.exe" if os.name == "nt" else "python3"
    folders = [os.path.dirname(sys.executable or ""), sys.exec_prefix, sys.base_exec_prefix,
               os.path.join(sys.exec_prefix, "bin"), os.path.join(sys.base_exec_prefix, "bin")]
    add("KiCad's Python", sys.executable, True)
    for f in folders:
        add("KiCad's Python", os.path.join(f, exe), True)
    # Pythons installed on the computer
    if os.name == "nt" and shutil.which("py"):
        try:                                   # the Windows launcher knows the newest one
            p = subprocess.run(["py", "-3", "-c", "import sys;print(sys.executable)"], capture_output=True,
                               text=True, timeout=15, creationflags=NO_WINDOW, env=clean_env(False))
            add("Python on this computer", p.stdout.strip().splitlines()[-1] if p.stdout.strip() else "", False)
        except Exception:
            pass
    for name in ("python", "python3"):
        add("Python on this computer", shutil.which(name) or "", False)
    return out


def deps_dir(version):
    """Folder with the packages the plugin installed for one Python version."""
    return DEPS / ("py" + version.replace(".", ""))


def clean_env(kicad, version=None):
    """Environment for a child process.

    A Python that is not KiCad's must not inherit KiCad's own Python
    settings; the plugin's package folder (if any) goes first on the path."""
    env = dict(os.environ)
    if not kicad:
        env.pop("PYTHONHOME", None)
        env.pop("PYTHONPATH", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    if version and deps_dir(version).is_dir():
        env["PYTHONPATH"] = os.pathsep.join([str(deps_dir(version))] +
                                            ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    return env


def probe(path, kicad):
    """Ask one interpreter what it has. Returns a dict
    {path, kicad, version, numpy, scipy, numba} or None if it does not run."""
    def ask(env):
        p = subprocess.run([path, "-c", PROBE], capture_output=True, text=True, timeout=60,
                           creationflags=NO_WINDOW, env=env)
        line = next((ln for ln in p.stdout.splitlines() if ln.startswith("PROBE")), None)
        return json.loads(line[5:]) if line else None
    try:
        info = ask(clean_env(kicad))                 # first: which version is it
        if info and deps_dir(info["version"]).is_dir():
            info = ask(clean_env(kicad, info["version"])) or info   # again, with the plugin's packages
    except Exception:
        return None
    if not info:
        return None
    info.update(path=path, kicad=kicad)
    return info


def describe(info):
    """One line for the user about an interpreter."""
    if not info:
        return "not found"
    have = [f"{m} {info[m]}" for m in ("numpy", "scipy", "numba") if info.get(m)]
    miss = [m for m in ("numpy", "scipy", "numba") if not info.get(m)]
    return (f"Python {info['version']}  -  " + (", ".join(have) if have else "no packages")
            + (f"  -  MISSING: {', '.join(miss)}" if miss else ""))


def usable(info):
    """'fast' (everything there), 'slow' (no Numba: pure Python search),
    or None (numpy / scipy missing: the engine cannot run)."""
    if not info or not info.get("numpy") or not info.get("scipy"):
        return None
    return "fast" if info.get("numba") else "slow"


def find_engine_python(forced=None):
    """Probe the candidates and choose. Returns (chosen info or None, all infos).

    Order of preference: an interpreter that has everything (KiCad's first),
    then one that only lacks Numba. 'forced' is a path chosen by the user."""
    cands = candidate_pythons()
    if forced and _is_python(forced):
        cands = [("Chosen by you", forced, False)] + cands
    infos = []
    for label, path, kicad in cands:
        info = probe(path, kicad)
        if info:
            info["label"] = label
            infos.append(info)
    if forced:
        hit = next((i for i in infos if i["path"] == forced), None)
        if hit and usable(hit):
            return hit, infos
    for want in ("fast", "slow"):
        hit = next((i for i in infos if usable(i) == want), None)
        if hit:
            return hit, infos
    return None, infos


def find_kicad_cli(forced=None):
    """kicad-cli for the final DRC: the one chosen by the user, the one next
    to the running KiCad, else the usual places (see engine/kicad_drc.py)."""
    exe = "kicad-cli.exe" if os.name == "nt" else "kicad-cli"
    cands = [forced, os.path.join(os.path.dirname(sys.executable or ""), exe)]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    try:
        sys.path.insert(0, str(ENGINE))
        import kicad_drc                       # same search as the engine
        return kicad_drc.find_kicad_cli()
    except Exception:
        return None
    finally:
        if sys.path and sys.path[0] == str(ENGINE):
            sys.path.pop(0)


def install_command(info):
    """pip command that puts numpy, scipy and Numba in the plugin's folder
    (no administrator rights needed, nothing else on the computer changes)."""
    target = deps_dir(info["version"])
    target.mkdir(parents=True, exist_ok=True)
    return [info["path"], "-m", "pip", "install", "--upgrade", "--no-warn-script-location",
            "--target", str(target), "numpy", "scipy", "numba"]


def start_logged(cmd, log_path, env, cwd=None):
    """Start a process whose output goes to a text file (read later, or while
    it runs). Returns the Popen object."""
    log = open(log_path, "w", encoding="utf-8", errors="replace")
    return subprocess.Popen([str(c) for c in cmd], stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            cwd=str(cwd) if cwd else None, env=env, creationflags=NO_WINDOW)


def tail(path, lines=12):
    """Last lines of a text file ('' if it is not there yet)."""
    try:
        return "\n".join(Path(path).read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# the board file (read with a few regular expressions: no parser needed here)
# ---------------------------------------------------------------------------

def copper_layers(board_path):
    """Copper layers of a .kicad_pcb in stack order: [(name, type)], type is
    what the Board Setup says (signal, power, mixed, jumper)."""
    text = Path(board_path).read_text(encoding="utf-8", errors="replace")[:20000]
    m = re.search(r"\(layers\s(.*?)\n\t?\)", text, re.S)
    found = re.findall(r'\(\s*(\d+)\s+"([^"]+\.Cu)"\s+(\w+)', m.group(1) if m else "")
    names = [(n, t) for _, n, t in found]
    # stack order: front, inner layers by number, back (the file order differs between KiCad versions)
    def key(item):
        n = item[0]
        return 0 if n == "F.Cu" else 10_000 if n == "B.Cu" else int(re.sub(r"\D", "", n) or 0)
    return sorted(names, key=key)


# purpose in the plugin <-> layer type in KiCad. In KiCad 'power' means a
# plane layer (covered by a zone), so it is our 'ground'; supply tracks go
# on 'mixed' layers. 'any' has no KiCad type and is saved as 'signal'.
USE_TO_KICAD = {"signal": "signal", "power": "mixed", "ground": "power", "crossings": "power", "any": "signal"}
KICAD_TO_USE = {"signal": "signal", "mixed": "power", "power": "ground", "jumper": "any"}
USES = ["any", "signal", "power", "ground", "crossings"]
GROUND_RE = re.compile(r"^(GND|AGND|DGND|PGND|SGND|GNDA|GNDD|GROUND|0V|VSS)$", re.I)


def zones_by_layer(board_path):
    """Copper zones the user already has: {layer: set of net names}
    (rule areas / keep-outs not included)."""
    text = Path(board_path).read_text(encoding="utf-8", errors="replace")
    out = {}
    for z in re.findall(r"\n\t\(zone\b(.*?)\n\t\)", text, re.S):
        if re.search(r"\(keepout\b", z):
            continue
        m_net = re.search(r'\((?:net_name|net) "([^"]*)"\)', z)
        m_l = re.search(r"\(layers? ([^)]*)\)", z)
        if m_net and m_l:
            for l in re.findall(r'"([^"]+\.Cu)"', m_l.group(1)):
                out.setdefault(l, set()).add(m_net.group(1))
    return out


def layer_warnings(layers, use, zones, board_zones, pads_side):
    """Problems of a layer set-up, as short texts (empty list = all fine).

    use        {layer: any/signal/power/ground/crossings}
    zones      {layer: supply net chosen as zone, or None}
    board_zones {layer: nets of the zones already on the board}
    pads_side  {layer: number of GND pads of components on that side}"""
    out = []
    names = [n for n, _ in layers]
    for n in names:
        mine = zones.get(n)
        theirs = board_zones.get(n, set())
        gnd_there = any(GROUND_RE.match(x.split("/")[-1]) for x in theirs)
        if mine and theirs - {mine}:
            out.append(("zone_over", n, mine, ", ".join(sorted(theirs - {mine}))))
        if gnd_there and use.get(n) in ("any", "signal", "power") and not mine and n not in (names[0], names[-1]):
            out.append(("cut_ground", n, "", ""))
        if mine and pads_side.get(n):
            out.append(("gnd_vias", n, str(pads_side[n]), ""))
    return out


def gnd_pads_per_side(board_path):
    """How many GND pads (not through-hole) each outer layer has."""
    text = Path(board_path).read_text(encoding="utf-8", errors="replace")
    out = {}
    starts = [m.start() for m in re.finditer(r"\n\t\(footprint ", text)] + [len(text)]
    for a, b in zip(starts, starts[1:]):
        fp = text[a:b]
        for body in re.findall(r'\n\t\t\(pad "[^"]*" smd(.*?)\n\t\t\)', fp, re.S):
            m_net = re.search(r'\(net (?:\d+ )?"([^"]*)"\)', body)
            m_l = re.search(r'\(layers "([FB])\.Cu"', body)
            if m_net and m_l and GROUND_RE.match(m_net.group(1).split("/")[-1]):
                k = "F.Cu" if m_l.group(1) == "F" else "B.Cu"
                out[k] = out.get(k, 0) + 1
    return out


def ground_zone_layers(board_path):
    """Copper layers that already carry a ground zone on the saved board."""
    text = Path(board_path).read_text(encoding="utf-8", errors="replace")
    out = set()
    for z in re.findall(r"\n\t\(zone\b(.*?)\n\t\)", text, re.S):
        m_net = re.search(r'\((?:net_name|net) "([^"]*)"\)', z)
        if not m_net or not GROUND_RE.match(m_net.group(1).split("/")[-1]):
            continue
        if re.search(r"\(keepout\b", z):                 # a rule area, not copper
            continue
        m_l = re.search(r"\(layers? ([^)]*)\)", z)
        if m_l:
            out |= set(re.findall(r'"([^"]+\.Cu)"', m_l.group(1)))
    return out


def layer_use_from_kicad(layers, board_path):
    """Purpose of every copper layer from the KiCad layer types.

    Returns ({layer: use}, guessed). When every layer is still 'signal'
    (KiCad's default, which says nothing) the ground planes are guessed: the
    layers with a ground zone, else on 4 layers or more the two inner layers
    next to the outer ones; all the others are 'any'. guessed is then True."""
    if any(t != "signal" for _, t in layers):
        return {n: KICAD_TO_USE.get(t, "any") for n, t in layers}, False
    names = [n for n, _ in layers]
    inner = names[1:-1]                     # outer layers are never guessed as planes:
    gz = ground_zone_layers(board_path)     # a GND pour there is just filling
    if any(n in gz for n in inner):
        planes = {n for n in inner if n in gz}
    elif len(names) >= 4:
        planes = {names[1], names[-2]}
    else:
        planes = set()
    return {n: ("ground" if n in planes else "any") for n in names}, True


def initial_layer_use(layers, board_path, saved_use=None, saved_kicad=None):
    """What the Layers tab shows when the window opens, and why.

    KiCad comes first: the user's choices of last time are used only if the
    KiCad layer types are still the ones seen last time. Returns
    ({layer: use}, reason) with reason 'kicad', 'guessed', 'saved' or 'changed'."""
    now = {n: t for n, t in layers}
    if saved_use and saved_kicad == now and set(saved_use) == set(now):
        return dict(saved_use), "saved"
    use, guessed = layer_use_from_kicad(layers, board_path)
    if saved_use and saved_kicad is not None and saved_kicad != now:
        return use, "changed"
    return use, "guessed" if guessed else "kicad"


# pin names of amplifier inputs: +, -, IN+, IN-, +IN, -IN, INP, INN (not +VIN:
# that is the input of a supply converter)
INPUT_PIN_RE = re.compile(r"^([+-]|[+-]IN\d*|IN\d*[+-]|IN[NP]\d*)$", re.I)
SUPPLY_NET_RE = re.compile(r"^([+-]?\d+V\d*|V(CC|DD|EE|SS|BUS|IN|BAT)\w*|[+-]V\w*)$", re.I)


def board_pads(board_path):
    """Pads of the saved board: [(ref, pad number, pin name, net, pads of the footprint)]."""
    text = Path(board_path).read_text(encoding="utf-8", errors="replace")
    out = []
    starts = [m.start() for m in re.finditer(r"\n\t\(footprint ", text)] + [len(text)]
    for a, b in zip(starts, starts[1:]):
        fp = text[a:b]
        m_ref = re.search(r'\(property "Reference" "([^"]*)"', fp) or re.search(r'\(fp_text reference "([^"]*)"', fp)
        ref = m_ref.group(1) if m_ref else "?"
        pads = re.findall(r'\n\t\t\(pad "([^"]*)"(.*?)\n\t\t\)', fp, re.S)
        for num, body in pads:
            m_net = re.search(r'\(net (?:\d+ )?"([^"]*)"\)', body)
            m_pin = re.search(r'\(pinfunction "([^"]*)"\)', body)
            if m_net:
                out.append((ref, num, m_pin.group(1) if m_pin else "", m_net.group(1), len(pads)))
    return out


def board_nets(board_path):
    """Names of the nets with 2 pads or more (the ones there is something to route)."""
    count = {}
    for _, _, _, net, _ in board_pads(board_path):
        if net and not net.lower().startswith("unconnected"):
            count[net] = count.get(net, 0) + 1
    return sorted(n for n, k in count.items() if k >= 2)


def net_parts(board_path):
    """{net: sorted references of the parts it touches} (for the filters of
    the net list)."""
    out = {}
    for ref, _, _, net, _ in board_pads(board_path):
        if net:
            out.setdefault(net, set()).add(ref)
    return {n: sorted(r) for n, r in out.items()}


def board_er(board_path):
    """Average permittivity (epsilon r) of the dielectrics in the board's
    stack-up, weighted by thickness; None when the board has no stack-up."""
    sys.path.insert(0, str(ENGINE)) if str(ENGINE) not in sys.path else None
    import impedance                             # the engine's stack-up reader
    diel = [d for d in impedance.read_stackup(board_path) if d["kind"] == "dielectric"]
    t = sum(d["t"] for d in diel)
    return sum(d["er"] * d["t"] for d in diel) / t if t else None


def amp_input_pairs(board_path, pairs):
    """The 'pairs' whose two nets go to the + and the - input of the SAME
    component (an amplifier): not a differential pair, coupling them adds
    capacitance between the inputs. Returns [(net a, net b, ref)]."""
    pins = {}                                    # net -> {(ref, pin name)}
    for ref, num, pin, net, npads in board_pads(board_path):
        if npads >= 5 and INPUT_PIN_RE.match(pin.strip()):
            pins.setdefault(net, set()).add((ref, pin.strip()))
    out = []
    for a, b in pairs:
        refs_a = {r for r, _ in pins.get(a, ())}
        refs_b = {r for r, _ in pins.get(b, ())}
        for r in sorted(refs_a & refs_b):
            out.append((a, b, r))
            break
    return out


def suggest_critical(board_path):
    """Nets on amplifier input pins (pin named +, -, IN+ ...) of components
    with 5 pads or more; ground and supply nets are never suggested."""
    out = set()
    for ref, num, pin, net, npads in board_pads(board_path):
        short = net.split("/")[-1]
        if npads >= 5 and INPUT_PIN_RE.match(pin.strip()) and not GROUND_RE.match(short) \
                and not SUPPLY_NET_RE.match(short):
            out.add(net)
    return sorted(out)


PIN_SUPPLY_RE = re.compile(r"^[+-]?V(IN|OUT|CC|DD|EE|BUS|BAT|SYS)\w*$|^[+-]VS$|^VBUS$", re.I)


def supply_nets(board_path):
    """Supply nets of the board: by name (+5V, VCC, 3V3...) or because they
    reach a supply pin (+Vin, VBUS, -Vout...). Ground is not included.
    Returned with the number of pads, most pads first."""
    count, supply = {}, set()
    for ref, num, pin, net, npads in board_pads(board_path):
        short = net.split("/")[-1]
        if not net or GROUND_RE.match(short) or net.lower().startswith("unconnected"):
            continue
        count[net] = count.get(net, 0) + 1
        if SUPPLY_NET_RE.match(short) or re.match(r"^[+-]?\d+V\w*$", short, re.I) \
                or re.search(r"(^|[^A-Z])(\d+V\d*|V\d+V\d*)$", short, re.I) \
                or PIN_SUPPLY_RE.match(pin.strip()):
            supply.add(net)
    return sorted((n for n in supply if count.get(n, 0) >= 2), key=lambda n: (-count[n], n))


def ipc_width(amps, rise_c=10.0, copper_um=35.0, internal=False):
    """Track width (mm) for a current, IPC-2221 (same formula as the engine)."""
    if amps <= 0:
        return 0.0
    k = 0.024 if internal else 0.048
    area_mil2 = (amps / (k * rise_c ** 0.44)) ** (1 / 0.725)
    return area_mil2 / (copper_um / 25.4) * 0.0254


def find_pairs(nets):
    """Differential pairs by name, KiCad's rule: two nets that differ only in
    the last character, '+'/'-' or 'P'/'N'. Returns [(positive, negative)]."""
    names = set(nets)
    return [(n, n[:-1] + neg) for n in sorted(names) for pos, neg in (("+", "-"), ("P", "N"))
            if n.endswith(pos) and len(n) > 1 and n[:-1] + neg in names]


def project_classes(board_path, nets):
    """Net classes of the KiCad project and their nets: {class: [nets]}.

    Read from the .kicad_pro next to the board (explicit assignments and
    patterns). Nets of no class are in 'Default'."""
    pro = Path(board_path).with_suffix(".kicad_pro")
    data = load_json(pro) if pro.exists() else {}
    ns = data.get("net_settings", {})
    classes = [c.get("name") for c in ns.get("classes", []) if c.get("name")]
    assign = ns.get("netclass_assignments") or {}
    patterns = ns.get("netclass_patterns") or []
    out = {c: [] for c in classes}
    for n in nets:
        cls = assign.get(n)
        if isinstance(cls, list):
            cls = cls[0] if cls else None
        if not cls:
            for pat in patterns:
                if fnmatch.fnmatchcase(n, pat.get("pattern", "")):
                    cls = pat.get("netclass")
                    break
        out.setdefault(cls or "Default", []).append(n)
    return {c: sorted(v) for c, v in out.items()}


def library_names():
    """Constraint files shipped with the plugin or extracted on this computer:
    {NAME: file name}."""
    out = {}
    for folder in (ENGINE / "library", ENGINE / "cache"):
        if folder.is_dir():
            for f in sorted(folder.glob("*.json")):
                out[f.stem.upper()] = f.name
    return out


def match_library(value, lib):
    """Library file for a component value ('ADA4817-1ACPZ-R7' -> ADA4817.json),
    the same rule the engine uses. None if nothing matches."""
    v = re.sub(r"[^A-Z0-9]", "", (value or "").upper())
    hits = [n for n in lib if len(n) >= 4 and re.sub(r"[^A-Z0-9]", "", n) in v]
    return lib[max(hits, key=len)] if hits else None


# ---------------------------------------------------------------------------
# work folder and engine process
# ---------------------------------------------------------------------------

def prepare_work(board_path):
    """Copy the board (and its project file) into the work folder next to it.

    The engine only ever sees the copy. Returns a dict with the paths used
    during a run. Files of the previous run are removed; the router options
    of this board are kept."""
    board = Path(board_path)
    work = board.parent / WORK_NAME
    work.mkdir(exist_ok=True)
    copy = work / board.name
    shutil.copy2(board, copy)
    pro = board.with_suffix(".kicad_pro")
    if pro.exists():
        shutil.copy2(pro, work / pro.name)
    paths = {"work": work, "board": copy, "events": work / "events.jsonl", "stop": work / "stop.flag",
             "copper": work / "new_copper.json", "log": work / "run_log.txt",
             "routed": work / (board.stem + "_routed.kicad_pcb"),
             "report": work / (board.stem + "_autoroute_report.html"),
             "has_project": pro.exists()}
    for k in ("events", "stop", "copper", "log", "routed"):
        try:
            paths[k].unlink()
        except OSError:
            pass
    return paths


def engine_command(info, paths, opts):
    """Command line of the whole chain (autoroute.py) for the chosen options.

    opts: {"layer_use": {layer: use}, "critical": [nets], "priority", "passes", "library": bool,
           "constraints": {ref: json path}, "datasheets": {ref: pdf path},
           "backend": "claude-code" | "api" | None}"""
    cmd = [info["path"], str(ENGINE / "autoroute.py"), str(paths["board"]),
           "--events", str(paths["events"]), "--stop-file", str(paths["stop"]),
           "--copper-json", str(paths["copper"]),
           "--priority", opts.get("priority", "signal_first"), "--passes", str(opts.get("passes", 4))]
    for layer, use in opts.get("layer_use", {}).items():
        cmd += [f"--layer-use={layer}={use}"]
    for net in opts.get("critical", []):
        cmd += [f"--critical={net}"]
    for net in opts.get("only", []):
        cmd += [f"--only={net}"]                 # route only the chosen nets
    if opts.get("pair_impedance") and opts.get("pairs"):
        cmd += [f"--pair-impedance={opts['pair_impedance']}"]   # pair width and gap from the stack-up
    if opts.get("user_areas"):
        cmd += [f"--user-areas={opts['user_areas']}"]   # shapes on a User layer guide the router
    for layer, price in opts.get("layer_price", {}).items():
        cmd += [f"--layer-cost={layer}={price}"]
    if opts.get("stitch"):
        cmd += [f"--stitch={opts['stitch']}"]   # stitching vias between the ground planes
    if opts.get("fence"):
        cmd += [f"--edge-fence={opts['fence']}"]   # via fence along the board edge
    if opts.get("return_vias"):
        cmd += ["--return-vias"]                 # a ground via beside every signal via
    if opts.get("thermal_vias"):
        cmd += ["--thermal-vias"]                # vias inside the exposed pads
    if "xtalk_len" in opts:
        cmd += [f"--xtalk-len={opts['xtalk_len']}"]   # 3W rule (0 = off)
    if opts.get("optimize"):
        # every net routed again (2 rounds at most) within the time limit
        cmd += ["--optimize=2", f"--optimize-time={opts['optimize']}"]
    if opts.get("pair_gnd"):
        cmd += [f"--pair-gnd-vias={opts['pair_gnd']}"]   # ground vias along the coupled pairs
    if opts.get("ds_listed"):
        cmd += ["--no-datasheet-critical"]      # they are already in the user's order above
    for layer, net in opts.get("zones", {}).items():
        if net:
            cmd += [f"--zone={layer}={net}"]
    for net, amps in opts.get("currents", {}).items():
        if amps and float(amps) > 0:
            cmd += [f"--current={net}={amps}"]
    for pos, neg in opts.get("pairs", []):
        cmd += [f"--pair={pos},{neg}"]
    for ref, f in opts.get("constraints", {}).items():
        cmd += [f"--constraints={ref}={f}"]
    for ref, f in opts.get("datasheets", {}).items():
        cmd += [f"--datasheet={ref}={f}"]
    if opts.get("backend") and opts.get("datasheets"):
        cmd += ["--backend", opts["backend"]]
    if not opts.get("datasheets"):
        cmd += ["--no-datasheets"]
    if not opts.get("kicad_drc", True):
        cmd += ["--no-kicad-drc"]
    elif opts.get("kicad_cli"):
        cmd += [f"--kicad-cli={opts['kicad_cli']}"]
    if not opts.get("library", True):
        cmd += ["--no-library"]
    return cmd


def datasheet_critical(info, board_path, opts):
    """Nets the datasheets want SHORT ('connect FB to -IN with a short
    trace'), as [(net, constraint id)], for the window's order list.

    The engine is run in list mode on a copy in a temporary folder: it only
    finds the constraints (library and JSON files; no PDF is read, so no
    Claude call) and stops before any routing. About 3 s. None when it
    could not run (then the engine adds those nets by itself, after yours)."""
    import tempfile
    board = Path(board_path)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        copy = tmp / board.name
        shutil.copy2(board, copy)
        pro = board.with_suffix(".kicad_pro")
        if pro.exists():
            shutil.copy2(pro, tmp / pro.name)
        out = tmp / "ds_critical.json"
        cmd = [info["path"], str(ENGINE / "autoroute.py"), str(copy), "--no-datasheets",
               f"--list-datasheet-critical={out}"]
        for ref, f in opts.get("constraints", {}).items():
            cmd += [f"--constraints={ref}={f}"]
        if not opts.get("library", True):
            cmd += ["--no-library"]
        try:
            subprocess.run(cmd, capture_output=True, text=True, timeout=120, cwd=str(tmp),
                           creationflags=NO_WINDOW, env=clean_env(info["kicad"], info["version"]))
            return [tuple(x) for x in json.loads(out.read_text(encoding="utf-8"))]
        except Exception:
            return None


def tune_lengths(info, board_path, nets, target, tolerance):
    """Serpentines for a group of nets on the SAVED board, worked out on a
    copy in a temporary folder (tune_lengths.py of the engine). Returns the
    engine's result: {"target", "nets": {net: {before, after, ok, note}},
    "remove": [...], "add": [...]} or {"error": text}."""
    import tempfile
    board = Path(board_path)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        copy = tmp / board.name
        shutil.copy2(board, copy)
        pro = board.with_suffix(".kicad_pro")
        if pro.exists():
            shutil.copy2(pro, tmp / pro.name)
        out = tmp / "tune.json"
        cmd = [info["path"], str(ENGINE / "tune_lengths.py"), str(copy), f"--out={out}",
               f"--tolerance={tolerance}"]
        cmd += [f"--net={n}" for n in nets]
        if target:
            cmd += [f"--target={target}"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600, cwd=str(tmp),
                           creationflags=NO_WINDOW, env=clean_env(info["kicad"], info["version"]))
        if not out.exists():
            return {"error": (r.stderr or r.stdout or "no result").strip()[-1500:]}
        return json.loads(out.read_text(encoding="utf-8"))


def start_engine(info, paths, opts):
    """Start the routing chain as a separate process (KiCad stays responsive)."""
    return start_logged(engine_command(info, paths, opts), paths["log"],
                        clean_env(info["kicad"], info["version"]), cwd=paths["work"])


def request_stop(paths):
    """Ask the engine to stop cleanly: it finishes the step it is in and
    still writes its result, so nothing of what was routed is lost."""
    Path(paths["stop"]).write_text("stop", encoding="utf-8")


# ---------------------------------------------------------------------------
# progress events -> picture of the board
# ---------------------------------------------------------------------------

class EventReader:
    """Reads the lines the engine appended to the events file since last time.
    A line still being written (no newline yet) is left for the next call."""

    def __init__(self, path):
        self.path, self.pos, self.rest = str(path), 0, b""

    def read(self):
        try:
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                data = f.read()
                self.pos = f.tell()
        except OSError:
            return []
        data = self.rest + data
        lines = data.split(b"\n")
        self.rest = lines.pop()                      # incomplete last line (or empty)
        out = []
        for ln in lines:
            try:
                out.append(json.loads(ln.decode("utf-8")))
            except Exception:
                pass
        return out


class PreviewModel:
    """What the preview shows, kept up to date from the events.

    Static part (never changes during a run): board edge, pads, copper that
    was already on the board. Moving part: the tracks and vias the router
    has placed so far - they appear and disappear as it works."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.layers = []            # copper layer names, top to bottom
        self.box = None             # (x1, y1, x2, y2) in mm
        self.edges = []             # [(x1, y1, x2, y2)]
        self.pads = []              # [{"l": [layer idx], "poly": [[x, y]], "net": str}]
        self.fixed = []             # [(layer idx, x1, y1, x2, y2, width)]
        self.fixed_vias = []        # [(x, y)]
        self.via_size = 0.6
        self.tracks = set()         # {(net, layer idx, x1, y1, x2, y2, width)}
        self.vias = set()           # {(net, x, y)}
        # +1 whenever the static part changes (the preview redraws its background);
        # it keeps growing across runs so an old background is never reused
        self.static_version = getattr(self, "static_version", 0) + 1
        self.step = (0, "")         # (number, name) of the step of the chain
        self.phase = ""             # sub-phase inside the routing step (cleanup, optimization...)
        self.net, self.kind, self.pas = "", "", 1
        self.done, self.total = 0, 0
        self.added = self.removed = 0   # totals, for the status line
        self.end = None             # the router's last event
        self.result = None          # the chain's last event

    def feed(self, ev):
        """Apply one event. Returns True if the picture changed."""
        t = ev.get("t")
        if t == "board":
            self.layers = ev["layers"]
            self.box = tuple(ev["box"])
            self.edges = [tuple(e) for e in ev["edges"]]
            self.pads = ev["pads"]
            self.fixed = [tuple(x) for x in ev["fixed"]]
            self.fixed_vias = [tuple(v) for v in ev["fixed_vias"]]
            self.via_size = ev.get("via", 0.6)
            self.tracks, self.vias = set(), set()
            self.static_version += 1
            return True
        if t == "cu":
            for x in ev["del"]:
                self.tracks.discard(tuple(x))
            for x in ev["add"]:
                self.tracks.add(tuple(x))
            for x in ev["vdel"]:
                self.vias.discard(tuple(x))
            for x in ev["vadd"]:
                self.vias.add(tuple(x))
            self.added += len(ev["add"])
            self.removed += len(ev["del"])
            return True
        if t == "net":
            self.net, self.kind, self.pas = ev["net"], ev["kind"], ev["pass"]
            self.done, self.total = ev["done"], ev["total"]
            return True
        if t == "step":
            self.step = (ev["n"], ev["name"])
            self.phase = ""                     # a new step: no sub-phase yet
        elif t == "phase":
            self.phase = ev["name"]             # what the router is doing inside the step
            return True
        elif t == "end":
            self.end = ev
            self.net = ""
            self.done, self.total = ev["routed"], ev["total"]
            return True
        elif t == "result":
            self.result = ev
        return False


class View:
    """World (mm) <-> screen (pixels) for the preview: fit, zoom, pan."""

    def __init__(self):
        self.scale, self.ox, self.oy = 1.0, 0.0, 0.0

    def fit(self, box, width, height, margin=12):
        """Show the whole board, centred."""
        if not box or width < 2 * margin + 2 or height < 2 * margin + 2:
            return
        bw, bh = max(box[2] - box[0], 1e-3), max(box[3] - box[1], 1e-3)
        self.scale = min((width - 2 * margin) / bw, (height - 2 * margin) / bh)
        self.ox = (width - bw * self.scale) / 2 - box[0] * self.scale
        self.oy = (height - bh * self.scale) / 2 - box[1] * self.scale

    def to_screen(self, x, y):
        return int(round(x * self.scale + self.ox)), int(round(y * self.scale + self.oy))

    def zoom(self, factor, sx, sy):
        """Zoom keeping the point under the mouse where it is."""
        new = min(max(self.scale * factor, 0.5), 2000.0)
        k = new / self.scale
        self.ox = sx - (sx - self.ox) * k
        self.oy = sy - (sy - self.oy) * k
        self.scale = new

    def pan(self, dx, dy):
        self.ox += dx
        self.oy += dy
