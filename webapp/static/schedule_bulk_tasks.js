/*
 * Bulk task entry on the Schedule page (Phase 43). A small, deliberate exception to this app's
 * otherwise strict zero-client-JS convention -- the same kind already made once for the voice
 * feature -- just enough to let "+ Add row" clone a blank row with no page reload and no cap on
 * how many tasks can be entered in one submission.
 */
(function () {
  "use strict";

  var addBtn = document.getElementById("bulk-task-add-row");
  var tbody = document.getElementById("bulk-task-rows");
  if (!addBtn || !tbody) return;

  addBtn.addEventListener("click", function () {
    var newRow = tbody.lastElementChild.cloneNode(true);
    newRow.querySelectorAll("input").forEach(function (input) {
      input.value = "";
    });
    newRow.querySelectorAll("select").forEach(function (select) {
      select.selectedIndex = 0;
    });
    tbody.appendChild(newRow);
  });
})();
