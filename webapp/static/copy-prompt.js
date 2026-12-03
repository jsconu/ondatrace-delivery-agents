// Copies the text of the element named by a button's data-copy-prompt, then shows the note beside it.
document.querySelectorAll("[data-copy-prompt]").forEach(function (button) {
  button.addEventListener("click", function () {
    var source = document.getElementById(button.dataset.copyPrompt);
    var note = document.getElementById(button.dataset.copyPrompt + "-note");
    if (!source || !navigator.clipboard) { if (note) { note.hidden = false; note.textContent = "Open \"See what it asks Claude\" and copy the text."; } return; }
    navigator.clipboard.writeText(source.textContent.trim()).then(function () { if (note) note.hidden = false; });
  });
});
