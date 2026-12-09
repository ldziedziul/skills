"""Tests for the give-pr-review scripts: render_report, fetch_pr_state,
apply_evidence and merge_findings."""
import contextlib
import copy
import io
import json
import pathlib
import re
import sys
import tempfile
import unittest

SKILL = pathlib.Path(__file__).resolve().parents[2] / "skills" / "give-pr-review"
sys.path.insert(0, str(SKILL / "scripts"))

import apply_evidence  # noqa: E402
import check_review_file  # noqa: E402
import fetch_pr_state  # noqa: E402
import merge_findings  # noqa: E402
import render_report  # noqa: E402
import review_lib  # noqa: E402

HEAD = "4f1c2e9d0a7b3c5e6f8091a2b3c4d5e6f7a8b9c0"
NEW = "9f3a2b1c0d4e5f60718293a4b5c6d7e8f9012345"
AT = "2026-12-01T10:00:00Z"


def examples():
    text = (SKILL / "references" / "review-file.md").read_text()
    return [json.loads(b) for b in re.findall(r"```json\n(.*?)```", text, re.S)]


def give():
    data = copy.deepcopy(examples()[0])
    data["findings"][0]["reply"] = None
    data["findings"][0]["talk"] = []
    return data


def self_review():
    return {
        "version": 1, "kind": "self", "pr": None,
        "branch": {"repo": "acme/widgets", "name": "feature/retry", "base": "origin/main", "head": HEAD},
        "reviewer": "me", "headSha": HEAD, "updatedAt": AT, "sources": ["correctness", "tests"], "report": None,
        "findings": [
            {"id": "missing-test", "title": "Missing test", "severity": "minor", "certainty": "verified",
             "lens": "tests", "status": "tofix", "path": "src/a.ts", "line": 10, "startLine": None, "side": "RIGHT",
             "link": f"https://github.com/acme/widgets/blob/{HEAD}/src/a.ts#L10", "verdict": "No test covers it.",
             "snippet": None, "suggestion": "+test('x')", "draft": None, "labels": ["correctness"],
             "thread": None, "checkedAt": HEAD, "history": [], "reply": None, "commit": None},
            {"id": "why-a-cache", "title": "Why a cache", "severity": "nit", "certainty": "likely",
             "lens": "correctness", "status": "explain", "path": None, "line": None, "startLine": None, "side": None,
             "link": f"https://github.com/acme/widgets/blob/{HEAD}/README.md", "verdict": "Reviewers will ask.",
             "snippet": None, "suggestion": None, "draft": "The cache keeps p99 flat.", "labels": [],
             "thread": None, "checkedAt": HEAD, "history": [], "reply": None, "commit": None},
            {"id": "done-one", "title": "Done one", "severity": "major", "certainty": "verified",
             "lens": "correctness", "status": "explained", "path": "src/b.ts", "line": 3, "startLine": None, "side": "RIGHT",
             "link": f"https://github.com/acme/widgets/blob/{HEAD}/src/b.ts#L3", "verdict": "Explained in the PR.",
             "snippet": None, "suggestion": None, "draft": "Because.", "labels": [],
             "thread": None, "checkedAt": HEAD, "history": [], "reply": None, "commit": None},
        ],
        "unmatched": [],
    }


def reply_review():
    base = {"severity": None, "certainty": None, "lens": None, "path": "src/a.ts", "line": 5, "startLine": None,
            "side": "RIGHT", "link": "https://github.com/acme/widgets/pull/382/changes#diff-xR5", "snippet": None,
            "labels": [], "history": [], "reply": None, "replyMissing": False}
    return {
        "version": 1, "kind": "reply",
        "pr": {"repo": "acme/widgets", "number": 382, "url": "https://github.com/acme/widgets/pull/382",
               "title": "Retry failed uploads", "author": "me"},
        "reviewer": "me", "headSha": HEAD, "updatedAt": AT, "sources": ["reviewers"], "report": None,
        "findings": [
            dict(base, id="null-check", title="Null check", reviewer="octo", quote="this can be null", section="code",
                 status="fixedpushed", verdict="It can.", suggestion="-a\n+b", draft="done: link",
                 thread={"url": "https://github.com/acme/widgets/pull/382#discussion_r11", "commentId": 11, "type": "review-comment"},
                 commit={"sha": NEW, "url": f"https://github.com/acme/widgets/commit/{NEW}"}),
            dict(base, id="naming", title="Naming", reviewer="cat", quote="rename it", section="answer",
                 status="action", verdict="The name matches the spec.", suggestion=None, draft="the spec calls it that",
                 thread={"url": "https://github.com/acme/widgets/pull/382#discussion_r21", "commentId": 21, "type": "review-comment"},
                 commit=None),
        ],
        "unmatched": [],
    }


def comment(cid, user, body, at, mine=False):
    return {"id": cid, "url": f"https://github.com/acme/widgets/pull/382#discussion_r{cid}", "user": user,
            "body": body, "createdAt": at, "mine": mine}


def state(threads=(), commits=(), since=None, issue_comments=(), reviews=()):
    return {"version": 1, "repo": "acme/widgets", "number": 382, "me": "ldziedziul",
            "pr": {"author": "octocat", "headSha": NEW},
            "threads": list(threads), "reviews": list(reviews), "issueComments": list(issue_comments),
            "commits": [{"sha": s} for s in commits], "files": [], "changedSince": since}


def thread(tid, path, line, comments, resolved=False):
    return {"id": tid, "isResolved": resolved, "isOutdated": False, "path": path, "line": line, "startLine": None,
            "side": "RIGHT", "comments": comments}


def since(files, commits=()):
    return {"base": HEAD, "head": NEW, "commits": list(commits), "files": files}


def run(findings, decisions=None, st=None):
    r = apply_evidence.Run(copy.deepcopy(findings), decisions, st, AT)
    return r, r.run()


class RenderTest(unittest.TestCase):
    def render(self, data, page=None):
        html = render_report.render(data, page)
        self.assertEqual(render_report.leftover_fill(html), [])
        return html

    def cards(self, html):
        return re.findall(r'<article class="item">', html)

    def tally(self, html):
        ul = re.search(r'<ul class="tally">(.*?)</ul>', html, re.S).group(1)
        return {st: int(n) for st, n in re.findall(r'data-st="(\w+)"><span class="n">(\d+)', ul)}

    def test_a_give_review_fills_every_placeholder(self):
        html = self.render(give())
        self.assertIn("<title>PR #382 Review Outbox</title>", html)
        self.assertIn('var KEY_PREFIX = "outbox-widgets-382-";', html)
        self.assertIn("(acme/widgets) review outbox report", html)
        self.assertIn("<h3>Retry loop never backs off</h3>", html)
        self.assertEqual(self.tally(html), {"topost": 1})
        self.assertNotIn('id="unmatched"', html)
        self.assertNotIn('class="viewbar" data-pinned', html)

    def test_the_tally_counts_every_card_once(self):
        data = give()
        second = dict(copy.deepcopy(data["findings"][0]), id="b", title="B", status="posted",
                      thread={"url": "u", "commentId": 1}, severity="nit")
        data["findings"].append(second)
        html = self.render(data)
        self.assertEqual(len(self.cards(html)), 2)
        self.assertEqual(self.tally(html), {"topost": 1, "posted": 1})
        self.assertIn('Posted: <a href="u">thread</a>', html)

    def test_sections_go_most_severe_first_and_verified_first(self):
        data = give()
        f = data["findings"][0]
        data["findings"] = [dict(f, id="n", title="Nit one", severity="nit"),
                            dict(f, id="m1", title="Major unsure", severity="major", certainty="unsure"),
                            dict(f, id="m2", title="Major verified", severity="major", certainty="verified")]
        html = self.render(data)
        order = re.findall(r"<h3>(.*?)</h3>", html)
        self.assertEqual(order, ["Major verified", "Major unsure", "Nit one"])

    def test_text_is_escaped_and_markdown_rendered(self):
        data = give()
        data["findings"][0]["verdict"] = "**Bad** `<x>` see [here](https://e.com/a) <script>alert(1)</script>"
        html = self.render(data)
        self.assertIn("<strong>Bad</strong> <code>&lt;x&gt;</code>", html)
        self.assertIn('<a href="https://e.com/a">here</a>', html)
        self.assertNotIn("<script>alert", html)

    def test_unmatched_comments_are_listed(self):
        data = give()
        data["unmatched"] = [{"url": "https://x/1", "body": "hm", "note": "near a, b"}]
        html = self.render(data)
        self.assertIn('<p class="meta" id="unmatched">Unmatched: <a href="https://x/1">hm</a> (near a, b)</p>', html)

    def test_a_follow_up_shows_the_reply_draft_instead_of_the_comment(self):
        data = give()
        fu = examples()[2]
        data["findings"][0].update(status="recheck", thread={"url": "t", "commentId": 1},
                                   followUp=dict(fu, verdict="notok", draft="Couldn't we cap it?"))
        html = self.render(data)
        self.assertIn("Couldn&#x27;t we cap it?", html)
        self.assertIn("not ok", html)
        self.assertNotIn("Paste-ready comment", html)
        data["findings"][0]["followUp"] = dict(fu, draft="")
        self.assertIn("Nothing to reply: resolve the thread.", self.render(data))

    def test_page_json_adds_prose_and_pins_labels(self):
        html = self.render(give(), {"meta": "custom **meta**", "pinned": ["quick win"],
                                    "sectionNotes": {"major": "fix first"}, "keyPrefix": "outbox-old-"})
        self.assertIn("custom <strong>meta</strong>", html)
        self.assertIn('data-pinned="quick win"', html)
        self.assertIn('<p class="section-note">fix first</p>', html)
        self.assertIn('var KEY_PREFIX = "outbox-old-";', html)

    def test_a_branch_self_review_has_lens_chips_and_every_pill(self):
        html = self.render(self_review())
        self.assertIn("<title>Branch feature/retry Self-Review</title>", html)
        self.assertIn('var KEY_PREFIX = "self-review-widgets-feature-retry-";', html)
        self.assertIn('<span class="lens">tests</span>', html)
        self.assertIn('<span class="lens">correctness</span>', html)
        self.assertEqual(self.tally(html), {"tofix": 1, "explain": 1, "explained": 1})
        self.assertIn("Paste-ready PR note", html)
        self.assertIn("Perspectives: correctness, tests", html)

    def test_a_reply_review_groups_by_section_and_counts_a_missing_reply_as_action(self):
        data = reply_review()
        data["findings"][0]["replyMissing"] = True
        html = self.render(data)
        self.assertEqual(re.findall(r'<section class="([\w-]+)">', html), ["s-fix", "s-answer"])
        self.assertIn('<span class="st open">commit reply missing</span>', html)
        self.assertEqual(self.tally(html), {"open": 2})
        self.assertIn('"this can be null"', html)
        self.assertIn('var KEY_PREFIX = "triage-widgets-382-";', html)

    def test_main_writes_report_html_into_the_folder(self):
        with tempfile.TemporaryDirectory() as d:
            review_lib.write_json(f"{d}/findings.json", give())
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(render_report.main([d]), 0)
            self.assertIn("Retry loop never backs off", pathlib.Path(d, "report.html").read_text())


class FakeGitHub:
    """Answers gh api calls from canned data, recording each call."""

    def __init__(self, fail_compare=False):
        self.calls = []
        self.fail_compare = fail_compare

    def __call__(self, args):
        self.calls.append(args)
        path = args[1]
        if path == "user":
            return {"login": "me"}
        if path == "graphql":
            cursor = next((a.split("=", 1)[1] for a in args if a.startswith("cursor=")), None)
            node = lambda tid, author, line, orig: {
                "id": tid, "isResolved": tid == "T2", "isOutdated": line is None, "path": "a.py", "line": line,
                "originalLine": orig, "startLine": None, "originalStartLine": None, "diffSide": "RIGHT",
                "comments": {"nodes": [{"databaseId": 1 if tid == "T1" else 2, "url": "u", "body": "b",
                                        "createdAt": AT, "author": {"login": author}, "replyTo": None}]}}
            page = {"nodes": [node("T1", "me", 5, 5)], "pageInfo": {"hasNextPage": True, "endCursor": "c1"}} if not cursor \
                else {"nodes": [node("T2", "octo", None, 9)], "pageInfo": {"hasNextPage": False, "endCursor": None}}
            return {"data": {"repository": {"pullRequest": {
                "url": "https://github.com/acme/widgets/pull/382", "title": "T", "state": "OPEN", "isDraft": False,
                "body": "", "reviewDecision": None, "author": {"login": "octo"}, "headRefOid": NEW,
                "headRefName": "f", "baseRefName": "main", "reviewThreads": page}}}}
        if "/compare/" in path:
            if self.fail_compare:
                raise RuntimeError("404")
            return {"status": "ahead", "commits": [{"sha": NEW, "commit": {"message": "Fix it\n\nbody", "committer": {"date": AT}}}],
                    "files": [{"filename": "a.py", "status": "modified", "patch": "@@ -4,3 +4,4 @@\n x\n+y"},
                              {"filename": "new.py", "status": "renamed", "previous_filename": "old.py"}]}
        if "/commits/" in path:
            return {"files": [{"filename": "a.py"}]}
        if path.startswith("repos/acme/widgets/pulls/382/reviews"):
            return [{"id": 7, "html_url": "r", "user": {"login": "me"}, "body": "LGTM", "state": "COMMENTED",
                     "submitted_at": AT, "commit_id": HEAD}]
        if path.startswith("repos/acme/widgets/issues/382/comments"):
            return [{"id": 8, "html_url": "i", "user": {"login": "octo"}, "body": "hi", "created_at": AT}]
        if path.startswith("repos/acme/widgets/pulls/382/commits"):
            return [{"sha": NEW, "author": {"login": "octo"}, "commit": {"message": "Fix it", "author": {"name": "O"}, "committer": {"date": AT}}}]
        if path.startswith("repos/acme/widgets/pulls/382/files"):
            return [{"filename": "a.py", "status": "modified", "additions": 1, "deletions": 0}]
        raise AssertionError(f"unexpected call {args}")


class FetchTest(unittest.TestCase):
    def test_everything_is_fetched_and_normalized(self):
        gh = FakeGitHub()
        s = fetch_pr_state.fetch("acme/widgets", 382, since=HEAD, runner=gh)
        self.assertEqual(s["me"], "me")
        self.assertEqual(s["pr"]["headSha"], NEW)
        self.assertEqual([t["id"] for t in s["threads"]], ["T1", "T2"], "both pages")
        self.assertEqual(s["threads"][1]["line"], 9, "outdated thread falls back to originalLine")
        self.assertTrue(s["threads"][0]["comments"][0]["mine"])
        self.assertTrue(s["threads"][1]["isResolved"])
        self.assertTrue(s["reviews"][0]["mine"])
        self.assertFalse(s["issueComments"][0]["mine"])
        self.assertEqual(s["files"][0]["anchor"], review_lib.diff_anchor("a.py"))
        cs = s["changedSince"]
        self.assertEqual(cs["commits"][0]["message"], "Fix it")
        self.assertEqual(cs["commits"][0]["files"], ["a.py"])
        self.assertEqual(cs["files"]["a.py"]["hunks"], [(4, 6, 4, 7)])
        self.assertEqual(cs["files"]["old.py"]["renamedTo"], "new.py")
        self.assertTrue(cs["files"]["new.py"]["patchMissing"])

    def test_no_since_means_no_changes_section(self):
        self.assertIsNone(fetch_pr_state.fetch("acme/widgets", 382, runner=FakeGitHub())["changedSince"])

    def test_a_failed_compare_is_reported_not_raised(self):
        s = fetch_pr_state.fetch("acme/widgets", 382, since=HEAD, runner=FakeGitHub(fail_compare=True))
        self.assertIn("compare failed", s["changedSince"]["error"])


class ApplyDecisionsTest(unittest.TestCase):
    def test_a_posted_decision_links_the_thread(self):
        posted = {"commentId": 99, "url": "https://x#discussion_r99", "at": AT}
        r, out = run(give(), {"decisions": {"retry-loop-never-backs-off": {"decision": "agree", "posted": posted, "at": AT}}})
        f = r.data["findings"][0]
        self.assertEqual((f["status"], f["thread"]), ("posted", {"url": posted["url"], "commentId": 99}))
        self.assertEqual(out["changes"][0]["change"], "topost -> posted")

    def test_a_drop_skips_with_its_reason_and_an_agree_undoes_it(self):
        r, _ = run(give(), {"decisions": {"retry-loop-never-backs-off": {"decision": "drop", "note": "not worth it", "at": AT}}})
        f = r.data["findings"][0]
        self.assertEqual(f["status"], "skipped")
        self.assertEqual(f["history"][-1]["note"], "dropped: not worth it")
        r2, _ = run(r.data, {"decisions": {"retry-loop-never-backs-off": {"decision": "agree", "at": AT}}})
        self.assertEqual(r2.data["findings"][0]["status"], "topost")

    def test_a_rewritten_draft_wins_and_a_conflict_is_reported(self):
        d = {"decision": None, "draft": "mine", "draftBase": "an older draft", "at": AT}
        r, out = run(give(), {"decisions": {"retry-loop-never-backs-off": d}})
        self.assertEqual(r.data["findings"][0]["draft"], "mine")
        self.assertEqual(out["todo"]["draftConflicts"][0]["id"], "retry-loop-never-backs-off")

    def test_an_unanswered_note_is_left_to_claude(self):
        r, out = run(give(), {"decisions": {"retry-loop-never-backs-off": {"decision": None, "note": "why major?", "at": AT}}})
        self.assertEqual(out["todo"]["notes"][0]["note"], "why major?")
        self.assertEqual(out["changes"], [])

    def test_sent_follow_ups_move_the_status(self):
        fu = examples()[2]
        for verdict, override, expected in (("ok", None, "addressed"), ("ok", "notok", "posted"), ("notok", None, "posted")):
            data = give()
            data["findings"][0].update(status="recheck", thread={"url": "t", "commentId": 1}, followUp=dict(fu, verdict=verdict))
            dec = {"followUp": {"key": fu["key"], "decision": "agree", "verdict": override, "sent": AT, "at": AT}, "at": AT}
            r, _ = run(data, {"decisions": {"retry-loop-never-backs-off": dec}})
            f = r.data["findings"][0]
            self.assertEqual(f["status"], expected, (verdict, override))
            self.assertIsNone(f["followUp"])
            self.assertTrue(f["history"])

    def test_a_dropped_follow_up_keeps_it_posted_and_the_follow_up(self):
        fu = examples()[2]
        data = give()
        data["findings"][0].update(status="recheck", thread={"url": "t", "commentId": 1}, followUp=fu)
        dec = {"followUp": {"key": fu["key"], "decision": "drop", "at": AT}, "at": AT}
        r, _ = run(data, {"decisions": {"retry-loop-never-backs-off": dec}})
        f = r.data["findings"][0]
        self.assertEqual(f["status"], "posted")
        self.assertEqual(f["followUp"]["key"], fu["key"])

    def test_a_follow_up_decision_for_an_older_key_is_ignored(self):
        fu = examples()[2]
        data = give()
        data["findings"][0].update(status="recheck", thread={"url": "t", "commentId": 1}, followUp=fu)
        dec = {"followUp": {"key": "c1", "decision": "agree", "sent": AT, "at": AT}, "at": AT}
        r, _ = run(data, {"decisions": {"retry-loop-never-backs-off": dec}})
        self.assertEqual(r.data["findings"][0]["status"], "recheck")


class ApplyMatchingTest(unittest.TestCase):
    def mine(self, body, line=43, cid=500):
        return thread("T", "src/upload/retry.ts", line, [comment(cid, "ldziedziul", body, AT, mine=True)])

    def test_your_comment_near_the_card_with_its_wording_is_matched(self):
        draft = give()["findings"][0]["draft"]
        r, _ = run(give(), None, state([self.mine(draft.replace("Couldn't", "could"))]))
        f = r.data["findings"][0]
        self.assertEqual((f["status"], f["thread"]["commentId"]), ("posted", 500))
        self.assertEqual(r.data["unmatched"], [])

    def test_a_comment_worded_differently_is_unmatched_with_the_candidate(self):
        r, _ = run(give(), None, state([self.mine("Totally different remark about naming")]))
        self.assertEqual(r.data["findings"][0]["status"], "topost")
        self.assertIn("near retry-loop-never-backs-off", r.data["unmatched"][0]["note"])

    def test_two_cards_matching_one_comment_is_ambiguous(self):
        data = give()
        data["findings"].append(dict(copy.deepcopy(data["findings"][0]), id="twin", title="Twin", line=44))
        draft = data["findings"][0]["draft"]
        r, out = run(data, None, state([self.mine(draft)]))
        self.assertEqual([f["status"] for f in r.data["findings"]], ["topost", "topost"])
        self.assertEqual(out["todo"]["ambiguous"][0]["candidates"], ["retry-loop-never-backs-off", "twin"])

    def test_a_comment_far_away_is_unmatched(self):
        r, _ = run(give(), None, state([self.mine(give()["findings"][0]["draft"], line=90)]))
        self.assertEqual(r.data["findings"][0]["status"], "topost")
        self.assertEqual(r.data["unmatched"][0]["note"], "")


class ApplyFollowUpTest(unittest.TestCase):
    def posted(self, **change):
        data = give()
        data["findings"][0].update(dict({"status": "posted", "thread": {"url": "t", "commentId": 500}}, **change))
        return data

    def test_an_author_reply_is_left_to_claude_with_its_key(self):
        t = thread("PRRT_1", "src/upload/retry.ts", 42, [comment(500, "ldziedziul", "c", "2026-11-01T00:00:00Z", True),
                                                         comment(502, "octocat", "no", "2026-11-02T00:00:00Z"),
                                                         comment(501, "octocat", "because", "2026-11-02T00:00:01Z")])
        r, out = run(self.posted(), None, state([t]))
        fu = out["todo"]["followUps"][0]["followUp"]
        self.assertEqual(fu["key"], "c501+c502")
        self.assertEqual((fu["did"], fu["threadId"], fu["commit"]), ("reply", "PRRT_1", None))
        self.assertTrue(check_review_file._key(fu["key"]))
        self.assertEqual(r.data["findings"][0]["status"], "posted", "Claude writes the follow-up and flips it")

    def test_a_commit_on_the_lines_after_your_comment_is_a_fix(self):
        t = thread("PRRT_1", "src/upload/retry.ts", 42, [comment(500, "ldziedziul", "c", "2026-11-01T00:00:00Z", True)])
        cs = since({"src/upload/retry.ts": {"status": "modified", "hunks": [(40, 44, 40, 47)]}},
                   [{"sha": NEW, "date": "2026-11-03T00:00:00Z", "files": ["src/upload/retry.ts"]}])
        _, out = run(self.posted(), None, state([t], since=cs))
        fu = out["todo"]["followUps"][0]["followUp"]
        self.assertEqual((fu["key"], fu["did"]), (NEW[:7], "fix"))
        self.assertEqual(fu["commit"]["url"], f"https://github.com/acme/widgets/commit/{NEW}")

    def test_a_commit_before_your_last_comment_is_not_an_answer(self):
        t = thread("PRRT_1", "src/upload/retry.ts", 42, [comment(500, "ldziedziul", "c", "2026-11-05T00:00:00Z", True)])
        cs = since({"src/upload/retry.ts": {"status": "modified", "hunks": [(40, 44, 40, 47)]}},
                   [{"sha": NEW, "date": "2026-11-03T00:00:00Z", "files": ["src/upload/retry.ts"]}])
        _, out = run(self.posted(), None, state([t], since=cs))
        self.assertNotIn("followUps", out["todo"])

    def test_a_follow_up_already_written_for_that_answer_is_not_repeated(self):
        t = thread("PRRT_1", "src/upload/retry.ts", 42, [comment(500, "ldziedziul", "c", AT, True), comment(501, "octocat", "x", "2026-12-02T00:00:00Z")])
        data = self.posted(followUp=dict(examples()[2], key="c501"))
        _, out = run(data, None, state([t]))
        self.assertNotIn("followUps", out["todo"])

    def test_a_resolved_thread_with_nothing_new_is_addressed(self):
        t = thread("PRRT_1", "src/upload/retry.ts", 42, [comment(500, "ldziedziul", "c", AT, True)], resolved=True)
        r, _ = run(self.posted(), None, state([t]))
        self.assertEqual(r.data["findings"][0]["status"], "addressed")

    def test_an_author_comment_quoting_a_whole_pr_comment_answers_it(self):
        mine = {"id": 900, "url": "i900", "user": "ldziedziul", "body": "Please add a changelog entry for this.", "createdAt": AT, "mine": True}
        answer = {"id": 901, "url": "i901", "user": "octocat", "body": "> Please add a changelog entry for this.\n\nDone.",
                  "createdAt": "2026-12-02T00:00:00Z", "mine": False}
        data = self.posted(path=None, line=None, side=None, thread={"url": "i900", "commentId": 900})
        _, out = run(data, None, state(issue_comments=[mine, answer]))
        fu = out["todo"]["followUps"][0]["followUp"]
        self.assertEqual((fu["key"], fu["threadId"]), ("c901", None))


class ApplyStaleTest(unittest.TestCase):
    def test_commits_on_an_unposted_cards_lines_make_it_stale(self):
        cs = since({"src/upload/retry.ts": {"status": "modified", "hunks": [(41, 41, 41, 43)]}})
        r, out = run(give(), None, state(since=cs))
        self.assertEqual(r.data["findings"][0]["status"], "stale")
        self.assertEqual(out["todo"]["reverify"][0]["why"], "stale")

    def test_commits_elsewhere_in_the_file_do_not(self):
        cs = since({"src/upload/retry.ts": {"status": "modified", "hunks": [(200, 210, 200, 211)]}})
        r, _ = run(give(), None, state(since=cs))
        self.assertEqual(r.data["findings"][0]["status"], "topost")

    def test_a_deleted_file_is_stale(self):
        r, _ = run(give(), None, state(since=since({"src/upload/retry.ts": {"status": "removed", "hunks": []}})))
        self.assertEqual(r.data["findings"][0]["status"], "stale")

    def test_a_card_checked_at_another_commit_is_left_to_compare_by_hand(self):
        data = give()
        data["findings"][0]["checkedAt"] = "1" * 40
        cs = since({"src/upload/retry.ts": {"status": "modified", "hunks": [(41, 41, 41, 43)]}})
        r, out = run(data, None, state(since=cs))
        self.assertEqual(r.data["findings"][0]["status"], "topost")
        self.assertIn("compare by hand", out["todo"]["reverify"][0]["why"])

    def test_a_self_review_open_card_goes_stale_too(self):
        cs = since({"src/a.ts": {"status": "modified", "hunks": [(9, 9, 9, 9)]}})
        r, _ = run(self_review(), None, state(since=cs))
        self.assertEqual(r.data["findings"][0]["status"], "stale")


class ApplySelfAndReplyTest(unittest.TestCase):
    def test_a_local_fix_on_the_pull_request_is_pushed(self):
        data = self_review()
        data["findings"][0].update(status="fixedlocal", commit={"sha": NEW, "url": "c"})
        r, _ = run(data, None, state(commits=[NEW]))
        self.assertEqual(r.data["findings"][0]["status"], "fixedpushed")

    def test_an_agreed_fix_is_left_to_claude(self):
        _, out = run(self_review(), {"decisions": {"missing-test": {"decision": "agree", "at": AT}}})
        self.assertEqual(out["todo"]["agreed"][0]["id"], "missing-test")

    def test_a_dropped_self_card_is_dropped(self):
        r, _ = run(self_review(), {"decisions": {"missing-test": {"decision": "drop", "note": "", "at": AT}}})
        self.assertEqual(r.data["findings"][0]["status"], "dropped")

    def test_the_commit_reply_audit(self):
        quiet = thread("T11", "src/a.ts", 5, [comment(11, "octo", "this can be null", AT)])
        r, out = run(reply_review(), None, state([quiet], commits=[NEW]))
        self.assertTrue(r.data["findings"][0]["replyMissing"])
        answered = thread("T11", "src/a.ts", 5, [comment(11, "octo", "null", AT), comment(12, "me", f"done: {NEW[:7]}", AT, True)])
        r2, _ = run(r.data, None, state([answered], commits=[NEW]))
        self.assertFalse(r2.data["findings"][0]["replyMissing"])

    def test_a_posted_reply_makes_the_card_replied(self):
        posted = {"commentId": 30, "url": "u", "at": AT}
        r, _ = run(reply_review(), {"decisions": {"naming": {"decision": "agree", "posted": posted, "at": AT}}})
        self.assertEqual(r.data["findings"][1]["status"], "replied")


class ApplyMainTest(unittest.TestCase):
    def test_main_writes_a_file_that_passes_the_check(self):
        with tempfile.TemporaryDirectory() as d:
            review_lib.write_json(f"{d}/findings.json", give())
            review_lib.write_json(f"{d}/decisions.json", {"version": 1, "decisions": {"retry-loop-never-backs-off": {
                "decision": "agree", "posted": {"commentId": 9, "url": "u", "at": AT}, "at": AT}}})
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(apply_evidence.main([d]), 0)
            self.assertEqual(json.loads(out.getvalue())["problems"], [])
            self.assertEqual(review_lib.read_json(f"{d}/findings.json")["findings"][0]["status"], "posted")

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            review_lib.write_json(f"{d}/findings.json", give())
            review_lib.write_json(f"{d}/decisions.json", {"version": 1, "decisions": {"retry-loop-never-backs-off": {"decision": "drop", "at": AT}}})
            with contextlib.redirect_stdout(io.StringIO()):
                apply_evidence.main([d, "--dry-run"])
            self.assertEqual(review_lib.read_json(f"{d}/findings.json")["findings"][0]["status"], "topost")


BLOCKS = """Found two.

FINDING
path: src/a.ts
line: 10
severity: critical
certainty: verified
claim: The retry loop never backs off
evidence: while (!ok) {
  ok = run();
}
assumes: none
fix: add a backoff

FINDING
path: src/b.ts
line: 3
severity: style
certainty: likely
claim: Name is unclear
evidence: let x = 1
assumes: the team prefers long names
fix: none
"""

LIST = """1. [major · verified] src/a.ts:11 - retry loop never backs off at all
   Checked: read retry.ts
   Suggestion: exponential backoff
2. [nit · unsure] src/c.ts:4-8 - why a map here?
   Assumes: order doesn't matter
"""


class MergeTest(unittest.TestCase):
    def test_finding_blocks_are_parsed_with_multi_line_fields(self):
        items, ok = merge_findings.parse(BLOCKS)
        self.assertTrue(ok)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["evidence"], "while (!ok) {\n  ok = run();\n}")
        self.assertEqual(items[0]["line"], 10)

    def test_lukasz_code_review_lists_are_parsed(self):
        items, ok = merge_findings.parse(LIST)
        self.assertTrue(ok)
        self.assertEqual([(i["path"], i["line"], i["severity"], i["certainty"]) for i in items],
                         [("src/a.ts", 11, "major", "verified"), ("src/c.ts", 8, "nit", "unsure")])
        self.assertEqual(items[0]["evidence"], "read retry.ts")
        self.assertEqual(items[1]["assumes"], "order doesn't matter")

    def test_no_findings_is_a_result_and_noise_is_a_failure(self):
        self.assertEqual(merge_findings.parse("NO FINDINGS"), ([], True))
        self.assertEqual(merge_findings.parse("I could not access the repo."), ([], False))

    def test_the_same_claim_from_two_passes_is_one_finding_with_both_lenses(self):
        every = [merge_findings.normalize(i, "tests") for i in merge_findings.parse(BLOCKS)[0]]
        every += [merge_findings.normalize(i, "bugs") for i in merge_findings.parse(LIST)[0]]
        merged = merge_findings.merge(every)
        first = merged[0]
        self.assertEqual(first["severity"], "major", "critical maps to major")
        self.assertEqual(first["lenses"], ["tests", "bugs"])
        self.assertEqual(len(first["from"]), 2)
        self.assertEqual(len(merged), 3)
        self.assertEqual([f["severity"] for f in merged], ["major", "nit", "nit"])
        self.assertEqual(merged[1]["certainty"], "likely", "verified/likely before unsure inside a severity")

    def test_different_claims_on_nearby_lines_stay_apart_but_cross_referenced(self):
        a = merge_findings.normalize({"path": "x", "line": 5, "severity": "minor", "certainty": "verified", "claim": "Leaks the file handle"}, "bugs")
        b = merge_findings.normalize({"path": "x", "line": 6, "severity": "nit", "certainty": "verified", "claim": "Variable name is misleading"}, "style")
        merged = merge_findings.merge([a, b])
        self.assertEqual(len(merged), 2)
        self.assertEqual((merged[0]["nearby"], merged[1]["nearby"]), ([2], [1]))

    def test_main_names_lenses_and_lists_failed_passes(self):
        with tempfile.TemporaryDirectory() as d:
            pathlib.Path(d, "bugs.txt").write_text(LIST)
            pathlib.Path(d, "x.txt").write_text("error: timed out")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                merge_findings.main([f"{d}/bugs.txt", f"arch={d}/x.txt"])
            result = json.loads(out.getvalue())
            self.assertEqual(result["findings"][0]["lens"], "bugs")
            self.assertEqual(result["failed"], [{"lens": "arch", "file": f"{d}/x.txt"}])


class LibTest(unittest.TestCase):
    def test_hunks_and_touches(self):
        self.assertEqual(review_lib.hunks("@@ -10,0 +11,2 @@\n+a\n+b"), [(10, 9, 11, 12)])
        change = {"status": "modified", "hunks": review_lib.hunks("@@ -10,0 +11,2 @@")}
        self.assertTrue(review_lib.touches(change, 12, 12))
        self.assertFalse(review_lib.touches(change, 30, 30))

    def test_slugs_are_unique(self):
        self.assertEqual(review_lib.slug("Retry loop: never backs off!"), "retry-loop-never-backs-off")
        self.assertEqual(review_lib.slug("A", {"a"}), "a-2")

    def test_review_folders_follow_the_format(self):
        f = review_lib.review_folder("acme/widgets", branch="feature/x", kind="self", state_home="/s")
        self.assertEqual(str(f), "/s/pr-reviews/acme/widgets/branches/feature%2Fx/self")
        self.assertEqual(str(review_lib.review_folder("acme/widgets", 3, state_home="/s")), "/s/pr-reviews/acme/widgets/3")

    def test_diff_links_hash_the_path(self):
        self.assertTrue(review_lib.diff_link("o/r", 1, "a.py", 5).endswith(review_lib.diff_anchor("a.py") + "R5"))


if __name__ == "__main__":
    unittest.main()
