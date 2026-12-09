#!/usr/bin/env python3
"""Merge the findings of several review passes into one ordered list.

Each input is one pass's final message saved to a file, in either shape the
review skills ask for:

- multi-perspective-review's FINDING blocks (path, line, severity,
  certainty, claim, evidence, assumes, fix), or "NO FINDINGS"
- lukasz-code-review's Step 4 list:
  `N. [severity · certainty] file:line - finding` with Checked, Assumes,
  Why it matters and Suggestion lines

The pass's name (its lens) is LENS=FILE, or the file name without its
extension. Severity and certainty synonyms are mapped (critical -> major,
question -> minor, style -> nit, ...).

Findings on the same file within 3 lines whose claims read alike are
merged: the most severe wording is kept and every lens that raised it is
listed. Findings that are near each other but read differently are kept
apart and cross-referenced under `nearby`, for Claude to judge - same
claim, contradiction, or two issues. Nothing is verified here: every
merged finding still needs checking against the code.

  python3 merge_findings.py [LENS=]FILE ... [--out merged.json]

Prints (or writes) {findings, failed, total}: findings sorted by severity
then certainty; failed lists inputs with nothing parseable (retry them, or
name them as failed in the report).
"""
import argparse
import json
import pathlib
import re
import sys

import review_lib as lib

LINE_SLACK = 3
SAME_CLAIM = 0.5

FIELD = re.compile(r"^\s*([A-Za-z][A-Za-z ]*?)\s*:\s?(.*)$")
FINDING_FIELDS = {"path", "line", "severity", "certainty", "claim", "evidence", "assumes", "fix"}
LIST_ITEM = re.compile(r"^\s*(\d+)\.\s*\[([^\]]+)\]\s*(.+?)\s+[-\u2013\u2014]\s+(.+)$")
LIST_FIELDS = {"checked": "evidence", "assumes": "assumes", "why it matters": "why", "suggestion": "fix"}


def _location(text):
    """(path, line) from `path:line`, `path:10-20` or `path`."""
    text = text.strip().strip("`")
    m = re.match(r"^(.+?):(\d+)(?:-(\d+))?$", text)
    if m:
        return m.group(1), int(m.group(3) or m.group(2))
    return (text or None), None


def parse_blocks(text):
    """FINDING blocks; a field's value runs on until the next field or block."""
    found = []
    for chunk in re.split(r"(?m)^\s*FINDING\s*$", text)[1:]:
        item, key = {}, None
        for line in chunk.splitlines():
            m = FIELD.match(line)
            if m and m.group(1).lower() in FINDING_FIELDS:
                key = m.group(1).lower()
                item[key] = m.group(2).strip()
            elif key and line.strip():
                item[key] += "\n" + line.rstrip()
        if item:
            found.append(item)
    out = []
    for item in found:
        path = (item.get("path") or "").strip("` ") or None
        line = re.match(r"\d+", item.get("line") or "")
        out.append({
            "path": path, "line": int(line.group()) if line else None,
            "severity": item.get("severity"), "certainty": item.get("certainty"),
            "claim": item.get("claim", "").strip(), "evidence": item.get("evidence", "").strip(),
            "assumes": item.get("assumes", "").strip(), "fix": item.get("fix", "").strip(),
        })
    return out


def parse_list(text):
    """lukasz-code-review's numbered Step 4 report."""
    out, current, key = [], None, None
    for line in text.splitlines():
        m = LIST_ITEM.match(line)
        if m:
            labels = re.split(r"\s*[·|,/]\s*", m.group(2))
            path, num = _location(m.group(3))
            current = {"path": path, "line": num, "severity": labels[0] if labels else None,
                       "certainty": labels[1] if len(labels) > 1 else None,
                       "claim": m.group(4).strip(), "evidence": "", "assumes": "", "fix": "", "why": ""}
            out.append(current)
            key = None
            continue
        f = FIELD.match(line)
        if current and f and f.group(1).lower() in LIST_FIELDS:
            key = LIST_FIELDS[f.group(1).lower()]
            current[key] = f.group(2).strip()
        elif current and key and line.strip() and line.startswith((" ", "\t")):
            current[key] += "\n" + line.strip()
    return out


def parse(text):
    """(findings, ok): ok is False when the text holds neither shape nor NO FINDINGS."""
    if re.search(r"(?m)^\s*FINDING\s*$", text):
        return parse_blocks(text), True
    items = parse_list(text)
    if items:
        return items, True
    return [], bool(re.search(r"\bNO FINDINGS\b", text, re.I))


def normalize(item, lens):
    sev = lib.severity(item.get("severity")) or "minor"
    cert = lib.certainty(item.get("certainty")) or "unsure"
    assumes = item.get("assumes") or ""
    if assumes.lower() in ("none", "n/a", "-"):
        assumes = ""
    fix = item.get("fix") or ""
    if fix.lower() in ("none", "n/a", "-"):
        fix = ""
    return {"path": item.get("path"), "line": item.get("line"), "severity": sev, "certainty": cert,
            "claim": item.get("claim", ""), "evidence": item.get("evidence", ""), "assumes": assumes,
            "fix": fix, "why": item.get("why", ""), "lens": lens, "lenses": [lens],
            "from": [{"lens": lens, "severity": sev, "certainty": cert, "claim": item.get("claim", "")}]}


def rank(f):
    return (lib.SEVERITY_ORDER[f["severity"]], lib.CERTAINTY_ORDER[f["certainty"]])


def near(a, b):
    if a["path"] != b["path"]:
        return False
    if a["path"] is None:
        return True
    if a["line"] is None or b["line"] is None:
        return a["line"] == b["line"]
    return abs(a["line"] - b["line"]) <= LINE_SLACK


def merge(findings):
    merged = []
    for f in findings:
        same = next((m for m in merged if near(m, f) and lib.similarity(m["claim"], f["claim"]) >= SAME_CLAIM), None)
        if same is None:
            merged.append(f)
            continue
        if rank(f) < rank(same):  # keep the most severe, most certain wording
            keep = dict(f, lenses=same["lenses"], **{"from": same["from"]})
            same.clear()
            same.update(keep)
        for lens in f["lenses"]:
            if lens not in same["lenses"]:
                same["lenses"].append(lens)
        same["from"] += f["from"]
    merged.sort(key=rank)
    for i, f in enumerate(merged):
        f["n"] = i + 1
    for f in merged:
        f["nearby"] = [g["n"] for g in merged if g is not f and near(f, g)]
    return merged


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("inputs", nargs="+", metavar="[LENS=]FILE")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    every, failed = [], []
    for spec in a.inputs:
        lens, _, path = spec.rpartition("=")
        path = pathlib.Path(path)
        lens = lens or path.stem
        items, ok = parse(path.read_text())
        if not ok:
            failed.append({"lens": lens, "file": str(path)})
        every += [normalize(i, lens) for i in items]
    merged = merge(every)
    result = {"findings": merged, "failed": failed, "total": {"raw": len(every), "merged": len(merged)}}
    if len(merged) > 15:
        result["note"] = f"{len(merged)} findings: past 15, keep the ones a human reviewer would type"
    if a.out:
        lib.write_json(a.out, result)
        print(f"wrote {a.out}: {len(every)} findings from {len(a.inputs)} passes -> {len(merged)}"
              + (f"; failed: {', '.join(x['lens'] for x in failed)}" if failed else ""))
    else:
        json.dump(result, sys.stdout, indent=2, ensure_ascii=False)
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
