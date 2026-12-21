import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

await import("../public/camera-scan.js");
const CS = globalThis.CameraScanner;

test("mobile device detection shows camera button only for phones/tablets", () => {
  const iphone = { userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1", maxTouchPoints: 5 };
  const android = { userAgent: "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36", userAgentData: { platform: "Android", mobile: true }, maxTouchPoints: 5 };
  const ipadDesktopUA = { userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15", maxTouchPoints: 5 };
  const firefoxAndroid = { userAgent: "Mozilla/5.0 (Android 14; Mobile; rv:131.0) Gecko/131.0 Firefox/131.0", maxTouchPoints: 5 };
  const linuxDesktop = { userAgent: "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36", platform: "Linux x86_64", maxTouchPoints: 0 };
  const macDesktop = { userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36", platform: "MacIntel", maxTouchPoints: 0 };
  const windowsTouchLaptop = { userAgent: "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36", platform: "Win32", maxTouchPoints: 10 };
  assert.equal(CS.isMobileDevice(iphone), true);
  assert.equal(CS.isMobileDevice(android), true);
  assert.equal(CS.isMobileDevice(ipadDesktopUA), true);
  assert.equal(CS.isMobileDevice(firefoxAndroid), true);
  assert.equal(CS.isMobileDevice(linuxDesktop), false);
  assert.equal(CS.isMobileDevice(macDesktop), false);
  assert.equal(CS.isMobileDevice(windowsTouchLaptop), false);
  assert.equal(CS.isMobileDevice({}), false);
  assert.equal(CS.isIOS(iphone), true);
  assert.equal(CS.isIOS(android), false);
});

test("camera code normalization strips GS1 zero-prefixed EAN-13 to UPC-A", () => {
  assert.equal(CS.normalizeCode("0036000291452", "ean_13"), "036000291452");
  assert.equal(CS.normalizeCode("0036000291452", "EAN-13"), "036000291452");
  assert.equal(CS.normalizeCode("0036000291452", "upc_a"), "0036000291452");
  assert.equal(CS.normalizeCode("1728300017790", "ean_13"), "1728300017790");
  assert.equal(CS.normalizeCode("036000291452", "upc_a"), "036000291452");
  assert.equal(CS.normalizeCode(" 036000 291452 ", "code_128"), "036000291452");
  assert.equal(CS.normalizeCode("12345", "ean_13"), "");
  assert.equal(CS.normalizeCode("not-a-barcode", "code_128"), "");
  assert.equal(CS.normalizeCode("ABC-123456", "code_128", { digitsOnly: false }), "ABC-123456");
  assert.equal(CS.normalizeCode("", "ean_13"), "");
});

test("camera scan ding uses a single Web Audio beep (unlocks AudioContext)", () => {
  const savedAudio = globalThis.AudioContext;
  const savedWebkit = globalThis.webkitAudioContext;
  delete globalThis.AudioContext;
  delete globalThis.webkitAudioContext;
  try {
    assert.equal(CS.playBeep(), false); // gracefully no-op without Web Audio
    const oscillators = [];
    let resumeCalls = 0;
    let started = 0;
    class FakeParam {
      constructor() { this.values = []; }
      setValueAtTime(v, t) { this.values.push(v); }
      exponentialRampToValueAtTime(v, t) { this.values.push(v); }
    }
    class FakeOsc {
      constructor() { this.frequency = new FakeParam(); this.type = ""; }
      connect() {}
      disconnect() {}
      start(t) { started += 1; }
      stop(t) {}
    }
    class FakeGain {
      constructor() { this.gain = new FakeParam(); }
      connect() {}
      disconnect() {}
    }
    class FakeCtx {
      constructor() { this.state = "suspended"; this.currentTime = 2.5; this.destination = {}; }
      resume() { resumeCalls += 1; this.state = "running"; return Promise.resolve(); }
      createOscillator() { const osc = new FakeOsc(); oscillators.push(osc); return osc; }
      createGain() { return new FakeGain(); }
    }
    globalThis.AudioContext = FakeCtx;
    try {
      assert.equal(CS.playBeep(), true);
      assert.equal(started, 1);
      assert.deepEqual(oscillators.map((o) => o.frequency.values[0]), [1760]);
      assert.equal(oscillators[0].type, "sine");
      assert.ok(resumeCalls >= 1);
    } finally {
      if (savedAudio === undefined) delete globalThis.AudioContext;
      else globalThis.AudioContext = savedAudio;
      if (savedWebkit === undefined) delete globalThis.webkitAudioContext;
      else globalThis.webkitAudioContext = savedWebkit;
    }
  } finally {
    if (savedAudio === undefined) delete globalThis.AudioContext;
    else globalThis.AudioContext = savedAudio;
    if (savedWebkit === undefined) delete globalThis.webkitAudioContext;
    else globalThis.webkitAudioContext = savedWebkit;
  }
});

test("camera error text gives iOS/Android permission recovery advice", () => {
  const iphone = { userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) Mobile/15E148 Safari/604.1", maxTouchPoints: 5 };
  const android = { userAgent: "Mozilla/5.0 (Linux; Android 15; Pixel 9) Chrome/131.0 Mobile Safari/537.36", userAgentData: { platform: "Android", mobile: true }, maxTouchPoints: 5 };
  const deniedIos = CS.formatError({ name: "NotAllowedError" }, iphone);
  assert.match(deniedIos.title, /permission/i);
  assert.ok(deniedIos.steps.some((s) => /iPhone\/iPad/.test(s)));
  assert.ok(deniedIos.steps.some((s) => /Safari or Chrome/.test(s)));
  const deniedAndroid = CS.formatError({ name: "NotAllowedError" }, android);
  assert.ok(deniedAndroid.steps.some((s) => /Android/.test(s)));
  const busy = CS.formatError({ name: "NotReadableError" });
  assert.match(busy.message, /in use|busy/i);
  const missing = CS.formatError({ name: "NotFoundError" });
  assert.match(missing.title, /no camera/i);
});

test("camera overlay API exists and canUseCamera is false without mediaDevices", () => {
  assert.equal(typeof CS.open, "function");
  assert.equal(typeof CS.close, "function");
  assert.equal(typeof CS.setFeedback, "function");
  assert.equal(typeof CS.playBeep, "function");
  assert.equal(CS.isOpen(), false);
  assert.equal(CS.canUseCamera(), false);
});

test("camera video stays inline below overlay controls on mobile browsers", () => {
  const base = fileURLToPath(new URL("../public/", import.meta.url));
  const js = readFileSync(base + "camera-scan.js", "utf8");
  const css = readFileSync(base + "camera-scan.css", "utf8");
  assert.match(js, /<video[^>]*playsinline[^>]*webkit-playsinline[^>]*muted/);
  assert.match(js, /disablePictureInPicture = true/);
  // The video layer must not be promoted above the sibling controls.
  const videoRule = css.match(/\.camera-video\s*\{[^}]*\}/)?.[0] || "";
  assert.match(videoRule, /z-index:\s*0\s*;/);
  assert.doesNotMatch(videoRule, /translateZ\(/);
  assert.match(css, /\.camera-stage\s*\{[^}]*isolation:\s*isolate/);
  assert.match(css, /\.camera-overlay\s*\{[^}]*height:\s*100dvh/);
  assert.match(css, /\.camera-topbar\s*\{[^}]*z-index:\s*3/);
  assert.match(css, /\.camera-bottom\s*\{[^}]*z-index:\s*3/);
});
