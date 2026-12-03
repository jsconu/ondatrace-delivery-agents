// Guidance pills under a suggestion (templates/_attention.html): each opens its own panel and says
// whether it will show or hide it.
(function () {
  function set(button, open) {
    var panel = document.getElementById(button.getAttribute('aria-controls'));
    button.setAttribute('aria-expanded', open ? 'true' : 'false');
    var act = button.querySelector('.gb-act');
    if (act) act.textContent = open ? 'Hide' : 'Show';
    if (panel) panel.hidden = !open;
  }
  document.addEventListener('click', function (e) {
    var b = e.target.closest ? e.target.closest('button[data-gb]') : null;
    if (b) set(b, b.getAttribute('aria-expanded') !== 'true');
  });
  window.ondatraceGuidance = {
    setAll: function (root, open) {
      (root || document).querySelectorAll('button[data-gb]').forEach(function (b) { set(b, open); });
    }
  };
})();
