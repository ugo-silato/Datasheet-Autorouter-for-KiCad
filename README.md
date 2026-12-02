# Datasheet Autorouter for KiCad

An autorouter plugin for **KiCad 10** that routes the board following the
**layout rules written in the component datasheets**, not just geometry.

<p align="center">
  <a href="https://ko-fi.com/ugosilato"><img src="https://raw.githubusercontent.com/ugo-silato/.github/main/buy-me-a-transistor.svg" alt="Buy me a Transistor"></a>
</p>

> Independent project, not affiliated with or endorsed by the KiCad project.
> **Beta (0.9.x)**: it works on the boards it was tested on, but you may meet cases it does not handle yet.
> Always check the result (it runs KiCad's DRC for you) before you make a board.

![Routing in progress](docs/screenshots/04_route.png)

<details><summary>More screenshots</summary>

| | |
|---|---|
| ![Setup](docs/screenshots/01_setup.png) | ![Constraints from the datasheets](docs/screenshots/02_constraints.png) |
| ![Critical nets](docs/screenshots/03_critical_nets.png) | ![Help](docs/screenshots/05_help.png) |

![Report](docs/screenshots/06_report.png)

</details>

## What makes it different

Most autorouters optimise geometry: they connect the pads and that's it. This one
also tries to respect what the datasheets ask for:

- **Constraints from the datasheets** (optional): for critical parts (regulators,
  MCUs, RF modules, transceivers, crystals, op-amps) the layout rules are extracted
  from the PDF into a JSON file, **every rule with the page it comes from**.
  Explicit values ("50 Ω trace") are kept apart from interpretations
  ("as close as possible" → 2 mm), which are always flagged, and you check them in
  a table before they are used. A small library of verified constraint files ships
  with the plugin.
- **Critical nets first**: nets that must be short (amplifier inputs, feedback,
  crystal) are routed before everything else and never moved afterwards.
- **Ground and power planes**: layer roles (signal / power / ground / crossings),
  pads joined to the planes, optional stitching vias, edge via fence, return vias
  next to signal vias, thermal vias in exposed pads.
- **Differential pairs**: coupled routing with a target impedance computed from the
  stackup (IPC-2141), automatic length matching.
- **3W rule**: signals running side by side for too long are moved apart.
- **Clean tracks**: no 90° corners, no useless bends or staircases, tracks in the
  middle of their corridor, straight exits from fine-pitch pads.
- **Your tracks are never touched**, and the board file is never changed until you
  press *Apply tracks to the board* (and you can undo it).

The goal is **100% of the connections**; when a net cannot be routed the report
says why.

## Requirements

- **KiCad 10** (Windows, Linux, macOS; developed and tested on Windows).
- A **Python 3** with **numpy**, **scipy** and **numba** for the routing engine.
  The plugin finds KiCad's Python or one installed on the computer, and can install
  the missing packages for you (into its own folder, after asking).
- Optional, only to extract constraints from new datasheets: Claude Code, or an
  Anthropic API key in the `ANTHROPIC_API_KEY` environment variable (it is read
  from the environment and never saved by the plugin). You can also extract them
  by hand in a chat and paste the JSON, or route without datasheet constraints.

## Installation

1. Download the repository (green **Code** button → *Download ZIP*) and unzip it.
2. In the KiCad PCB editor: **Tools → External Plugins → Open Plugin Directory**.
3. Copy the folder **`datasheet_autorouter`** there.
4. Restart KiCad. The button appears on the top toolbar and under
   **Tools → External Plugins**.

To update: close KiCad, replace the folder, open KiCad again (KiCad keeps the old
Python code in memory until it is restarted).

## Quick start

1. Save the board (Ctrl+S): the router reads the saved file and works on a copy
   in the folder `autorouter_work` next to the board.
2. Open the plugin and follow the tabs from left to right (*Next >*):
   - **Setup**: language (English / Italiano), routing engine status, kicad-cli.
   - **Constraints**: optional datasheet or constraints file per component.
   - **Layers**: what every copper layer is for (read from KiCad).
   - **Critical nets**, **Differential pairs**: check the suggestions.
   - **Route**: *Start*. The preview shows the tracks as they are made; *Stop*
     keeps what was routed. Then **Apply tracks to the board**.
3. Fill the zones in KiCad (**B**) and look at the report.

Every tab has a *How to* box, the controls have tooltips, and the **Help** tab
explains everything in detail (with drawings).

## Options worth knowing

| Option (Route tab) | Default | What it does |
|---|---|---|
| Keep signals apart (3W rule) | on, 5 mm | moves apart signals side by side closer than 3 track widths for at least this length |
| Final optimization | off | routes every net again and keeps the better version; can take minutes, with a time limit |
| Stitching vias / edge fence / return vias / thermal vias | off | ground plane helpers |
| Router areas on a User layer | none | shapes drawn by hand: no-route areas, no-pour areas, corridors for one net |
| Final check with KiCad's DRC | on | runs `kicad-cli pcb drc` on the result |

## Known limitations

- Two runs on the same board can give different (equally valid) results.
- No BGA fan-out yet; no automatic split planes.
- Some KiCad builds do not answer the Python ratsnest query: the plugin then
  works out the complete nets from the copper itself.
- Small 0.05 mm jogs can remain next to fine-pitch pins whose centres are off the
  routing grid (45°, electrically harmless).

## Command line

The engine also runs without KiCad's window:

```
python datasheet_autorouter/engine/autoroute.py board.kicad_pcb [options]
python datasheet_autorouter/engine/autoroute.py --help
```

## Licence and support

Released under the **GNU General Public License v3.0** (see `LICENSE`).

The plugin is free and complete. If it saves you time, you can support its
development:

[![Buy me a Transistor](https://raw.githubusercontent.com/ugo-silato/.github/main/buy-me-a-transistor.svg)](https://ko-fi.com/ugosilato)

Bug reports and boards it gets wrong are very welcome: open an *Issue* and, if you
can, attach the board (or a cut-down copy) and the HTML report from
`autorouter_work`.

Author: Ugo Silato
