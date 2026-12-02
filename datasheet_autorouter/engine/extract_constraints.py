#!/usr/bin/env python3
"""
extract_constraints.py
======================
Stage 1 of the "datasheet-aware autorouter" project.

Reads one or more datasheet PDFs of a component, sends them to the Claude API
and gets back a JSON file of PCB layout constraints (schema v0.2), then writes:
  - cache/<COMPONENT>.json        -> the constraints (reusable across projects)
  - cache/<COMPONENT>_review.html -> validation table to accept/reject each item
  - cache/<COMPONENT>_review.csv  -> same table, for spreadsheets

Optional: --compare <reference.json> prints which reference constraints were
found or missed (used to check the script against the manual Stage 0 result).

Three backends (--backend):
  claude-code (default) -> runs "claude -p" with your Claude subscription
  api                   -> Claude API, needs ANTHROPIC_API_KEY and "pip install anthropic"
  manual                -> no AI call: uses cache/<COMPONENT>.json made in chat

Usage examples:
  python extract_constraints.py LC76G hd.pdf refdesign.pdf --antenna passive
  python extract_constraints.py LC76G hd.pdf refdesign.pdf --antenna passive --compare LC76G_constraints.json
  python extract_constraints.py LC76G --backend manual
"""

import argparse        # command-line parsing
import base64          # PDFs are sent to the API as base64
import csv             # CSV export of the review table
import hashlib         # hash of the input PDFs, used as cache key
import html            # escaping text for the HTML table
import json            # read/write constraint files
import os              # environment variables
import sys             # exit codes
from pathlib import Path  # path handling

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Model used for extraction (can be overridden with --model)
DEFAULT_MODEL = "claude-opus-5-5"

# Folder where the JSON constraints and review tables are stored
CACHE_DIR = Path(__file__).parent / "cache"

# Allowed values for the enumerated fields of the schema.
# Used both in the prompt and to validate the model's answer.
ALLOWED = {
    "origin": {"explicit", "interpreted"},
    "phase": {"placement_check", "routing_rule", "review_only"},
    "confidence": {"high", "medium", "low"},
}

# Instructions sent to Claude. They encode every rule decided in Stage 0.
SYSTEM_PROMPT = """You extract PCB layout constraints from component datasheets.
Return ONLY a JSON object, no prose, no markdown fences, with this structure:
{
  "schema_version": "0.2",
  "component": "<name>",
  "variant_notes": "<configuration assumptions, e.g. passive antenna>",
  "documents": {"<short id>": "<full document title and version>"},
  "constraints": [
    {
      "id": "<COMPONENT>-001",
      "nets_pins": ["<pin or net names>"],
      "category": "impedance|length|via|isolation|placement|decoupling|width|ground|keepout|component_spec|schematic",
      "description": "<short English description>",
      "value": {<numeric fields with units in the key, e.g. "max_distance_mm": 2>} or null,
      "origin": "explicit|interpreted",
      "source_text": "<short verbatim quote from the document>",
      "source": [{"document": "<short id>", "page": <PDF page number>}],
      "phase": "placement_check|routing_rule|review_only",
      "confidence": "high|medium|low",
      "notes": "<optional>"
    }
  ]
}
Rules:
- Every constraint MUST cite the PDF page(s) it comes from.
- "explicit" only when the number/requirement is literally in the document.
  Vague wording ("as close as possible", "short") turned into a number is
  "interpreted" and the reasoning goes in "notes".
- The user places components; the router only connects them. So:
  placement_check = proximity, keep-out, ordering, distances, trace length
  fixed by placement (warnings only, the user decides);
  routing_rule = impedance/width, vias, ground guard, clearances, trace widths;
  review_only = schematic choices, component specs, things not checkable on copper.
- An interpreted value must be physically realistic given typical part sizes;
  never set a limit that normal placement cannot meet.
- Skip constraints that do not apply to the stated configuration.
- English only."""


# ---------------------------------------------------------------------------
# Cache helpers
# ---------------------------------------------------------------------------

def pdf_hash(pdf_paths, antenna):
    """Return a short hash of the PDF contents plus options.
    If nothing changed, the cached JSON is reused and the API is not called."""
    h = hashlib.sha256()
    for p in sorted(pdf_paths):          # sorted: order of arguments irrelevant
        h.update(Path(p).read_bytes())
    h.update(str(antenna).encode())       # options change the result too
    return h.hexdigest()[:16]


def load_cache(component, digest):
    """Return cached constraints if they exist and match the input hash."""
    path = CACHE_DIR / f"{component}.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    # The hash is stored in a private field "_input_hash"
    return data if data.get("_input_hash") == digest else None


# ---------------------------------------------------------------------------
# Claude API call
# ---------------------------------------------------------------------------

def call_claude(component, pdf_paths, antenna, model):
    """Send the PDFs to Claude and return the parsed JSON answer."""
    import anthropic  # imported here so --help works without the package

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY automatically

    # Build the message: one "document" block per PDF, then the request text
    content = []
    for p in pdf_paths:
        data = base64.standard_b64encode(Path(p).read_bytes()).decode()
        content.append({
            "type": "document",
            "source": {"type": "base64", "media_type": "application/pdf", "data": data},
            "title": Path(p).name,   # lets the model refer to each document
        })
    request = f"Component: {component}."
    if antenna:
        request += f" Antenna configuration: {antenna}."
    request += " Extract all PCB layout constraints."
    content.append({"type": "text", "text": request})

    # Streaming avoids timeouts on long answers from large datasheets
    with client.messages.stream(
        model=model,
        max_tokens=16000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": content}],
    ) as stream:
        msg = stream.get_final_message()

    # Join all text blocks of the answer and parse the JSON
    text = "".join(b.text for b in msg.content if b.type == "text")
    return parse_json_text(text)


def parse_json_text(text):
    """Turn the model's text answer into a dict.
    Strips ``` fences and any prose before/after the JSON object."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0]
    # Keep only what is between the first '{' and the last '}'
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise ValueError("No JSON object found in the answer")
    return json.loads(text[start:end + 1])


def call_claude_code(component, pdf_paths, antenna, model):
    """Run Claude Code in headless mode (claude -p) using the user's
    subscription instead of an API key. Claude Code reads the PDFs itself."""
    import shutil       # find the 'claude' executable on PATH
    import subprocess   # run the external command

    exe = shutil.which("claude")   # also finds claude.cmd / claude.exe on Windows
    if not exe:
        sys.exit("Claude Code not found. Install it and run 'claude' once to log in.")

    # Absolute paths, so Claude Code finds the files wherever they are
    files = [str(Path(p).resolve()) for p in pdf_paths]
    prompt = (SYSTEM_PROMPT
              + f"\n\nComponent: {component}."
              + (f" Antenna configuration: {antenna}." if antenna else "")
              + "\nRead these PDF files completely (all pages) and extract all PCB "
              + "layout constraints:\n" + "\n".join(files)
              + "\nYour final answer must be ONLY the JSON object.")

    cmd = [exe, "-p", prompt,
           "--output-format", "json",   # wrapper JSON with the answer in "result"
           "--allowedTools", "Read"]    # read-only: it can open files, nothing else
    if model:
        cmd += ["--model", model]
    # Allow access to every folder that contains a PDF
    for d in sorted({str(Path(f).parent) for f in files}):
        cmd += ["--add-dir", d]

    # Run and wait (large datasheets can take a few minutes)
    # stdin=DEVNULL: otherwise claude -p waits for piped input before starting
    proc = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                          encoding="utf-8", timeout=1800)
    if proc.returncode != 0:
        sys.exit(f"Claude Code error:\n{proc.stderr or proc.stdout}")

    wrapper = json.loads(proc.stdout)          # {"result": "...", "is_error": ...}
    if wrapper.get("is_error"):
        sys.exit(f"Claude Code reported an error:\n{wrapper.get('result')}")
    return parse_json_text(wrapper["result"])


def load_manual(component):
    """'manual' backend: use a JSON produced in chat and copied into cache/."""
    path = CACHE_DIR / f"{component}.json"
    if not path.exists():
        sys.exit(f"Manual mode: put the JSON from the chat in {path}")
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Validation of the model's answer
# ---------------------------------------------------------------------------

def validate(data):
    """Check schema rules; return a list of warning strings (empty = OK)."""
    problems = []
    for c in data.get("constraints", []):
        cid = c.get("id", "?")
        # Enumerated fields must use allowed values
        for field, allowed in ALLOWED.items():
            if c.get(field) not in allowed:
                problems.append(f"{cid}: invalid {field} = {c.get(field)!r}")
        # Every constraint needs at least one page reference
        if not c.get("source") or not all("page" in s for s in c["source"]):
            problems.append(f"{cid}: missing page reference")
        # Interpreted values should explain the reasoning
        if c.get("origin") == "interpreted" and not c.get("notes"):
            problems.append(f"{cid}: interpreted value without notes")
    return problems


# ---------------------------------------------------------------------------
# Review table output
# ---------------------------------------------------------------------------

COLUMNS = ["id", "phase", "nets_pins", "category", "description", "value",
           "origin", "confidence", "source", "source_text", "notes"]


def cell(c, key):
    """Format one field of a constraint as plain text for the table."""
    v = c.get(key)
    if key == "source":   # e.g. "HD p.26, RD p.16"
        return ", ".join(f"{s.get('document')} p.{s.get('page')}" for s in v or [])
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False)
    return "" if v is None else str(v)


def write_csv(data, path):
    """CSV with an extra empty 'accept' column for the user's decision."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")   # ';' opens cleanly in Italian Excel
        w.writerow(COLUMNS + ["accept"])
        for c in data["constraints"]:
            w.writerow([cell(c, k) for k in COLUMNS] + [""])


def write_html(data, path):
    """Standalone HTML table; interpreted rows highlighted in yellow."""
    rows = []
    for c in data["constraints"]:
        style = ' style="background:#fff3c4"' if c.get("origin") == "interpreted" else ""
        tds = "".join(f"<td>{html.escape(cell(c, k))}</td>" for k in COLUMNS)
        # Checkbox for accept/reject (visual only, decisions go in the CSV)
        rows.append(f"<tr{style}>{tds}<td><input type=checkbox></td></tr>")
    head = "".join(f"<th>{k}</th>" for k in COLUMNS + ["accept"])
    page = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>{html.escape(data.get('component', ''))} constraints review</title>
<style>body{{font-family:sans-serif;font-size:13px}}
table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:4px;vertical-align:top}}
th{{background:#eee}}</style></head><body>
<h2>{html.escape(data.get('component', ''))} — {html.escape(data.get('variant_notes', ''))}</h2>
<p>Yellow rows = interpreted values, check them first.</p>
<table><tr>{head}</tr>{''.join(rows)}</table></body></html>"""
    Path(path).write_text(page, encoding="utf-8")


# ---------------------------------------------------------------------------
# Comparison with a reference file (Stage 0 manual extraction)
# ---------------------------------------------------------------------------

import re  # used to normalise pin names and split words

# Common words that carry no meaning for matching
STOPWORDS = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "with", "near",
             "be", "is", "are", "must", "should", "each", "any", "all", "for", "from",
             "it", "if", "by", "at", "as", "than", "then", "keep", "place", "pin"}


def norm_pins(c):
    """Pin/net names in a comparable form.
    'RF_IN (pin 11)' -> 'RF_IN', 'C401 10 uF' -> 'C401'. Only the first token is kept."""
    out = set()
    for p in c.get("nets_pins", []):
        tok = re.split(r"[\s(]", p.strip())[0].upper()
        if tok and tok != "*":
            out.add(tok)
    return out


def words(c):
    """Meaningful lowercase words of the description (for text similarity)."""
    w = re.findall(r"[a-z0-9]+", c.get("description", "").lower())
    return {x for x in w if x not in STOPWORDS and len(x) > 1}


def similarity(a, b):
    """Score: 20% pin overlap + 80% word overlap (Jaccard), +0.15 if same category.
    Text weighs more because many constraints share the same pin (e.g. RF_IN)."""
    pa, pb = norm_pins(a), norm_pins(b)
    wa, wb = words(a), words(b)
    pin = len(pa & pb) / len(pa | pb) if pa | pb else 0.5   # no pins on both = neutral
    txt = len(wa & wb) / len(wa | wb) if wa | wb else 0
    bonus = 0.15 if a.get("category") == b.get("category") else 0
    return 0.2 * pin + 0.8 * txt + bonus


def compare(data, ref_path, threshold=0.25):
    """For each reference constraint find the most similar extracted one.
    One extracted item may cover several reference items (and vice versa),
    so this is a fuzzy match, not a 1:1 key match. Always check by eye."""
    ref = json.loads(Path(ref_path).read_text(encoding="utf-8"))
    got = data["constraints"]
    used = set()   # ids of extracted constraints matched at least once

    print(f"\nComparison with {ref_path} (fuzzy, threshold {threshold}):")
    found = 0
    for r in ref["constraints"]:
        # Best candidate by similarity score
        best = max(got, key=lambda g: similarity(r, g), default=None)
        score = similarity(r, best) if best else 0
        if best and score >= threshold:
            found += 1
            used.add(best["id"])
            print(f"  FOUND  {r['id']} -> {best['id']} ({score:.2f}) {r['description'][:60]}")
        else:
            print(f"  MISSED {r['id']} ({score:.2f}) {r['description']}")

    # Extracted items that matched nothing: new information, to review
    extra = [g for g in got if g["id"] not in used]
    print(f"Found {found}/{len(ref['constraints'])}; {len(extra)} extra constraints to review:")
    for g in extra:
        print(f"  EXTRA  {g['id']} [{g.get('phase')}] {g['description'][:80]}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Extract PCB layout constraints from datasheets")
    ap.add_argument("component", help="component name, e.g. LC76G")
    ap.add_argument("pdfs", nargs="*", help="datasheet / design guide PDFs (not needed in manual mode)")
    ap.add_argument("--backend", choices=["claude-code", "api", "manual"], default="claude-code",
                    help="claude-code = your subscription, api = API key, manual = JSON from chat")
    ap.add_argument("--antenna", choices=["passive", "active"], help="RF modules only")
    ap.add_argument("--model", default=None,
                    help=f"model name (api default: {DEFAULT_MODEL}; claude-code default: its own)")
    ap.add_argument("--force", action="store_true", help="ignore cache, extract again")
    ap.add_argument("--compare", help="reference JSON to compare against")
    args = ap.parse_args()

    CACHE_DIR.mkdir(exist_ok=True)

    if args.backend == "manual":
        # No PDFs and no AI call: just check and tabulate the chat JSON
        data = load_manual(args.component)
    else:
        if not args.pdfs:
            sys.exit("Give at least one PDF (or use --backend manual).")
        # Check the input files exist before spending anything
        for p in args.pdfs:
            if not Path(p).is_file():
                sys.exit(f"File not found: {p}")

        digest = pdf_hash(args.pdfs, args.antenna)

        # Reuse the cache unless --force or the PDFs changed
        data = None if args.force else load_cache(args.component, digest)
        if data:
            print("Using cached result (use --force to re-extract).")
        else:
            if args.backend == "api":
                if not os.environ.get("ANTHROPIC_API_KEY"):
                    sys.exit("Set the ANTHROPIC_API_KEY environment variable first.")
                model = args.model or DEFAULT_MODEL
                print(f"Sending {len(args.pdfs)} PDF(s) to the API ({model})...")
                data = call_claude(args.component, args.pdfs, args.antenna, model)
            else:
                print(f"Running Claude Code on {len(args.pdfs)} PDF(s), this can take minutes...")
                data = call_claude_code(args.component, args.pdfs, args.antenna, args.model)
            data["_input_hash"] = digest   # remember which input produced this
            data["_backend"] = args.backend
            out = CACHE_DIR / f"{args.component}.json"
            out.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"Saved {out}")

    # Schema check of the answer
    problems = validate(data)
    print(f"{len(data.get('constraints', []))} constraints, {len(problems)} schema warnings")
    for p in problems:
        print("  WARN", p)

    # Review tables
    write_csv(data, CACHE_DIR / f"{args.component}_review.csv")
    write_html(data, CACHE_DIR / f"{args.component}_review.html")
    print(f"Review tables written in {CACHE_DIR}")

    if args.compare:
        compare(data, args.compare)


if __name__ == "__main__":
    main()
