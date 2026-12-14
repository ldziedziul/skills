"""Helpers the review scripts share: review folders, atomic writes, links,
labels, unified-diff hunks and comment matching.

Not a command; render_report.py, fetch_pr_state.py, apply_evidence.py and
merge_findings.py import it.
"""
import datetime
import difflib
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys

SEVERITY_ORDER = {"major": 0, "minor": 1, "nit": 2}
CERTAINTY_ORDER = {"verified": 0, "likely": 1, "unsure": 2}
# Synonyms the review skills map (lukasz-code-review Step 4 labels).
SEVERITY_SYNONYMS = {
    "critical": "major", "blocker": "major", "must-fix": "major", "must fix": "major", "high": "major",
    "important": "minor", "should-fix": "minor", "should fix": "minor", "question": "minor",
    "medium": "minor", "idea": "minor", "suggestion": "minor",
    "style": "nit", "low": "nit", "trivial": "nit", "nitpick": "nit",
}
CERTAINTY_SYNONYMS = {"confirmed": "verified", "certain": "verified", "probable": "likely",
                      "possible": "unsure", "uncertain": "unsure", "speculative": "unsure"}

HERE = pathlib.Path(__file__).resolve().parent
CHECKER = HERE / "check_review_file.py"


def now():
    """The current time as review-file.md writes it: ISO 8601 UTC, seconds, Z."""
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def severity(value):
    v = (value or "").strip().lower()
    v = SEVERITY_SYNONYMS.get(v, v)
    return v if v in SEVERITY_ORDER else None


def certainty(value):
    v = (value or "").strip().lower()
    v = CERTAINTY_SYNONYMS.get(v, v)
    return v if v in CERTAINTY_ORDER else None


def slug(text, taken=()):
    """A finding id: lowercase words of the title joined by -, unique among taken."""
    base = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:60].strip("-") or "finding"
    out, n = base, 2
    while out in taken:
        out, n = f"{base}-{n}", n + 1
    return out


def review_folder(repo, number=None, kind=None, branch=None, state_home=None):
    """The folder review-file.md names for a review."""
    root = pathlib.Path(state_home or os.environ.get("XDG_STATE_HOME") or pathlib.Path.home() / ".local" / "state")
    owner, name = repo.split("/", 1)
    base = root / "pr-reviews" / owner / name
    folder = base / "branches" / branch.replace("/", "%2F") if branch else base / str(number)
    return folder / kind if kind in ("self", "reply") else folder


def read_json(path, default=None):
    path = pathlib.Path(path)
    if not path.exists():
        return default
    return json.loads(path.read_text())


def write_json(path, data):
    """Write whole and atomically: <name>.tmp in the same folder, renamed over <name>."""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def write_text(path, text):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def check_folder(folder):
    """Run check_review_file.py on a folder; its problems, [] when clean."""
    sys.path.insert(0, str(HERE))
    import check_review_file  # noqa: E402
    return check_review_file.problems(folder)


def diff_anchor(path):
    """The hex SHA-256 GitHub's changes view uses as the file's anchor."""
    return hashlib.sha256(path.encode()).hexdigest()


def diff_link(repo, number, path, line, side="RIGHT"):
    return f"https://github.com/{repo}/pull/{number}/changes#diff-{diff_anchor(path)}{'L' if side == 'LEFT' else 'R'}{line}"


def blob_link(repo, sha, path, line=None, start=None):
    url = f"https://github.com/{repo}/blob/{sha}/{path}"
    if line:
        url += f"#L{start}-L{line}" if start else f"#L{line}"
    return url


HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def hunks(patch):
    """[(old_start, old_end, new_start, new_end)] of a unified diff's hunks; an empty side has end < start."""
    out = []
    for line in (patch or "").splitlines():
        m = HUNK.match(line)
        if m:
            os_, oc = int(m.group(1)), int(m.group(2) or 1)
            ns, nc = int(m.group(3)), int(m.group(4) or 1)
            out.append((os_, os_ + oc - 1, ns, ns + nc - 1))
    return out


def touches(file_change, start, end, slack=3):
    """Whether a changed file's hunks reach the old-side lines start..end (within slack).

    file_change is one entry of pr-state.json's changedSince.files. A deleted
    or renamed file, or one whose patch GitHub left out, counts as touched.
    """
    if file_change is None:
        return False
    if file_change.get("status") in ("removed", "renamed") or file_change.get("patchMissing"):
        return True
    if start is None:
        return True
    for os_, oe, _, _ in file_change.get("hunks", []):
        lo, hi = os_, max(oe, os_)  # a pure insertion sits between os_ and os_+1
        if lo - slack <= end and start <= hi + slack:
            return True
    return False


def similarity(a, b):
    """How alike two comment texts are, 0..1, ignoring case, spacing and Markdown punctuation."""
    norm = lambda s: re.sub(r"[\s`*_>]+", " ", (s or "").lower()).strip()
    return difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()


def run_gh(args, runner=None):
    """Run gh with args, returning its stdout parsed as JSON. runner replaces subprocess in tests."""
    if runner is not None:
        return runner(args)
    out = subprocess.run(["gh"] + args, check=True, capture_output=True, text=True).stdout
    return json.loads(out) if out.strip() else None
