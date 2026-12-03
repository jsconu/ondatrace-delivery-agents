// Run with: node --test chrome-extension/tests/*.test.cjs
// Tests execute the actual injected capture function in a controlled DOM model.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const script = fs.readFileSync(path.join(__dirname, "..", "background.js"), "utf8");

function harness({ selected = "Project launch is Friday", editable = false, injectionFails = false } = {}) {
  const handlers = {};
  const writes = [];
  let injections = 0, opened = 0;
  const el = { closest: selector => editable ? { tagName: "TEXTAREA" } : null };
  const range = { startContainer: { nodeType: 3, parentElement: el },
                  endContainer: { nodeType: 3, parentElement: el } };
  const selection = { isCollapsed: !selected, rangeCount: selected ? 1 : 0,
                      getRangeAt: () => range, toString: () => selected };
  const chrome = {
    runtime: { onInstalled: { addListener: fn => { handlers.installed = fn; } } },
    contextMenus: {
      create: () => {},
      onClicked: { addListener: fn => { handlers.clicked = fn; } },
    },
    sidePanel: {
      setPanelBehavior: async () => {},
      open: async () => { opened++; },
    },
    scripting: {
      executeScript: async ({ func }) => {
        injections++;
        if (injectionFails) throw new Error("not allowed");
        const result = vm.runInNewContext("(" + func.toString() + ")()", {
          window: { getSelection: () => selection },
          document: { activeElement: el },
          Node: { ELEMENT_NODE: 1 },
        });
        return [{ result }];
      },
    },
    storage: { session: { set: async value => { writes.push(value); } } },
  };
  vm.runInNewContext(script, { chrome, URL, Date });
  return {
    async click(url, menuSelection = selected, menuId = "ondatrace-capture-selection") {
      await handlers.clicked(
        { menuItemId: menuId, selectionText: menuSelection },
        { id: 1, windowId: 2, url }
      );
    },
    writes,
    get injections() { return injections; },
    get opened() { return opened; },
  };
}

test("explicit HTTPS selection creates a temporary draft with stripped URL", async () => {
  const h = harness();
  await h.click("https://jira.example.com/browse/ABC-12?token=secret#fragment");
  assert.equal(h.writes.length, 1);
  const draft = h.writes[0].captureDraft;
  assert.equal(draft.observation, "Project launch is Friday");
  assert.equal(draft.source_url, "https://jira.example.com/browse/ABC-12");
  assert.equal(h.opened, 1);
});

test("non-HTTPS and sensitive routes reject capture before injection", async () => {
  for (const url of [
    "http://example.com/issues/1", "https://example.com/login",
    "https://example.com/oauth/authorize", "https://example.com/checkout",
    "https://example.com/reset-password", "chrome://settings",
  ]) {
    const h = harness();
    await h.click(url);
    assert.equal(h.writes.length, 0, url);
    assert.equal(h.injections, 0, url);
  }
});

test("editable text selections are discarded (including context-menu selections)", async () => {
  const h = harness({ editable: true });
  await h.click("https://example.com/projects/1");
  assert.equal(h.injections, 1);
  assert.equal(h.writes.length, 0);
  assert.equal(h.opened, 0);
});

test("collapsed selection is discarded", async () => {
  const h = harness({ selected: "" });
  await h.click("https://example.com/projects/1");
  assert.equal(h.writes.length, 0);
});

test("page selection must match the explicit context-menu selection", async () => {
  const h = harness();
  await h.click("https://example.com/projects/1", "Different or stale selection");
  assert.equal(h.writes.length, 0);
});

test("wrong menu command and blocked injection do not create drafts", async () => {
  const h = harness();
  await h.click("https://example.com/projects/1", "Project launch is Friday", "other-menu");
  assert.equal(h.injections, 0);
  const blocked = harness({ injectionFails: true });
  await blocked.click("https://example.com/projects/1");
  assert.equal(blocked.writes.length, 0);
  assert.equal(blocked.opened, 0);
});
