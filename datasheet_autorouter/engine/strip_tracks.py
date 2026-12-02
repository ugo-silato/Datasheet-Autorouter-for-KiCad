#!/usr/bin/env python3
r"""
strip_tracks.py - make an "unrouted" copy of a KiCad board.

Removes every top-level track segment, track arc and via from a
.kicad_pcb file and writes the result to a NEW file. Footprints, zones,
board outline, net classes and stackup are left untouched, so the copy
can be used as a test input for the autorouter.

Usage:
    python strip_tracks.py board.kicad_pcb [output.kicad_pcb]
    python strip_tracks.py board.kicad_pcb out.kicad_pcb --remove-nets "FB_|VOUT|\+5V$"

With --remove-nets only the tracks and vias of the nets whose name matches
the regular expression are removed: a partly routed board, to test that the
router keeps what is already there.

The original file is never modified.
"""
import os
import re
import sys

# Top-level s-expression items that are routing copper and must be removed.
ROUTING_ITEMS = ("(segment", "(via", "(arc")


def block_end(text, start):
    """Return the index just after the ')' that closes the '(' at `start`.

    Strings are skipped so that parentheses inside quoted text
    (for example in a net name) do not break the depth count.
    """
    depth = 0
    i = start
    in_string = False
    while i < len(text):
        c = text[i]
        if in_string:
            if c == "\\":          # escaped character inside a string
                i += 1
            elif c == '"':
                in_string = False
        elif c == '"':
            in_string = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise ValueError("unbalanced parentheses in board file")


def item_net(block, names):
    """Net name of a (segment ...) / (via ...) block. Old files store a net
    number: 'names' maps the numbers to names."""
    m = re.search(r'\(net\s+(?:(\d+)\s+)?"([^"]*)"\)', block)
    if m:
        return m.group(2)
    m = re.search(r"\(net\s+(\d+)\)", block)
    return names.get(m.group(1), "") if m else ""


def strip_tracks(text, only=None):
    """Return (new_text, removed_count) with the routing items removed.
    'only' is an optional compiled regular expression: when given, an item
    is removed only if its net name matches."""
    # net number -> name table of older file formats
    names = dict(re.findall(r'\n\t\(net (\d+) "([^"]*)"\)', text))
    out = []            # pieces of the file that are kept
    removed = 0         # how many items were dropped
    depth = 0           # current nesting depth (1 = inside kicad_pcb)
    i = 0
    keep_from = 0       # start of the piece currently being kept
    in_string = False
    while i < len(text):
        c = text[i]
        if in_string:
            if c == "\\":
                i += 1
            elif c == '"':
                in_string = False
        elif c == '"':
            in_string = True
        elif c == "(":
            # Only items directly inside (kicad_pcb ...) are board tracks;
            # arcs inside footprints or zones are deeper and are kept.
            if depth == 1 and text.startswith(ROUTING_ITEMS, i):
                # make sure "(via" is not the start of a longer keyword
                word_end = i + 1
                while text[word_end].isalnum() or text[word_end] == "_":
                    word_end += 1
                if text[i:word_end] in ROUTING_ITEMS:
                    end = block_end(text, i)
                    if only is not None and not only.search(item_net(text[i:end], names)):
                        i = end                    # another net: keep this item
                        continue
                    # drop the indentation/newline that preceded the item
                    out.append(text[keep_from:i].rstrip(" \t"))
                    if out[-1].endswith("\n"):
                        out[-1] = out[-1][:-1]
                    keep_from = end
                    i = end
                    removed += 1
                    continue
            depth += 1
        elif c == ")":
            depth -= 1
        i += 1
    out.append(text[keep_from:])
    return "".join(out), removed


def main():
    args = sys.argv[1:]
    only = None
    if "--remove-nets" in args:                    # optional net filter
        k = args.index("--remove-nets")
        only = re.compile(args[k + 1])
        del args[k:k + 2]
    sys.argv = [sys.argv[0]] + args
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    src = sys.argv[1]
    # default output name: <board>_notracks.kicad_pcb next to the input
    dst = sys.argv[2] if len(sys.argv) > 2 else \
        os.path.splitext(src)[0] + "_notracks.kicad_pcb"
    with open(src, encoding="utf-8") as f:
        text = f.read()
    new_text, removed = strip_tracks(text, only)
    with open(dst, "w", encoding="utf-8") as f:
        f.write(new_text)
    print(f"removed {removed} tracks/arcs/vias -> {dst}")


if __name__ == "__main__":
    main()
