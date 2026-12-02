"""
widgets.py - lists and drop-down choices drawn by the plugin itself.

With KiCad's dark theme on Windows some native controls draw the selected
row white with white text, so it cannot be read. These replacements draw
every row themselves: the selected row is LIGHT BLUE WITH BLACK TEXT, the
others follow the theme. They offer the few methods the window uses, with
the same names as the wx controls they replace.

  ChoiceBox  replaces wx.Choice        (drop-down list)
  PlainList  replaces wx.ListBox       (one column, one selection)
  CheckList  replaces wx.CheckListBox  (a tick box on every row)
  TableList  replaces wx.ListCtrl      (several columns, report style)
"""
import wx
import wx.adv

SEL_BG = wx.Colour(170, 205, 255)      # selected row: light blue ...
SEL_FG = wx.Colour(0, 0, 0)            # ... with black text
ROW_PAD = 6                            # pixels above and below the text


def dark():
    """True when KiCad (Windows) uses a dark theme: dark window background."""
    c = wx.SystemSettings.GetColour(wx.SYS_COLOUR_WINDOW)
    return (0.299 * c.Red() + 0.587 * c.Green() + 0.114 * c.Blue()) < 128


def accent(kind):
    """Text colours readable on both themes:
    'steps' (the 'How to' boxes), 'warn' (warnings), 'hint' (small notes)."""
    if dark():
        return {"steps": wx.Colour(140, 200, 255), "warn": wx.Colour(255, 120, 120),
                "hint": wx.Colour(185, 185, 185)}[kind]
    return {"steps": wx.Colour(20, 70, 140), "warn": wx.Colour(170, 40, 40),
            "hint": wx.Colour(90, 90, 90)}[kind]


def theme():
    """Background and text colour of lists in the current theme."""
    return (wx.SystemSettings.GetColour(wx.SYS_COLOUR_LISTBOX),
            wx.SystemSettings.GetColour(wx.SYS_COLOUR_LISTBOXTEXT))


# ---------------------------------------------------------------------------
# drop-down choice
# ---------------------------------------------------------------------------

class ChoiceBox(wx.adv.OwnerDrawnComboBox):
    """A read-only drop-down list that draws its own rows."""

    def __init__(self, parent, choices=(), size=wx.DefaultSize):
        super().__init__(parent, choices=list(choices), size=size, style=wx.CB_READONLY)
        # wide enough for the longest entry (wx.Choice does this by itself)
        if choices and size == wx.DefaultSize:
            w = max(self.GetTextExtent(str(c))[0] for c in choices) + 44
            self.SetMinSize((min(max(w, 90), 420), -1))

    def Bind(self, event, handler, *a, **k):
        """Code written for wx.Choice binds EVT_CHOICE: here it is EVT_COMBOBOX."""
        if event is wx.EVT_CHOICE:
            event = wx.EVT_COMBOBOX
        return super().Bind(event, handler, *a, **k)

    def OnDrawItem(self, dc, rect, item, flags):
        if item == wx.NOT_FOUND:
            return
        bg, fg = theme()
        selected = flags & wx.adv.ODCB_PAINTING_SELECTED
        in_field = flags & wx.adv.ODCB_PAINTING_CONTROL       # the closed box itself
        if selected and not in_field:
            dc.SetBrush(wx.Brush(SEL_BG))
            dc.SetPen(wx.TRANSPARENT_PEN)
            dc.DrawRectangle(rect)
            dc.SetTextForeground(SEL_FG)
        else:
            dc.SetTextForeground(fg)
        h = dc.GetTextExtent("Ag")[1]
        dc.DrawText(self.GetString(item), rect.x + 4, rect.y + (rect.height - h) // 2)

    def OnDrawBackground(self, dc, rect, item, flags):
        bg, fg = theme()
        if flags & wx.adv.ODCB_PAINTING_SELECTED and not flags & wx.adv.ODCB_PAINTING_CONTROL:
            return                          # drawn by OnDrawItem
        dc.SetBrush(wx.Brush(bg))
        dc.SetPen(wx.TRANSPARENT_PEN)
        dc.DrawRectangle(rect)

    def OnMeasureItem(self, item):
        return self.GetCharHeight() + ROW_PAD


# ---------------------------------------------------------------------------
# lists
# ---------------------------------------------------------------------------

class _Rows(wx.VListBox):
    """Common part: rows of text, one selection, own drawing."""

    def __init__(self, parent, choices=()):
        super().__init__(parent, style=wx.BORDER_SIMPLE)
        self.items = list(choices)
        self._handlers = {}
        self.SetItemCount(len(self.items))
        bg, _ = theme()
        self.SetBackgroundColour(bg)

    def Set(self, items):
        self.items = list(items)
        self.SetItemCount(len(self.items))
        self.SetSelection(-1)
        self.Refresh()

    def OnMeasureItem(self, n):
        return self.GetCharHeight() + ROW_PAD

    def OnDrawBackground(self, dc, rect, n):
        bg, _ = theme()
        dc.SetBrush(wx.Brush(SEL_BG if self.IsSelected(n) else bg))
        dc.SetPen(wx.TRANSPARENT_PEN)
        dc.DrawRectangle(rect)

    def _text_colour(self, dc, n):
        dc.SetTextForeground(SEL_FG if self.IsSelected(n) else theme()[1])


class PlainList(_Rows):
    """One column of text (replaces wx.ListBox)."""

    def OnDrawItem(self, dc, rect, n):
        self._text_colour(dc, n)
        dc.DrawText(self.items[n], rect.x + 4, rect.y + ROW_PAD // 2)


class CheckList(_Rows):
    """A tick box on every row (replaces wx.CheckListBox). A click on the
    box, or the space bar on the selected row, ticks / unticks it and
    sends EVT_CHECKLISTBOX to the handler bound to it."""

    BOX = 16

    def __init__(self, parent, choices=()):
        super().__init__(parent, choices)
        self.checked = set()
        super().Bind(wx.EVT_LEFT_DOWN, self._on_click)
        super().Bind(wx.EVT_KEY_DOWN, self._on_key)

    def Bind(self, event, handler, *a, **k):
        if event is wx.EVT_CHECKLISTBOX:
            self._handlers["check"] = handler          # called by _toggle
            return None
        return super().Bind(event, handler, *a, **k)

    def Set(self, items):
        self.checked = set()
        super().Set(items)

    def Check(self, i, on=True):
        (self.checked.add if on else self.checked.discard)(i)
        self.RefreshRow(i) if 0 <= i < len(self.items) else None

    def IsChecked(self, i):
        return i in self.checked

    def _toggle(self, i):
        self.Check(i, i not in self.checked)
        h = self._handlers.get("check")
        if h:
            h(None)

    def _on_click(self, evt):
        i = self.VirtualHitTest(evt.GetY())
        if i != wx.NOT_FOUND and evt.GetX() <= self.BOX + 10:
            self.SetSelection(i)
            self._toggle(i)
        else:
            evt.Skip()                                   # normal selection

    def _on_key(self, evt):
        i = self.GetSelection()
        if evt.GetKeyCode() == wx.WXK_SPACE and i != wx.NOT_FOUND:
            self._toggle(i)
        else:
            evt.Skip()

    def OnDrawItem(self, dc, rect, n):
        b = self.BOX
        box = wx.Rect(rect.x + 4, rect.y + (rect.height - b) // 2, b, b)
        flags = wx.CONTROL_CHECKED if n in self.checked else 0
        wx.RendererNative.Get().DrawCheckBox(self, dc, box, flags)
        self._text_colour(dc, n)
        dc.DrawText(self.items[n], rect.x + b + 10, rect.y + ROW_PAD // 2)


class TableList(_Rows):
    """Rows with several columns (replaces wx.ListCtrl in report style).
    The column titles are drawn as the first, fixed line of the control."""

    def __init__(self, parent):
        super().__init__(parent, ())
        self.columns = []                                # [(title, width px)]
        self.rows = []                                   # [[text per column]]

    # --- the ListCtrl methods the window uses ---------------------------
    def InsertColumn(self, i, title, width=100):
        self.columns.insert(i, (title, width))

    def DeleteAllItems(self):
        self.rows = []
        self.SetItemCount(1)                             # row 0 = the titles
        self.SetSelection(-1)
        self.Refresh()

    def GetItemCount(self):
        return len(self.rows)

    def InsertItem(self, i, text):
        self.rows.insert(i, [text] + [""] * (len(self.columns) - 1))
        self.SetItemCount(len(self.rows) + 1)
        return i

    def SetItem(self, i, col, text):
        self.rows[i][col] = text
        self.RefreshRow(i + 1)

    def GetFirstSelected(self):
        s = self.GetSelection()
        return s - 1 if s >= 1 else -1

    # --- drawing -----------------------------------------------------------
    def OnDrawBackground(self, dc, rect, n):
        if n == 0:                                       # the titles
            dc.SetBrush(wx.Brush(wx.SystemSettings.GetColour(wx.SYS_COLOUR_BTNFACE)))
            dc.SetPen(wx.TRANSPARENT_PEN)
            dc.DrawRectangle(rect)
        else:
            super().OnDrawBackground(dc, rect, n)

    def OnDrawItem(self, dc, rect, n):
        if n == 0:
            dc.SetTextForeground(wx.SystemSettings.GetColour(wx.SYS_COLOUR_BTNTEXT))
            texts = [t for t, _ in self.columns]
        else:
            self._text_colour(dc, n)
            texts = self.rows[n - 1]
        x = rect.x + 4
        for (title, w), t in zip(self.columns, texts):
            dc.SetClippingRegion(x, rect.y, w - 6, rect.height)
            dc.DrawText(t, x, rect.y + ROW_PAD // 2)
            dc.DestroyClippingRegion()
            x += w

    def OnDrawSeparator(self, dc, rect, n):
        pass

    def IsSelected(self, n):
        return n != 0 and super().IsSelected(n)
