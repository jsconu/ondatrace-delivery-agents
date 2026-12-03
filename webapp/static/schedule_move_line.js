// "Move a line" on the schedule page posts to the chosen line's own URL
// (/schedule/tasks/{task_id}/parent), so the form's action follows the "Line" picker.
(function () {
  var form = document.getElementById("move-line-form");
  var pick = document.getElementById("move-line-task");
  if (!form || !pick) return;
  var base = form.getAttribute("action").replace(/\/tasks\/[^/]+\/parent$/, "/tasks/");
  pick.addEventListener("change", function () {
    form.setAttribute("action", base + pick.value + "/parent");
  });
})();
