// Pages built by give-pr-review/scripts/render_report.py from a review
// file must run under the kit's script: no errors, every card wired up
// (decision buttons, editable drafts), the tally tiles and label chips the
// filters read.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { spawnSync } = require("node:child_process");
const jsdom = require(require.resolve("jsdom", { paths: [process.cwd()] }));
const { JSDOM, VirtualConsole } = jsdom;

const REPO = path.resolve(__dirname, "..", "..", "..");

// The review files the Python tests use, rendered by render_report.py.
function rendered() {
  const code = [
    "import json, sys",
    `sys.path[:0] = ['${REPO}/.github/scripts', '${REPO}/skills/give-pr-review/scripts']`,
    "import test_review_scripts as t, render_report as r",
    "d = t.give(); f = d['findings'][0]",
    "d['findings'].append(dict(f, id='b', title='Second card', status='posted', severity='nit', thread={'url': 'u', 'commentId': 1}))",
    "print(json.dumps({'give': r.render(d), 'self': r.render(t.self_review()), 'reply': r.render(t.reply_review())}))",
  ].join("\n");
  const out = spawnSync("python3", ["-c", code], { encoding: "utf8" });
  assert.equal(out.status, 0, out.stderr);
  return JSON.parse(out.stdout);
}

function load(html) {
  const vc = new VirtualConsole();
  vc.on("jsdomError", (e) => { throw e; });
  return new JSDOM(html, {
    virtualConsole: vc, runScripts: "dangerously", url: "https://example.test/report", pretendToBeVisual: true,
    beforeParse(window) { window.Element.prototype.scrollIntoView = function () {}; },
  }).window;
}

const pages = rendered();
const counts = { give: 2, self: 3, reply: 2 };

for (const kind of Object.keys(counts)) {
  test(`${kind}: a rendered page runs and wires every card`, () => {
    const w = load(pages[kind]);
    const cards = w.document.querySelectorAll("article.item");
    assert.equal(cards.length, counts[kind]);
    for (const card of cards) {
      assert.equal(card.querySelectorAll("button[data-decision]").length, 2, "agree and drop buttons");
    }
    const tiles = Array.from(w.document.querySelectorAll(".tally li .n")).map((n) => Number(n.textContent));
    assert.equal(tiles.reduce((a, b) => a + b, 0), counts[kind], "tally equals the card count");
    const drafts = w.document.querySelectorAll(".snippet.draft").length;
    assert.equal(w.document.querySelectorAll("textarea.draftbox").length, drafts, "every draft is editable");
    assert.ok(w.document.querySelector(".actionbar .copyall"), "export bar is built");
  });
}

test("give: label chips come from the cards' tags", () => {
  const w = load(pages.give);
  const chips = Array.from(w.document.querySelectorAll(".labelchip")).map((c) => c.textContent);
  assert.ok(chips.some((c) => c.startsWith("quick win")), chips.join("|"));
  assert.ok(chips.some((c) => c.startsWith("major")), chips.join("|"));
});
