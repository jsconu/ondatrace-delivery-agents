// The shared Atari-Adventure-style quest engine (one game, re-skinned per gamification theme --
// confirmed with the user). Grid-based movement across a small, PROCEDURALLY-CONNECTED graph of
// screens -- Zelda-style: walking off a screen's open edge cuts to the neighboring screen, one
// key is hidden somewhere among the non-start/non-goal screens, and the goal screen only actually
// wins the quest once you're carrying it. No dependencies, matches this app's near-zero-JS
// convention elsewhere -- this and help_voice.js are the only real client-side logic in the whole
// webapp.
//
// Difficulty scales with the level being unlocked (confirmed with the user): more screens and
// more roaming obstacles per screen at higher levels, capped so a very high level doesn't produce
// an unplayably sprawling dungeon -- the CAP is on quest complexity specifically, not on leveling
// itself (gamification/levels.py's own leveling curve has no ceiling).
(function () {
  "use strict";

  var canvas = document.getElementById("quest-canvas");
  if (!canvas) return;
  var ctx = canvas.getContext("2d");
  var messageEl = document.getElementById("quest-message");
  var progressEl = document.getElementById("quest-progress");
  var winForm = document.getElementById("quest-win-form");

  var playerColor = canvas.dataset.playerColor || "#0f766e";
  var level = parseInt(canvas.dataset.level, 10) || 2;
  var CELL = 36;

  // Every screen shares this exact interior shape -- a ring corridor around the edge (always
  // walkable from any of the 4 border-midpoint door cells to any other) plus the same riskier
  // inner shortcut through the middle. A stated v1 simplification: screens differ in their DOORS,
  // obstacles, and what they contain, not in their wall layout -- real per-screen maze variety is
  // a natural future enhancement, not attempted here. Reusing one proven-connected shape also
  // means a door carved into any of the 4 border midpoints is guaranteed reachable from anywhere
  // else inside the room, with no risk of generating an unsolvable screen.
  var BASE_MAZE = [
    [1, 1, 1, 1, 1, 1, 1, 1, 1],
    [1, 0, 0, 0, 0, 0, 0, 0, 1],
    [1, 0, 1, 1, 0, 1, 1, 0, 1],
    [1, 0, 1, 0, 0, 0, 1, 0, 1],
    [1, 0, 1, 0, 1, 0, 1, 0, 1],
    [1, 0, 1, 0, 0, 0, 1, 0, 1],
    [1, 0, 1, 1, 0, 1, 1, 0, 1],
    [1, 0, 0, 0, 0, 0, 0, 0, 1],
    [1, 1, 1, 1, 1, 1, 1, 1, 1]
  ];
  var ROWS = BASE_MAZE.length, COLS = BASE_MAZE[0].length;
  var START_CELL = { row: 1, col: 1 };

  var DIRECTIONS = [
    { name: "north", dr: -1, dc: 0, opposite: "south" },
    { name: "south", dr: 1, dc: 0, opposite: "north" },
    { name: "east", dr: 0, dc: 1, opposite: "west" },
    { name: "west", dr: 0, dc: -1, opposite: "east" }
  ];
  // Where a door sits on the border, and where you land just inside it after entering from that
  // side -- the ring corridor already passes through all 4 of these midpoints.
  var DOOR_CELL = {
    north: { row: 0, col: 4 }, south: { row: 8, col: 4 },
    west: { row: 4, col: 0 }, east: { row: 4, col: 8 }
  };
  var DOCK_CELL = {
    north: { row: 1, col: 4 }, south: { row: 7, col: 4 },
    west: { row: 4, col: 1 }, east: { row: 4, col: 7 }
  };

  function cloneGrid(grid) {
    return grid.map(function (row) { return row.slice(); });
  }

  function buildScreenGrid(doors) {
    var grid = cloneGrid(BASE_MAZE);
    DIRECTIONS.forEach(function (d) {
      if (doors[d.name]) grid[DOOR_CELL[d.name].row][DOOR_CELL[d.name].col] = 0;
    });
    return grid;
  }

  function openCells(grid, exclude) {
    var excluded = {};
    (exclude || []).forEach(function (c) { excluded[c.row + "," + c.col] = true; });
    var cells = [];
    for (var r = 1; r < ROWS - 1; r++) {
      for (var c = 1; c < COLS - 1; c++) {
        if (grid[r][c] === 0 && !excluded[r + "," + c]) cells.push({ row: r, col: c });
      }
    }
    return cells;
  }

  function pickRandom(list) {
    return list[Math.floor(Math.random() * list.length)];
  }

  function shuffled(list) {
    return list.slice().sort(function () { return Math.random() - 0.5; });
  }

  // Difficulty curve: more screens and more roaming obstacles at higher levels, capped so the
  // dungeon stays a reasonable size to actually finish in one sitting.
  var numScreens = Math.min(2 + Math.max(level - 2, 0), 6);
  var obstaclesPerScreen = Math.min(1 + Math.floor(Math.max(level - 2, 0) / 2), 3);

  function generateDungeon() {
    var visited = {};
    var path = [];
    var cur = { c: 0, r: 0 };
    var curKey = "0,0";
    visited[curKey] = { doors: {}, c: 0, r: 0 };
    path.push(curKey);

    while (path.length < numScreens) {
      var candidates = shuffled(DIRECTIONS);
      var moved = false;
      for (var i = 0; i < candidates.length; i++) {
        var d = candidates[i];
        var nc = cur.c + d.dc, nr = cur.r + d.dr;
        var nk = nc + "," + nr;
        if (!visited[nk]) {
          visited[curKey].doors[d.name] = true;
          visited[nk] = { doors: {}, c: nc, r: nr };
          visited[nk].doors[d.opposite] = true;
          cur = { c: nc, r: nr };
          curKey = nk;
          path.push(curKey);
          moved = true;
          break;
        }
      }
      if (!moved) {
        // Dead end -- backtrack to any already-placed screen that still has an unvisited
        // neighbor, and keep extending the path from there.
        var backtrackable = path.filter(function (k) {
          var s = visited[k];
          return DIRECTIONS.some(function (d) { return !visited[(s.c + d.dc) + "," + (s.r + d.dr)]; });
        });
        if (backtrackable.length === 0) break; // extremely unlikely at numScreens <= 6; accept fewer
        curKey = pickRandom(backtrackable);
        cur = visited[curKey];
      }
    }

    var startKey = path[0];
    var goalKey = path[path.length - 1];
    // The key lives on a screen strictly between start and goal so it can't be skipped by luck;
    // a 2-screen quest has no such screen, so it falls back to the start screen itself (still
    // never the same screen as the goal, since goalKey is always the LAST path entry and start
    // is always the FIRST -- distinct for any path of length >= 2).
    var between = path.slice(1, path.length - 1);
    var keyKey = between.length > 0 ? pickRandom(between) : startKey;

    var screens = {};
    path.forEach(function (key) {
      var s = visited[key];
      var grid = buildScreenGrid(s.doors);
      var reserved = [DOCK_CELL.north, DOCK_CELL.south, DOCK_CELL.east, DOCK_CELL.west, START_CELL];
      var pool = shuffled(openCells(grid, reserved));
      var featureCell = null;
      if (key === goalKey || key === keyKey) {
        featureCell = pool.pop() || { row: 3, col: 4 };
      }
      var obstacleStarts = [];
      for (var i = 0; i < obstaclesPerScreen && pool.length > 0; i++) obstacleStarts.push(pool.pop());
      screens[key] = {
        grid: grid,
        doors: s.doors,
        hasKey: key === keyKey,
        isGoal: key === goalKey,
        featureCell: featureCell,
        obstacleStarts: obstacleStarts
      };
    });

    return { screens: screens, startKey: startKey };
  }

  var dungeon = generateDungeon();
  var currentScreenKey = dungeon.startKey;
  var currentScreen = dungeon.screens[currentScreenKey];
  var entryCell = START_CELL;
  var player = { row: START_CELL.row, col: START_CELL.col };
  var obstacles = currentScreen.obstacleStarts.map(function (p) { return { row: p.row, col: p.col }; });
  var keyTaken = false;
  var hasKey = false;
  var won = false;

  canvas.width = COLS * CELL;
  canvas.height = ROWS * CELL;

  function isOpenInScreen(screen, row, col) {
    return row >= 0 && row < ROWS && col >= 0 && col < COLS && screen.grid[row][col] === 0;
  }

  function neighbors(screen, pos) {
    return [
      { row: pos.row - 1, col: pos.col }, { row: pos.row + 1, col: pos.col },
      { row: pos.row, col: pos.col - 1 }, { row: pos.row, col: pos.col + 1 }
    ].filter(function (c) { return isOpenInScreen(screen, c.row, c.col); });
  }

  function setMessage(text) {
    if (messageEl) messageEl.textContent = text;
  }

  function setProgress() {
    if (!progressEl) return;
    progressEl.textContent = hasKey ? "You have the key." : "Find the key hidden somewhere in these rooms.";
  }

  function draw() {
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    for (var r = 0; r < ROWS; r++) {
      for (var c = 0; c < COLS; c++) {
        ctx.fillStyle = currentScreen.grid[r][c] === 1 ? "#1f2937" : "#f3f4f6";
        ctx.fillRect(c * CELL, r * CELL, CELL, CELL);
      }
    }
    if (currentScreen.featureCell) {
      var isKeyHere = currentScreen.hasKey && !keyTaken;
      var isGoalHere = currentScreen.isGoal;
      if (isKeyHere || isGoalHere) {
        ctx.fillStyle = isKeyHere ? "#eab308" : (hasKey ? "#22c55e" : "#facc15");
        var fc = currentScreen.featureCell;
        if (isKeyHere) {
          // A small diamond for the key, distinct from the goal's plain circle.
          var cx = fc.col * CELL + CELL / 2, cy = fc.row * CELL + CELL / 2, half = CELL * 0.28;
          ctx.beginPath();
          ctx.moveTo(cx, cy - half); ctx.lineTo(cx + half, cy); ctx.lineTo(cx, cy + half); ctx.lineTo(cx - half, cy);
          ctx.closePath();
          ctx.fill();
        } else {
          ctx.beginPath();
          ctx.arc(fc.col * CELL + CELL / 2, fc.row * CELL + CELL / 2, CELL * 0.3, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    }
    ctx.fillStyle = "#dc2626";
    obstacles.forEach(function (o) {
      ctx.beginPath();
      ctx.arc(o.col * CELL + CELL / 2, o.row * CELL + CELL / 2, CELL * 0.32, 0, Math.PI * 2);
      ctx.fill();
    });
    ctx.fillStyle = playerColor;
    ctx.beginPath();
    ctx.arc(player.col * CELL + CELL / 2, player.row * CELL + CELL / 2, CELL * 0.32, 0, Math.PI * 2);
    ctx.fill();
  }

  function resetToScreenEntry() {
    player = { row: entryCell.row, col: entryCell.col };
    obstacles = currentScreen.obstacleStarts.map(function (p) { return { row: p.row, col: p.col }; });
  }

  function checkCaught() {
    var caught = obstacles.some(function (o) { return o.row === player.row && o.col === player.col; });
    if (caught) {
      // Getting caught only resets you to THIS screen's own entry point, never back to the very
      // start of the dungeon -- confirmed with the user.
      resetToScreenEntry();
      setMessage("Caught! Back to the start of this area.");
    }
    return caught;
  }

  function win() {
    won = true;
    clearInterval(obstacleTimer);
    setMessage("Quest complete! Unlocking your new theme...");
    if (winForm) winForm.submit();
  }

  function enterScreen(screenKey, fromDirection) {
    currentScreenKey = screenKey;
    currentScreen = dungeon.screens[screenKey];
    entryCell = fromDirection ? DOCK_CELL[fromDirection] : START_CELL;
    resetToScreenEntry();
    setMessage("You step into a new area.");
  }

  function tryTransition(direction) {
    var doorDef = DOOR_CELL[direction];
    var atDoor = player.row === doorDef.row && player.col === doorDef.col;
    if (!atDoor || !currentScreen.doors[direction]) return false;
    var d = DIRECTIONS.filter(function (dir) { return dir.name === direction; })[0];
    // Screen keys are literally "col,row" in the same lattice generateDungeon() built them in, so
    // the neighbor in this exact direction is directly computable -- no search needed, and no way
    // for it to resolve to a screen that doesn't actually exist, since a door is only ever carved
    // where generateDungeon() already created that neighbor.
    var parts = currentScreenKey.split(",").map(Number);
    var neighborKey = (parts[0] + d.dc) + "," + (parts[1] + d.dr);
    if (!dungeon.screens[neighborKey]) return false;
    enterScreen(neighborKey, d.opposite);
    return true;
  }

  function move(dr, dc) {
    if (won) return;
    var direction = DIRECTIONS.filter(function (d) { return d.dr === dr && d.dc === dc; })[0].name;
    var next = { row: player.row + dr, col: player.col + dc };

    if (!isOpenInScreen(currentScreen, next.row, next.col)) {
      if (tryTransition(direction)) { draw(); return; }
      return;
    }
    player = next;
    if (checkCaught()) { draw(); return; }

    if (currentScreen.hasKey && !keyTaken && player.row === currentScreen.featureCell.row
        && player.col === currentScreen.featureCell.col) {
      keyTaken = true;
      hasKey = true;
      setMessage("You found a key!");
      setProgress();
      draw();
      return;
    }
    if (currentScreen.isGoal && player.row === currentScreen.featureCell.row
        && player.col === currentScreen.featureCell.col) {
      if (hasKey) { draw(); win(); return; }
      setMessage("This looks like the way out, but it's barred. You need to find a key first.");
      draw();
      return;
    }
    setMessage("");
    draw();
  }

  document.addEventListener("keydown", function (e) {
    if (won) return;
    if (e.key === "ArrowUp" || e.key === "w" || e.key === "W") move(-1, 0);
    else if (e.key === "ArrowDown" || e.key === "s" || e.key === "S") move(1, 0);
    else if (e.key === "ArrowLeft" || e.key === "a" || e.key === "A") move(0, -1);
    else if (e.key === "ArrowRight" || e.key === "d" || e.key === "D") move(0, 1);
    else return;
    e.preventDefault();
  });

  // On-screen buttons for touch devices, since arrow keys don't exist there.
  document.querySelectorAll("[data-quest-move]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var dir = btn.dataset.questMove;
      if (dir === "up") move(-1, 0);
      else if (dir === "down") move(1, 0);
      else if (dir === "left") move(0, -1);
      else if (dir === "right") move(0, 1);
    });
  });

  var obstacleTimer = setInterval(function () {
    if (won) return;
    obstacles.forEach(function (o) {
      var options = neighbors(currentScreen, o);
      if (options.length === 0) return;
      var next = pickRandom(options);
      o.row = next.row;
      o.col = next.col;
    });
    if (checkCaught()) { draw(); return; }
    draw();
  }, 450);

  setProgress();
  draw();
})();
