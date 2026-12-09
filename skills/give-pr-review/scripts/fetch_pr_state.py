#!/usr/bin/env python3
"""Fetch a pull request's review state from GitHub into one JSON file.

Everything the review skills read from GitHub on a run, fetched in one go
and normalized, so Claude reads a file instead of composing gh queries:

- the pull request (head SHA, branches, author, body, review decision)
- every review thread with its GraphQL id, resolution, path and line
  (`line` falls back to `originalLine` for outdated threads), comments
  flagged `mine` by the signed-in login
- review bodies and conversation comments
- the pull request's commits and changed files, with the changes-view
  anchor of each file (SHA-256 of its path)
- with --since SHA: the commits after it and, per file, the hunks that
  changed since then, for spotting stale findings

  python3 fetch_pr_state.py OWNER/REPO NUMBER [--since SHA] [--out FILE]

Writes the JSON to --out (atomically) or stdout. Needs an authenticated gh.
"""
import argparse
import json
import sys

import review_lib as lib

THREADS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      url title state isDraft body reviewDecision
      author { login }
      headRefOid headRefName baseRefName
      reviewThreads(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id isResolved isOutdated path line originalLine startLine originalStartLine diffSide
          comments(first: 100) {
            nodes { databaseId url body createdAt author { login } replyTo { databaseId } }
          }
        }
      }
    }
  }
}
"""


def _login(node):
    return (node or {}).get("login") or "ghost"


def _rest_list(path, runner):
    """Every item of a paginated REST list."""
    items, page = [], 1
    while True:
        sep = "&" if "?" in path else "?"
        batch = lib.run_gh(["api", f"{path}{sep}per_page=100&page={page}"], runner) or []
        items += batch
        if len(batch) < 100:
            return items
        page += 1


def fetch_threads(repo, number, runner):
    owner, name = repo.split("/", 1)
    pr, threads, cursor = None, [], None
    while True:
        args = ["api", "graphql", "-f", "query=" + THREADS_QUERY, "-F", f"owner={owner}", "-F", f"name={name}",
                "-F", f"number={number}"]
        if cursor:
            args += ["-F", f"cursor={cursor}"]
        data = lib.run_gh(args, runner)
        node = data["data"]["repository"]["pullRequest"]
        if node is None:
            raise SystemExit(f"{repo}#{number}: no such pull request, or no access")
        pr = pr or node
        page = node["reviewThreads"]
        threads += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return pr, threads
        cursor = page["pageInfo"]["endCursor"]


def normalize_thread(t, me):
    comments = [{
        "id": c["databaseId"],
        "url": c["url"],
        "user": _login(c.get("author")),
        "body": c.get("body") or "",
        "createdAt": c.get("createdAt"),
        "mine": _login(c.get("author")) == me,
    } for c in t["comments"]["nodes"]]
    return {
        "id": t["id"],
        "isResolved": bool(t.get("isResolved")),
        "isOutdated": bool(t.get("isOutdated")),
        "path": t.get("path"),
        "line": t.get("line") or t.get("originalLine"),
        "startLine": t.get("startLine") or t.get("originalStartLine"),
        "side": t.get("diffSide") or "RIGHT",
        "comments": comments,
    }


def changed_since(repo, base, head, runner):
    """Commits after base and the hunks per file between base and head."""
    try:
        cmp = lib.run_gh(["api", f"repos/{repo}/compare/{base}...{head}"], runner)
    except Exception as e:  # a force-push can drop base from the repository
        return {"base": base, "head": head, "error": f"compare failed: {e}", "commits": [], "files": {}}
    commits = []
    for c in cmp.get("commits", []):
        detail = lib.run_gh(["api", f"repos/{repo}/commits/{c['sha']}"], runner) or {}
        commits.append({
            "sha": c["sha"],
            "message": (c["commit"]["message"] or "").split("\n", 1)[0],
            "date": c["commit"].get("committer", {}).get("date"),
            "files": [f["filename"] for f in detail.get("files", [])],
        })
    files = {}
    for f in cmp.get("files", []):
        entry = {"status": f.get("status"), "previousPath": f.get("previous_filename"),
                 "hunks": lib.hunks(f.get("patch")), "patchMissing": "patch" not in f}
        files[f["filename"]] = entry
        if f.get("previous_filename"):
            files[f["previous_filename"]] = dict(entry, renamedTo=f["filename"])
    return {"base": base, "head": head, "status": cmp.get("status"), "commits": commits, "files": files}


def fetch(repo, number, since=None, runner=None):
    me = lib.run_gh(["api", "user"], runner)["login"]
    pr, threads = fetch_threads(repo, number, runner)
    head = pr["headRefOid"]
    reviews = [{
        "id": r["id"], "url": r.get("html_url"), "user": _login(r.get("user")), "body": r.get("body") or "",
        "state": r.get("state"), "submittedAt": r.get("submitted_at"), "commitId": r.get("commit_id"),
        "mine": _login(r.get("user")) == me,
    } for r in _rest_list(f"repos/{repo}/pulls/{number}/reviews", runner)]
    issue_comments = [{
        "id": c["id"], "url": c.get("html_url"), "user": _login(c.get("user")), "body": c.get("body") or "",
        "createdAt": c.get("created_at"), "mine": _login(c.get("user")) == me,
    } for c in _rest_list(f"repos/{repo}/issues/{number}/comments", runner)]
    commits = [{
        "sha": c["sha"], "message": (c["commit"]["message"] or "").split("\n", 1)[0],
        "author": _login(c.get("author")) if c.get("author") else c["commit"]["author"].get("name"),
        "date": c["commit"].get("committer", {}).get("date"),
    } for c in _rest_list(f"repos/{repo}/pulls/{number}/commits", runner)]
    files = [{
        "path": f["filename"], "status": f.get("status"), "additions": f.get("additions"),
        "deletions": f.get("deletions"), "anchor": lib.diff_anchor(f["filename"]),
    } for f in _rest_list(f"repos/{repo}/pulls/{number}/files", runner)]
    return {
        "version": 1,
        "fetchedAt": lib.now(),
        "repo": repo,
        "number": int(number),
        "me": me,
        "pr": {
            "url": pr["url"], "title": pr["title"], "author": _login(pr.get("author")), "state": pr.get("state"),
            "isDraft": pr.get("isDraft"), "headSha": head, "headRef": pr.get("headRefName"),
            "baseRef": pr.get("baseRefName"), "body": pr.get("body") or "", "reviewDecision": pr.get("reviewDecision"),
        },
        "threads": [normalize_thread(t, me) for t in threads],
        "reviews": reviews,
        "issueComments": issue_comments,
        "commits": commits,
        "files": files,
        "changedSince": changed_since(repo, since, head, runner) if since and since != head else None,
    }


def main(argv=None, runner=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("repo", help="OWNER/REPO")
    ap.add_argument("number", type=int)
    ap.add_argument("--since", help="the head SHA the review last checked; adds changedSince")
    ap.add_argument("--out", help="write here instead of stdout")
    a = ap.parse_args(argv)
    state = fetch(a.repo, a.number, a.since, runner)
    if a.out:
        lib.write_json(a.out, state)
        cs = state["changedSince"]
        print(f"wrote {a.out}: {len(state['threads'])} threads, {len(state['commits'])} commits"
              + (f", {len(cs['commits'])} since {a.since[:7]}" if cs else ""))
    else:
        json.dump(state, sys.stdout, indent=2, ensure_ascii=False)
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
