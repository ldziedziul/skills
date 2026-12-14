#!/usr/bin/env python3
"""Apply the mechanical part of a re-run to a review folder.

Reads findings.json and decisions.json from the folder and, optionally, a
pr-state.json from fetch_pr_state.py, then makes every change that needs
no judgment, as references/review-file.md and the skills' re-run
checklists describe:

- decisions: the user's rewritten drafts, drops (and an agree that undoes
  a drop), and posted comments (an exact thread match)
- sent follow-ups: addressed (ok) or back to posted (not ok), with a
  history note; a dropped follow-up keeps the finding posted
- your comments on the pull request matched to cards (same file, line
  within 3, similar wording) - anything less certain is listed as
  unmatched, naming the candidate cards, never force-fitted
- a resolved thread with nothing new to check -> addressed
- commits since a card was checked that touch its lines -> stale (open
  cards only)
- self and reply reviews: a local fix whose commit is now on the pull
  request -> fixedpushed; reply reviews also get the commit-reply audit
  (`replyMissing`)

Everything that needs judgment is listed under "todo" in the printed JSON
and left to Claude: follow-ups to write (with key, replies, commit, thread
id and resolution precomputed), notes to act on, agreed fixes to make,
stale cards to re-verify.

  python3 apply_evidence.py FOLDER [--state pr-state.json] [--dry-run]

Writes findings.json atomically (unless --dry-run), runs
check_review_file.py, prints {changes, todo, problems} and exits 1 when
the check fails.
"""
import argparse
import json
import sys

import review_lib as lib

LINE_SLACK = 3
MATCH = 0.6  # similarity a comment needs to count as a card's draft

OPEN = {"give": {"topost", "stale"}, "self": {"tofix", "explain", "stale"}, "reply": {"action"}}
DROPPED = {"give": "skipped", "self": "dropped", "reply": "dropped"}
REOPEN = {"give": "topost", "self": "tofix", "reply": "action"}


class Run:
    def __init__(self, findings, decisions, state, at):
        self.data = findings
        self.kind = findings.get("kind") or "give"
        self.decisions = (decisions or {}).get("decisions", {})
        self.state = state
        self.at = at
        self.changes = []
        self.todo = {"followUps": [], "notes": [], "agreed": [], "reverify": [], "draftConflicts": [], "ambiguous": []}

    # ---- bookkeeping -------------------------------------------------------
    def change(self, f, what, history=None):
        self.changes.append({"id": f["id"], "change": what})
        if history:
            hist = f.setdefault("history", [])
            if not hist or hist[-1].get("note") != history:
                hist.append({"at": self.at, "note": history})

    def status(self, f, new, history):
        if f.get("status") != new:
            old = f.get("status")
            f["status"] = new
            self.change(f, f"{old} -> {new}", history)

    # ---- GitHub lookups ----------------------------------------------------
    def threads(self):
        return (self.state or {}).get("threads", [])

    def thread_of(self, comment_id):
        for t in self.threads():
            if any(c["id"] == comment_id for c in t["comments"]):
                return t
        return None

    def pr_shas(self):
        return {c["sha"] for c in (self.state or {}).get("commits", [])}

    def since(self):
        return (self.state or {}).get("changedSince")

    def touched(self, f):
        """Whether commits since the card was checked touch its lines; None when unknown."""
        cs = self.since()
        if not cs or cs.get("error") or not f.get("path"):
            return None
        if f.get("checkedAt") and f["checkedAt"] != cs["base"]:
            return None
        line = f.get("line")
        return lib.touches(cs["files"].get(f["path"]), f.get("startLine") or line, line, LINE_SLACK)

    # ---- decisions -----------------------------------------------------------
    def apply_decisions(self):
        for f in self.data["findings"]:
            d = self.decisions.get(f["id"])
            if not d:
                continue
            if d.get("draft") is not None and d["draft"] != f.get("draft"):
                if d.get("draftBase") != f.get("draft"):
                    self.todo["draftConflicts"].append({"id": f["id"], "note": "Claude rewrote the draft after your edit; kept your wording"})
                f["draft"] = d["draft"]
                self.change(f, "draft replaced by your rewrite")
            decision = d.get("decision")
            if decision == "drop" and f.get("status") in OPEN[self.kind]:
                reason = (d.get("note") or "").strip()
                self.status(f, DROPPED[self.kind], "dropped" + (f": {reason}" if reason else ""))
            elif decision == "agree" and f.get("status") == DROPPED[self.kind] and not d.get("posted"):
                self.status(f, REOPEN[self.kind], "drop undone")
            posted = d.get("posted")
            if posted and self.kind == "give":
                thread = {"url": posted["url"], "commentId": posted["commentId"]}
                if f.get("thread") != thread and f.get("status") in ("topost", "stale", "skipped"):
                    f["thread"] = thread
                    self.status(f, "posted", "posted" + (" in your pending review" if posted.get("draft") else ""))
            elif posted and self.kind == "reply":
                if f.get("status") == "fixedpushed":
                    if f.get("replyMissing"):
                        f["replyMissing"] = False
                        self.change(f, "commit reply posted")
                elif f.get("status") in ("action", "none"):
                    self.status(f, "replied", "reply posted")
            if decision == "agree" and self.kind in ("self", "reply") and f.get("status") in OPEN[self.kind] and f.get("suggestion"):
                self.todo["agreed"].append({"id": f["id"], "title": f["title"]})
            note = (d.get("note") or "").strip()
            if note and note != ((f.get("reply") or {}).get("note") or "").strip():
                if decision == "drop" and f.get("status") == DROPPED[self.kind]:
                    pass  # the note is the drop's reason, already in history
                else:
                    self.todo["notes"].append({"id": f["id"], "title": f["title"], "note": d["note"]})

    def apply_sent_follow_ups(self):
        for f in self.data["findings"]:
            fu = f.get("followUp")
            d = (self.decisions.get(f["id"]) or {}).get("followUp")
            if not fu or not d or d.get("key") != fu.get("key"):
                continue
            if d.get("sent"):
                verdict = d.get("verdict") or fu.get("verdict")
                summary = fu.get("summary", "").rstrip(".")
                if verdict == "ok":
                    self.status(f, "addressed", f"{summary}; ok, resolved")
                else:
                    self.status(f, "posted", f"{summary}; not ok, replied")
                f["followUp"] = None
                self.change(f, "follow-up sent")
            elif d.get("decision") == "drop" and f.get("status") != "posted":
                self.status(f, "posted", f"follow-up {fu['key']} skipped")

    # ---- matching your comments ---------------------------------------------
    def linked_ids(self):
        ids = set()
        for f in self.data["findings"]:
            t = f.get("thread")
            if t and t.get("commentId"):
                ids.add(t["commentId"])
                thread = self.thread_of(t["commentId"])
                if thread:
                    ids.update(c["id"] for c in thread["comments"])
        return ids

    def wording(self, f):
        d = self.decisions.get(f["id"]) or {}
        return [x for x in (f.get("draft"), d.get("draft")) if x]

    def match_comments(self):
        if self.kind != "give" or not self.state:
            return
        unthreaded = [f for f in self.data["findings"] if not f.get("thread") and f.get("status") in ("topost", "stale", "skipped")]
        linked = self.linked_ids()
        mine = []
        for t in self.threads():
            root = t["comments"][0] if t["comments"] else None
            if root and root["mine"] and root["id"] not in linked:
                mine.append({"id": root["id"], "url": root["url"], "body": root["body"], "path": t["path"], "line": t["line"]})
        for c in self.state.get("issueComments", []) + self.state.get("reviews", []):
            if c["mine"] and c["body"].strip() and c["id"] not in linked:
                mine.append({"id": c["id"], "url": c["url"], "body": c["body"], "path": None, "line": None})
        unmatched = []
        for c in mine:
            near = [f for f in unthreaded if f.get("path") == c["path"] and (
                c["path"] is None or (f.get("line") and c["line"] and abs(f["line"] - c["line"]) <= LINE_SLACK))]
            scored = sorted(((max([lib.similarity(c["body"], w) for w in self.wording(f)] or [0]), f) for f in near),
                            key=lambda x: -x[0])
            good = [f for s, f in scored if s >= MATCH]
            if len(good) == 1:
                f = good[0]
                f["thread"] = {"url": c["url"], "commentId": c["id"]}
                self.status(f, "posted", "found on the pull request")
                unthreaded.remove(f)
                continue
            note = ""
            if len(good) > 1:
                note = "ambiguous: " + ", ".join(f["id"] for f in good)
                self.todo["ambiguous"].append({"url": c["url"], "candidates": [f["id"] for f in good]})
            elif scored:
                note = "near " + ", ".join(f["id"] for _, f in scored) + " but worded differently"
            unmatched.append({"url": c["url"], "body": c["body"], "note": note})
        self.data["unmatched"] = unmatched

    # ---- follow-ups and resolution ------------------------------------------
    def quotes(self, body, mine):
        for line in body.splitlines():
            q = line.lstrip()
            if q.startswith(">"):
                q = q.lstrip("> ").strip()
                if len(q) >= 10 and q in mine:
                    return True
        return False

    def detect_follow_ups(self):
        if self.kind != "give" or not self.state:
            return
        author = self.state["pr"]["author"]
        for f in self.data["findings"]:
            if f.get("status") not in ("posted", "recheck") or not f.get("thread"):
                continue
            cid = f["thread"]["commentId"]
            thread = self.thread_of(cid)
            if thread:
                comments = thread["comments"]
                mine = [c for c in comments if c["mine"]]
                last_mine = mine[-1] if mine else None
                after = comments[comments.index(last_mine) + 1:] if last_mine else []
                replies = [c for c in after if not c["mine"]]
                thread_id, resolved = thread["id"], thread["isResolved"]
                since_time = last_mine["createdAt"] if last_mine else None
            else:  # a comment on the whole pull request: only a quoting author comment answers it
                own = next((c for c in self.state.get("issueComments", []) + self.state.get("reviews", []) if c["id"] == cid), None)
                if not own:
                    continue
                since_time = own.get("createdAt") or own.get("submittedAt")
                replies = [c for c in self.state.get("issueComments", [])
                           if c["user"] == author and (c.get("createdAt") or "") > (since_time or "") and self.quotes(c["body"], own["body"])]
                thread_id, resolved = None, False
            commit = None
            if thread and f.get("path") and self.touched(f):
                cs = self.since()
                hits = [c for c in cs["commits"]
                        if (f["path"] in c["files"] or cs["files"].get(f["path"], {}).get("renamedTo") in c["files"])
                        and (c.get("date") or "") > (since_time or "")]
                if hits:
                    commit = hits[-1]
            if not replies and not commit:
                if resolved and f["status"] == "posted":
                    self.status(f, "addressed", "thread resolved")
                continue
            ids = sorted(c["id"] for c in replies)
            key = "+".join([f"c{i}" for i in ids] + ([commit["sha"][:7]] if commit else []))
            if (f.get("followUp") or {}).get("key") == key:
                continue  # already written (or skipped) for this answer
            self.todo["followUps"].append({
                "id": f["id"], "title": f["title"],
                "followUp": {
                    "key": key,
                    "did": "both" if replies and commit else ("reply" if replies else "fix"),
                    "commit": {"sha": commit["sha"], "url": f"https://github.com/{self.state['repo']}/commit/{commit['sha']}"} if commit else None,
                    "replies": [{"commentId": c["id"], "url": c["url"], "body": c["body"], "user": c["user"]} for c in replies],
                    "threadId": thread_id,
                    "resolved": resolved,
                },
            })

    # ---- stale and pushed fixes ----------------------------------------------
    def mark_stale(self):
        for f in self.data["findings"]:
            if f.get("status") not in OPEN[self.kind] or not f.get("path"):
                continue
            t = self.touched(f)
            if t is None and self.since() and f.get("checkedAt") != (self.since() or {}).get("base"):
                self.todo["reverify"].append({"id": f["id"], "why": "checked at another commit than --since; compare by hand"})
            elif t:
                if f["status"] != "stale":
                    self.status(f, "stale", "code under it changed since " + f["checkedAt"][:7])
                self.todo["reverify"].append({"id": f["id"], "why": "stale"})

    def mark_pushed(self):
        if self.kind not in ("self", "reply") or not self.state:
            return
        shas = self.pr_shas()
        for f in self.data["findings"]:
            commit = f.get("commit") or {}
            if f.get("status") == "fixedlocal" and commit.get("sha") in shas:
                self.status(f, "fixedpushed", f"fix {commit['sha'][:7]} pushed")

    def audit_replies(self):
        if self.kind != "reply" or not self.state:
            return
        for f in self.data["findings"]:
            if f.get("status") != "fixedpushed" or not f.get("commit"):
                continue
            sha7 = f["commit"]["sha"][:7]
            thread = self.thread_of(f["thread"]["commentId"])
            if thread:
                comments, resolved = thread["comments"], thread["isResolved"]
            else:
                comments, resolved = self.state.get("issueComments", []), False
            posted = (self.decisions.get(f["id"]) or {}).get("posted")
            answered = resolved or bool(posted) or any(c["mine"] and sha7 in c["body"] for c in comments)
            if f.get("replyMissing", False) != (not answered):
                f["replyMissing"] = not answered
                self.change(f, "commit reply missing" if not answered else "commit reply found")

    def run(self):
        self.apply_decisions()
        self.apply_sent_follow_ups()
        self.match_comments()
        self.detect_follow_ups()
        self.mark_pushed()
        self.mark_stale()
        self.audit_replies()
        if self.changes:
            self.data["updatedAt"] = self.at
        return {"changes": self.changes, "todo": {k: v for k, v in self.todo.items() if v}}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("folder")
    ap.add_argument("--state", help="pr-state.json from fetch_pr_state.py")
    ap.add_argument("--dry-run", action="store_true", help="print what would change, write nothing")
    a = ap.parse_args(argv)
    folder = a.folder.rstrip("/")
    findings = lib.read_json(f"{folder}/findings.json")
    if findings is None:
        sys.exit(f"{folder}/findings.json: not found")
    run = Run(findings, lib.read_json(f"{folder}/decisions.json"), lib.read_json(a.state) if a.state else None, lib.now())
    result = run.run()
    if not a.dry_run and run.changes:
        lib.write_json(f"{folder}/findings.json", run.data)
    result["problems"] = [] if a.dry_run else lib.check_folder(folder)
    json.dump(result, sys.stdout, indent=2, ensure_ascii=False)
    print()
    return 1 if result["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
