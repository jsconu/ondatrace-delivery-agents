// No background scraping. A selection is read only after a user clicks the context menu.
const MENU_ID = "ondatrace-capture-selection";

function safeSourceUrl(raw) {
  try {
    const url = new URL(raw);
    if (url.protocol !== "https:" || url.username || url.password) return null;
    if (/\b(login|signin|sign-in|oauth|authorize|checkout|payment|password|reset-password)\b/i.test(url.pathname)) return null;
    return (url.origin + url.pathname).slice(0, 500);
  } catch { return null; }
}

chrome.runtime.onInstalled.addListener(async () => {
  chrome.contextMenus.create({ id: MENU_ID, title: "Review selection in Ondatrace", contexts: ["selection"] });
  await chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== MENU_ID || !tab?.id || tab.windowId == null) return;
  const sourceUrl = safeSourceUrl(tab.url || "");
  if (!sourceUrl) return;
  try {
    // Ignore the menu's selectionText: Chrome can provide it from password/editable
    // fields or frames. Only accept a verified, noneditable main-frame selection.
    const [result] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => {
        const selection = window.getSelection();
        if (!selection || selection.isCollapsed || !selection.rangeCount) return "";
        const range = selection.getRangeAt(0);
        const blocked = "input,textarea,select,[contenteditable], [role='textbox']";
        const el = node => (node?.nodeType === Node.ELEMENT_NODE ? node : node?.parentElement);
        if (el(range.startContainer)?.closest(blocked) || el(range.endContainer)?.closest(blocked)) return "";
        if (document.activeElement?.closest?.(blocked)) return "";
        return selection.toString().trim().slice(0, 3000);
      },
    });
    const observation = String(result?.result || "").trim();
    if (!observation || observation !== String(info.selectionText || "").trim().slice(0, 3000)) return;
    await chrome.storage.session.set({
      captureDraft: { observation, source_url: sourceUrl, captured_at: new Date().toISOString() },
    });
    await chrome.sidePanel.open({ windowId: tab.windowId });
  } catch {
    // Chrome internal pages, blocked contexts, and inaccessible frames are not captured.
  }
});
