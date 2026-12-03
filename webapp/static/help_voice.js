/*
 * Turn-based voice front-end for the Help bot (Phase 42, revised 2026-09-04). The one deliberate
 * exception to this app's otherwise strict zero-client-JS convention -- a browser mic and audio
 * playback cannot be done any other way -- but a small, ordinary amount of it: MediaRecorder to
 * capture one Blob, a single fetch() POST, an <audio> element to play the reply. No AudioWorklet,
 * no WebSocket, no manual PCM encoding -- replaced an earlier realtime design that needed all of
 * that; this is deliberately simpler.
 */
(function () {
  "use strict";

  var recordBtn = document.getElementById("voice-record");
  var statusEl = document.getElementById("voice-status");
  var transcriptEl = document.getElementById("voice-transcript");
  var replyEl = document.getElementById("voice-reply");
  var audioEl = document.getElementById("voice-audio");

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
    // CSRF protection (webapp/csrf.py) checks every POST for a matching form field -- this is
    // the one JS-driven POST in the app, so it needs to append the token itself rather than
    // relying on CSRFInjectingTemplates' automatic <form> rewriting (there's no <form> here).
    formData.append("csrf_token", document.documentElement.dataset.csrfToken || "");

    var response = await fetch("/help/voice/turn", { method: "POST", body: formData });
    var data = await response.json();

    if (data.error) {
      setStatus(data.error);
      return;
    }

    transcriptEl.textContent = "You asked: " + data.transcript;
    replyEl.textContent = data.reply_text;
    audioEl.src = "data:audio/mpeg;base64," + data.audio_base64;
    audioEl.play().catch(function () {
      /* Autoplay can be blocked until the user has interacted with the page -- clicking
         "Record" itself counts as that interaction, so this is expected to succeed. */
    });
    setStatus("Ready.");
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
