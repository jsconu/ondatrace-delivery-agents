const form = document.querySelector("#draftForm");
const empty = document.querySelector("#empty");
const observation = document.querySelector("#observation");
const source = document.querySelector("#source");
const status = document.querySelector("#status");

function safeSourceUrl(raw) {
  try {
    const url = new URL(raw);
    if (url.protocol !== "https:" || url.username || url.password) return null;
    if (/\b(login|signin|sign-in|oauth|authorize|checkout|payment|password|reset-password)\b/i.test(url.pathname)) return null;
    return (url.origin + url.pathname).slice(0, 500);
  } catch { return null; }
}

async function load() {
  const { captureDraft } = await chrome.storage.session.get("captureDraft");
  form.hidden = !captureDraft;
  empty.hidden = Boolean(captureDraft);
  if (!captureDraft) { observation.value = ""; source.value = ""; return; }
  observation.value = captureDraft.observation;
  source.value = captureDraft.source_url;
}

document.querySelector("#captureCurrent").addEventListener("click", async () => {
  status.textContent = "";
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    const safeUrl = safeSourceUrl(tab?.url || "");
    if (!tab?.id || !safeUrl) throw new Error("This page cannot be captured. Use an ordinary HTTPS project page.");
    const [result] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => {
        const selected = window.getSelection()?.toString()?.trim() || "";
        const range = window.getSelection()?.rangeCount ? window.getSelection().getRangeAt(0) : null;
        const blocked = "input,textarea,select,[contenteditable],[role='textbox']";
        const el = node => node?.nodeType === Node.ELEMENT_NODE ? node : node?.parentElement;
        if (!range || el(range.startContainer)?.closest(blocked) || el(range.endContainer)?.closest(blocked)) return "";
        if (document.activeElement?.closest?.(blocked)) return "";
        return selected.slice(0, 3000);
      },
    });
    const text = typeof result?.result === "string" ? result.result.trim() : "";
    if (!text) throw new Error("Highlight text on the page first. Text in editable fields is not captured.");
    await chrome.storage.session.set({
      captureDraft: {
        observation: text,
        source_url: safeUrl,
        page_title: String(tab.title || "").slice(0, 200),
        captured_at: new Date().toISOString(),
      },
    });
    status.textContent = "Captured for review. Nothing has been uploaded.";
    await load();
  } catch (error) {
    status.textContent = error?.message || "Chrome could not read the selection. Try the right-click menu.";
  }
});

document.querySelector("#copy").addEventListener("click", async () => {
  if (!observation.value.trim()) return;
  try {
    await navigator.clipboard.writeText(observation.value);
    status.textContent = "Evidence copied. Open Ondatrace to review where it belongs.";
  } catch { status.textContent = "Could not copy. Select and copy the text manually."; }
});

document.querySelector("#discard").addEventListener("click", async () => {
  await chrome.storage.session.remove("captureDraft");
  status.textContent = "Draft discarded.";
  await load();
});

load().catch(() => { status.textContent = "Unable to load your draft."; });
