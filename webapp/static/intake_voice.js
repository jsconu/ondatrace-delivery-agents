/*
 * Turn-based voice front-end for Intake -- mirrors webapp/static/help_voice.js's exact shape.
 * One shared script for both the "start a new project" page and the "continue an existing
 * session" page -- each page injects window.INTAKE_VOICE_TURN_URL for its own first POST; once
 * the "new" page's first turn returns a real project_id, this script rewrites the turn URL to the
 * project-scoped continuation endpoint itself, so every later recording on the SAME page
 * continues that one project's conversation instead of starting a fresh one each time.
 */
(function () {
  "use strict";

  var recordBtn = document.getElementById("voice-record");
  if (!recordBtn) return; // the finalized state renders no recording controls at all

  var statusEl = document.getElementById("voice-status");
  var transcriptEl = document.getElementById("voice-transcript");
  var replyEl = document.getElementById("voice-reply");
  var audioEl = document.getElementById("voice-audio");
  var continueEl = document.getElementById("voice-continue");

  var turnUrl = window.INTAKE_VOICE_TURN_URL;
  var orgId = window.INTAKE_ORG_ID;

  var mediaRecorder = null;
  var chunks = [];
  var recording = false;

  function setStatus(text) {
    statusEl.textContent = text;
  }

  async function startRecording() {
    var stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    mediaRecorder = new MediaRecorder(stream);
    chunks = [];
    mediaRecorder.ondataavailable = function (e) {
      if (e.data && e.data.size > 0) chunks.push(e.data);
    };
    mediaRecorder.onstop = function () {
      stream.getTracks().forEach(function (t) {
        t.stop();
      });
      sendRecording();
    };
    mediaRecorder.start();
    recording = true;
    recordBtn.textContent = "Stop";
    setStatus("Recording…");
  }

  function stopRecording() {
    if (mediaRecorder && recording) {
      mediaRecorder.stop();
      recording = false;
      recordBtn.textContent = "Record";
    }
  }

  async function sendRecording() {
    setStatus("Thinking…");
    var blob = new Blob(chunks, { type: mediaRecorder.mimeType });
    var formData = new FormData();
    formData.append("audio", blob, "recording.webm");
    // CSRF protection (webapp/csrf.py) checks every POST for a matching form field -- this is a
    // JS-driven POST with no <form> for CSRFInjectingTemplates to rewrite, so it appends the
    // token itself, same as help_voice.js.
    formData.append("csrf_token", document.documentElement.dataset.csrfToken || "");

    var response = await fetch(turnUrl, { method: "POST", body: formData });
    var data = await response.json();

    if (data.error) {
      setStatus(data.error);
      return;
    }

    transcriptEl.textContent = "You said: " + data.transcript;
    replyEl.textContent = data.reply_text;
    if (data.audio_base64) {
      audioEl.src = "data:audio/mpeg;base64," + data.audio_base64;
      audioEl.play().catch(function () {
        /* Autoplay can be blocked until the user has interacted with the page -- clicking
           "Record" itself counts as that interaction, so this is expected to succeed. */
      });
    }

    if (data.project_id) {
      // The "new" page starts with no project yet -- once the first turn creates one, point
      // every later recording on this same page at that project's own continuation endpoint
      // instead of the "create a new project" one.
      turnUrl = "/orgs/" + orgId + "/intake/" + data.project_id + "/voice/turn";
      continueEl.innerHTML =
        '<a href="/orgs/' + orgId + '/intake/' + data.project_id + '/voice">Reload this conversation</a>';
    }

    if (data.is_finalized) {
      setStatus("Charter confirmed.");
      recordBtn.disabled = true;
      continueEl.innerHTML =
        '<a href="/orgs/' + orgId + '/projects/' + data.project_id + '">View the project &rarr;</a>';
    } else {
      setStatus("Ready.");
    }
  }

  recordBtn.addEventListener("click", function () {
    if (recording) {
      stopRecording();
    } else {
      startRecording().catch(function (err) {
        setStatus("Microphone error: " + err.message);
      });
    }
  });
})();
