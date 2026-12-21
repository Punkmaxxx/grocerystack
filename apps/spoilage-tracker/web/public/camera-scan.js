// Shared mobile camera barcode scanner for the /spoilage/ and /inventory/ web apps.
// Classic browser script (UMD-style export for Node unit tests).
// Uses the native BarcodeDetector where supported (Chrome/Edge Android), and
// lazily loads a vendored ZXing-C++ WebAssembly barcode-detector ponyfill
// (/vendor/barcode-detector.js + /vendor/zxing_reader.wasm) for Safari/iOS
// and Firefox. Requires HTTPS (or localhost) for getUserMedia.
// Each accepted scan plays a short single Web Audio ding (+ vibrates when
// supported); the AudioContext is unlocked from the camera-button tap for
// iOS Safari.
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root && typeof root === "object") root.CameraScanner = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function (root) {
  "use strict";

  const DECODER_SCRIPT = "/vendor/barcode-detector.js";
  const DECODER_WASM = "/vendor/zxing_reader.wasm";
  const DETECT_FORMATS = ["upc_a", "upc_e", "ean_13", "ean_8", "code_128", "code_39", "itf"];
  const DECODE_INTERVAL_MS = 120;
  const SAME_CODE_ABSENT_MS = 900;
  const CODE_COOLDOWN_MS = 1500;

  let overlay = null;
  let els = null;
  let stream = null;
  let detector = null;
  let detectorPromise = null;
  let decoderScriptPromise = null;
  let decodeTimer = null;
  let running = false;
  let generation = 0;
  let options = null;
  let resolveClosed = null;
  let torchOn = false;
  let torchSupported = false;
  let videoDevices = [];
  let flipIndex = 0;
  let scanCount = 0;
  let acceptedCode = "";
  let acceptedLastSeen = 0;
  let lastAccepted = new Map();
  let canvas = null;
  let canvasCtx = null;
  let keyHandler = null;
  let audioCtx = null;

  function navOf(env) {
    if (env && env.navigator) return env.navigator;
    if (env && (env.userAgent || env.platform || env.maxTouchPoints)) return env;
    return (root && root.navigator) || {};
  }

  function isMobileDevice(env) {
    const nav = navOf(env);
    const ua = String(nav.userAgent || "");
    const data = nav.userAgentData || {};
    const platform = String(data.platform || nav.platform || "");
    const touch = Number(nav.maxTouchPoints || 0) > 1;
    const android = /Android/i.test(ua) || /Android/i.test(platform);
    const ios = /iPhone|iPad|iPod/i.test(ua) ||
      (touch && (/Macintosh/i.test(ua) || platform === "MacIntel"));
    const mobileUA = /Mobile|Mobi|Windows Phone|IEMobile|Opera Mini|BlackBerry/i.test(ua);
    return Boolean(android || ios || mobileUA || data.mobile === true);
  }

  function isIOS(env) {
    const nav = navOf(env);
    const ua = String(nav.userAgent || "");
    return /iPhone|iPad|iPod/i.test(ua) ||
      (Number(nav.maxTouchPoints || 0) > 1 && /Macintosh/i.test(ua));
  }

  /**
   * Normalize a decoded barcode value for inventory/spoilage lookups.
   * Returns "" for non-retail values (unless digitsOnly:false). EAN-13 values
   * with a leading 0 (the GS1 zero-prefixed form of UPC-A) become 12-digit
   * UPC-A, matching how products are stored in the reference databases.
   */
  function normalizeCode(text, format, opts) {
    const o = opts || {};
    const digitsOnly = o.digitsOnly !== false;
    const stripLeadingZeroEan13 = o.stripLeadingZeroEan13 !== false;
    const raw = String(text == null ? "" : text).trim();
    if (!raw) return "";
    const compact = raw.replace(/\s+/g, "");
    const isDigits = /^\d+$/.test(compact);
    if (digitsOnly && !isDigits) return "";
    if (isDigits && (compact.length < 6 || compact.length > 24)) return "";
    const fmt = String(format || "").toLowerCase().replace(/[^a-z0-9]/g, "");
    if (stripLeadingZeroEan13 && isDigits && compact.length === 13 &&
        compact[0] === "0" && fmt === "ean13") {
      return compact.slice(1);
    }
    return isDigits ? compact : compact;
  }

  function formatError(err, env) {
    const name = (err && err.name) || "";
    const ios = isIOS(env);
    const steps = [];
    if (name === "NotAllowedError" || name === "SecurityError" || name === "PermissionDeniedError") {
      steps.push(ios
        ? "iPhone/iPad: tap the aA or lock icon beside the address bar → Website Settings → Camera → Allow. You can also check Settings → Safari → Camera."
        : "Android: tap the lock/tune icon in the address bar → Permissions → Camera → Allow. In Chrome you can also open Settings → Site settings → Camera.");
      steps.push("If this page is open inside another app (Instagram, Facebook, etc.), open it in Safari or Chrome instead.");
      return {
        title: "Camera permission blocked",
        message: "Camera access was not allowed for this site. Enable camera permission, then tap Try again.",
        steps,
      };
    }
    if (name === "NotFoundError" || name === "DevicesNotFoundError") {
      return {
        title: "No camera found",
        message: "This device does not report an available camera. You can still type the barcode in the scan field.",
        steps: [],
      };
    }
    if (name === "NotReadableError" || name === "TrackStartError" || name === "AbortError") {
      return {
        title: "Camera is busy",
        message: "The camera could not be started — it may be in use by another app or tab. Close other camera apps and tap Try again.",
        steps: [],
      };
    }
    if (name === "OverconstrainedError" || name === "ConstraintNotSatisfiedError") {
      return {
        title: "Camera unavailable",
        message: "This device's camera does not support the requested mode. Tap Try again or use the manual barcode field.",
        steps: [],
      };
    }
    return {
      title: "Could not start camera",
      message: "The camera could not be opened" + (err && err.message ? `: ${err.message}` : ".") +
        " You can still type the barcode manually.",
      steps: [],
    };
  }

  function canUseCamera() {
    return Boolean(root && root.isSecureContext !== false &&
      root.navigator && root.navigator.mediaDevices &&
      typeof root.navigator.mediaDevices.getUserMedia === "function");
  }

  function loadDecoderScript() {
    if (root && root.BarcodeDetectionAPI && typeof root.BarcodeDetectionAPI.BarcodeDetector === "function") {
      return Promise.resolve();
    }
    if (decoderScriptPromise) return decoderScriptPromise;
    decoderScriptPromise = new Promise((resolve, reject) => {
      const doc = root && root.document;
      if (!doc) return reject(new Error("No document available."));
      const script = doc.createElement("script");
      script.src = DECODER_SCRIPT;
      script.async = true;
      script.onload = () => resolve();
      script.onerror = () => {
        decoderScriptPromise = null;
        reject(new Error("Could not load the barcode decoder library. Check your connection and try again."));
      };
      doc.head.appendChild(script);
    });
    return decoderScriptPromise;
  }

  async function buildDetector() {
    if (detector) return detector;
    if (detectorPromise) return detectorPromise;
    detectorPromise = (async () => {
      const native = root && root.BarcodeDetector;
      if (native && typeof native === "function") {
        try {
          let chosen = DETECT_FORMATS;
          if (typeof native.getSupportedFormats === "function") {
            const supported = await native.getSupportedFormats();
            if (Array.isArray(supported) && supported.length) {
              chosen = DETECT_FORMATS.filter((f) => supported.includes(f));
            }
          }
          if (chosen.length) {
            detector = new native({ formats: chosen });
            return detector;
          }
        } catch (_) {
          // fall through to the vendored WebAssembly decoder
        }
      }
      await loadDecoderScript();
      const api = root && root.BarcodeDetectionAPI;
      if (!api || typeof api.BarcodeDetector !== "function") {
        throw new Error("No barcode decoder is available in this browser.");
      }
      if (typeof api.prepareZXingModule === "function") {
        api.prepareZXingModule({
          overrides: {
            locateFile: (path, prefix) => {
              const p = String(path || "");
              if (p.endsWith(".wasm")) return DECODER_WASM;
              return (prefix || "") + p;
            },
          },
        });
      }
      detector = new api.BarcodeDetector({ formats: DETECT_FORMATS });
      return detector;
    })();
    try {
      return await detectorPromise;
    } catch (err) {
      detector = null;
      detectorPromise = null;
      throw err;
    }
  }

  function makeOverlay() {
    const doc = root.document;
    const div = doc.createElement("div");
    div.id = "cameraOverlay";
    div.className = "camera-overlay";
    div.setAttribute("role", "dialog");
    div.setAttribute("aria-modal", "true");
    div.setAttribute("aria-label", "Scan barcode with camera");
    div.innerHTML = `
      <div class="camera-stage">
        <video id="cameraVideo" class="camera-video" playsinline webkit-playsinline muted autoplay disablepictureinpicture></video>
        <div class="camera-topbar">
          <div class="camera-heading">
            <div id="cameraTitle" class="camera-title">Scan barcode</div>
            <div id="cameraHint" class="camera-subtitle"></div>
          </div>
          <button id="cameraCloseTop" class="camera-round-btn" type="button" aria-label="Close camera">✕</button>
        </div>
        <div class="camera-middle">
          <div id="cameraViewfinder" class="camera-viewfinder" aria-hidden="true">
            <i class="camera-corner tl"></i><i class="camera-corner tr"></i>
            <i class="camera-corner bl"></i><i class="camera-corner br"></i>
            <span class="camera-scanline"></span>
          </div>
        </div>
        <div class="camera-bottom">
          <div id="cameraStatus" class="camera-status" aria-live="polite">Starting camera…</div>
          <div id="cameraLast" class="camera-last"></div>
          <div class="camera-controls">
            <button id="cameraTorchBtn" class="camera-pill hidden" type="button" aria-pressed="false">🔆 Light</button>
            <button id="cameraFlipBtn" class="camera-pill hidden" type="button">⇄ Flip camera</button>
            <button id="cameraCancelBtn" class="camera-pill primary" type="button">Done</button>
          </div>
          <div class="camera-privacy">Frames stay on-device; only the scanned barcode is used.</div>
        </div>
        <div id="cameraErrorPanel" class="camera-error-panel hidden">
          <div class="camera-error-card">
            <div class="camera-error-icon" aria-hidden="true">📷</div>
            <h2 id="cameraErrorTitle">Camera access needed</h2>
            <p id="cameraErrorMsg"></p>
            <ul id="cameraErrorSteps" class="camera-error-steps"></ul>
            <div class="camera-error-actions">
              <button id="cameraErrCloseBtn" class="camera-pill" type="button">Close</button>
              <button id="cameraRetryBtn" class="camera-pill primary" type="button">Try again</button>
            </div>
          </div>
        </div>
      </div>`;
    return div;
  }

  function cacheOverlayEls() {
    const q = (id) => overlay.querySelector("#" + id);
    els = {
      video: q("cameraVideo"),
      title: q("cameraTitle"),
      hint: q("cameraHint"),
      closeTop: q("cameraCloseTop"),
      viewfinder: q("cameraViewfinder"),
      status: q("cameraStatus"),
      last: q("cameraLast"),
      torch: q("cameraTorchBtn"),
      flip: q("cameraFlipBtn"),
      cancel: q("cameraCancelBtn"),
      errorPanel: q("cameraErrorPanel"),
      errorTitle: q("cameraErrorTitle"),
      errorMsg: q("cameraErrorMsg"),
      errorSteps: q("cameraErrorSteps"),
      errorClose: q("cameraErrCloseBtn"),
      errorRetry: q("cameraRetryBtn"),
    };
  }

  function setStatus(text, tone) {
    if (!els || !els.status) return;
    els.status.textContent = text;
    els.status.className = "camera-status" + (tone ? " camera-" + tone : "");
  }

  function showError(title, message, steps) {
    if (!overlay || !els) return;
    running = false;
    if (decodeTimer) {
      clearTimeout(decodeTimer);
      decodeTimer = null;
    }
    stopStream();
    if (els.video) {
      try { els.video.pause(); } catch (_) {}
      try { els.video.srcObject = null; } catch (_) {}
    }
    els.errorTitle.textContent = title;
    els.errorMsg.textContent = message;
    els.errorSteps.textContent = "";
    for (const step of steps || []) {
      const li = root.document.createElement("li");
      li.textContent = step;
      els.errorSteps.appendChild(li);
    }
    els.errorPanel.classList.remove("hidden");
    els.errorRetry.classList.toggle("hidden", !canUseCamera());
    setStatus("Camera unavailable", "error");
  }

  function hideError() {
    if (els && els.errorPanel) els.errorPanel.classList.add("hidden");
  }

  function stopStream() {
    if (stream) {
      try {
        for (const track of stream.getTracks()) track.stop();
      } catch (_) {}
      stream = null;
    }
    torchOn = false;
    torchSupported = false;
  }

  async function setupTrackFeatures() {
    if (!stream) return;
    let track = null;
    try { track = stream.getVideoTracks()[0]; } catch (_) {}
    torchSupported = false;
    if (els && els.torch) {
      els.torch.classList.add("hidden");
      els.torch.classList.remove("active");
      els.torch.setAttribute("aria-pressed", "false");
      els.torch.textContent = "🔆 Light";
    }
    if (track && typeof track.getCapabilities === "function") {
      try {
        const caps = track.getCapabilities() || {};
        if (caps.torch) {
          torchSupported = true;
          if (els && els.torch) els.torch.classList.remove("hidden");
        }
      } catch (_) {}
    }
    videoDevices = [];
    if (els && els.flip) els.flip.classList.add("hidden");
    try {
      if (root.navigator && root.navigator.mediaDevices && root.navigator.mediaDevices.enumerateDevices) {
        const devices = await root.navigator.mediaDevices.enumerateDevices();
        videoDevices = (devices || []).filter((d) => d.kind === "videoinput");
        if (videoDevices.length > 1 && els && els.flip) {
          els.flip.classList.remove("hidden");
          const label = track && track.label ? track.label : "";
          const idx = videoDevices.findIndex((d) => d.label && label && d.label === label);
          if (idx >= 0) flipIndex = idx;
        }
      }
    } catch (_) {}
  }

  function friendlyConstraints(deviceId) {
    if (deviceId) {
      return {
        audio: false,
        video: {
          deviceId: { exact: deviceId },
          width: { ideal: 1920 },
          height: { ideal: 1080 },
        },
      };
    }
    return {
      audio: false,
      video: {
        facingMode: { ideal: "environment" },
        width: { ideal: 1920 },
        height: { ideal: 1080 },
      },
    };
  }

  async function requestStream(constraints) {
    const md = root.navigator && root.navigator.mediaDevices;
    try {
      return await md.getUserMedia(constraints);
    } catch (err) {
      if (err && (err.name === "OverconstrainedError" || err.name === "ConstraintNotSatisfiedError" ||
          err.name === "TypeError")) {
        // Retry with the simplest possible camera request (some older mobile
        // browsers reject width/height/facingMode ideals).
        return await md.getUserMedia({ audio: false, video: true });
      }
      throw err;
    }
  }

  async function startCamera(opts) {
    const opt = opts || {};
    const gen = ++generation;
    running = false;
    if (decodeTimer) {
      clearTimeout(decodeTimer);
      decodeTimer = null;
    }
    stopStream();
    acceptedCode = "";
    acceptedLastSeen = 0;
    hideError();
    if (els && els.video) {
      try { els.video.srcObject = null; } catch (_) {}
    }
    setStatus(opt.switching ? "Switching camera…" : "Requesting camera permission…");
    if (!canUseCamera()) {
      showError(
        "Camera not available",
        "Camera scanning needs a secure HTTPS connection and a browser with camera support. Open this site over https:// in Safari or Chrome, or type the barcode manually.",
        [],
      );
      return;
    }
    let nextStream = null;
    try {
      if (opt.deviceId) {
        try {
          nextStream = await requestStream(friendlyConstraints(opt.deviceId));
        } catch (err) {
          // If a remembered/flipped deviceId fails, fall back to the rear camera.
          nextStream = await requestStream(friendlyConstraints(null));
        }
      } else {
        nextStream = await requestStream(friendlyConstraints(null));
      }
    } catch (err) {
      if (gen !== generation) return;
      const info = formatError(err);
      showError(info.title, info.message, info.steps);
      return;
    }
    if (gen !== generation || !overlay) {
      try { for (const t of nextStream.getTracks()) t.stop(); } catch (_) {}
      return;
    }
    stream = nextStream;
    if (!els || !els.video) return;
    // Keep the feed inline on iPhone/iPad Safari and Android WebViews:
    // playsinline/webkit-playsinline must be present before srcObject, and
    // native controls / picture-in-picture must never take over the overlay.
    els.video.setAttribute("playsinline", "");
    els.video.setAttribute("webkit-playsinline", "");
    els.video.setAttribute("x5-playsinline", "");
    els.video.setAttribute("controlslist", "nodownload noplaybackrate noremoteplayback");
    els.video.controls = false;
    try { els.video.disablePictureInPicture = true; } catch (_) {}
    els.video.muted = true;
    els.video.srcObject = stream;
    els.video.addEventListener("loadedmetadata", () => {
      if (overlay && els && els.video) {
        try { els.video.play().catch(() => {}); } catch (_) {}
      }
    }, { once: true });
    try {
      await els.video.play();
    } catch (_) {
      // Autoplay can reject before metadata; the muted/playsinline attributes
      // normally let it start; the decode loop waits for readyState.
    }
    if (gen !== generation) return;
    await setupTrackFeatures();
    if (gen !== generation) return;
    setStatus("Preparing barcode decoder…");
    try {
      await buildDetector();
    } catch (err) {
      if (gen === generation) {
        showError("Barcode decoder unavailable", (err && err.message) || "Could not load the barcode decoder.", []);
      }
      return;
    }
    if (gen !== generation || !overlay) return;
    running = true;
    acceptedCode = "";
    setStatus("Point the camera at the barcode inside the frame", "");
    const loop = () => runDecodeLoop(gen);
    loop();
  }

  function computeRoi(video, viewfinder) {
    const vw = video.videoWidth;
    const vh = video.videoHeight;
    if (!vw || !vh) return null;
    let sx = vw * 0.05;
    let sy = vh * 0.25;
    let sw = vw * 0.9;
    let sh = vh * 0.5;
    try {
      const vr = video.getBoundingClientRect();
      const fr = viewfinder ? viewfinder.getBoundingClientRect() : null;
      if (vr.width > 0 && vr.height > 0 && fr && fr.width > 0 && fr.height > 0) {
        const scale = Math.max(vr.width / vw, vr.height / vh);
        const dispW = vw * scale;
        const dispH = vh * scale;
        const offX = vr.left + (vr.width - dispW) / 2;
        const offY = vr.top + (vr.height - dispH) / 2;
        const padX = fr.width * 0.08;
        const padY = fr.height * 0.16;
        sx = (fr.left - padX - offX) / scale;
        sy = (fr.top - padY - offY) / scale;
        sw = (fr.width + padX * 2) / scale;
        sh = (fr.height + padY * 2) / scale;
      }
    } catch (_) {}
    sx = Math.max(0, Math.min(vw - 2, sx));
    sy = Math.max(0, Math.min(vh - 2, sy));
    sw = Math.min(vw - sx, sw);
    sh = Math.min(vh - sy, sh);
    if (sw < 40 || sh < 20) return null;
    return { sx, sy, sw, sh };
  }

  function runDecodeLoop(gen) {
    if (!running || gen !== generation || !overlay) return;
    const tick = async () => {
      if (!running || gen !== generation || !overlay) return;
      try {
        const doc = root.document;
        const body = doc && doc.body;
        // Pause while an app modal (conflict/product/etc.) sits above the camera.
        const paused = (doc && doc.hidden) || (body && body.classList.contains("modal-open"));
        if (paused || !els || !els.video || !detector) {
          scheduleNext(gen);
          return;
        }
        const video = els.video;
        if (video.readyState < 2 || !video.videoWidth || !video.videoHeight) {
          scheduleNext(gen);
          return;
        }
        const roi = computeRoi(video, els.viewfinder);
        if (!roi) {
          scheduleNext(gen);
          return;
        }
        if (!canvas) {
          canvas = doc.createElement("canvas");
          canvas.className = "camera-decode-canvas";
          canvasCtx = canvas.getContext("2d", { willReadFrequently: true });
        }
        const cw = Math.min(1280, Math.max(320, Math.round(roi.sw)));
        const ch = Math.max(80, Math.round(roi.sh * (cw / roi.sw)));
        if (canvas.width !== cw || canvas.height !== ch) {
          canvas.width = cw;
          canvas.height = ch;
        }
        canvasCtx.drawImage(video, roi.sx, roi.sy, roi.sw, roi.sh, 0, 0, cw, ch);
        const results = await detector.detect(canvas);
        if (!running || gen !== generation || !overlay) return;
        handleDetections(results, gen);
      } catch (_) {
        // Transient decoder/canvas errors should not stop the camera preview;
        // the next tick retries.
      }
      scheduleNext(gen);
    };
    tick();
  }

  function scheduleNext(gen) {
    if (!running || gen !== generation || !overlay) return;
    if (decodeTimer) clearTimeout(decodeTimer);
    decodeTimer = setTimeout(() => {
      decodeTimer = null;
      runDecodeLoop(gen);
    }, DECODE_INTERVAL_MS);
  }

  function handleDetections(results, gen) {
    if (!options) return;
    const now = performance.now();
    let sawAccepted = false;
    if (Array.isArray(results) && results.length) {
      for (const item of results) {
        if (!item) continue;
        const raw = item.rawValue != null ? item.rawValue : (item.text != null ? item.text : "");
        const format = item.format || "";
        const code = normalizeCode(raw, format, options);
        if (!code) continue;
        if (code === acceptedCode) {
          acceptedLastSeen = now;
          sawAccepted = true;
          continue;
        }
        const seen = lastAccepted.get(code) || 0;
        if (seen && now - seen < CODE_COOLDOWN_MS) {
          acceptedCode = code;
          acceptedLastSeen = now;
          sawAccepted = true;
          continue;
        }
        acceptedCode = code;
        acceptedLastSeen = now;
        lastAccepted.set(code, now);
        acceptCode(code, format, gen);
        return;
      }
    }
    // Only allow the same barcode to be scanned again after it has been out
    // of view for SAME_CODE_ABSENT_MS (prevents continuous-mode duplicate
    // increments while a barcode stays in the frame).
    if (!sawAccepted && acceptedCode && now - acceptedLastSeen > SAME_CODE_ABSENT_MS) {
      acceptedCode = "";
    }
  }

  function ensureAudioContext() {
    const Ctx = root && (root.AudioContext || root.webkitAudioContext);
    if (!Ctx) return null;
    if (!audioCtx) {
      try {
        audioCtx = new Ctx();
      } catch (_) {
        audioCtx = null;
        return null;
      }
    }
    try {
      if (audioCtx.state === "suspended" && typeof audioCtx.resume === "function") {
        const p = audioCtx.resume();
        if (p && typeof p.catch === "function") p.catch(() => {});
      }
    } catch (_) {}
    return audioCtx;
  }

  // Short single-tone scanner "ding" (soft sine envelope). One sound per
  // accepted barcode so nothing sounds like a double scan.
  function playBeep() {
    const ctx = audioCtx || ensureAudioContext();
    if (!ctx || typeof ctx.createOscillator !== "function" ||
        typeof ctx.createGain !== "function") return false;
    try {
      if (ctx.state === "suspended" && typeof ctx.resume === "function") {
        const p = ctx.resume();
        if (p && typeof p.catch === "function") p.catch(() => {});
      }
      const base = Number(ctx.currentTime || 0);
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(1760, base);
      gain.gain.setValueAtTime(0.0001, base);
      gain.gain.exponentialRampToValueAtTime(0.12, base + 0.012);
      gain.gain.exponentialRampToValueAtTime(0.0001, base + 0.14);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.onended = () => {
        try { osc.disconnect(); gain.disconnect(); } catch (_) {}
      };
      osc.start(base);
      osc.stop(base + 0.16);
      return true;
    } catch (_) {
      return false;
    }
  }

  function acceptCode(code, format, gen) {
    if (!running || gen !== generation || !options || !els) return;
    scanCount += 1;
    if (els.viewfinder) {
      els.viewfinder.classList.remove("camera-found");
      // restart the flash animation
      void els.viewfinder.offsetWidth;
      els.viewfinder.classList.add("camera-found");
      setTimeout(() => {
        if (els && els.viewfinder) els.viewfinder.classList.remove("camera-found");
      }, 380);
    }
    playBeep();
    try {
      if (root.navigator && typeof root.navigator.vibrate === "function") root.navigator.vibrate(55);
    } catch (_) {}
    if (els.last) {
      els.last.textContent = `Last scan: ${code}` + (scanCount > 1 ? ` · ${scanCount} scanned` : "");
      els.last.classList.remove("hidden");
    }
    const opts = options;
    if (opts.mode === "single") {
      closeInternal("detected");
      try { opts.onDetect?.(code, { format, scanCount }); } catch (_) {}
      return;
    }
    setStatus(`Scanned ${code} — keep scanning or tap Done`, "found");
    try { opts.onDetect?.(code, { format, scanCount }); } catch (err) {
      setStatus("Scan failed: " + ((err && err.message) || "unknown error"), "error");
    }
    acceptedLastSeen = performance.now();
  }

  function closeInternal(reason) {
    if (!overlay) return;
    const opts = options;
    const doc = root && root.document;
    const hadOverlay = overlay;
    running = false;
    generation += 1;
    if (decodeTimer) {
      clearTimeout(decodeTimer);
      decodeTimer = null;
    }
    stopStream();
    if (els && els.video) {
      try { els.video.pause(); } catch (_) {}
      try { els.video.srcObject = null; } catch (_) {}
    }
    try { hadOverlay.remove(); } catch (_) {}
    overlay = null;
    els = null;
    options = null;
    canvas = null;
    canvasCtx = null;
    if (doc && doc.body) {
      try { doc.body.classList.remove("camera-open"); } catch (_) {}
    }
    if (keyHandler) {
      try { doc.removeEventListener("keydown", keyHandler); } catch (_) {}
      keyHandler = null;
    }
    const resolver = resolveClosed;
    resolveClosed = null;
    if (opts && typeof opts.onClose === "function") {
      try { opts.onClose(reason || "cancel"); } catch (_) {}
    }
    if (resolver) {
      try { resolver(reason || "cancel"); } catch (_) {}
    }
  }

  async function open(userOptions) {
    const doc = root && root.document;
    if (!doc) throw new Error("Camera scanner requires a browser document.");
    if (overlay) closeInternal("replaced");
    options = Object.assign({
      title: "Scan barcode",
      hint: "Hold the barcode inside the frame",
      mode: "single",       // "single": one scan closes overlay; "continuous": stays open
      digitsOnly: true,
      stripLeadingZeroEan13: true,
    }, userOptions || {});
    scanCount = 0;
    acceptedCode = "";
    acceptedLastSeen = 0;
    lastAccepted = new Map();
    torchOn = false;
    torchSupported = false;
    flipIndex = 0;
    running = false;
    hideError();

    overlay = makeOverlay();
    doc.body.appendChild(overlay);
    cacheOverlayEls();
    // Unlock Web Audio from the camera-button tap so the scan ding can play
    // later on iOS Safari even after the async camera-permission prompt.
    ensureAudioContext();
    overlay.addEventListener("pointerdown", () => { ensureAudioContext(); }, { passive: true });
    els.title.textContent = options.title || "Scan barcode";
    els.hint.textContent = options.hint || "Hold the barcode inside the frame";
    els.cancel.textContent = options.mode === "single" ? "Cancel" : "Done";
    els.closeTop.addEventListener("click", () => closeInternal("cancel"));
    els.cancel.addEventListener("click", () => closeInternal("cancel"));
    els.errorClose.addEventListener("click", () => closeInternal("cancel"));
    els.errorRetry.addEventListener("click", () => startCamera({}));
    els.torch.addEventListener("click", toggleTorch);
    els.flip.addEventListener("click", flipCamera);
    htmlModalOpen(doc);
    keyHandler = (ev) => {
      if (ev.key === "Escape" && overlay && !doc.body.classList.contains("modal-open")) {
        ev.preventDefault();
        closeInternal("cancel");
      }
    };
    doc.addEventListener("keydown", keyHandler);
    const promise = new Promise((resolve) => { resolveClosed = resolve; });
    setStatus("Starting camera…");
    // Call getUserMedia synchronously from the click gesture (iOS Safari
    // requires a direct user gesture for the first camera prompt).
    startCamera({});
    return promise;
  }

  function htmlModalOpen(doc) {
    try { doc.body.classList.add("camera-open"); } catch (_) {}
  }

  async function toggleTorch() {
    if (!stream || !torchSupported) return;
    const track = stream.getVideoTracks()[0];
    const next = !torchOn;
    try {
      await track.applyConstraints({ advanced: [{ torch: next }] });
      torchOn = next;
      if (els && els.torch) {
        els.torch.classList.toggle("active", torchOn);
        els.torch.setAttribute("aria-pressed", String(torchOn));
        els.torch.textContent = torchOn ? "🔆 Light on" : "🔆 Light";
      }
    } catch (_) {
      torchOn = false;
      setStatus("Flashlight is not supported by this camera.", "error");
    }
  }

  async function flipCamera() {
    if (videoDevices.length < 2) return;
    const nextIndex = (flipIndex + 1) % videoDevices.length;
    flipIndex = nextIndex;
    const device = videoDevices[nextIndex];
    if (!device || !device.deviceId) return;
    await startCamera({ deviceId: device.deviceId, switching: true });
  }

  function close(reason) {
    closeInternal(reason || "cancel");
  }

  function isOpen() {
    return Boolean(overlay);
  }

  function setFeedback(text, isError) {
    if (!overlay || !els) return;
    setStatus(String(text || ""), isError ? "error" : "found");
  }

  return {
    open,
    close,
    isOpen,
    setFeedback,
    playBeep,
    isMobileDevice,
    isIOS,
    normalizeCode,
    formatError,
    canUseCamera,
  };
});
