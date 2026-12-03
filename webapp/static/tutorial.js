// Tutorial mode (webapp/routes/tutorial.py). Fixed sample data, browser-only progress per lesson version.
(function () {
  var root = document.querySelector(".tutorial");
  if (!root) return;
  var key = "ondatrace-tutorial:" + root.dataset.lesson;
  var order = ["1", "2", "3", "4", "done"];
  var steps = {};
  root.querySelectorAll(".tutorial-step").forEach(function (s) { steps[s.dataset.step] = s; });
  var nav = { back: root.querySelector('[data-action="back"]'), skip: root.querySelector('[data-action="skip"]'),
              next: root.querySelector('[data-action="next"]') };
  var progress = root.querySelector(".tutorial-progress");

  function load() {
    try { return JSON.parse(localStorage.getItem(key)) || { step: "1", done: {} }; }
    catch (e) { return { step: "1", done: {} }; }
  }
  function save() { try { localStorage.setItem(key, JSON.stringify(state)); } catch (e) {} }
  var state = load();
  if (order.indexOf(state.step) < 0) state = { step: "1", done: {} };

  function show(step, focus) {
    state.step = step; save();
    order.forEach(function (s) { steps[s].hidden = s !== step; });
    var last = step === "done";
    nav.back.hidden = step === "1" || last;
    nav.skip.hidden = last;
    nav.next.hidden = last;
    nav.next.disabled = !state.done[step];
    nav.next.textContent = step === "4" ? "Finish" : "Next";
    progress.textContent = last ? "Finished" : "Step " + step + " of 4";
    steps[step].querySelector(".tutorial-learn") && (steps[step].querySelector(".tutorial-learn").hidden = !state.done[step]);
    if (focus) { var h = steps[step].querySelector("h1"); if (h) h.focus(); }
  }

  function complete(step, message) {
    state.done[step] = true; save();
    var s = steps[step];
    s.querySelector(".tutorial-feedback").textContent = message;
    s.querySelector(".tutorial-learn").hidden = false;
    nav.next.disabled = false;
  }
  function hint(step, message) {
    steps[step].querySelector(".tutorial-feedback").textContent = message;
  }

  // Step 1: tick exactly the three answers.
  var s1 = steps["1"].querySelector("fieldset");
  s1.addEventListener("change", function () {
    var want = s1.dataset.answer.split(",").sort().join(",");
    var got = Array.prototype.map.call(s1.querySelectorAll("input:checked"), function (i) { return i.value; }).sort().join(",");
    if (got === want) complete("1", "Right: overnight agents, supervisors and Finance controls.");
    else if (s1.querySelectorAll("input:checked").length >= 3) hint("1", "Not quite. Check which groups the 1 February change touches.");
    else { hint("1", ""); }
  });

  // Step 2: every select matches.
  var selects = steps["2"].querySelectorAll("select");
  selects.forEach(function (sel) {
    sel.addEventListener("change", function () {
      var all = Array.prototype.every.call(selects, function (x) { return x.value === x.dataset.answer; });
      var filled = Array.prototype.every.call(selects, function (x) { return x.value; });
      if (all) complete("2", "All three actions are linked.");
      else if (filled) hint("2", "One link doesn't fit yet. Try the hint.");
    });
  });

  // Step 3: any decision completes it; each gets its own explanation.
  steps["3"].querySelectorAll("[data-choice]").forEach(function (b) {
    b.addEventListener("click", function () {
      var msg = { accept: "Accepted. The access request becomes a task due 11 January.",
                  edit: "Changed and accepted. The task is due 8 January, and your edit is recorded.",
                  dismiss: "Dismissed. The risk stays on record with your reason, and Ondatrace won't raise it again unless something changes." };
      complete("3", msg[b.dataset.choice]);
    });
  });

  // Step 4: both questions answered correctly.
  var s4 = steps["4"].querySelectorAll("fieldset");
  steps["4"].addEventListener("change", function () {
    var ok = Array.prototype.every.call(s4, function (f) { var c = f.querySelector("input:checked"); return c && c.value === f.dataset.answer; });
    var answered = Array.prototype.every.call(s4, function (f) { return f.querySelector("input:checked"); });
    if (ok) complete("4", "Right. The memory shows the reason and who owes the next action.");
    else if (answered) hint("4", "Not quite. Read the memory card again.");
  });

  nav.next.addEventListener("click", function () { show(order[order.indexOf(state.step) + 1], true); });
  nav.skip.addEventListener("click", function () { show(order[order.indexOf(state.step) + 1], true); });
  nav.back.addEventListener("click", function () { show(order[Math.max(0, order.indexOf(state.step) - 1)], true); });
  root.querySelector('[data-action="restart"]').addEventListener("click", function () {
    try { localStorage.removeItem(key); } catch (e) {}
    window.location.reload();
  });

  // Restore any answers already given (steps marked done show as done).
  show(state.step, false);
})();
