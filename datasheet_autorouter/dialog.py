"""
dialog.py - the plugin window (wxPython).

Tabs:
  Setup          language, which board, which Python runs the engine, Numba install
  Constraints    datasheet constraints per component (library, PDF, JSON, none)
  Layers         what every copper layer is for (any / signal / power / ground)
  Diff. pairs    differential pairs routed as two coupled tracks
  Critical nets  nets to make as short as possible
  Route          options, Start / Stop / Apply, live preview of the tracks
  Report         what the engine printed, link to the full HTML report
  Help           how to prepare the board, keep-out areas, what each tab does

Every choice is saved as soon as it is made (per board), and so are the
language and the size and position of the window (for every board).

The engine runs as a separate process on a COPY of the board. The open
board is changed only by "Apply tracks to the board", after the user confirms.
"""
import os
import re
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

import wx

try:                                   # inside KiCad: part of the plugin package
    from . import runner, i18n, widgets
except ImportError:                    # started on its own, for tests
    import runner
    import i18n
    import widgets
from_i18n = i18n.tr                    # short name used everywhere below
_ = from_i18n

# ---- colours of the preview (close to KiCad's default theme) ---------------
BACKGROUND = (0, 16, 35)
EDGE = (208, 210, 205)
THROUGH_PAD = (200, 170, 60)
CURRENT_NET = (255, 240, 90)
LAYER_COLOURS = {"F.Cu": (200, 52, 52), "B.Cu": (77, 127, 196),
                 "In1.Cu": (127, 200, 127), "In2.Cu": (206, 125, 44)}
SPARE = [(79, 203, 203), (219, 98, 139), (167, 165, 198), (40, 204, 217), (232, 178, 167), (242, 237, 161)]


def layer_colour(name, index):
    """Colour of a copper layer."""
    return LAYER_COLOURS.get(name, SPARE[index % len(SPARE)])


def dim(rgb, k=0.55):
    """A darker shade of a colour (used for copper that was already there)."""
    return tuple(int(c * k) for c in rgb)


# ===========================================================================
# live preview
# ===========================================================================


def _fit_button(b, pad=28):
    """Make a button at least as wide as its label plus some room: on some
    Windows themes wxPython sizes it a little too narrow and cuts the text."""
    try:
        w, h = b.GetTextExtent(b.GetLabel())
        cur = b.GetBestSize()
        b.SetMinSize((max(cur.width, w + pad), cur.height))
    except Exception:
        pass

class Canvas(wx.Panel):
    """Draws the board edge, the pads and the tracks as the router places and
    removes them. Mouse wheel = zoom, drag = move, double click = whole board."""

    def __init__(self, parent, model):
        super().__init__(parent, style=wx.FULL_REPAINT_ON_RESIZE | wx.BORDER_SIMPLE)
        self.model = model
        self.view = runner.View()
        self.hidden = set()            # layer names switched off by the user
        self._fit = True               # fit the board at the next paint
        self._static = None            # bitmap with everything that does not move
        self._static_key = None        # what the bitmap was drawn for
        self._drag = None              # last mouse position while dragging
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.SetMinSize((420, 320))
        self.Bind(wx.EVT_PAINT, self.on_paint)
        self.Bind(wx.EVT_SIZE, self.on_size)
        self.Bind(wx.EVT_MOUSEWHEEL, self.on_wheel)
        self.Bind(wx.EVT_LEFT_DOWN, self.on_down)
        self.Bind(wx.EVT_LEFT_UP, self.on_up)
        self.Bind(wx.EVT_MOTION, self.on_move)
        self.Bind(wx.EVT_LEFT_DCLICK, self.on_fit)
        self.Bind(wx.EVT_MOUSE_CAPTURE_LOST, lambda e: setattr(self, "_drag", None))

    # ---- mouse ---------------------------------------------------------
    def on_size(self, evt):
        self._fit = True               # a new size shows the whole board again
        self.Refresh()
        evt.Skip()

    def on_fit(self, evt):
        self._fit = True
        self.Refresh()

    def on_wheel(self, evt):
        self.view.zoom(1.25 if evt.GetWheelRotation() > 0 else 0.8, evt.GetX(), evt.GetY())
        self.Refresh()

    def on_down(self, evt):
        self._drag = (evt.GetX(), evt.GetY())
        if not self.HasCapture():
            self.CaptureMouse()

    def on_up(self, evt):
        self._drag = None
        if self.HasCapture():
            self.ReleaseMouse()

    def on_move(self, evt):
        if self._drag and evt.Dragging() and evt.LeftIsDown():
            x, y = evt.GetX(), evt.GetY()
            self.view.pan(x - self._drag[0], y - self._drag[1])
            self._drag = (x, y)
            self.Refresh()

    # ---- drawing -------------------------------------------------------
    def _width_px(self, mm):
        """Track width in pixels (never thinner than one pixel)."""
        return max(1, int(round(mm * self.view.scale)))

    def _lines(self, dc, groups):
        """Draw groups of lines: {(colour, width px): [(x1, y1, x2, y2)]}."""
        for (colour, wpx), lines in groups.items():
            dc.SetPen(wx.Pen(wx.Colour(*colour), wpx))
            dc.DrawLineList(lines)

    def _render_static(self, w, h):
        """Bitmap with the edge, the pads and the copper already on the board."""
        m, ts = self.model, self.view.to_screen
        bmp = wx.Bitmap(max(w, 1), max(h, 1))
        dc = wx.MemoryDC(bmp)
        dc.SetBackground(wx.Brush(wx.Colour(*BACKGROUND)))
        dc.Clear()
        n = len(m.layers)
        # copper that was already there: dim, bottom layer first
        for li in range(n - 1, -1, -1):
            if m.layers[li] in self.hidden:
                continue
            col = dim(layer_colour(m.layers[li], li))
            groups = {}
            for l, x1, y1, x2, y2, wd in m.fixed:
                if l == li:
                    groups.setdefault((col, self._width_px(wd)), []).append(ts(x1, y1) + ts(x2, y2))
            self._lines(dc, groups)
        # pads: bottom side first, through-hole pads last (they are on every layer)
        dc.SetPen(wx.TRANSPARENT_PEN)
        order = sorted(m.pads, key=lambda p: (len(p["l"]) > 1, -min(p["l"]) if p["l"] else 0))
        for p in order:
            if not p["l"] or len(p["poly"]) < 3:
                continue
            if len(p["l"]) > 1:
                col = THROUGH_PAD
            else:
                li = p["l"][0]
                if m.layers[li] in self.hidden:
                    continue
                col = layer_colour(m.layers[li], li)
            dc.SetBrush(wx.Brush(wx.Colour(*col)))
            dc.DrawPolygon([ts(x, y) for x, y in p["poly"]])
        # vias already there
        r = max(2, int(m.via_size * self.view.scale / 2))
        dc.SetBrush(wx.Brush(wx.Colour(*dim(THROUGH_PAD, 0.7))))
        for x, y in m.fixed_vias:
            dc.DrawCircle(*ts(x, y), r)
        # board edge and cut-outs
        dc.SetPen(wx.Pen(wx.Colour(*EDGE), 1))
        if m.edges:
            dc.DrawLineList([ts(x1, y1) + ts(x2, y2) for x1, y1, x2, y2 in m.edges])
        dc.SelectObject(wx.NullBitmap)
        return bmp

    def on_paint(self, evt):
        dc = wx.AutoBufferedPaintDC(self)
        w, h = self.GetClientSize()
        m = self.model
        if not m.box:                              # nothing to show yet
            dc.SetBackground(wx.Brush(wx.Colour(*BACKGROUND)))
            dc.Clear()
            dc.SetTextForeground(wx.Colour(150, 160, 175))
            dc.DrawText(_("The preview appears here when the routing starts."), 14, 12)
            return
        if self._fit:
            self.view.fit(m.box, w, h)
            self._fit = False
        v = self.view
        key = (m.static_version, w, h, v.scale, v.ox, v.oy, tuple(sorted(self.hidden)))
        if key != self._static_key:                # redraw the background only when needed
            self._static = self._render_static(w, h)
            self._static_key = key
        dc.DrawBitmap(self._static, 0, 0)
        ts = v.to_screen
        n = len(m.layers)
        cur = []                                   # tracks of the net being routed: drawn last
        for li in range(n - 1, -1, -1):            # bottom layer first, top layer over it
            if m.layers[li] in self.hidden:
                continue
            col = layer_colour(m.layers[li], li)
            groups = {}
            for net, l, x1, y1, x2, y2, wd in m.tracks:
                if l != li:
                    continue
                line = ts(x1, y1) + ts(x2, y2)
                if net == m.net:
                    cur.append((self._width_px(wd), line))
                else:
                    groups.setdefault((col, self._width_px(wd)), []).append(line)
            self._lines(dc, groups)
        groups = {}
        for wpx, line in cur:
            groups.setdefault((CURRENT_NET, wpx), []).append(line)
        self._lines(dc, groups)
        # vias: a disc with a dark hole
        r = max(2, int(m.via_size * v.scale / 2))
        for net, x, y in m.vias:
            sx, sy = ts(x, y)
            dc.SetPen(wx.TRANSPARENT_PEN)
            dc.SetBrush(wx.Brush(wx.Colour(*(CURRENT_NET if net == m.net else THROUGH_PAD))))
            dc.DrawCircle(sx, sy, r)
            dc.SetBrush(wx.Brush(wx.Colour(*BACKGROUND)))
            dc.DrawCircle(sx, sy, max(1, r // 2))
        self._legend(dc)

    def _legend(self, dc):
        """Small legend in the top-left corner of the preview."""
        lines = [(_("Bright = new tracks"), (230, 230, 230)),
                 (_("Dim = tracks already on the board"), (150, 150, 150)),
                 (_("Yellow = net being routed"), CURRENT_NET),
                 (_("Wheel = zoom, drag = move, double click = whole board"), (150, 160, 175))]
        h = dc.GetTextExtent("Ag")[1] + 2
        w = max(dc.GetTextExtent(t)[0] for t, _c in lines) + 12
        dc.SetPen(wx.TRANSPARENT_PEN)
        dc.SetBrush(wx.Brush(wx.Colour(0, 10, 25)))
        dc.DrawRectangle(4, 4, w, h * len(lines) + 8)
        for i, (t, c) in enumerate(lines):
            dc.SetTextForeground(wx.Colour(*c))
            dc.DrawText(t, 10, 8 + i * h)


# ===========================================================================
# the window
# ===========================================================================

ID_RESTART = 5990                      # returned by ShowModal(): reopen the window (new language)
TAB_SETUP, TAB_CONSTRAINTS, TAB_LAYERS, TAB_CRITICAL, TAB_PAIRS, TAB_ROUTE, TAB_LENGTHS, TAB_REPORT, TAB_HELP, \
    TAB_ABOUT = range(10)


class AutorouterDialog(wx.Dialog):
    """Main window. After ShowModal(), 'apply_file' is the JSON with the new
    copper if the user asked to put it on the open board, else None.

    board_path   the .kicad_pcb (as saved on disk)
    components   [(reference, value, number of pads)]
    layers       [(name, KiCad type)] of the open board, or None to read the file
    net_classes  {class: [nets]} known to KiCad, or None to read the project file
    set_layer_types  function {layer: KiCad type} -> error text or None, given
                     by the plugin (None outside KiCad)
    host         plugin object for the open board (apply, undo, state...):
                 given, the window is NOT modal and stays open after Apply"""

    def __init__(self, parent, board_path, components, layers=None, net_classes=None, set_layer_types=None,
                 host=None):
        self.settings = runner.load_json(runner.SETTINGS)          # same for every board
        i18n.set_language(self.settings.get("language", "en"))
        super().__init__(parent, title=_("Datasheet Autorouter for KiCad"), size=(1180, 820),
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER | wx.MAXIMIZE_BOX)
        self.board_path = Path(board_path)
        self.components = components
        self.set_layer_types = set_layer_types
        # host: the plugin's link to the open board when the window is NOT
        # modal (inside KiCad). None = modal (tests, old behaviour): then
        # 'apply_file' is read by the caller after the window closes.
        self.host = host
        self.on_restart = None                 # set by the plugin: reopen after a change of language
        self.route_state = None                # the board as it was when the routing started
        self.apply_file = None
        self.work = self.board_path.parent / runner.WORK_NAME
        self.bfile = self.work / "plugin_settings.json"             # this board's choices
        self.bs = runner.load_json(self.bfile)
        self.engine = self.settings.get("engine")      # chosen interpreter (dict from runner.probe)
        self.infos = []                                # every interpreter found
        self.model = runner.PreviewModel()
        self.reader = None                             # reads the engine's events
        self.proc = None                               # the engine process while it runs
        self.install = None                            # the pip process while it runs
        self.paths = None                              # files of the current / last run
        self.t0 = 0.0
        self.stop_asked = False
        self.loading = True                            # no saving while the controls are filled
        self.assigned = {r: tuple(v) for r, v in self.bs.get("assigned", {}).items()}   # ref -> (kind, path)
        self.layers = layers or runner.copper_layers(self.board_path)
        self.nets = runner.board_nets(self.board_path)
        self.classes = net_classes if net_classes else runner.project_classes(self.board_path, self.nets)

        book = wx.Notebook(self)
        self.book = book
        book.AddPage(self._page_setup(book), _("Setup"))
        book.AddPage(self._page_constraints(book), _("Constraints"))
        book.AddPage(self._page_layers(book), _("Layers"))
        book.AddPage(self._page_critical(book), _("Critical nets"))
        book.AddPage(self._page_pairs(book), _("Differential pairs"))
        book.AddPage(self._page_route(book), _("Route"))
        book.AddPage(self._page_lengths(book), _("Lengths"))
        book.AddPage(self._page_report(book), _("Report"))
        book.AddPage(self._page_help(book), _("Help"))
        book.AddPage(self._page_about(book), _("About"))
        book.Bind(wx.EVT_NOTEBOOK_PAGE_CHANGED, self.on_page)

        # bottom row: previous / next tab, close
        self.btn_prev = wx.Button(self, label=_("< Previous"))
        self.btn_next = wx.Button(self, label=_("Next >"))
        btn_close = wx.Button(self, wx.ID_CLOSE, _("Close"))
        self.btn_prev.Bind(wx.EVT_BUTTON, lambda e: self.go(-1))
        self.btn_next.Bind(wx.EVT_BUTTON, lambda e: self.go(+1))
        btn_close.Bind(wx.EVT_BUTTON, lambda e: self.Close())
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(self.btn_prev, 0, wx.ALL, 6)
        row.Add(self.btn_next, 0, wx.ALL, 6)
        # status row: how many nets, how many complete, how many to route
        self.lbl_nets = wx.StaticText(self, label="")
        row.Add(self.lbl_nets, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 18)
        row.AddStretchSpacer()
        row.Add(btn_close, 0, wx.ALL, 6)
        top = wx.BoxSizer(wx.VERTICAL)
        top.Add(book, 1, wx.EXPAND | wx.ALL, 6)
        top.Add(row, 0, wx.EXPAND)
        self.SetSizer(top)

        self.timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self.on_timer, self.timer)
        self.Bind(wx.EVT_CLOSE, self.on_close)
        self.Bind(wx.EVT_ACTIVATE, self.on_activate)
        self._restore_geometry()
        book.SetSelection(min(int(self.bs.get("tab", 0)), book.GetPageCount() - 1))
        self._shine_run(book.GetSelection() == TAB_ABOUT)   # opened straight on About
        self._update_nav()
        self._connected = None                   # nets complete on the board (from KiCad), None = unknown
        self._refresh_connected()
        self._status_row()
        self._show_engine()
        self.loading = False
        self._save()
        if not self.engine or not os.path.isfile(self.engine.get("path", "")):
            wx.CallAfter(self.on_check, None)      # first time: look for a Python right away

    # ------------------------------------------------------------------
    # small helpers for the explanations
    # ------------------------------------------------------------------
    def _tip(self, ctrl, text):
        """Explanation shown when the mouse rests on a control (tooltip)."""
        try:
            ctrl.SetToolTip(_(text))
        except Exception:
            pass

    def _steps(self, page, text):
        """A framed 'How to' box with the numbered steps of a tab."""
        box = wx.StaticBoxSizer(wx.VERTICAL, page, _("How to"))
        t = wx.StaticText(page, label=text)
        t.SetForegroundColour(widgets.accent("steps"))
        box.Add(t, 0, wx.ALL, 6)
        return box

    # ------------------------------------------------------------------
    # saving: every choice at once, window size and position at the end
    # ------------------------------------------------------------------
    def _save(self, evt=None):
        """Write this board's choices (called on every change)."""
        if evt is not None:
            evt.Skip()
        if getattr(self, "_no_save", False):
            return                               # just reset: nothing to write
        if self.loading:
            return
        self.bs.update(self._options(), assigned={r: list(v) for r, v in self.assigned.items()},
                       layer_kicad={n: t for n, t in self.layers}, tab=self.book.GetSelection(),
                       critical_checked=self._checked_items(), critical_order=list(self.crit_order),
                       ds_removed=sorted(self.ds_removed),
                       stitch_on=self.chk_stitch.GetValue(), stitch_mm=round(self.spn_stitch.GetValue(), 2),
                       stitch_freq=round(self.spn_freq.GetValue(), 0),
                       fence_on=self.chk_fence.GetValue(), fence_mm=round(self.spn_fence.GetValue(), 2),
                       return_on=self.chk_return.GetValue(), thermal_on=self.chk_thermal.GetValue(),
                       optimize_on=self.chk_opt.GetValue(), optimize_s=int(self.spn_opt.GetValue()),
                       xtalk_on=self.chk_xt.GetValue(), xtalk_mm=round(self.spn_xt.GetValue(), 1),
                       layer_price={n: round(sp.GetValue(), 2) for n, sp in self.spn_price.items()},
                       pair_impedance=round(self.spn_zdiff.GetValue(), 1),
                       pair_gnd_on=self.chk_pgnd.GetValue(), pair_gnd_mm=round(self.spn_pgnd.GetValue(), 2),
                       only_nets=list(self.only_nets), only_on=self.cho_only.GetSelection() == 1,
                       user_areas=self.cho_areas.GetStringSelection() if self.cho_areas.GetSelection() > 0 else "",
                       pair_list=[list(x) for x in self.pair_list])
        self.bs.pop("constraints", None)       # derived from 'assigned', not stored twice
        self.bs.pop("datasheets", None)
        try:
            self.work.mkdir(exist_ok=True)
        except OSError:
            return
        runner.save_json(self.bfile, self.bs)

    def _save_global(self):
        if getattr(self, "_no_save", False):
            return                               # just reset: nothing to write
        """Settings shared by all boards: language, engine, window rectangle."""
        if not self.IsMaximized() and not self.IsIconized():
            x, y = self.GetPosition()
            w, h = self.GetSize()
            self.settings["window"] = [x, y, w, h]
        self.settings["maximized"] = bool(self.IsMaximized())
        runner.save_json(runner.SETTINGS, self.settings)

    def _restore_geometry(self):
        """Put the window back where it was, if that place is still on a screen."""
        rect = self.settings.get("window")
        if rect and len(rect) == 4:
            x, y, w, h = rect
            if wx.Display.GetFromPoint(wx.Point(x + 40, y + 20)) != wx.NOT_FOUND:
                self.SetSize(x, y, max(w, 700), max(h, 500))
            else:
                self.SetSize(max(w, 700), max(h, 500))
                self.CentreOnParent()
        else:
            self.CentreOnParent()
        if self.settings.get("maximized"):
            self.Maximize()

    # ------------------------------------------------------------------
    # tab navigation
    # ------------------------------------------------------------------
    def go(self, step):
        """Previous / next tab."""
        i = self.book.GetSelection() + step
        if 0 <= i < self.book.GetPageCount():
            self.book.SetSelection(i)
        self._update_nav()
        self._save()

    def on_page(self, evt):
        evt.Skip()
        if evt.GetSelection() == TAB_CRITICAL:
            wx.CallAfter(self.read_ds_critical)
        wx.CallAfter(self._update_nav)
        wx.CallAfter(self._save)
        self._shine_run(evt.GetSelection() == TAB_ABOUT)   # the shine only while About is shown

    def _shine_run(self, on):
        """Start the shine when the About tab is shown, stop it otherwise (no
        work for a tab nobody is looking at)."""
        t = getattr(self, "_shine_timer", None)
        if t is None or not getattr(self, "_shine", None):
            return
        if on and not t.IsRunning():
            self._shine_pos = 0
            t.Start(35)                          # about 28 frames per second (the loop lasts ~1.2 s)
        elif not on and t.IsRunning():
            t.Stop()
            try:
                self._shine_btn.SetBitmapLabel(self._shine[0])   # back to the plain picture
            except Exception:
                pass

    def _on_shine(self, evt):
        """One step of the shine: next frame of the sweep, then a pause."""
        n = len(self._shine)
        pause = 85                               # steps of 35 ms = about 3 s between two loops
        k = self._shine_pos
        try:
            if k < n:
                self._shine_btn.SetBitmapLabel(self._shine[k])
            elif k == n:
                self._shine_btn.SetBitmapLabel(self._shine[0])   # band gone: plain button
        except Exception:
            self._shine_timer.Stop()             # button destroyed: stop quietly
            return
        self._shine_pos = (k + 1) % (n + pause)

    def _update_nav(self):
        i = self.book.GetSelection()
        self.btn_prev.Enable(i > 0)
        self.btn_next.Enable(i < self.book.GetPageCount() - 1)

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------
    def _page_setup(self, book):
        page = wx.Panel(book)
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(self._steps(page, _(
            "1. Save the board in KiCad (Ctrl+S): the router reads the saved file.\n"
            "2. Check that the routing engine says READY. If not, press 'Install the missing packages'.\n"
            "3. Check that kicad-cli is found (for the final check). Then go on with 'Next >'.")),
            0, wx.EXPAND | wx.ALL, 8)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(wx.StaticText(page, label=_("Language")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        codes = list(i18n.LANGUAGES)
        self.cho_lang = widgets.ChoiceBox(page, choices=[i18n.LANGUAGES[c] for c in codes])
        self.cho_lang.SetSelection(codes.index(i18n.language()))
        self.cho_lang.Bind(wx.EVT_CHOICE, self.on_language)
        self._tip(self.cho_lang, "Language of this window. The window reopens in the new language.")
        row.Add(self.cho_lang, 0)
        s.Add(row, 0, wx.ALL, 8)
        s.Add(wx.StaticLine(page), 0, wx.EXPAND | wx.ALL, 4)
        s.Add(wx.StaticText(page, label=_("Board:  {path}", path=self.board_path)), 0, wx.ALL, 8)
        note = wx.StaticText(page, label=_(
            "The router reads the board AS LAST SAVED on disk: save it (Ctrl+S) before starting.\n"
            "It works on a copy in the folder '{work}' next to the board. Your board is changed only\n"
            "when you press 'Apply tracks to the board', and tracks already on the board are never touched.",
            work=runner.WORK_NAME))
        s.Add(note, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        s.Add(wx.StaticLine(page), 0, wx.EXPAND | wx.ALL, 4)
        s.Add(wx.StaticText(page, label=_("Routing engine")), 0, wx.LEFT | wx.TOP, 8)
        self.lbl_engine = wx.StaticText(page, label="")
        s.Add(self.lbl_engine, 0, wx.ALL, 8)
        row = wx.BoxSizer(wx.HORIZONTAL)
        self.btn_check = wx.Button(page, label=_("Check again"))
        self.btn_install = wx.Button(page, label=_("Install the missing packages"))
        self.btn_choose = wx.Button(page, label=_("Choose another Python..."))
        self.btn_check.Bind(wx.EVT_BUTTON, self.on_check)
        self._tip(self.btn_check, "Looks again for a Python that can run the routing engine "
                                  "(KiCad's own or one installed on the computer).")
        self.btn_install.Bind(wx.EVT_BUTTON, self.on_install)
        self._tip(self.btn_install, "Downloads numpy, scipy and Numba into the plugin folder (asks first). "
                                    "Nothing else on the computer changes.")
        self.btn_choose.Bind(wx.EVT_BUTTON, self.on_choose)
        self._tip(self.btn_choose, "Point at a python.exe of your choice.")
        for b in (self.btn_check, self.btn_install, self.btn_choose):
            _fit_button(b)
            row.Add(b, 0, wx.RIGHT, 6)
        s.Add(row, 0, wx.LEFT | wx.BOTTOM, 8)
        # kicad-cli for the final check
        s.Add(wx.StaticLine(page), 0, wx.EXPAND | wx.ALL, 4)
        row = wx.BoxSizer(wx.HORIZONTAL)
        self.lbl_cli = wx.StaticText(page, label="")
        b_cli = wx.Button(page, label=_("Choose kicad-cli..."))
        b_cli.Bind(wx.EVT_BUTTON, self.on_choose_cli)
        self._tip(b_cli, "kicad-cli is in KiCad's 'bin' folder, e.g. C:\\Program Files\\KiCad\\10.0\\bin\\kicad-cli.exe")
        row.Add(self.lbl_cli, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        _fit_button(b_cli)                       # the whole label visible, in every language
        row.Add(b_cli, 0)
        s.Add(row, 0, wx.EXPAND | wx.ALL, 8)
        self.kicad_cli = runner.find_kicad_cli(self.settings.get("kicad_cli"))
        self._show_cli()
        self.txt_setup = wx.TextCtrl(page, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_DONTWRAP)
        s.Add(self.txt_setup, 1, wx.EXPAND | wx.ALL, 8)
        page.SetSizer(s)
        return page

    def _show_cli(self):
        self.lbl_cli.SetLabel(_("kicad-cli (KiCad's DRC for the final check): {path}",
                                path=self.kicad_cli or _("NOT FOUND - the final check with KiCad's DRC is skipped")))

    def on_choose_cli(self, evt):
        """Let the user point at kicad-cli (in KiCad's 'bin' folder)."""
        wild = "kicad-cli (kicad-cli.exe)|kicad-cli.exe|*|*" if os.name == "nt" else "*|*"
        with wx.FileDialog(self, _("Choose kicad-cli..."), wildcard=wild,
                           style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST) as fd:
            if fd.ShowModal() != wx.ID_OK:
                return
            self.settings["kicad_cli"] = fd.GetPath()
        self.kicad_cli = runner.find_kicad_cli(self.settings["kicad_cli"])
        runner.save_json(runner.SETTINGS, self.settings)
        self._show_cli()

    def on_language(self, evt):
        """Store the new language; the window is rebuilt to show it."""
        code = list(i18n.LANGUAGES)[self.cho_lang.GetSelection()]
        if code == i18n.language():
            return
        self.settings["language"] = code
        self._save_global()
        if self.proc is not None or self.install is not None:
            return                                 # busy: the language changes next time
        i18n.set_language(code)                    # the question already in the new language
        if wx.MessageBox(_("The new language is used from the next time the window opens. Reopen it now?"),
                         _("Datasheet Autorouter for KiCad"), wx.YES_NO | wx.ICON_QUESTION, self) == wx.YES:
            self._save()
            self.timer.Stop()
            self._end(ID_RESTART)

    def _show_engine(self):
        """Write the state of the engine on the Setup tab."""
        e = self.engine
        kind = runner.usable(e)
        if kind == "fast":
            head = _("READY - compiled search (Numba)")
        elif kind == "slow":
            head = _("USABLE BUT SLOW - Numba is missing (about 20 times slower). Press 'Install the missing packages'.")
        elif e:
            head = _("NOT READY - numpy / scipy are missing. Press 'Install the missing packages'.")
        else:
            head = _("NOT READY - no Python found. Press 'Check again' or 'Choose another Python...'.")
        self.lbl_engine.SetLabel(head + (f"\n{_(e.get('label', ''))}: {e['path']}\n{runner.describe(e)}" if e else ""))
        self.btn_install.Enable(bool(e) and kind != "fast" and self.install is None)
        if self.infos:
            self.txt_setup.SetValue(_("Python interpreters found:") + "\n\n" + "\n".join(
                f"{_(i.get('label', ''))}\n   {i['path']}\n   {runner.describe(i)}\n" for i in self.infos))
        self.Layout()

    def on_check(self, evt, forced=None):
        """Look for the interpreters and choose one (takes a few seconds)."""
        busy = wx.BusyCursor()
        try:
            self.engine, self.infos = runner.find_engine_python(forced or self.settings.get("forced"))
        finally:
            del busy
        self.settings["engine"] = self.engine
        runner.save_json(runner.SETTINGS, self.settings)
        self._show_engine()

    def on_choose(self, evt):
        """Let the user point at a python executable."""
        wild = "Python (python*.exe)|python*.exe|*|*" if os.name == "nt" else "*|*"
        with wx.FileDialog(self, _("Choose the Python interpreter"), wildcard=wild,
                           style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST) as fd:
            if fd.ShowModal() != wx.ID_OK:
                return
            path = fd.GetPath()
        self.settings["forced"] = path
        self.on_check(None, forced=path)
        if not self.engine or self.engine["path"] != path:
            wx.MessageBox(_("That Python could not be used (it does not start, or numpy / scipy are missing and "
                            "nothing was installed yet). Another one was chosen instead, if available."),
                          _("Datasheet Autorouter for KiCad"), wx.OK | wx.ICON_WARNING, self)

    def on_install(self, evt):
        """Install numpy, scipy and Numba into the plugin's own folder."""
        if not self.engine or self.install is not None:
            return
        target = runner.deps_dir(self.engine["version"])
        ask = wx.MessageBox(_(
            "The routing engine needs three Python packages: numpy, scipy and Numba.\n\n"
            "They will be downloaded from the internet (about 150 MB) and installed ONLY in this folder:\n{target}\n\n"
            "using this Python:\n{python}\n\n"
            "Nothing else on the computer is changed, and no administrator rights are needed. "
            "Deleting that folder removes them.\n\nInstall now?", target=target, python=self.engine["path"]),
            _("Datasheet Autorouter for KiCad"), wx.YES_NO | wx.ICON_QUESTION, self)
        if ask != wx.YES:
            return
        self.install_log = runner.HERE / "install_log.txt"
        try:
            self.install = runner.start_logged(runner.install_command(self.engine), self.install_log,
                                               runner.clean_env(self.engine["kicad"]))
        except Exception as err:
            wx.MessageBox(_("Could not start the installation:\n{err}", err=err), _("Datasheet Autorouter for KiCad"),
                          wx.OK | wx.ICON_ERROR, self)
            return
        self.btn_install.Disable()
        self.txt_setup.SetValue(_("Installing... (this takes a few minutes)") + "\n")
        self.timer.Start(250)

    def _poll_install(self):
        """Called by the timer while pip runs: show its output, finish."""
        if self.install is None:
            return
        self.txt_setup.SetValue(_("Installing... (this takes a few minutes)") + "\n\n"
                                + runner.tail(self.install_log, 14))
        code = self.install.poll()
        if code is None:
            return
        self.install = None
        if self.proc is None:
            self.timer.Stop()
        log = runner.tail(self.install_log, 30)
        self.on_check(None)                        # see what the interpreter has now
        self.txt_setup.SetValue((_("Installation finished.") if code == 0 else
                                 _("INSTALLATION FAILED - the text below says why.")) + "\n\n" + log)

    # ------------------------------------------------------------------
    # Constraints
    # ------------------------------------------------------------------
    def _page_constraints(self, book):
        page = wx.Panel(book)
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(self._steps(page, _(
            "1. Look at the last column: components found in the library already have their constraints.\n"
            "2. For another component: select its row, then 'Datasheet (PDF)...' or 'Constraints file (JSON)...'.\n"
            "3. Nothing to do? Go on: the components without constraints follow the general rules.")),
            0, wx.EXPAND | wx.ALL, 8)
        s.Add(wx.StaticText(page, label=_(
            "Layout constraints come from the components' datasheets: decoupling capacitors close to the right pins,\n"
            "nets without vias, keep-out areas, track widths... They are OPTIONAL: a component without them is routed\n"
            "with the general rules (net classes, clearance, board edge).\n\n"
            "For each component the last column says where its constraints come from:\n"
            "  library    a ready-made file shipped with the plugin, found from the component value\n"
            "  datasheet  a PDF you chose, read with Claude when the routing starts\n"
            "  file       a constraints file (JSON) you chose, e.g. one extracted with Claude in a chat\n"
            "  none       general rules only\n"
            "Select a row and use the buttons. What you choose always wins over the library.")), 0, wx.ALL, 8)
        self.lst = widgets.TableList(page)
        for i, (title, width) in enumerate(((_("Ref"), 70), (_("Value"), 230), (_("Pads"), 60),
                                            (_("Constraints"), 560))):
            self.lst.InsertColumn(i, title, width=width)
        s.Add(self.lst, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        row = wx.BoxSizer(wx.HORIZONTAL)
        for label, handler in ((_("Datasheet (PDF)..."), lambda e: self.on_assign("pdf")),
                               (_("Constraints file (JSON)..."), lambda e: self.on_assign("json")),
                               (_("Remove"), lambda e: self.on_assign(None))):
            b = wx.Button(page, label=label)
            b.Bind(wx.EVT_BUTTON, handler)
            self._tip(b, {"pdf": "The datasheet of the selected component, read with Claude when the routing starts.",
                          "json": "A constraints file already made (e.g. extracted with Claude in a chat).",
                          None: "The selected component goes back to the library, or to the general rules."}[
                              "pdf" if b.GetLabel() == _("Datasheet (PDF)...") else
                              "json" if b.GetLabel() == _("Constraints file (JSON)...") else None])
            row.Add(b, 0, wx.RIGHT, 6)
        s.Add(row, 0, wx.ALL, 8)
        self.chk_library = wx.CheckBox(page, label=_("Use the built-in library (matched to the component value)"))
        self.chk_library.SetValue(self.bs.get("library", True))
        self.chk_library.Bind(wx.EVT_CHECKBOX, lambda e: (self._fill_components(), self._save()))
        s.Add(self.chk_library, 0, wx.LEFT | wx.BOTTOM, 8)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(wx.StaticText(page, label=_("Read datasheets (PDF) with:")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self.cho_backend = widgets.ChoiceBox(page, choices=[_("Claude Code (installed on this computer)"),
                                                    _("Anthropic API key (ANTHROPIC_API_KEY)")])
        self.cho_backend.SetSelection(1 if self.bs.get("backend") == "api" else 0)
        self.cho_backend.Bind(wx.EVT_CHOICE, self._save)
        row.Add(self.cho_backend, 0)
        s.Add(row, 0, wx.LEFT | wx.BOTTOM, 8)
        page.SetSizer(s)
        self._fill_components()
        return page

    def _fill_components(self):
        """Fill the list: components with 5 pads or more, and where their
        constraints come from."""
        lib = runner.library_names() if self.chk_library.GetValue() else {}
        self.lst.DeleteAllItems()
        self.rows = []
        for ref, value, pads in self.components:
            if pads < 5 and ref not in self.assigned:
                continue
            if ref in self.assigned:
                kind, path = self.assigned[ref]
                src = _("file: {name}", name=path) if kind == "json" else _("datasheet: {name}", name=path)
            else:
                hit = runner.match_library(value, lib)
                src = _("library: {name}", name=hit) if hit else _("(none - general rules)")
            i = self.lst.InsertItem(self.lst.GetItemCount(), ref)
            self.lst.SetItem(i, 1, value)
            self.lst.SetItem(i, 2, str(pads))
            self.lst.SetItem(i, 3, src)
            self.rows.append(ref)

    def on_assign(self, kind):
        """Give the selected component a PDF / a JSON, or remove what it has."""
        i = self.lst.GetFirstSelected()
        if i < 0:
            wx.MessageBox(_("Select a component in the list first."), _("Datasheet Autorouter for KiCad"), wx.OK, self)
            return
        ref = self.rows[i]
        if kind is None:
            self.assigned.pop(ref, None)
        else:
            wild = "JSON (*.json)|*.json" if kind == "json" else "PDF (*.pdf)|*.pdf"
            with wx.FileDialog(self, _("File for {ref}", ref=ref), wildcard=wild,
                               style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST) as fd:
                if fd.ShowModal() != wx.ID_OK:
                    return
                self.assigned[ref] = (kind, fd.GetPath())
        self._fill_components()
        self._save()

    # ------------------------------------------------------------------
    # Layers
    # ------------------------------------------------------------------
    def _page_layers(self, book):
        page = wx.ScrolledWindow(book)              # a long page: it scrolls
        page.SetScrollRate(0, 12)
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(self._steps(page, _(
            "1. In the 'Use' column say what each copper layer is for (they start from the layer types set in KiCad).\n"
            "2. Optional: on a 'power' layer choose a supply that becomes a copper ZONE instead of tracks.\n"
            "3. Optional: write the currents of the supplies that stay as tracks.\n"
            "4. Read the warnings in red, if any, before starting.")), 0, wx.EXPAND | wx.ALL, 8)
        s.Add(wx.StaticText(page, label=_(
            "What every copper layer is for:\n"
            "  signal     signals go here\n"
            "  power      supply nets go here, as tracks (or as a zone, see the last column)\n"
            "  ground     a ground plane: no tracks at all (the router adds a GND zone if the layer has none)\n"
            "  crossings  a ground plane that a track may cross, only when there is no other way, as short as possible\n"
            "  any        no preference\n"
            "F.Cu and B.Cu always carry components: the short tracks to the pads of that side are always allowed there.\n"
            "Signal and power are preferences, not walls: a net may still use another layer when there is no "
            "other way.")), 0, wx.ALL, 8)
        self.lbl_layer_src = wx.StaticText(page, label="")
        f = self.lbl_layer_src.GetFont()
        self.lbl_layer_src.SetFont(f.Italic() if hasattr(f, "Italic") else f)
        s.Add(self.lbl_layer_src, 0, wx.LEFT | wx.RIGHT, 8)
        self.supplies = runner.supply_nets(self.board_path)
        grid = wx.FlexGridSizer(cols=5, vgap=6, hgap=18)
        for title in (_("Layer"), _("Type in KiCad"), _("Use"), _("Supply as a copper zone"), _("Price")):
            t = wx.StaticText(page, label=title)
            t.SetFont(t.GetFont().Bold())
            grid.Add(t)
        self.cho_use = {}
        self.cho_zone = {}
        self.spn_price = {}
        for name, typ in self.layers:
            grid.Add(wx.StaticText(page, label=name), 0, wx.ALIGN_CENTER_VERTICAL)
            grid.Add(wx.StaticText(page, label=typ), 0, wx.ALIGN_CENTER_VERTICAL)
            c = widgets.ChoiceBox(page, choices=runner.USES)
            c.Bind(wx.EVT_CHOICE, self.on_use_change)
            self._tip(c, "signal: signals.  power: supplies (tracks or a zone).  ground: ground plane, no tracks.  "
                         "crossings: ground plane that a track may cross when there is no other way.  any: no preference.")
            self.cho_use[name] = c
            grid.Add(c)
            z = widgets.ChoiceBox(page, choices=[_("(tracks)")] + self.supplies)
            saved = self.bs.get("zones", {}).get(name)
            z.SetSelection(self.supplies.index(saved) + 1 if saved in self.supplies else 0)
            z.Bind(wx.EVT_CHOICE, self.on_zone_change)
            self._tip(z, "Only on a 'power' layer: the chosen supply becomes a copper zone covering the board on this "
                         "layer. Its pads get a short track and a via down to it.")
            self.cho_zone[name] = z
            grid.Add(z)
            # the user's price of the layer: 1 = normal, 3 = only if really needed
            sp = wx.SpinCtrlDouble(page, min=0.5, max=10.0, inc=0.5,
                                   initial=float(self.bs.get("layer_price", {}).get(name, 1.0)))
            sp.SetDigits(1)
            sp.Bind(wx.EVT_SPINCTRLDOUBLE, self._save)
            self._tip(sp, "How much the router pays to use this layer. 1 = normal. 2-3 = only when it saves a "
                          "long detour. 0.5 = preferred. Applies on top of the use chosen beside it.")
            self.spn_price[name] = sp
            grid.Add(sp)
        s.Add(grid, 0, wx.ALL, 12)
        # warnings about the set-up (zones of the user, ground pads, planes cut by tracks)
        self.board_zones = runner.zones_by_layer(self.board_path)
        self.gnd_side = runner.gnd_pads_per_side(self.board_path)
        self.lbl_layer_warn = wx.StaticText(page, label="")
        self.lbl_layer_warn.SetForegroundColour(widgets.accent("warn"))
        s.Add(self.lbl_layer_warn, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        row = wx.BoxSizer(wx.HORIZONTAL)
        b_read = wx.Button(page, label=_("Read again from KiCad"))
        self._tip(b_read, "Shows again the purposes that follow from the layer types set in KiCad "
                          "(Board Setup > Board Stackup).")
        b_read.Bind(wx.EVT_BUTTON, self.on_layers_reload)
        self.btn_layers_save = wx.Button(page, label=_("Save the layer types in KiCad"))
        self.btn_layers_save.Bind(wx.EVT_BUTTON, self.on_layers_save)
        self._tip(self.btn_layers_save, "Writes these purposes as layer types in the open board "
                                        "(then save the board with Ctrl+S).")
        if self.set_layer_types is None:
            self.btn_layers_save.Disable()
            self.btn_layers_save.SetToolTip(_("Only available when the window is opened from KiCad."))
        row.Add(b_read, 0, wx.RIGHT, 6)
        row.Add(self.btn_layers_save, 0)
        s.Add(row, 0, wx.LEFT | wx.BOTTOM, 12)
        s.Add(wx.StaticText(page, label=_(
            "Saved in KiCad as:  signal -> signal,  power -> mixed,  ground -> power (KiCad's name for a plane layer).\n"
            "'any' has no KiCad type: it is saved as 'signal' and read back as 'signal'; 'crossings' is saved as "
            "'power'\nand read back as 'ground'.")), 0, wx.LEFT | wx.BOTTOM, 12)
        # supply zones
        s.Add(wx.StaticLine(page), 0, wx.EXPAND | wx.ALL, 4)
        s.Add(wx.StaticText(page, label=_(
            "A supply net can be a copper ZONE on a power layer instead of tracks: each capacitor and part gets a short\n"
            "track and a via down to the zone, an IC supply pin is joined to its decoupling capacitor (the via goes at the\n"
            "capacitor). The other nets avoid that layer; if they still cut the zone in pieces, the pieces are joined\n"
            "with tracks. One zone per layer. In KiCad press B to fill the zones.")), 0, wx.ALL, 8)
        b_rails = wx.Button(page, label=_("Zones for the main rails"))
        b_rails.Bind(wx.EVT_BUTTON, self.on_main_rails)
        self._tip(b_rails, "Each 'power' layer gets as zone the supply with most pads that is not used yet.")
        s.Add(b_rails, 0, wx.LEFT | wx.BOTTOM, 12)
        # supply currents
        s.Add(wx.StaticLine(page), 0, wx.EXPAND | wx.ALL, 4)
        s.Add(wx.StaticText(page, label=_("Supply currents (A)")), 0, wx.LEFT | wx.TOP, 8)
        s.Add(wx.StaticText(page, label=_(
            "The tracks of a supply net are made at least as wide as its current needs (IPC-2221, outer layer,\n"
            "35 um copper, 10 C rise). 0 = use the net class width.")), 0, wx.ALL, 8)
        cur = wx.FlexGridSizer(cols=6, vgap=4, hgap=10)
        self.spn_cur, self.lbl_cur = {}, {}
        saved_cur = self.bs.get("currents", {})
        for net in self.supplies[:12]:
            cur.Add(wx.StaticText(page, label=net.split("/")[-1]), 0, wx.ALIGN_CENTER_VERTICAL)
            sp = wx.SpinCtrlDouble(page, min=0.0, max=50.0, inc=0.1, initial=float(saved_cur.get(net, 0.0)))
            sp.SetDigits(1)
            sp.Bind(wx.EVT_SPINCTRLDOUBLE, self.on_current)
            self._tip(sp, "Current of this supply in ampere: its tracks are made at least as wide as it needs "
                          "(IPC-2221). 0 = width of the net class.")
            self.spn_cur[net] = sp
            cur.Add(sp)
            lb = wx.StaticText(page, label="", size=(110, -1))
            self.lbl_cur[net] = lb
            cur.Add(lb, 0, wx.ALIGN_CENTER_VERTICAL)
        if not self.supplies:
            cur.Add(wx.StaticText(page, label=_("No supply net found.")))
        s.Add(cur, 0, wx.LEFT | wx.BOTTOM, 12)
        page.SetSizer(s)
        self._current_hints()
        use, why = runner.initial_layer_use(self.layers, self.board_path, self.bs.get("layer_use"),
                                            self.bs.get("layer_kicad"))
        self._set_layers(use, why)
        return page

    def _set_layers(self, use, why):
        """Show the layer purposes and where they come from."""
        for n, c in self.cho_use.items():
            c.SetStringSelection(use.get(n, "any"))
        self._layer_warn()
        self.lbl_layer_src.SetLabel({
            "kicad": _("Values read from the layer types of the KiCad board."),
            "saved": _("Your choices from last time (the KiCad layer types have not changed since)."),
            "changed": _("The KiCad layer types have changed since last time: values read again from KiCad."),
            "guessed": _("The KiCad layer types are all 'signal' (KiCad's default): ground planes guessed from "
                         "the GND zones and from the inner layers.")}[why])

    def on_use_change(self, evt):
        """A zone makes sense only on a power layer: other layers go back to tracks."""
        for n, c in self.cho_use.items():
            if c.GetStringSelection() != "power":
                self.cho_zone[n].SetSelection(0)
        self._layer_warn()
        self._save()

    def on_zone_change(self, evt):
        self._layer_warn()
        self._save()

    def _layer_warn(self):
        """Write in red what does not fit in the layer set-up."""
        use = {n: c.GetStringSelection() for n, c in self.cho_use.items()}
        zones = {n: (z.GetStringSelection() if z.GetSelection() > 0 else None) for n, z in self.cho_zone.items()}
        lines = []
        for kind, layer, a, b in runner.layer_warnings(self.layers, use, zones, self.board_zones, self.gnd_side):
            if kind == "zone_over":
                lines.append(_("{layer} already has your zone of {other}: the zone {net} gets a higher priority and "
                               "covers it (in KiCad your zone fills only what is left). Remove or shrink your zone "
                               "if you want the layer all for {net}.", layer=layer, other=b, net=a))
            elif kind == "cut_ground":
                lines.append(_("{layer} has your GND zone but is set to '{use}': tracks routed there cut the ground "
                               "plane. Use 'ground', or 'crossings' to allow only short crossings.",
                               layer=layer, use=use.get(layer, "")))
            elif kind == "gnd_vias":
                lines.append(_("{layer} becomes a supply zone: its {n} GND pads are joined to the inner ground plane "
                               "with a short track and a via each.", layer=layer, n=a))
        self.lbl_layer_warn.SetLabel("\n".join("! " + x for x in lines))
        try:
            self.lbl_layer_warn.Wrap(900)
        except Exception:
            pass
        self.Layout()

    def on_main_rails(self, evt):
        """Each power layer gets as zone the supply net with most pads not yet used."""
        used = set()
        for n, c in self.cho_use.items():
            if c.GetStringSelection() != "power":
                self.cho_zone[n].SetSelection(0)
                continue
            net = next((x for x in self.supplies if x not in used), None)
            if net:
                used.add(net)
                self.cho_zone[n].SetSelection(self.supplies.index(net) + 1)
        self._save()

    def on_current(self, evt):
        self._current_hints()
        self._save()

    def _current_hints(self):
        """Width needed for each current, next to it (same formula as the engine)."""
        for net, sp in self.spn_cur.items():
            a = sp.GetValue()
            self.lbl_cur[net].SetLabel(_("needs {w} mm", w=f"{runner.ipc_width(a):.2f}") if a > 0 else "")

    def on_layers_reload(self, evt):
        use, guessed = runner.layer_use_from_kicad(self.layers, self.board_path)
        self._set_layers(use, "guessed" if guessed else "kicad")
        self._save()

    def on_layers_save(self, evt):
        """Write the purposes as KiCad layer types on the open board."""
        if self.set_layer_types is None:
            return
        types = {n: runner.USE_TO_KICAD[c.GetStringSelection()] for n, c in self.cho_use.items()}
        lines = "\n".join(f"{n}:  {self.cho_use[n].GetStringSelection()}  ->  {t}" for n, t in types.items())
        if wx.MessageBox(_("Set these layer types on the open board?\n\n{lines}\n\nThen save the board (Ctrl+S) "
                           "to keep them.", lines=lines), _("Datasheet Autorouter for KiCad"),
                         wx.YES_NO | wx.ICON_QUESTION, self) != wx.YES:
            return
        err = self.set_layer_types(types)
        if err:
            wx.MessageBox(_("The layer types could not be set:\n{err}", err=err), _("Datasheet Autorouter for KiCad"),
                          wx.OK | wx.ICON_ERROR, self)
            return
        # KiCad now has these types: what is shown is the same as KiCad
        self.layers = [(n, types[n]) for n, _t in self.layers]
        self._save()
        wx.MessageBox(_("Layer types set on the open board. Save it (Ctrl+S) to keep them."),
                      _("Datasheet Autorouter for KiCad"), wx.OK | wx.ICON_INFORMATION, self)

    # ------------------------------------------------------------------
    # Critical nets
    # ------------------------------------------------------------------
    def _page_critical(self, book):
        page = wx.Panel(book)
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(self._steps(page, _(
            "1. Tick on the left the net classes or the single nets that must be as short as possible "
            "(or press 'Suggest').\n"
            "2. On the right, put them in order: the first one is routed first and gets the straightest path.\n"
            "   The nets the datasheets want short are added there by themselves (marked 'datasheet'):\n"
            "   move them like the others, or 'Remove' the ones you do not want.\n"
            "3. Go on to the next tab.")), 0, wx.EXPAND | wx.ALL, 8)
        s.Add(wx.StaticText(page, label=_(
            "Critical nets are made AS SHORT AS POSSIBLE: they are routed first, on the empty board, they are never\n"
            "moved to make room for other nets, and they may change layer freely when that makes them shorter\n"
            "(a short track with a via is better than a long detour). Use them for amplifier inputs, feedback,\n"
            "clocks, RF... Tick a net class (all its nets) or single nets.")), 0, wx.ALL, 8)
        # left: the net classes with nets first, then every net; right: the order
        self.crit_items = [("class", c) for c in sorted(self.classes)
                           if c != "Default" and self.classes[c]] + [("net", n) for n in self.nets]
        labels = [self._crit_label(x) for x in self.crit_items]
        cols = wx.BoxSizer(wx.HORIZONTAL)
        left = wx.BoxSizer(wx.VERTICAL)
        left.Add(wx.StaticText(page, label=_("Nets and net classes")), 0, wx.BOTTOM, 2)
        self.lst_crit = widgets.CheckList(page, choices=labels)
        self._tip(self.lst_crit, "Tick a net (or a whole net class) to make it critical.")
        checked = set(self.bs.get("critical_checked", []))
        for i, (k, v) in enumerate(self.crit_items):
            if f"{k}:{v}" in checked:
                self.lst_crit.Check(i, True)
        self.lst_crit.Bind(wx.EVT_CHECKLISTBOX, self.on_crit_change)
        left.Add(self.lst_crit, 1, wx.EXPAND)
        cols.Add(left, 1, wx.EXPAND | wx.RIGHT, 8)
        right = wx.BoxSizer(wx.VERTICAL)
        right.Add(wx.StaticText(page, label=_("Order of priority (first = most important)")), 0, wx.BOTTOM, 2)
        # the order: what was saved, then the ticked items not in it yet
        # the datasheet nets ('ds:NET') are kept too: they are checked against
        # the constraints the first time this tab is opened
        self.ds_found = {}                       # net -> constraint id (last reading)
        self.ds_listed = False                   # True once the reading worked
        self.ds_busy = False                     # a reading runs in the background
        self.ds_sig = None                       # constraints the reading was made with
        self.ds_removed = set(self.bs.get("ds_removed", []))
        saved = [x for x in self.bs.get("critical_order", []) if x in checked or x.startswith("ds:")]
        self.crit_order = saved + [x for x in self._checked_items() if x not in saved]
        self.lst_order = widgets.PlainList(page, choices=[self._crit_label(tuple(x.split(":", 1))) for x in self.crit_order])
        self.lst_order.Bind(wx.EVT_LISTBOX_DCLICK, lambda e: self.on_crit_remove(None))
        self._tip(self.lst_order, "The first net is routed first and gets the straightest path; when two critical "
                                  "nets are in each other's way, the lower one gives way.")
        right.Add(self.lst_order, 1, wx.EXPAND)
        btns = wx.BoxSizer(wx.HORIZONTAL)
        for label, step, tip in ((_("To the top"), -999, "Move the selected net to the top of the order."),
                                 (_("Up"), -1, "Move the selected net one place up."),
                                 (_("Down"), 1, "Move the selected net one place down."),
                                 (_("To the bottom"), 999, "Move the selected net to the bottom of the order.")):
            b = wx.Button(page, label=label)
            b.Bind(wx.EVT_BUTTON, lambda e, k=step: self.on_crit_move(k))
            self._tip(b, tip)
            btns.Add(b, 0, wx.RIGHT, 4)
        b_rem = wx.Button(page, label=_("Remove"))
        b_rem.Bind(wx.EVT_BUTTON, self.on_crit_remove)
        self._tip(b_rem, "Take the selected net out of the critical ones. A datasheet net stays out "
                         "until you press 'Read the datasheets again'.")
        btns.Add(b_rem, 0, wx.LEFT, 8)
        right.Add(btns, 0, wx.TOP, 4)
        cols.Add(right, 1, wx.EXPAND)
        s.Add(cols, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        row = wx.BoxSizer(wx.HORIZONTAL)
        b_sug = wx.Button(page, label=_("Suggest (amplifier inputs)"))
        b_sug.Bind(wx.EVT_BUTTON, self.on_crit_suggest)
        self._tip(b_sug, "Ticks the nets on pins named +, -, IN+, IN-, +IN, -IN, INP, INN of components with "
                         "5 pads or more.")
        b_clr = wx.Button(page, label=_("Clear all"))
        b_clr.Bind(wx.EVT_BUTTON, self.on_crit_clear)
        b_ds = wx.Button(page, label=_("Read the datasheets again"))
        b_ds.Bind(wx.EVT_BUTTON, lambda e: self.read_ds_critical(force=True))
        self._tip(b_ds, "Looks again in the constraints for the nets the datasheets want short and puts back "
                        "the ones you removed.")
        b_sel = wx.Button(page, label=_("From the KiCad selection"))
        b_sel.Bind(wx.EVT_BUTTON, self.on_crit_selection)
        self._tip(b_sel, "Select tracks, pads or footprints in the editor, then press here: their nets are "
                         "ticked and put at the top of the priority order.")
        if self.host is None:
            b_sel.Disable()
        row.Add(b_sel, 0, wx.RIGHT, 6)
        row.Add(b_sug, 0, wx.RIGHT, 6)
        row.Add(b_clr, 0, wx.RIGHT, 6)
        row.Add(b_ds, 0, wx.RIGHT, 18)
        self.lbl_crit = wx.StaticText(page, label="")
        row.Add(self.lbl_crit, 0, wx.ALIGN_CENTER_VERTICAL)
        s.Add(row, 0, wx.ALL, 8)
        page.SetSizer(s)
        self._crit_count()
        return page

    def _crit_label(self, item):
        """Text of a row: a net class with its number of nets, or a net name."""
        k, v = item
        if k == "ds":                            # added by the datasheet
            cid = getattr(self, "ds_found", {}).get(v)
            return v + "   - " + (_("datasheet {id}", id=cid) if cid else _("datasheet"))
        return _("Net class: {name}  ({n} nets)", name=v, n=len(self.classes.get(v, []))) if k == "class" else v

    def _checked_items(self):
        """Ticked rows as 'class:NAME' / 'net:NAME' (what is saved)."""
        return [f"{k}:{v}" for i, (k, v) in enumerate(self.crit_items) if self.lst_crit.IsChecked(i)]

    def critical_nets(self):
        """Every critical net, IN THE ORDER OF PRIORITY: the ordered items,
        a net class expanded into its nets (in place)."""
        out = []
        for x in self.crit_order:
            k, v = x.split(":", 1)                  # 'class', 'net' or 'ds' (datasheet)
            for n in (self.classes.get(v, []) if k == "class" else [v]):
                if n not in out:
                    out.append(n)
        return out

    def _order_refresh(self, select=None):
        """Bring the order list in line with the ticks (new ticks at the end)
        and with the datasheet nets (new ones at the end, removed ones out,
        and out when the same net is also ticked by hand)."""
        ticked = self._checked_items()
        hand = {x[4:] for x in ticked if x.startswith("net:")}

        def ds_ok(x):
            net = x[3:]
            if net in hand or net in self.ds_removed:
                return False
            return net in self.ds_found or not self.ds_listed     # not read yet: keep what was saved
        ds_new = [f"ds:{n}" for n in self.ds_found]
        self.crit_order = [x for x in self.crit_order if (x in ticked) or (x.startswith("ds:") and ds_ok(x))] + \
            [x for x in ticked if x not in self.crit_order] + \
            [x for x in ds_new if x not in self.crit_order and ds_ok(x)]
        self.lst_order.Set([self._crit_label(tuple(x.split(":", 1))) for x in self.crit_order])
        if select is not None and 0 <= select < len(self.crit_order):
            self.lst_order.SetSelection(select)

    def on_crit_move(self, step):
        """Up / down / top / bottom for the selected row of the order."""
        i = self.lst_order.GetSelection()
        if i < 0 or i >= len(self.crit_order):
            return
        item = self.crit_order.pop(i)
        j = max(0, min(len(self.crit_order), i + step))
        self.crit_order.insert(j, item)
        self._order_refresh(select=j)
        self._save()

    def _crit_count(self):
        n = len(self.critical_nets())
        text = _("{n} critical nets", n=n)
        if n > 12:
            text += "  -  " + _("Too many critical nets make them fight each other: keep them few.")
        self.lbl_crit.SetLabel(text)

    def on_crit_change(self, evt):
        self._order_refresh()
        self._crit_count()
        self._save()

    def on_crit_suggest(self, evt):
        """Tick the nets on amplifier input pins."""
        found = set(runner.suggest_critical(self.board_path))
        if not found:
            wx.MessageBox(_("No amplifier input found (no pin named +, -, IN+, IN-...)."), _("Datasheet Autorouter for KiCad"),
                          wx.OK, self)
            return
        for i, (k, v) in enumerate(self.crit_items):
            if k == "net" and v in found:
                self.lst_crit.Check(i, True)
        self.on_crit_change(None)

    def on_crit_selection(self, evt):
        """Nets of what is selected in the KiCad editor: ticked and moved to
        the top of the order, in the order they come."""
        try:
            nets = self.host.selected_nets() if self.host else []
        except Exception:
            nets = []
        nets = [n for n in nets if ("net", n) in self.crit_items]
        if not nets:
            wx.MessageBox(_("Nothing usable is selected in the editor: select tracks, pads or footprints of the "
                            "nets you want first."), _("Datasheet Autorouter for KiCad"), wx.OK | wx.ICON_INFORMATION, self)
            return
        for i, item in enumerate(self.crit_items):
            if item[0] == "net" and item[1] in nets:
                self.lst_crit.Check(i, True)
        self._order_refresh()
        top = [f"net:{n}" for n in nets]
        self.crit_order = top + [x for x in self.crit_order if x not in top and x not in [f"ds:{n}" for n in nets]]
        self._order_refresh(select=0)
        self._crit_count()
        self._save()

    def on_crit_remove(self, evt):
        """Take the selected row out: a ticked item is unticked, a datasheet
        net is remembered as removed (until the datasheets are read again)."""
        i = self.lst_order.GetSelection()
        if i < 0 or i >= len(self.crit_order):
            return
        k, v = self.crit_order[i].split(":", 1)
        if k == "ds":
            self.ds_removed.add(v)
        else:
            for j, item in enumerate(self.crit_items):
                if item == (k, v):
                    self.lst_crit.Check(j, False)
        self._order_refresh(select=min(i, len(self.crit_order) - 2))
        self._crit_count()
        self._save()

    def _ds_signature(self):
        """What the datasheet reading depends on: the constraint files and the library switch."""
        return (tuple(sorted((r, str(p)) for r, (k, p) in self.assigned.items() if k == "json")),
                self.chk_library.GetValue())

    def read_ds_critical(self, force=False):
        """Ask the engine which nets the datasheets want short and put them in
        the order list. Done when the tab is opened (if the constraints have
        changed since last time) or with the button (force: removed nets back).
        It runs IN THE BACKGROUND (a few seconds): the window stays usable and
        the nets appear in the list when they are ready."""
        if self.ds_busy:
            return                               # a reading is already running
        if not force and self.ds_sig == self._ds_signature():
            return
        if runner.usable(self.engine) is None or not self.board_path.exists():
            return                               # the engine will add them by itself
        if force:
            self.ds_removed = set()
        self.ds_busy = True
        self.lbl_crit.SetLabel(_("Reading the datasheets..."))
        engine, path, opts, sig = self.engine, self.board_path, self._options(), self._ds_signature()

        def work():
            """Background thread: only the engine call, no window access."""
            try:
                found = runner.datasheet_critical(engine, path, opts)
            except Exception:
                found = None
            wx.CallAfter(self._ds_done, found, sig)
        import threading
        threading.Thread(target=work, daemon=True).start()

    def _ds_done(self, found, sig):
        """Back in the window thread: put the datasheet nets in the list."""
        try:
            self.ds_busy = False
        except RuntimeError:
            return                               # the window was closed meanwhile
        if found is None:
            self.ds_listed = False               # fall back: the engine adds them after yours
        else:
            self.ds_found = {n: cid for n, cid in found}
            self.ds_listed = True
            self.ds_sig = sig
            self._order_refresh()
            self._save()
        self._crit_count()

    def on_crit_clear(self, evt):
        for i in range(len(self.crit_items)):
            self.lst_crit.Check(i, False)
        self.on_crit_change(None)

    # ------------------------------------------------------------------
    # Differential pairs
    # ------------------------------------------------------------------
    def _page_pairs(self, book):
        page = wx.Panel(book)
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(self._steps(page, _(
            "1. Set width and gap of the pairs in KiCad: Board Setup > Net Classes, 'DP Width' and 'DP Gap'.\n"
            "2. Tick the pairs to route coupled ('Tick all the pairs found', or one by one; add missing ones below).\n"
            "3. Never tick two nets with a high voltage between them.")), 0, wx.EXPAND | wx.ALL, 8)
        s.Add(wx.StaticText(page, label=_(
            "A differential pair (USB D+/D-, Ethernet, LVDS...) is routed as two tracks side by side at constant\n"
            "distance, on one layer, from one component to the next; only the short legs to the pads are separate.\n"
            "Width and gap come from the net class of the pair (KiCad: Board Setup > Net Classes, 'DP Width' and\n"
            "'DP Gap'): set them there for the impedance you need (e.g. 90 ohm for USB).\n"
            "Pairs are found by name, like KiCad does: two nets that differ only in the last character, + / - or P / N.")),
            0, wx.ALL, 8)
        warn = wx.StaticText(page, label=_(
            "WARNING: do not couple nets that carry a high voltage between them (e.g. the two inputs of a 500 V probe):\n"
            "two tracks at a fraction of a millimetre need the right insulation distance, not the pair gap."))
        warn.SetForegroundColour(widgets.accent("warn"))
        s.Add(warn, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        # the list: pairs found by name, then the ones added by hand last time
        found = runner.find_pairs(self.nets)
        saved = [tuple(x) for x in self.bs.get("pair_list", [])]
        self.pair_list = list(dict.fromkeys(saved + [x for x in found if x not in saved]))
        self.lst_pairs = widgets.CheckList(page, choices=[f"{a}   /   {b}" for a, b in self.pair_list])
        ticked = {tuple(x) for x in self.bs.get("pairs", [])}
        for i, pr in enumerate(self.pair_list):
            if pr in ticked:
                self.lst_pairs.Check(i, True)
        self.lst_pairs.Bind(wx.EVT_CHECKLISTBOX, self.on_pairs_change)
        s.Add(self.lst_pairs, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        row = wx.BoxSizer(wx.HORIZONTAL)
        b_all = wx.Button(page, label=_("Tick all the pairs found"))
        b_all.Bind(wx.EVT_BUTTON, self.on_pairs_all)
        b_del = wx.Button(page, label=_("Remove the selected pair"))
        b_del.Bind(wx.EVT_BUTTON, self.on_pairs_remove)
        row.Add(b_all, 0, wx.RIGHT, 6)
        row.Add(b_del, 0, wx.RIGHT, 18)
        self.lbl_pairs = wx.StaticText(page, label="")
        row.Add(self.lbl_pairs, 0, wx.ALIGN_CENTER_VERTICAL)
        s.Add(row, 0, wx.ALL, 8)
        # target impedance: width and gap from the stack-up of the board
        row_z = wx.BoxSizer(wx.HORIZONTAL)
        row_z.Add(wx.StaticText(page, label=_("Differential impedance (ohm), 0 = from the net class")), 0,
                  wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self.spn_zdiff = wx.SpinCtrlDouble(page, min=0.0, max=200.0, inc=5.0,
                                           initial=float(self.bs.get("pair_impedance", 0.0)))
        self.spn_zdiff.SetDigits(0)
        self.spn_zdiff.Bind(wx.EVT_SPINCTRLDOUBLE, self._save)
        self._tip(self.spn_zdiff, "E.g. 90 for USB, 100 for Ethernet and LVDS. Width and gap are worked out from the "
                                  "stack-up of the board (Board Setup > Board Stackup: thicknesses and epsilon_r) "
                                  "with the usual formulas; the pairs then stay on the outer layers. Check the result "
                                  "with your PCB maker's impedance table.")
        row_z.Add(self.spn_zdiff, 0)
        s.Add(row_z, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        # ground vias on both sides of the coupled part of the pairs
        row_g = wx.BoxSizer(wx.HORIZONTAL)
        self.chk_pgnd = wx.CheckBox(page, label=_("Ground vias along the pairs, one every (mm)"))
        self.chk_pgnd.SetValue(self.bs.get("pair_gnd_on", False))
        self._tip(self.chk_pgnd, "Ground vias on both sides of the coupled tracks: a close return path and a screen "
                                 "from the nearby signals. Only where two ground planes overlap, never at pads or "
                                 "inside parts; on a crowded board they go where there is room.")
        self.chk_pgnd.Bind(wx.EVT_CHECKBOX, lambda e: (self.spn_pgnd.Enable(self.chk_pgnd.GetValue()), self._save()))
        self.spn_pgnd = wx.SpinCtrlDouble(page, min=1.0, max=20.0, inc=0.5,
                                          initial=float(self.bs.get("pair_gnd_mm", 3.0)))
        self.spn_pgnd.SetDigits(1)
        self.spn_pgnd.Enable(self.chk_pgnd.GetValue())
        self.spn_pgnd.Bind(wx.EVT_SPINCTRLDOUBLE, self._save)
        row_g.Add(self.chk_pgnd, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        row_g.Add(self.spn_pgnd, 0)
        s.Add(row_g, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        # adding a pair by hand: two nets
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(wx.StaticText(page, label=_("Add a pair:")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self.cho_pair_a = widgets.ChoiceBox(page, choices=self.nets)
        self.cho_pair_b = widgets.ChoiceBox(page, choices=self.nets)
        b_add = wx.Button(page, label=_("Add"))
        b_add.Bind(wx.EVT_BUTTON, self.on_pairs_add)
        row.Add(self.cho_pair_a, 1, wx.RIGHT, 6)
        row.Add(wx.StaticText(page, label="/"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        row.Add(self.cho_pair_b, 1, wx.RIGHT, 6)
        row.Add(b_add, 0)
        s.Add(row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        if not found:
            s.Add(wx.StaticText(page, label=_("No pair found by name: add them by hand below.")), 0, wx.LEFT, 8)
        page.SetSizer(s)
        self._pairs_count()
        return page

    def checked_pairs(self):
        """The ticked pairs: [(positive net, negative net)]."""
        return [list(pr) for i, pr in enumerate(self.pair_list) if self.lst_pairs.IsChecked(i)]

    def _pairs_count(self):
        text = _("{n} pairs ticked", n=len(self.checked_pairs()))
        # a 'pair' made of the + and - inputs of one amplifier: warn in red
        try:
            bad = runner.amp_input_pairs(self.board_path, self.checked_pairs())
        except Exception:
            bad = []
        if bad:
            a, b, ref = bad[0]
            text += "   " + _("WARNING: {a} / {b} are the + and - inputs of {ref}, not a differential pair: coupling "
                              "them adds capacitance between the inputs. Make them critical nets instead.",
                              a=a, b=b, ref=ref)
            self.lbl_pairs.SetForegroundColour(widgets.accent("warn"))
        else:
            try:                                 # back to the normal text colour
                self.lbl_pairs.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_WINDOWTEXT))
            except Exception:
                pass
        self.lbl_pairs.SetLabel(text)
        self.lbl_pairs.Wrap(700)

    def _pairs_rebuild(self, keep):
        """Refill the list after adding / removing a pair, keeping the ticks."""
        self.lst_pairs.Set([f"{a}   /   {b}" for a, b in self.pair_list])
        for i, pr in enumerate(self.pair_list):
            self.lst_pairs.Check(i, pr in keep)

    def on_pairs_change(self, evt):
        self._pairs_count()
        self._save()

    def on_pairs_all(self, evt):
        found = set(runner.find_pairs(self.nets))
        for i, pr in enumerate(self.pair_list):
            if pr in found:
                self.lst_pairs.Check(i, True)
        self.on_pairs_change(None)

    def on_pairs_add(self, evt):
        a, b = self.cho_pair_a.GetStringSelection(), self.cho_pair_b.GetStringSelection()
        if not a or not b or a == b:
            wx.MessageBox(_("Choose two different nets."), _("Datasheet Autorouter for KiCad"), wx.OK, self)
            return
        keep = {tuple(x) for x in self.checked_pairs()} | {(a, b)}
        if (a, b) not in self.pair_list:
            self.pair_list.append((a, b))
        self._pairs_rebuild(keep)
        self.on_pairs_change(None)

    def on_pairs_remove(self, evt):
        i = self.lst_pairs.GetSelection()
        if i < 0 or i >= len(self.pair_list):
            return
        keep = {tuple(x) for x in self.checked_pairs()}
        self.pair_list.pop(i)
        self._pairs_rebuild(keep)
        self.on_pairs_change(None)

    # ------------------------------------------------------------------
    # Route
    # ------------------------------------------------------------------
    def _page_route(self, book):
        page = wx.Panel(book)
        # the column of controls scrolls when the window is low (nothing is cut)
        lp = wx.ScrolledWindow(page, style=wx.VSCROLL)
        lp.SetScrollRate(0, 12)
        left = wx.BoxSizer(wx.VERTICAL)
        left.Add(self._steps(lp, _("1. Start.\n2. Watch; Stop if you\n    do not like it.\n"
                                     "3. Read the result,\n    then 'Apply'.")), 0, wx.EXPAND | wx.BOTTOM, 8)
        left.Add(wx.StaticText(lp, label=_("Priority")), 0, wx.BOTTOM, 2)
        self.cho_priority = widgets.ChoiceBox(lp, choices=[_("Signals first"), _("Power first")])
        self.cho_priority.SetSelection(1 if self.bs.get("priority") == "power_first" else 0)
        self.cho_priority.Bind(wx.EVT_CHOICE, self._save)
        self._tip(self.cho_priority, "Which nets get the direct paths first: signals (supplies go around them) or "
                                     "supplies. Critical nets and pairs always come first.")
        left.Add(self.cho_priority, 0, wx.EXPAND | wx.BOTTOM, 10)
        left.Add(wx.StaticText(lp, label=_("Retries on incomplete nets")), 0, wx.BOTTOM, 2)
        self.spn_passes = wx.SpinCtrl(lp, min=1, max=8, initial=int(self.bs.get("passes", 4)))
        self.spn_passes.Bind(wx.EVT_SPINCTRL, self._save)
        self._tip(self.spn_passes, "How many rounds over the nets still incomplete. More = fewer open nets, but longer.")
        left.Add(self.spn_passes, 0, wx.EXPAND | wx.BOTTOM, 2)
        hint = wx.StaticText(lp, label=_(
            "After the first round over all the nets, the nets still\nincomplete are tried again, each time moving other\n"
            "nets more boldly. This is the total number of rounds.\nMore = fewer open nets, but longer."))
        hint.SetForegroundColour(widgets.accent("hint"))
        left.Add(hint, 0, wx.BOTTOM, 12)
        # stitching vias between the ground planes (never at the pads)
        self.chk_stitch = wx.CheckBox(lp, label=_("Stitching vias between the ground planes"))
        self.chk_stitch.SetValue(self.bs.get("stitch_on", False))
        self._tip(self.chk_stitch, "Vias on a square grid all over the board that tie the ground planes together "
                                   "(inner planes and outer pours). Never at the pads: pads inside the ground pour "
                                   "of their layer need nothing.")
        self.chk_stitch.Bind(wx.EVT_CHECKBOX, lambda e: (self.spn_stitch.Enable(self.chk_stitch.GetValue()),
                                                         self._save()))
        left.Add(self.chk_stitch, 0, wx.BOTTOM, 2)
        row_s = wx.BoxSizer(wx.HORIZONTAL)
        row_s.Add(wx.StaticText(lp, label=_("Grid spacing (mm)")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self.spn_stitch = wx.SpinCtrlDouble(lp, min=2.0, max=30.0, inc=0.5,
                                            initial=float(self.bs.get("stitch_mm", 10.0)))
        self.spn_stitch.SetDigits(1)
        self.spn_stitch.Enable(self.chk_stitch.GetValue())
        self.spn_stitch.Bind(wx.EVT_SPINCTRLDOUBLE, self._save)
        self._tip(self.spn_stitch, "Distance between the stitching vias. Proposed: 10 mm (enough up to a few "
                                   "hundred MHz); 5 mm for fast signals. Smaller = more vias.")
        row_s.Add(self.spn_stitch, 0)
        left.Add(row_s, 0, wx.BOTTOM, 4)
        # the spacing proposed from the highest frequency on the board: a
        # twentieth of the wavelength in the board material (lambda/20)
        row_f = wx.BoxSizer(wx.HORIZONTAL)
        row_f.Add(wx.StaticText(lp, label=_("from max frequency (MHz)")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self.spn_freq = wx.SpinCtrlDouble(lp, min=1.0, max=20000.0, inc=10.0,
                                          initial=float(self.bs.get("stitch_freq", 500.0)))
        self.spn_freq.SetDigits(0)
        self._tip(self.spn_freq, "The highest frequency on the board, harmonics included (a 100 MHz clock: about "
                                 "500 MHz). The grid spacing becomes a twentieth of the wavelength in the board "
                                 "(lambda/20), between 2 and 30 mm.")
        b_freq = wx.Button(lp, label=_("Propose"), style=wx.BU_EXACTFIT)
        b_freq.Bind(wx.EVT_BUTTON, self.on_freq_spacing)
        row_f.Add(self.spn_freq, 0, wx.RIGHT, 4)
        row_f.Add(b_freq, 0)
        left.Add(row_f, 0, wx.BOTTOM, 8)
        # a row of ground vias along the board edge
        self.chk_fence = wx.CheckBox(lp, label=_("Via fence along the board edge"))
        self.chk_fence.SetValue(self.bs.get("fence_on", False))
        self._tip(self.chk_fence, "Ground vias in a row all along the edge of the board (and around the cut-outs): "
                                  "they keep the fields inside the board. Never at the pads or inside parts, only "
                                  "where two ground planes overlap.")
        self.chk_fence.Bind(wx.EVT_CHECKBOX, lambda e: (self.spn_fence.Enable(self.chk_fence.GetValue()),
                                                        self._save()))
        left.Add(self.chk_fence, 0, wx.BOTTOM, 2)
        row_e = wx.BoxSizer(wx.HORIZONTAL)
        row_e.Add(wx.StaticText(lp, label=_("One via every (mm)")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self.spn_fence = wx.SpinCtrlDouble(lp, min=1.0, max=20.0, inc=0.5,
                                           initial=float(self.bs.get("fence_mm", 5.0)))
        self.spn_fence.SetDigits(1)
        self.spn_fence.Enable(self.chk_fence.GetValue())
        self.spn_fence.Bind(wx.EVT_SPINCTRLDOUBLE, self._save)
        self._tip(self.spn_fence, "Distance between the vias of the fence; usually half the stitching spacing. "
                                  "The row is 1 mm inside the edge.")
        row_e.Add(self.spn_fence, 0)
        left.Add(row_e, 0, wx.BOTTOM, 6)
        # a ground via beside every signal via
        self.chk_return = wx.CheckBox(lp, label=_("Ground via beside each signal via"))
        self.chk_return.SetValue(self.bs.get("return_on", False))
        self._tip(self.chk_return, "When a signal changes layer, its return current must change ground plane too: "
                                   "a ground via within 1.5 mm gives it a short way (less noise, cleaner fast "
                                   "signals).")
        self.chk_return.Bind(wx.EVT_CHECKBOX, self._save)
        left.Add(self.chk_return, 0, wx.BOTTOM, 6)
        # thermal vias in the exposed pads
        self.chk_thermal = wx.CheckBox(lp, label=_("Thermal vias in the exposed pads"))
        self.chk_thermal.SetValue(self.bs.get("thermal_on", False))
        self._tip(self.chk_thermal, "A grid of vias inside the big pad under QFN/DFN/PowerPAD chips (when it belongs "
                                    "to a ground plane): heat and current go down to the plane. Check with your "
                                    "maker whether vias in pads must be filled.")
        self.chk_thermal.Bind(wx.EVT_CHECKBOX, self._save)
        left.Add(self.chk_thermal, 0, wx.BOTTOM, 12)
        # 3W rule: signals not side by side for long
        row_x = wx.BoxSizer(wx.HORIZONTAL)
        self.chk_xt = wx.CheckBox(lp, label=_("Keep signals apart (3W rule) from"))
        self.chk_xt.SetValue(self.bs.get("xtalk_on", True))
        self._tip(self.chk_xt, "Two signals running side by side closer than 3 track widths (centre to centre) "
                               "disturb each other (crosstalk). At the end the router moves them apart where "
                               "they run together for at least this many mm; the ones it cannot separate are "
                               "listed in the report. Coupled pairs are not touched: they must run together.")
        self.spn_xt = wx.SpinCtrlDouble(lp, min=1.0, max=50.0, inc=1.0, initial=float(self.bs.get("xtalk_mm", 5.0)))
        self.spn_xt.SetDigits(1)
        self._tip(self.spn_xt, "Shortest side-by-side length (mm) worth separating. 5 mm suits most boards; "
                               "lower it for very fast edges.")
        row_x.Add(self.chk_xt, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        row_x.Add(self.spn_xt, 0, wx.RIGHT, 4)
        row_x.Add(wx.StaticText(lp, label="mm"), 0, wx.ALIGN_CENTER_VERTICAL)
        left.Add(row_x, 0, wx.BOTTOM, 12)
        self.chk_xt.Bind(wx.EVT_CHECKBOX, lambda e: (self.spn_xt.Enable(self.chk_xt.GetValue()), self._save()))
        self.spn_xt.Bind(wx.EVT_SPINCTRLDOUBLE, self._save)
        self.spn_xt.Enable(self.chk_xt.GetValue())
        # final optimization: every net routed again, the better version kept
        self.chk_opt = wx.CheckBox(lp, label=_("Final optimization (routes every net again)"))
        self.chk_opt.SetValue(self.bs.get("optimize_on", False))
        self._tip(self.chk_opt, "When the board is complete, every net is taken away and routed again with the "
                                "whole board known; the new route is kept only if it is shorter, has fewer vias "
                                "or fewer bends. Critical nets, pairs and your tracks are not touched. It can take "
                                "a long time and often gains little: you decide.")
        left.Add(self.chk_opt, 0, wx.BOTTOM, 2)
        row_o = wx.BoxSizer(wx.HORIZONTAL)
        row_o.Add(wx.StaticText(lp, label=_("Time limit (s)")), 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 18)
        self.spn_opt = wx.SpinCtrl(lp, min=10, max=3600, initial=int(self.bs.get("optimize_s", 120)))
        self._tip(self.spn_opt, "The optimization stops after this many seconds and keeps what it improved so far.")
        row_o.Add(self.spn_opt, 0)
        left.Add(row_o, 0, wx.BOTTOM, 2)
        self.lbl_opt = wx.StaticText(lp, label=_("Warning: it can take a long time (minutes)."))
        self.lbl_opt.SetForegroundColour(widgets.accent("warn"))
        left.Add(self.lbl_opt, 0, wx.LEFT | wx.BOTTOM, 18)

        def opt_toggle(evt=None):
            on = self.chk_opt.GetValue()
            self.spn_opt.Enable(on)
            self.lbl_opt.Show(on)                  # the warning only when it matters
            lp.Layout()
            if evt is not None:
                self._save()
        self.chk_opt.Bind(wx.EVT_CHECKBOX, opt_toggle)
        self.spn_opt.Bind(wx.EVT_SPINCTRL, self._save)
        opt_toggle()
        left.AddSpacer(10)
        # which nets: all, or only the ticked ones (chosen in a list with filters)
        row_n = wx.BoxSizer(wx.HORIZONTAL)
        row_n.Add(wx.StaticText(lp, label=_("Nets to route")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self.cho_only = widgets.ChoiceBox(lp, choices=[_("all"), _("only the chosen ones")])
        self.only_nets = list(self.bs.get("only_nets", []))
        self.cho_only.SetSelection(1 if self.bs.get("only_on") and self.only_nets else 0)
        self.cho_only.Bind(wx.EVT_CHOICE, lambda e: (self._status_row(), self._save()))
        self._tip(self.cho_only, "All the nets, or only the ones chosen with 'Choose...': the others are left as "
                                 "they are (their pads stay obstacles). Useful to route the critical part first, "
                                 "check it, then the rest.")
        b_choose = wx.Button(lp, label=_("Choose..."))
        b_choose.Bind(wx.EVT_BUTTON, self.on_choose_nets)
        row_n.Add(self.cho_only, 1, wx.EXPAND)
        left.Add(row_n, 0, wx.EXPAND | wx.BOTTOM, 4)
        left.Add(b_choose, 0, wx.EXPAND | wx.BOTTOM, 12)     # on its own line: the column is narrow
        # areas drawn by hand on a User layer to guide the router
        row_a = wx.BoxSizer(wx.HORIZONTAL)
        row_a.Add(wx.StaticText(lp, label=_("Router areas on layer")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        user_layers = [f"User.{k}" for k in range(1, 10)]
        self.cho_areas = widgets.ChoiceBox(lp, choices=[_("(none)")] + user_layers)
        saved = self.bs.get("user_areas", "")
        self.cho_areas.SetSelection(user_layers.index(saved) + 1 if saved in user_layers else 0)
        self.cho_areas.Bind(wx.EVT_CHOICE, self._save)
        self._tip(self.cho_areas, "Closed shapes (rectangles, polygons, circles) drawn on this layer guide the "
                                  "router. No text inside: no tracks and no vias there. Text 'nopour': no copper "
                                  "pour there (no ground plane, no supply zone, no stitching vias). Text "
                                  "'net NAME': a corridor for that net, the other nets keep out.")
        row_a.Add(self.cho_areas, 0)
        left.Add(row_a, 0, wx.BOTTOM, 12)
        self.chk_drc = wx.CheckBox(lp, label=_("Final check with KiCad's DRC"))
        self.chk_drc.SetValue(self.bs.get("kicad_drc", True))
        self.chk_drc.SetToolTip(_("At the end KiCad itself fills the zones and runs its DRC on the routed copy,\n"
                                  "with the project rules; problems already in your board are not counted."))
        self.chk_drc.Bind(wx.EVT_CHECKBOX, self._save)
        left.Add(self.chk_drc, 0, wx.BOTTOM, 4)
        self.chk_open = wx.CheckBox(lp, label=_("Open the report in the browser\nif there are problems"))
        self.chk_open.SetValue(self.bs.get("open_report", True))
        self._tip(self.chk_open, "When the routing ends with open nets, errors of the check or of KiCad's DRC, "
                                 "the full HTML report opens by itself.")
        self.chk_open.Bind(wx.EVT_CHECKBOX, self._save)
        left.Add(self.chk_open, 0, wx.BOTTOM, 10)
        self.btn_start = wx.Button(lp, label=_("Start"))
        self.btn_stop = wx.Button(lp, label=_("Stop"))
        self.btn_apply = wx.Button(lp, label=_("Apply tracks to the board"))
        self.btn_stop.Disable()
        self.btn_apply.Disable()
        self.btn_start.Bind(wx.EVT_BUTTON, self.on_start)
        self._tip(self.btn_start, "Copies the saved board into 'autorouter_work' and routes the copy. "
                                  "Your board is not touched.")
        self.btn_stop.Bind(wx.EVT_BUTTON, self.on_stop)
        self._tip(self.btn_stop, "First press: stops cleanly and keeps what is routed. Second press: stops at once.")
        self.btn_apply.Bind(wx.EVT_BUTTON, self.on_apply)
        self._tip(self.btn_apply, "Adds the new tracks, vias and zones to the open board (asks first). "
                                  "Undo with 'Undo the last Apply'; nothing is saved.")
        left.Add(self.btn_start, 0, wx.EXPAND | wx.BOTTOM, 6)
        left.Add(self.btn_stop, 0, wx.EXPAND | wx.BOTTOM, 6)
        left.Add(self.btn_apply, 0, wx.EXPAND | wx.BOTTOM, 4)
        self.btn_undo = wx.Button(lp, label=_("Undo the last Apply"))
        self.btn_undo.Disable()
        self.btn_undo.Bind(wx.EVT_BUTTON, self.on_undo)
        self._tip(self.btn_undo, "Takes away the tracks, vias and zones the last Apply put on the board. "
                                 "KiCad's Ctrl+Z does not see them, because the window works beside the editor.")
        if self.host is not None:
            left.Add(self.btn_undo, 0, wx.EXPAND | wx.BOTTOM, 12)
        else:
            self.btn_undo.Hide()
            left.AddSpacer(8)
        self.gauge = wx.Gauge(lp, range=100)
        left.Add(self.gauge, 0, wx.EXPAND | wx.BOTTOM, 8)
        self.lbl_status = wx.StaticText(lp, label=_("Not started."), size=(260, 160))
        left.Add(self.lbl_status, 0, wx.EXPAND | wx.BOTTOM, 10)
        left.Add(wx.StaticText(lp, label=_("Show layers")), 0, wx.BOTTOM, 2)
        self.canvas = Canvas(page, self.model)
        for i, (name, _t) in enumerate(self.layers):
            c = wx.CheckBox(lp, label=name)
            c.SetValue(True)
            c.SetForegroundColour(wx.Colour(*dim(layer_colour(name, i), 1.0 if widgets.dark() else 0.75)))
            c.Bind(wx.EVT_CHECKBOX, lambda e, n=name: self.on_layer_toggle(n, e.IsChecked()))
            left.Add(c, 0, wx.BOTTOM, 2)
        lp.SetSizer(left)
        # the column is as wide as its widest control (long labels, the hint, the
        # checkboxes) plus the vertical scrollbar: nothing is cut on the right,
        # whatever the language, font or Windows scaling
        try:
            sb = wx.SystemSettings.GetMetric(wx.SYS_VSCROLL_X)
            sb = sb if sb and sb > 0 else 18
        except Exception:
            sb = 18
        try:
            need = int(left.CalcMin().width) + int(sb) + 8
        except Exception:
            need = 290                           # size unknown: the old fixed width
        lp.SetMinSize((max(290, need), -1))
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(lp, 0, wx.EXPAND | wx.ALL, 10)
        row.Add(self.canvas, 1, wx.EXPAND | wx.TOP | wx.RIGHT | wx.BOTTOM, 10)
        page.SetSizer(row)
        return page

    def on_freq_spacing(self, evt):
        """Stitching spacing from the highest frequency: a twentieth of the
        wavelength in the board material (lambda/20, the usual rule), with
        the permittivity of the stack-up (4.3 when unknown), kept between 2
        and 30 mm. The fence spacing becomes half of it."""
        f = max(self.spn_freq.GetValue(), 1.0)
        er = 4.3
        try:
            er = float(runner.board_er(self.board_path) or er)   # from the stack-up, if the board has one
        except Exception:
            pass
        lam = 299792.458 / (f * er ** 0.5)       # wavelength in mm (c in mm/us, f in MHz)
        mm = round(min(30.0, max(2.0, lam / 20)) * 2) / 2      # to 0.5 mm
        self.spn_stitch.SetValue(mm)
        self.spn_fence.SetValue(max(1.0, round(mm / 2 * 2) / 2))
        self.chk_stitch.SetValue(True)
        self.spn_stitch.Enable(True)
        self._save()

    def on_layer_toggle(self, name, shown):
        (self.canvas.hidden.discard if shown else self.canvas.hidden.add)(name)
        self.canvas.Refresh()

    def _options(self):
        """Everything chosen in the window, as the engine wants it."""
        return {"fence": round(self.spn_fence.GetValue(), 2) if self.chk_fence.GetValue() else 0,
                "return_vias": self.chk_return.GetValue(),
                "thermal_vias": self.chk_thermal.GetValue(),
                "optimize": int(self.spn_opt.GetValue()) if self.chk_opt.GetValue() else 0,
                "xtalk_len": round(self.spn_xt.GetValue(), 1) if self.chk_xt.GetValue() else 0,
                "layer_use": {n: c.GetStringSelection() for n, c in self.cho_use.items()},
                "critical": self.critical_nets(),
                "ds_listed": self.ds_listed,
                "pairs": self.checked_pairs(),
                "pair_impedance": round(self.spn_zdiff.GetValue(), 1),
                "pair_gnd": round(self.spn_pgnd.GetValue(), 2) if self.chk_pgnd.GetValue() else 0,
                "only": list(self.only_nets) if self.cho_only.GetSelection() == 1 else [],
                "zones": {n: (z.GetStringSelection() if z.GetSelection() > 0 else None)
                          for n, z in self.cho_zone.items()},
                "currents": {n: round(sp.GetValue(), 2) for n, sp in self.spn_cur.items() if sp.GetValue() > 0},
                "priority": "power_first" if self.cho_priority.GetSelection() == 1 else "signal_first",
                "passes": self.spn_passes.GetValue(),
                "library": self.chk_library.GetValue(),
                "kicad_drc": self.chk_drc.GetValue(),
                "open_report": self.chk_open.GetValue(),
                "layer_price": {n: round(sp.GetValue(), 2) for n, sp in self.spn_price.items()
                                if abs(sp.GetValue() - 1.0) > 1e-6},
                "user_areas": self.cho_areas.GetStringSelection() if self.cho_areas.GetSelection() > 0 else None,
                "stitch": round(self.spn_stitch.GetValue(), 2) if self.chk_stitch.GetValue() else 0,
                "kicad_cli": self.kicad_cli,
                "backend": "api" if self.cho_backend.GetSelection() == 1 else "claude-code",
                "constraints": {r: p for r, (k, p) in self.assigned.items() if k == "json"},
                "datasheets": {r: p for r, (k, p) in self.assigned.items() if k == "pdf"}}

    def on_start(self, evt):
        """Copy the board to the work folder and start the engine."""
        kind = runner.usable(self.engine)
        if kind is None:
            wx.MessageBox(_("The routing engine is not ready: see the Setup tab."), _("Datasheet Autorouter for KiCad"),
                          wx.OK | wx.ICON_WARNING, self)
            self.book.SetSelection(TAB_SETUP)
            return
        if kind == "slow" and wx.MessageBox(_(
                "Numba is not installed: the search runs in pure Python, about 20 times slower "
                "(minutes instead of seconds on a small board).\n\nStart anyway?"),
                _("Datasheet Autorouter for KiCad"), wx.YES_NO | wx.ICON_WARNING, self) != wx.YES:
            return
        if not self.board_path.exists():
            wx.MessageBox(_("The board has never been saved: save it first."), _("Datasheet Autorouter for KiCad"),
                          wx.OK | wx.ICON_WARNING, self)
            return
        if self.ds_busy:
            wx.MessageBox(_("Still reading the datasheets (Critical nets tab): try again in a moment."),
                          _("Datasheet Autorouter for KiCad"), wx.OK | wx.ICON_INFORMATION, self)
            return
        if self.host is not None:
            # the router reads the SAVED file: unsaved changes would be ignored
            changes = self.host.file_changes()
            if changes and wx.MessageBox(_(
                    "The board open in KiCad has changes that are not saved:\n{list}\n\n"
                    "The router reads the saved file, so it would not see them. Save the board (Ctrl+S in "
                    "the editor) and press Route again.\n\nRoute the saved version anyway?",
                    list="\n".join("  - " + c for c in changes[:12])),
                    _("Datasheet Autorouter for KiCad"), wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING, self) != wx.YES:
                return
            self.route_state = self.host.state()
        opts = self._options()
        try:
            self._save()
            self.paths = runner.prepare_work(self.board_path)
            self.model.reset()
            self.reader = runner.EventReader(self.paths["events"])
            self.proc = runner.start_engine(self.engine, self.paths, opts)
        except Exception as err:
            wx.MessageBox(_("Could not start the router:\n{err}", err=err), _("Datasheet Autorouter for KiCad"),
                          wx.OK | wx.ICON_ERROR, self)
            self.proc = None
            return
        self.t0 = time.time()
        self.stop_asked = False
        self.canvas._fit = True
        self.btn_start.Disable()
        self.btn_stop.Enable()
        self.btn_stop.SetLabel(_("Stop"))
        self.btn_apply.Disable()
        self.gauge.SetValue(0)
        self._prog_max = 0                         # the bar starts again from zero
        self.txt_report.SetValue("")
        self.timer.Start(200)                      # the preview is refreshed 5 times per second

    def on_stop(self, evt):
        """First press: ask the engine to stop cleanly. Second press: kill it."""
        if self.proc is None:
            return
        if not self.stop_asked:
            self.stop_asked = True
            runner.request_stop(self.paths)
            self.btn_stop.SetLabel(_("Force stop"))
        else:
            try:
                self.proc.kill()
            except Exception:
                pass

    def _progress(self):
        """How far the whole run is, 0-100, for the progress bar. Each step
        has its share: constraints, placement and rules are quick (8 %),
        routing takes most of the bar (8-85 %, by nets complete), then our
        check (85-92 %) and KiCad's DRC (92-100 %). It never goes back."""
        m = self.model
        n, name = m.step if m.step else (0, "")
        if n <= 0:
            v = 0
        elif n < 4:
            v = {1: 1, 2: 3, 3: 6}.get(n, 0)
        elif n == 4:
            v = 8 + 77 * (m.done / max(m.total, 1) if m.total else 0)
        elif name == "KiCad DRC":
            v = 92
        else:
            v = 85
        if m.end is not None and n == 4:
            v = 85
        self._prog_max = max(getattr(self, "_prog_max", 0), int(v))
        return min(100, self._prog_max)

    def _status(self):
        """Text under the progress bar."""
        m = self.model
        secs = int(time.time() - self.t0)
        lines = [_("{p} % - step {n}/5: {name}", p=self._progress(), n=m.step[0], name=_(m.step[1]))
                 if m.step[0] else _("Starting...")]
        # inside the routing step: what the router is doing now, once the
        # nets are routed (retries, ground, cleanup, optimization...)
        if m.step[0] == 4 and getattr(m, "phase", ""):
            lines.append(_("Phase: {name}", name=_(m.phase)))
        if m.total:
            lines += [_("Nets complete: {done} of {total}", done=m.done, total=m.total), _("Round: {n}", n=m.pas),
                      _("Now: {net}", net=m.net.split('/')[-1]) if m.net else "",
                      _("Track segments: {n}", n=len(m.tracks)), _("Vias: {n}", n=len(m.vias)),
                      _("Segments removed and redone: {n}", n=m.removed)]
        if self.stop_asked:
            lines.append(_("Stopping..."))
        # the time stays, small, at the end: in the last rounds the bar may
        # rest a while, the clock shows the work goes on
        lines.append(_("Time elapsed: {t}", t=f"{secs // 60}:{secs % 60:02d}"))
        return "\n".join(x for x in lines if x)

    def on_timer(self, evt):
        """Five times per second: read the news from the engine and draw it."""
        self._poll_install()
        if self.proc is None:
            return
        changed = False
        for ev in self.reader.read():
            changed = self.model.feed(ev) or changed
        code = self.proc.poll()
        if code is not None:                       # the engine ended: take the last events too
            time.sleep(0.05)
            for ev in self.reader.read():
                changed = self.model.feed(ev) or changed
        if changed:
            self.canvas.Refresh()
        self.gauge.SetValue(self._progress())
        self.lbl_status.SetLabel(self._status())
        if code is not None:
            self._finished(code)

    def _finished(self, code):
        """The engine process ended: show the result."""
        self.proc = None
        if self.install is None:
            self.timer.Stop()
        self.btn_start.Enable()
        self.btn_stop.Disable()
        self.btn_stop.SetLabel(_("Stop"))
        m = self.model
        log = runner.tail(self.paths["log"], 100000)
        r = m.result
        if r:
            # the work is over: the bar goes to the end (the DRC step sends no
            # news of its own, so the bar would stay where that step began)
            self._prog_max = 100
            self.gauge.SetValue(100)
        if r:
            head = (_("All {total} nets connected, no errors found.", total=r["total"]) if r["good"] else
                    _("{done} of {total} nets connected - see the Report tab.", done=r["done"], total=r["total"]))
            head += "\n" + _("Verification: {v}", v=r["verify"])
            if r.get("kicad_drc") and r["kicad_drc"] != "skipped":
                head += "\n" + _("KiCad DRC: {v}", v=r["kicad_drc"])
            head += "\n" + _("Total time: {s} s", s=r["seconds"])
            if self.stop_asked:
                head = _("STOPPED by you. ") + head
        elif self.stop_asked:
            head = _("Stopped before any result was written.")
        else:
            head = _("The engine ended with an error. The text below says why.")
        self.txt_report.SetValue(head + "\n\n" + _("The text of the engine below is in English.") + "\n"
                                 + "-" * 70 + "\n" + log)
        self.lbl_status.SetLabel(self._status() + "\n\n" + head.splitlines()[0])
        have = bool(m.tracks or m.vias) and Path(self.paths["copper"]).exists()
        self.btn_apply.Enable(have)
        self.btn_report.Enable(Path(self.paths["report"]).exists())
        if not r and not self.stop_asked:
            self.book.SetSelection(TAB_REPORT)     # an error: show the text right away
        # problems: the full report opens by itself in the browser (if asked)
        if r and not r.get("good") and self.chk_open.GetValue() and Path(self.paths["report"]).exists():
            try:
                webbrowser.open(Path(self.paths["report"]).as_uri())
            except Exception:
                pass
        self.canvas.Refresh()
        self._refresh_connected()                  # the counts at the bottom, after the run
        self._status_row()

    # ------------------------------------------------------------------
    # Report and Help
    # ------------------------------------------------------------------
    # ---- Lengths: serpentines on tracks already on the board ----------------
    def _page_lengths(self, book):
        """Tab 'Lengths': make the tracks of a group of nets equally long
        (or as long as a given value) with serpentines, on tracks that are
        already on the board (yours or the router's, after Apply)."""
        page = wx.Panel(book)
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(self._steps(page, _(
            "1. In KiCad select a piece of each track to match (the window stays open beside the editor) and save "
            "the board (Ctrl+S).\n"
            "2. Press 'From the KiCad selection': the nets and their lengths appear below.\n"
            "3. Choose the target (the longest net, or a length) and the tolerance, then press 'Match the lengths'.\n"
            "4. Check the result in the table, then 'Apply'. 'Undo' takes it away again.")), 0, wx.EXPAND | wx.ALL, 8)
        s.Add(wx.StaticText(page, label=_(
            "The shorter tracks get serpentines (45-degree corners, the clearances of the board) on their straight\n"
            "stretches, until they are as long as the target. Nothing else on the board is moved. The length is the\n"
            "copper of the net from pad to pad; on a net that branches it is the total of its branches.")),
            0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        row = wx.BoxSizer(wx.HORIZONTAL)
        b_sel = wx.Button(page, label=_("From the KiCad selection"))
        b_sel.Bind(wx.EVT_BUTTON, self.on_len_selection)
        self._tip(b_sel, "Takes the nets of the tracks, pads or footprints selected in the editor.")
        if self.host is None:
            b_sel.Disable()
        b_clr = wx.Button(page, label=_("Clear"))
        b_clr.Bind(wx.EVT_BUTTON, lambda e: self._len_set([]))
        row.Add(b_sel, 0, wx.RIGHT, 6)
        row.Add(b_clr, 0, wx.RIGHT, 18)
        row.Add(wx.StaticText(page, label=_("Target")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self.cho_len_target = widgets.ChoiceBox(page, choices=[_("the longest net"), _("this length (mm):")])
        self.cho_len_target.SetSelection(0)
        row.Add(self.cho_len_target, 0, wx.RIGHT, 6)
        self.spn_len_target = wx.SpinCtrlDouble(page, min=1.0, max=500.0, inc=0.5, initial=20.0)
        self.spn_len_target.SetDigits(2)
        row.Add(self.spn_len_target, 0, wx.RIGHT, 18)
        row.Add(wx.StaticText(page, label=_("Tolerance (mm)")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self.spn_len_tol = wx.SpinCtrlDouble(page, min=0.01, max=5.0, inc=0.05, initial=0.1)
        self.spn_len_tol.SetDigits(2)
        row.Add(self.spn_len_tol, 0)
        s.Add(row, 0, wx.ALL, 8)
        self.lst_len = widgets.TableList(page)
        for i, (title, w) in enumerate(((_("Net"), 220), (_("Before (mm)"), 100), (_("After (mm)"), 100),
                                        (_("Result"), 420))):
            self.lst_len.InsertColumn(i, title, width=w)
        self.lst_len.DeleteAllItems()
        s.Add(self.lst_len, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        row2 = wx.BoxSizer(wx.HORIZONTAL)
        self.btn_len_go = wx.Button(page, label=_("Match the lengths"))
        self.btn_len_go.Bind(wx.EVT_BUTTON, self.on_len_go)
        self.btn_len_apply = wx.Button(page, label=_("Apply"))
        self.btn_len_apply.Bind(wx.EVT_BUTTON, self.on_len_apply)
        self.btn_len_apply.Disable()
        self.btn_len_undo = wx.Button(page, label=_("Undo"))
        self.btn_len_undo.Bind(wx.EVT_BUTTON, self.on_undo)
        self.btn_len_undo.Disable()
        self.lbl_len = wx.StaticText(page, label="")
        for b in (self.btn_len_go, self.btn_len_apply, self.btn_len_undo):
            row2.Add(b, 0, wx.RIGHT, 6)
        row2.Add(self.lbl_len, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 12)
        s.Add(row2, 0, wx.ALL, 8)
        page.SetSizer(s)
        self.len_nets = []                       # nets of the group
        self.len_result = None                   # last result of the engine
        return page

    def _len_set(self, nets, result=None):
        """Show the nets of the group (and, if given, the engine's result)."""
        self.len_nets = list(nets)
        self.len_result = result
        self.lst_len.DeleteAllItems()
        for i, n in enumerate(self.len_nets):
            self.lst_len.InsertItem(i, n)
            info = (result or {}).get("nets", {}).get(n)
            if info:
                self.lst_len.SetItem(i, 1, f"{info['before']:.2f}")
                self.lst_len.SetItem(i, 2, f"{info['after']:.2f}")
                self.lst_len.SetItem(i, 3, ("OK" if info["ok"] else _("NOT reached")) +
                                     (f" - {info['note']}" if info.get("note") else ""))
        self.btn_len_apply.Enable(bool(result and result.get("add")))

    def on_len_selection(self, evt):
        """The nets of what is selected in KiCad become the group."""
        try:
            nets = self.host.selected_nets() if self.host else []
        except Exception:
            nets = []
        if not nets:
            wx.MessageBox(_("Nothing usable is selected in the editor: select tracks, pads or footprints of the "
                            "nets you want first."), _("Datasheet Autorouter for KiCad"), wx.OK | wx.ICON_INFORMATION, self)
            return
        self._len_set(nets)

    def on_len_go(self, evt):
        """Run the length tuning (in the background: the window stays usable)."""
        nets = self.len_nets
        by_value = self.cho_len_target.GetSelection() == 1
        if len(nets) < (1 if by_value else 2):
            wx.MessageBox(_("Choose at least two nets (or one net and a length)."), _("Datasheet Autorouter for KiCad"),
                          wx.OK | wx.ICON_INFORMATION, self)
            return
        if runner.usable(self.engine) is None:
            wx.MessageBox(_("The engine is not ready: see the Setup tab."), _("Datasheet Autorouter for KiCad"),
                          wx.OK | wx.ICON_WARNING, self)
            return
        if self.host is not None:
            changes = self.host.file_changes()
            if changes and wx.MessageBox(_(
                    "The board open in KiCad has changes that are not saved:\n{list}\n\n"
                    "The router reads the saved file, so it would not see them. Save the board (Ctrl+S in "
                    "the editor) and press Route again.\n\nRoute the saved version anyway?",
                    list="\n".join("  - " + c for c in changes[:12])),
                    _("Datasheet Autorouter for KiCad"), wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING, self) != wx.YES:
                return
            self.len_state = self.host.state()
        target = round(self.spn_len_target.GetValue(), 3) if by_value else None
        tol = round(self.spn_len_tol.GetValue(), 3)
        self.btn_len_go.Disable()
        self.lbl_len.SetLabel(_("Working..."))
        engine, path = self.engine, self.board_path

        def work():
            """Background thread: only the engine call."""
            try:
                res = runner.tune_lengths(engine, path, nets, target, tol)
            except Exception as err:
                res = {"error": str(err)}
            wx.CallAfter(self._len_done, res)
        import threading
        threading.Thread(target=work, daemon=True).start()

    def _len_done(self, res):
        """Back in the window: show the result of the length tuning."""
        try:
            self.btn_len_go.Enable()
        except RuntimeError:
            return                               # the window was closed meanwhile
        if not res or res.get("error"):
            self.lbl_len.SetLabel("")
            wx.MessageBox(_("Length tuning failed:\n{err}", err=(res or {}).get("error", "?")),
                          _("Datasheet Autorouter for KiCad"), wx.OK | wx.ICON_ERROR, self)
            return
        self._len_set(self.len_nets, res)
        self.lbl_len.SetLabel(_("Target {t} mm: {n} serpentine pieces to add.", t=res.get("target"),
                                n=len(res.get("add", []))))

    def on_len_apply(self, evt):
        """Put the serpentines on the open board (asks first)."""
        res = self.len_result
        if not res or self.host is None:
            return
        changed = self.host.changes_since(getattr(self, "len_state", None))
        warn = ""
        if changed:
            warn = _("\n\nWARNING: the board has changed since the routing started:\n") + \
                "\n".join("  - " + c for c in changed[:12]) + \
                _("\nThe new tracks may not fit any more: better route again.")
        if wx.MessageBox(_("Replace {r} straight pieces with serpentines ({a} pieces) on the open board?",
                           r=len(res["remove"]), a=len(res["add"])) + warn, _("Datasheet Autorouter for KiCad"),
                         wx.YES_NO | wx.ICON_QUESTION, self) != wx.YES:
            return
        try:
            text, bad = self.host.apply_tuning(res)
        except Exception as err:
            wx.MessageBox(_("Could not add the tracks:\n{err}", err=err), _("Datasheet Autorouter for KiCad"),
                          wx.OK | wx.ICON_ERROR, self)
            return
        self.btn_len_apply.Disable()
        self.btn_len_undo.Enable()
        self.btn_undo.Enable(True)
        wx.MessageBox(text, _("Datasheet Autorouter for KiCad"), wx.OK | (wx.ICON_WARNING if bad else wx.ICON_INFORMATION),
                      self)

    def _page_report(self, book):
        page = wx.Panel(book)
        s = wx.BoxSizer(wx.VERTICAL)
        self.txt_report = wx.TextCtrl(page, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_DONTWRAP)
        self.txt_report.SetFont(wx.Font(9, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
        s.Add(self.txt_report, 1, wx.EXPAND | wx.ALL, 8)
        row = wx.BoxSizer(wx.HORIZONTAL)
        self.btn_report = wx.Button(page, label=_("Open the full report in the browser"))
        self.btn_report.Disable()
        self.btn_report.Bind(wx.EVT_BUTTON, lambda e: webbrowser.open(Path(self.paths["report"]).as_uri()))
        btn_folder = wx.Button(page, label=_("Open the work folder"))
        btn_folder.Bind(wx.EVT_BUTTON, self.on_folder)
        row.Add(self.btn_report, 0, wx.RIGHT, 6)
        row.Add(btn_folder, 0)
        s.Add(row, 0, wx.LEFT | wx.BOTTOM, 8)
        page.SetSizer(s)
        return page

    def _page_help(self, book):
        page = wx.Panel(book)
        s = wx.BoxSizer(wx.VERTICAL)
        try:
            # help with pictures (wx.html shows simple HTML and PNG images)
            import importlib
            wxhtml = importlib.import_module("wx.html")   # (a plain 'import wx.html' here would hide 'wx')
            html = wxhtml.HtmlWindow(page, style=wxhtml.HW_SCROLLBAR_AUTO)
            folder = runner.HERE / "help"
            try:
                url = wx.FileSystem.FileNameToURL(str(folder))     # file:///C:/... on Windows
            except Exception:
                url = folder.as_uri()
            html.SetPage(i18n.help_html(url))
            s.Add(html, 1, wx.EXPAND | wx.ALL, 8)
        except Exception:
            # without wx.html: the plain text help
            txt = wx.TextCtrl(page, value=i18n.help_text(), style=wx.TE_MULTILINE | wx.TE_READONLY)
            txt.SetFont(wx.Font(10, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
            s.Add(txt, 1, wx.EXPAND | wx.ALL, 8)
        page.SetSizer(s)
        return page

    # ---- About: version, author, licence, links ----------------------------
    def _page_about(self, book):
        """Tab 'About': what this plugin is, who made it, the licence, the
        links (repository, donations) and two service buttons."""
        import importlib
        info = importlib.import_module(__package__ + ".about") if __package__ else importlib.import_module("about")
        page = wx.Panel(book)
        s = wx.BoxSizer(wx.VERTICAL)
        top = wx.BoxSizer(wx.HORIZONTAL)
        logo = runner.HERE / "help" / "logo.png"
        if logo.exists():
            try:                                 # the logo is a nicety: without it the tab still works
                top.Add(wx.StaticBitmap(page, bitmap=wx.Bitmap(str(logo), wx.BITMAP_TYPE_PNG)), 0, wx.ALL, 12)
            except Exception:
                pass
        col = wx.BoxSizer(wx.VERTICAL)
        title = wx.StaticText(page, label="Datasheet Autorouter for KiCad")
        f = title.GetFont()
        f.SetPointSize(f.GetPointSize() + 8)
        title.SetFont(f.Bold())
        col.Add(title, 0, wx.BOTTOM, 4)
        col.Add(wx.StaticText(page, label=_("Autorouter for KiCad that follows the layout rules of the datasheets")),
                0, wx.BOTTOM, 2)
        note = wx.StaticText(page, label=_("Independent project, not affiliated with or endorsed by the KiCad project."))
        note.SetForegroundColour(widgets.accent("hint"))
        col.Add(note, 0, wx.BOTTOM, 12)
        grid = wx.FlexGridSizer(cols=2, vgap=4, hgap=12)
        for k, v in ((_("Version"), info.VERSION), (_("Author"), info.AUTHOR), (_("Licence"), info.LICENSE)):
            t = wx.StaticText(page, label=k)
            t.SetFont(t.GetFont().Bold())
            grid.Add(t)
            grid.Add(wx.StaticText(page, label=v))
        col.Add(grid, 0, wx.BOTTOM, 12)
        for label, url in ((_("GitHub page"), info.REPO_URL), (_("Licence text (GPL-3.0)"), info.LICENSE_URL)):
            link = wx.Button(page, label=label, style=wx.BU_EXACTFIT)
            link.SetToolTip(url)
            link.Bind(wx.EVT_BUTTON, lambda e, u=url: webbrowser.open(u))
            col.Add(link, 0, wx.BOTTOM, 4)
        top.Add(col, 1, wx.ALL, 12)
        s.Add(top, 0, wx.EXPAND)
        # donations
        # the author's own "Buy me a Transistor" button (same as on GitHub);
        # a plain button if the picture cannot be shown
        b_don = None
        is_pic = False                           # True when the picture button was made
        pic = runner.HERE / "help" / "donate_small.png"
        if pic.exists():
            try:
                b_don = wx.BitmapButton(page, bitmap=wx.Bitmap(str(pic), wx.BITMAP_TYPE_PNG),
                                        style=wx.BORDER_NONE)
                is_pic = True
            except Exception:
                b_don = None
        if b_don is None:
            b_don = wx.Button(page, label="\u2665  " + _("Donate on Ko-fi"))
            f = b_don.GetFont()
            f.SetPointSize(f.GetPointSize() + 3)
            b_don.SetFont(f.Bold())
        # the animation: a copper track runs around the button, as if the router
        # were drawing it, flashes when the loop closes, then fades away
        self._shine = []                         # frames of the sweep (wx.Bitmap)
        self._shine_btn = b_don if is_pic else None
        strip = runner.HERE / "help" / "donate_route.png"
        if self._shine_btn is not None and strip.exists():
            try:
                img = wx.Image(str(strip), wx.BITMAP_TYPE_PNG)
                fh = img.GetHeight()
                fw = self._shine_btn.GetBitmapLabel().GetWidth() or fh
                # the strip holds the frames side by side: cut it into pieces
                self._shine = [wx.Bitmap(img.GetSubImage(wx.Rect(k * fw, 0, fw, fh)))
                               for k in range(int(img.GetWidth()) // int(fw))]
            except Exception:
                self._shine = []
        self._shine_pos = 0                      # frame shown now; past the end = pause
        self._shine_timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_shine, self._shine_timer)
        b_don.SetToolTip(info.DONATE_URL)
        b_don.Bind(wx.EVT_BUTTON, lambda e: webbrowser.open(info.DONATE_URL))
        s.Add(b_don, 0, wx.ALIGN_CENTER | wx.TOP, 8)
        note = wx.StaticText(page, label=_(
            "Free and open source (GPL-3.0). If it saves you time, a donation helps to keep it growing."),
            style=wx.ALIGN_CENTER_HORIZONTAL)
        s.Add(note, 0, wx.ALIGN_CENTER | wx.ALL, 8)
        s.AddStretchSpacer()
        # service buttons
        row = wx.BoxSizer(wx.HORIZONTAL)
        b_logs = wx.Button(page, label=_("Open the log folder"))
        b_logs.Bind(wx.EVT_BUTTON, self.on_open_logs)
        self._tip(b_logs, "Opens the plugin folder: load_error.txt, last_error.txt, install_log.txt.")
        b_work = wx.Button(page, label=_("Open the work folder"))
        b_work.Bind(wx.EVT_BUTTON, self.on_folder)
        self._tip(b_work, "Opens autorouter_work next to the board: the routed copy, the report, run_log.txt.")
        b_reset = wx.Button(page, label=_("Reset all settings"))
        b_reset.Bind(wx.EVT_BUTTON, self.on_reset_all)
        self._tip(b_reset, "Forgets every choice: language, engine, window, and the choices made for this board. "
                           "The board itself is not touched.")
        for b in (b_logs, b_work, b_reset):
            row.Add(b, 0, wx.RIGHT, 6)
        s.Add(row, 0, wx.ALIGN_CENTER | wx.ALL, 12)
        page.SetSizer(s)
        return page

    def _open_path(self, path):
        """Show a folder in the file manager of the system."""
        try:
            if os.name == "nt":
                os.startfile(str(path))
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])
        except Exception as err:
            wx.MessageBox(f"{path}\n\n{err}", _("Datasheet Autorouter for KiCad"), wx.OK, self)

    # ---- nets to route: the list with filters, and the status row ----------
    def _refresh_connected(self):
        """Ask KiCad which nets are already complete (for the status row and
        the 'hide connected' filter)."""
        try:
            self._connected = self.host.connected_nets() if self.host else None
        except Exception:
            self._connected = None

    def _status_row(self):
        """'Total | Connected | To route | Chosen' at the bottom of the window."""
        try:
            total = len(self.nets)
            conn = self._connected
            c_txt = "?" if conn is None else str(len([n for n in self.nets if n in conn]))
            # 'only the chosen ones' with nothing chosen routes everything: count it so
            only = self.cho_only.GetSelection() == 1 and bool(self.only_nets)
            chosen = len(self.only_nets) if only else total
            todo = chosen if conn is None else len([n for n in (self.only_nets if only else self.nets)
                                                    if n not in conn])
            self.lbl_nets.SetLabel(_("Board in KiCad - nets: {t}  |  complete: {c}  |  to route: {r}  |  chosen: {s}",
                                     t=total, c=c_txt, r=todo, s=chosen))
            # '?' : the reason KiCad gave, in the tooltip (useful to fix it)
            why = getattr(self.host, "_why_unknown", "") if conn is None else \
                getattr(self.host, "_open_detail", "")
            base = _("These counts are about the board open in KiCad, as it is now.\nThe router's result counts here only after 'Apply tracks to the board'\n(before that, see 'Nets complete' in the Route tab).")
            self.lbl_nets.SetToolTip(base + ("\n\n" + why if why else ""))
        except Exception:
            pass

    def on_choose_nets(self, evt):
        """A list of the nets with filters (name, part, hide the complete ones):
        the ticked ones are routed when 'only the chosen ones' is set."""
        self._refresh_connected()
        parts = runner.net_parts(self.board_path)
        dlg = wx.Dialog(self, title=_("Nets to route"), size=(460, 560),
                        style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        s = wx.BoxSizer(wx.VERTICAL)
        g = wx.FlexGridSizer(cols=2, vgap=4, hgap=6)
        g.AddGrowableCol(1)
        g.Add(wx.StaticText(dlg, label=_("Name contains")), 0, wx.ALIGN_CENTER_VERTICAL)
        txt = wx.TextCtrl(dlg)
        g.Add(txt, 1, wx.EXPAND)
        g.Add(wx.StaticText(dlg, label=_("Part")), 0, wx.ALIGN_CENTER_VERTICAL)
        refs = sorted({r for rs in parts.values() for r in rs},
                      key=lambda r: (re.sub(r"\d+", "", r), int(re.sub(r"\D", "", r) or 0)))
        cho = widgets.ChoiceBox(dlg, choices=[_("(all)")] + refs)
        cho.SetSelection(0)
        g.Add(cho, 1, wx.EXPAND)
        s.Add(g, 0, wx.EXPAND | wx.ALL, 8)
        chk_hide = wx.CheckBox(dlg, label=_("Hide the nets already complete"))
        chk_hide.SetValue(self._connected is not None)
        chk_hide.Enable(self._connected is not None)
        s.Add(chk_hide, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        lst = widgets.CheckList(dlg, choices=[])
        s.Add(lst, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        chosen = set(self.only_nets)
        shown = []

        def fill(evt=None):
            """Rebuild the list from the filters, keeping the ticks."""
            for i, n in enumerate(shown):
                (chosen.add if lst.IsChecked(i) else chosen.discard)(n)
            word = txt.GetValue().strip().lower()
            ref = cho.GetStringSelection() if cho.GetSelection() > 0 else None
            shown[:] = [n for n in self.nets
                        if (not word or word in n.lower())
                        and (ref is None or ref in parts.get(n, []))
                        and not (chk_hide.GetValue() and self._connected and n in self._connected)]
            lst.Set(shown)
            for i, n in enumerate(shown):
                lst.Check(i, n in chosen)
            lbl.SetLabel(_("{n} shown, {c} chosen", n=len(shown), c=len(chosen)))

        def tick_all(value):
            for i in range(len(shown)):
                lst.Check(i, value)
            fill()
        row = wx.BoxSizer(wx.HORIZONTAL)
        b_all = wx.Button(dlg, label=_("Tick the shown"))
        b_none = wx.Button(dlg, label=_("Untick the shown"))
        b_sel = wx.Button(dlg, label=_("From the KiCad selection"))
        b_all.Bind(wx.EVT_BUTTON, lambda e: tick_all(True))
        b_none.Bind(wx.EVT_BUTTON, lambda e: tick_all(False))

        def from_kicad(evt):
            try:
                for n in (self.host.selected_nets() if self.host else []):
                    chosen.add(n)
            except Exception:
                pass
            fill()
            for i, n in enumerate(shown):
                lst.Check(i, n in chosen)
        b_sel.Bind(wx.EVT_BUTTON, from_kicad)
        if self.host is None:
            b_sel.Disable()
        for b in (b_all, b_none, b_sel):
            row.Add(b, 0, wx.RIGHT, 6)
        s.Add(row, 0, wx.ALL, 8)
        lbl = wx.StaticText(dlg, label="")
        s.Add(lbl, 0, wx.LEFT | wx.RIGHT, 8)
        s.Add(dlg.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL), 0, wx.EXPAND | wx.ALL, 8)
        dlg.SetSizer(s)
        txt.Bind(wx.EVT_TEXT, fill)
        cho.Bind(wx.EVT_CHOICE, fill)
        chk_hide.Bind(wx.EVT_CHECKBOX, fill)
        lst.Bind(wx.EVT_CHECKLISTBOX, lambda e: lbl.SetLabel(
            _("{n} shown, {c} chosen", n=len(shown),
              c=len(chosen | {n for i, n in enumerate(shown) if lst.IsChecked(i)}
                    - {n for i, n in enumerate(shown) if not lst.IsChecked(i)}))))
        fill()
        if dlg.ShowModal() == wx.ID_OK:
            for i, n in enumerate(shown):
                (chosen.add if lst.IsChecked(i) else chosen.discard)(n)
            self.only_nets = [n for n in self.nets if n in chosen]
            if self.only_nets:
                self.cho_only.SetSelection(1)
            self._status_row()
            self._save()
        dlg.Destroy()

    def on_open_logs(self, evt):
        self._open_path(runner.HERE)

    def on_reset_all(self, evt):
        """Forget every saved choice (global and of this board), then reopen
        the window with the defaults. Nothing on the board changes."""
        if wx.MessageBox(_("Forget every saved choice (language, engine, window and the choices made for this "
                           "board)? The board is not touched."), _("Datasheet Autorouter for KiCad"),
                         wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING, self) != wx.YES:
            return
        for f in (runner.SETTINGS, self.work / "plugin_settings.json"):
            try:
                Path(f).unlink()
            except OSError:
                pass
        self._no_save = True                     # closing must not write them again
        self.timer.Stop()
        self._end(ID_RESTART)

    def on_folder(self, evt):
        """Show the work folder in the file manager."""
        self.work.mkdir(exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(str(self.work))
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(self.work)])
        except Exception as err:
            wx.MessageBox(f"{self.work}\n\n{err}", _("Datasheet Autorouter for KiCad"), wx.OK, self)

    # ------------------------------------------------------------------
    # apply / close
    # ------------------------------------------------------------------
    def on_apply(self, evt):
        """Ask, then put the new copper on the open board."""
        m = self.model
        r = m.result or {}
        warn = "" if r.get("good") else _("\n\nNOTE: the routing is NOT complete or the verification found "
                                          "problems (see the Report tab). The tracks are added as they are.")
        # the board was changed in KiCad while (or after) routing?
        changed = self.host.changes_since(self.route_state) if self.host else []
        if changed:
            warn += _("\n\nWARNING: the board has changed since the routing started:\n") + \
                "\n".join("  - " + c for c in changed[:12]) + \
                _("\nThe new tracks may not fit any more: better route again.")
        ask = wx.MessageBox(_(
            "Add {t} track segments and {v} vias to the open board?\n\n"
            "Tracks already on the board are not touched. Nothing is saved to disk: "
            "you can take it away with 'Undo the last Apply' or close without saving.", t=len(m.tracks), v=len(m.vias)) + warn,
            _("Datasheet Autorouter for KiCad"), wx.YES_NO | wx.ICON_QUESTION | (wx.NO_DEFAULT if changed else 0), self)
        if ask != wx.YES:
            return
        self._save()
        self._save_global()
        if self.host is None:                  # modal: the caller applies after closing
            self.apply_file = str(self.paths["copper"])
            self.timer.Stop()
            self.EndModal(wx.ID_OK)
            return
        try:
            text, bad = self.host.apply(str(self.paths["copper"]))
        except Exception as err:
            wx.MessageBox(_("Could not add the tracks:\n{err}", err=err), _("Datasheet Autorouter for KiCad"),
                          wx.OK | wx.ICON_ERROR, self)
            return
        self.btn_undo.Enable(True)
        self.btn_apply.Disable()               # once is enough: route again for a new result
        self._refresh_connected()              # the counts at the bottom now include the new tracks
        self._status_row()
        wx.MessageBox(text, _("Datasheet Autorouter for KiCad"), wx.OK | (wx.ICON_WARNING if bad else wx.ICON_INFORMATION),
                      self)

    def on_undo(self, evt):
        """Take away what the last Apply put on the board."""
        if self.host is None:
            return
        if wx.MessageBox(_("Take away the tracks, vias and zones added by the last Apply?"),
                         _("Datasheet Autorouter for KiCad"), wx.YES_NO | wx.ICON_QUESTION, self) != wx.YES:
            return
        n = self.host.undo()
        self.btn_undo.Disable()
        self.btn_len_undo.Disable()
        self.btn_apply.Enable(bool(self.model.tracks or self.model.vias))
        self._refresh_connected()              # the counts at the bottom without the removed tracks
        self._status_row()
        wx.MessageBox(_("{n} items taken away from the board.", n=n), _("Datasheet Autorouter for KiCad"), wx.OK, self)

    def _end(self, code):
        """Close the window: modal -> EndModal(code); not modal -> destroy it
        (and reopen it when the language was changed)."""
        if self.IsModal():
            self.EndModal(code)
            return
        again = self.on_restart if code == ID_RESTART else None
        self.Destroy()
        if again:
            again()

    def on_activate(self, evt):
        """Back to the window after working in KiCad: new net classes made in
        Board Setup appear in the Critical nets list at once."""
        evt.Skip()
        if not evt.GetActive() or self.host is None or self.proc is not None:
            return
        self._refresh_connected()
        self._status_row()
        try:
            classes = self.host.net_classes()
        except Exception:
            return
        if classes and classes != self.classes:
            checked = set(self._checked_items())
            self.classes = classes
            self.crit_items = [("class", c) for c in sorted(self.classes)
                               if c != "Default" and self.classes[c]] + [("net", n) for n in self.nets]
            self.lst_crit.Set([self._crit_label(x) for x in self.crit_items])
            for i, (k, v) in enumerate(self.crit_items):
                if f"{k}:{v}" in checked:
                    self.lst_crit.Check(i, True)
            self._order_refresh()
            self._crit_count()

    def on_close(self, evt):
        """Closing while something runs: ask first, then stop it."""
        self._shine_run(False)                   # no timer left running after the window
        if self.proc is not None or self.install is not None:
            if wx.MessageBox(_("Work is still in progress. Stop it and close?"), _("Datasheet Autorouter for KiCad"),
                             wx.YES_NO | wx.ICON_QUESTION, self) != wx.YES:
                return
            for p in (self.proc, self.install):
                try:
                    if p is not None:
                        p.kill()
                except Exception:
                    pass
        self.timer.Stop()
        self._save()
        self._save_global()
        self._end(wx.ID_CANCEL)
