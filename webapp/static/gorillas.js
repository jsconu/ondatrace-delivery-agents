/* Banana Duel -- a small Gorillas (QBasic, 1991)-style artillery game. Two players share one
 * keyboard/browser tab, taking turns throwing an exploding banana across a randomly generated,
 * destructible city skyline. Entirely client-side -- no server-side gameplay simulation, matching
 * this app's existing trust model for its other canvas-based games (see quest.js's own docstring).
 */
(function () {
  "use strict";

  var canvas = document.getElementById("gorillas-canvas");
  if (!canvas) return;
  var ctx = canvas.getContext("2d");

  var W = 800;
  var H = 450;
  canvas.width = W;
  canvas.height = H;

  var GRAVITY = 0.16;
  var GORILLA_SIZE = 22;
  var BANANA_RADIUS = 4;
  var EXPLOSION_RADIUS = 34;

  var messageEl = document.getElementById("gorillas-message");
  var turnEl = document.getElementById("gorillas-turn");
  var windEl = document.getElementById("gorillas-wind");
  var angleInput = document.getElementById("gorillas-angle");
  var velocityInput = document.getElementById("gorillas-velocity");
  var throwButton = document.getElementById("gorillas-throw");
  var playAgainButton = document.getElementById("gorillas-play-again");

  var COLORS = ["#64748b", "#7c8ba1", "#8b7a9e", "#9e8b7a", "#6b8b7a"];

  var buildings = [];     // [{x0, x1, color}]
  var groundY = new Array(W); // per-pixel-column top-of-skyline y (canvas y-down: smaller = taller)
  var gorillas = [];       // [{x, y}, {x, y}] -- player 0 and player 1
  var wind = 0;
  var currentPlayer = 0;
  var state = "aiming";   // "aiming" | "flying" | "gameover"
  var banana = null;       // {x, y, vx, vy, trail: [...]}

  function randInt(min, max) {
    return Math.floor(Math.random() * (max - min + 1)) + min;
  }

  function buildSkyline() {
    buildings = [];
    var x = 0;
    var i = 0;
    while (x < W) {
      var width = randInt(50, 90);
      if (x + width > W) width = W - x;
      var height = randInt(90, 300);
      var color = COLORS[i % COLORS.length];
      buildings.push({ x0: x, x1: x + width, height: height, color: color });
      for (var col = x; col < x + width && col < W; col++) {
        groundY[col] = H - height;
      }
      x += width;
      i++;
    }
  }

  function placeGorillas() {
    var leftBuildings = buildings.slice(0, Math.max(1, Math.floor(buildings.length / 3)));
    var rightBuildings = buildings.slice(-Math.max(1, Math.floor(buildings.length / 3)));
    var leftB = leftBuildings[randInt(0, leftBuildings.length - 1)];
    var rightB = rightBuildings[randInt(0, rightBuildings.length - 1)];
    var leftX = Math.floor((leftB.x0 + leftB.x1) / 2);
    var rightX = Math.floor((rightB.x0 + rightB.x1) / 2);
    gorillas = [
      { x: leftX, y: groundY[leftX] },
      { x: rightX, y: groundY[rightX] },
    ];
  }

  function newRound() {
    buildSkyline();
    placeGorillas();
    wind = randInt(-6, 6);
    currentPlayer = 0;
    state = "aiming";
    banana = null;
    setMessage("Player 1's turn.");
    updateTurnUI();
    draw();
  }

  function newWindForNextThrow() {
    wind = randInt(-6, 6);
  }

  function setMessage(text) {
    if (messageEl) messageEl.textContent = text;
  }

  function updateTurnUI() {
    if (turnEl) turnEl.textContent = "Player " + (currentPlayer + 1) + "'s turn";
    if (windEl) {
      var arrow = wind === 0 ? "none" : (wind > 0 ? "→" : "←");
      windEl.textContent = "Wind: " + arrow + " " + Math.abs(wind);
    }
    if (throwButton) throwButton.disabled = state !== "aiming";
  }

  function drawSkyline() {
    ctx.fillStyle = "#0f1a2b";
    ctx.fillRect(0, 0, W, H);
    for (var col = 0; col < W; col++) {
      var top = groundY[col];
      var buildingColor = colorAt(col);
      ctx.fillStyle = buildingColor;
      ctx.fillRect(col, top, 1, H - top);
    }
  }

  function colorAt(col) {
    for (var i = 0; i < buildings.length; i++) {
      if (col >= buildings[i].x0 && col < buildings[i].x1) return buildings[i].color;
    }
    return COLORS[0];
  }

  function drawGorilla(g, facingRight) {
    ctx.fillStyle = "#3a2a1a";
    ctx.fillRect(g.x - GORILLA_SIZE / 2, g.y - GORILLA_SIZE, GORILLA_SIZE, GORILLA_SIZE);
    ctx.fillStyle = "#f5d76e";
    var eyeX = facingRight ? g.x + 4 : g.x - 8;
    ctx.fillRect(eyeX, g.y - GORILLA_SIZE + 6, 4, 4);
  }

  function drawBanana(b) {
    ctx.save();
    ctx.translate(b.x, b.y);
    ctx.fillStyle = "#f4d13d";
    ctx.beginPath();
    ctx.arc(0, 0, BANANA_RADIUS, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  function draw() {
    drawSkyline();
    drawGorilla(gorillas[0], true);
    drawGorilla(gorillas[1], false);
    if (banana) drawBanana(banana);
  }

  function throwBanana() {
    if (state !== "aiming") return;
    var angleDeg = clamp(parseFloat(angleInput.value) || 0, 0, 90);
    var velocity = clamp(parseFloat(velocityInput.value) || 0, 1, 100);
    var angleRad = (angleDeg * Math.PI) / 180;
    var direction = currentPlayer === 0 ? 1 : -1;
    var speed = velocity / 6; // scales the 1-100 "power" input into a usable px/frame speed

    var shooter = gorillas[currentPlayer];
    banana = {
      x: shooter.x,
      y: shooter.y - GORILLA_SIZE - 2,
      vx: direction * speed * Math.cos(angleRad),
      vy: -speed * Math.sin(angleRad),
    };
    state = "flying";
    updateTurnUI();
    requestAnimationFrame(step);
  }

  function clamp(value, min, max) {
    return Math.max(min, Math.min(max, value));
  }

  function step() {
    if (state !== "flying" || !banana) return;

    banana.vx += wind * 0.003;
    banana.vy += GRAVITY;
    banana.x += banana.vx;
    banana.y += banana.vy;

    if (banana.x < 0 || banana.x > W || banana.y > H) {
      missedThrow();
      return;
    }

    var opponent = gorillas[1 - currentPlayer];
    var dx = banana.x - opponent.x;
    var dy = banana.y - (opponent.y - GORILLA_SIZE / 2);
    if (Math.sqrt(dx * dx + dy * dy) < GORILLA_SIZE) {
      explodeAt(banana.x, banana.y);
      draw();
      endGame(currentPlayer);
      return;
    }

    var col = Math.floor(banana.x);
    if (col >= 0 && col < W && banana.y >= groundY[col]) {
      explodeAt(banana.x, banana.y);
      afterExplosionContinue();
      return;
    }

    draw();
    requestAnimationFrame(step);
  }

  function missedThrow() {
    banana = null;
    setMessage("Missed! Switching turns.");
    switchTurn();
  }

  function afterExplosionContinue() {
    // A building hit (not a gorilla hit) still ends the turn -- matches classic Gorillas.
    banana = null;
    draw();
    checkBuriedGorillas();
    if (state === "gameover") return;
    setMessage("Boom! Switching turns.");
    switchTurn();
  }

  function checkBuriedGorillas() {
    // A crater dug directly under a gorilla can drop it -- simplest, faithful-enough handling:
    // if the ground beneath a gorilla's feet has been dug away (groundY increased, since a
    // shorter building means a larger top-of-skyline y value), settle it onto the new surface.
    for (var i = 0; i < gorillas.length; i++) {
      var col = Math.floor(gorillas[i].x);
      if (col >= 0 && col < W && groundY[col] > gorillas[i].y) {
        gorillas[i].y = groundY[col];
      }
    }
  }

  function explodeAt(cx, cy) {
    for (var col = Math.max(0, Math.floor(cx - EXPLOSION_RADIUS)); col < Math.min(W, cx + EXPLOSION_RADIUS); col++) {
      var dx = col - cx;
      var underRadical = EXPLOSION_RADIUS * EXPLOSION_RADIUS - dx * dx;
      if (underRadical <= 0) continue;
      var craterBottom = cy + Math.sqrt(underRadical);
      if (craterBottom > groundY[col]) {
        groundY[col] = Math.min(craterBottom, H);
      }
    }
    drawCrater(cx, cy);
  }

  function drawCrater(cx, cy) {
    ctx.save();
    ctx.fillStyle = "#0f1a2b";
    ctx.beginPath();
    ctx.arc(cx, cy, EXPLOSION_RADIUS, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  function switchTurn() {
    currentPlayer = 1 - currentPlayer;
    newWindForNextThrow();
    state = "aiming";
    updateTurnUI();
    setTimeout(function () {
      setMessage("Player " + (currentPlayer + 1) + "'s turn.");
    }, 400);
  }

  function endGame(winnerIndex) {
    state = "gameover";
    var message = "Player " + (winnerIndex + 1) + " wins!";
    setMessage(message);
    if (turnEl) turnEl.textContent = "Game over";
    if (throwButton) throwButton.disabled = true;
    if (playAgainButton) playAgainButton.hidden = false;
    // Purely client-side game, no server round-trip to hang a redirect query param on -- call the
    // shared confetti trigger (base.html) directly the instant a direct hit is confirmed.
    if (window.pmoLaunchConfetti) window.pmoLaunchConfetti(message);
  }

  if (throwButton) {
    throwButton.addEventListener("click", throwBanana);
  }
  if (playAgainButton) {
    playAgainButton.addEventListener("click", function () {
      playAgainButton.hidden = true;
      newRound();
    });
  }

  newRound();
})();
