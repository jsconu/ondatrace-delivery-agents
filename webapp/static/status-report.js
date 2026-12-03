(function () {
  var editor = document.getElementById("report-text");
  var printed = document.getElementById("report-print");
  var feedback = document.getElementById("report-feedback");
  if (!editor) return;
  function printText() { printed.textContent = editor.value; }
  window.addEventListener("beforeprint", printText);
  document.querySelector("[data-report-print]").addEventListener("click", function () {
    printText();
    window.print();
  });
  document.querySelector("[data-report-copy]").addEventListener("click", function () {
    function selectText() {
      editor.focus();
      editor.select();
      feedback.textContent = "The report is selected. Copy it with your keyboard.";
    }
    if (!navigator.clipboard) { selectText(); return; }
    navigator.clipboard.writeText(editor.value).then(function () {
      feedback.textContent = "Report copied.";
    }, selectText);
  });
  document.querySelector("[data-report-download]").addEventListener("click", function () {
    var url = URL.createObjectURL(new Blob([editor.value], {type: "text/plain;charset=utf-8"}));
    var link = document.createElement("a");
    link.href = url;
    link.download = "ondatrace-status-report.txt";
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
    feedback.textContent = "Report downloaded.";
  });
})();
