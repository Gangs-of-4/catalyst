/**
 * The browser side of a voice web call: the only file that knows the voice vendor, so it can change
 * behind it (the frontend twin of the backend's VoiceOrchestrator).
 * - `startCall`: Vapi (ADR-0029), through its Web SDK, which loads only when a call starts.
 * - `startOwnCall`: our own voice service (ADR-0040), plain WebRTC with no SDK (issue #85).
 */

export type CallRole = "assistant" | "user";

export type CallEvents = {
  onLive: () => void;
  onEnded: () => void;
  onSpeaking: (who: CallRole) => void;
  onVolume: (level: number) => void;
  onTranscript: (role: CallRole, text: string) => void;
  onError: (message: string) => void;
  /** The caller's microphone carried speech-level sound. For a stack that sends no transcripts. */
  onCallerHeard?: () => void;
};

export type VoiceCall = { stop: () => void };

/** Thrown before a call starts when the browser won't give us the microphone. */
export class MicBlockedError extends Error {
  constructor() {
    super("The microphone is blocked.");
    this.name = "MicBlockedError";
  }
}

/**
 * Ask for the microphone. Call this before the cap check (`POST /api/try/{id}/start`), so a denied
 * microphone never uses up one of the business's daily calls, and the denial gets a clear message
 * instead of a vague SDK error. Throws MicBlockedError.
 */
export async function requestMicrophone() {
  if (!navigator.mediaDevices?.getUserMedia) throw new MicBlockedError();
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    stream.getTracks().forEach((t) => t.stop());
  } catch {
    throw new MicBlockedError();
  }
}

type VapiMessage = { type?: string; transcriptType?: string; transcript?: string; role?: string };

function errorText(e: unknown): string {
  const any = e as { errorMsg?: string; message?: string; error?: { message?: string } } | undefined;
  return String(any?.errorMsg || any?.message || any?.error?.message || "The call couldn't connect.");
}

/** Thrown when a pending start is cancelled (the page closed, or the owner pressed Cancel). */
export class CallCancelled extends Error {
  constructor() {
    super("The call was cancelled.");
    this.name = "CallCancelled";
  }
}

/** What the SDK reports on its "error" event but carries on from, in its own words "non-critical". */
const CALL_GOES_ON = new Set([
  "audio-processing-setup-error",
  "audio-processor-recovery-error",
  "audio-observer-setup-error",
  "video-recording-setup-error",
]);

type VapiClass = typeof import("@vapi-ai/web").default;

/**
 * The Vapi class from the SDK module, whichever shape the bundler gives it. `@vapi-ai/web` is
 * CommonJS (`exports.default = Vapi`), and Vite's production build hands a dynamic import of it
 * back as `{ default: { default: Vapi } }`, so `new mod.default()` failed on the live site with
 * "i is not a constructor". The dev server and the tests give `{ default: Vapi }`.
 */
export function vapiClass(mod: unknown): VapiClass {
  let found: unknown = mod;
  for (let i = 0; i < 3 && typeof found !== "function"; i++) {
    found = (found as { default?: unknown } | undefined)?.default;
  }
  if (typeof found !== "function") throw new Error("The voice library didn't load. Reload the page.");
  return found as VapiClass;
}

let loading: Promise<VapiClass> | null = null;

/**
 * Load the voice library once and check it holds a usable class. The test page calls this before
 * `POST /api/try/{id}/start`, which counts a daily call, so a library that fails to load never
 * uses one up. A failure isn't cached: the next press tries again.
 */
export function loadVoice(): Promise<VapiClass> {
  loading ??= import("@vapi-ai/web")
    .then(vapiClass)
    .catch(async (err: unknown) => {
      loading = null;
      if (err instanceof Error && err.message.startsWith("The voice library")) throw err;
      if (await siteUpdated()) {
        // A tab opened before the last deploy asks for an old file name, which no longer exists.
        window.location.reload();
        throw new Error("This page was updated. Reloading it…");
      }
      throw new Error("The voice library didn't load. Check your internet and try again.");
    });
  return loading;
}

/** True when the live site now serves a different build from the one this tab is running. */
async function siteUpdated(): Promise<boolean> {
  const running = new URL(import.meta.url).pathname.split("/").pop();
  if (!running || !running.endsWith(".js")) return false; // the dev server and the tests
  try {
    const res = await fetch("/", { cache: "no-store" });
    return res.ok && !(await res.text()).includes(running);
  } catch {
    return false;
  }
}

/**
 * Start the web call. Call `requestMicrophone()` and `loadVoice()` first. Aborting `signal` cancels a pending start
 * and hangs up a call that connects afterwards, so closing the page mid-connect never leaves a call
 * running in the background with the microphone on (review on #25).
 */
export async function startCall(
  publicKey: string,
  assistantId: string,
  events: CallEvents,
  signal?: AbortSignal,
): Promise<VoiceCall> {
  const Vapi = await loadVoice(); // already loaded by the page, before the call cap was spent
  if (signal?.aborted) throw new CallCancelled();
  const vapi = new Vapi(publicKey);
  vapi.on("call-start", events.onLive);
  vapi.on("call-end", events.onEnded);
  vapi.on("speech-start", () => events.onSpeaking("assistant"));
  vapi.on("speech-end", () => events.onSpeaking("user"));
  vapi.on("volume-level", (v: number) => events.onVolume(Math.min(1, Math.max(0, v))));
  vapi.on("message", (m: VapiMessage) => {
    if (m?.type === "transcript" && m.transcriptType === "final" && m.transcript) {
      events.onTranscript(m.role === "assistant" ? "assistant" : "user", m.transcript);
    }
  });
  vapi.on("error", (e: unknown) => {
    if (!CALL_GOES_ON.has((e as { type?: string } | undefined)?.type ?? "")) events.onError(errorText(e));
  });
  const stop = () => void vapi.stop();
  signal?.addEventListener("abort", stop, { once: true });
  try {
    await vapi.start(assistantId);
  } catch (err) {
    signal?.removeEventListener("abort", stop);
    throw signal?.aborted ? new CallCancelled() : err;
  }
  if (signal?.aborted) {
    stop(); // connected after the page asked to cancel: hang up at once
    throw new CallCancelled();
  }
  return { stop };
}

// --- Our own voice stack (ADR-0040, contracts.md §6.3) ------------------------------------------

const ICE_WAIT_MS = 2000; // the offer goes out with the candidates gathered by then
const OFFER_TIMEOUT_MS = 15_000;
const DROP_WAIT_MS = 4000; // a "disconnected" connection often recovers; give it this long
const LAST_WORDS_MS = 300; // after the service hangs up, let the goodbye's buffered audio finish
const DROPPED = "The call dropped. Check your internet and call again.";
const NOT_CONNECTED = "The call couldn't connect. Check your internet and try again.";
const SPEAKING_LEVEL = 0.04; // the agent's audio above this counts as it speaking
const QUIET_MS = 600; // …and this long below it hands the turn back to the caller
const HEARD_LEVEL = 0.08; // the caller's microphone above this counts as speech

/** The voice service's address, if it is safe to call from this page: https, or http only on this
 * computer. An http address from an https page would be blocked as mixed content anyway. */
export function safeVoiceUrl(url: string): string | null {
  try {
    const u = new URL(url);
    const local = ["localhost", "127.0.0.1", "[::1]"].includes(u.hostname);
    if (u.protocol !== "https:" && !(u.protocol === "http:" && local)) return null;
    return u.href.replace(/\/+$/, "");
  } catch {
    return null;
  }
}

/** Measures a stream's loudness (0–1) every 100 ms. Returns the function that stops it. */
function meter(stream: MediaStream, onLevel: (level: number) => void): () => void {
  const Ctx =
    window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!Ctx) return () => {};
  const ctx = new Ctx();
  // Safari and iOS start an AudioContext made after an await suspended, and its levels read 0
  // (review on #95): resume it, or the "no sound from your microphone" warning shows wrongly.
  if (ctx.state === "suspended") void ctx.resume().catch(() => {});
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 512;
  ctx.createMediaStreamSource(stream).connect(analyser);
  const buf = new Uint8Array(analyser.fftSize);
  const timer = setInterval(() => {
    analyser.getByteTimeDomainData(buf);
    let sum = 0;
    for (const v of buf) sum += ((v - 128) / 128) ** 2;
    onLevel(Math.min(1, Math.sqrt(sum / buf.length) * 4));
  }, 100);
  return () => {
    clearInterval(timer);
    void ctx.close();
  };
}

function iceGathered(pc: RTCPeerConnection): Promise<void> {
  if (pc.iceGatheringState === "complete") return Promise.resolve();
  return new Promise((done) => {
    const t = setTimeout(done, ICE_WAIT_MS);
    pc.addEventListener("icegatheringstatechange", () => {
      if (pc.iceGatheringState === "complete") {
        clearTimeout(t);
        done();
      }
    });
  });
}

async function refusal(res: Response): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: unknown };
    if (typeof body.detail === "string" && body.detail) return body.detail;
  } catch {
    // not JSON: fall through to the plain sentence
  }
  return "The voice service didn't accept the call. Please try again.";
}

/**
 * Start a web call on our own voice service. `url` and `token` come from `POST /api/try/{id}/start`;
 * the token, not the page, tells the service which business this is. Call `requestMicrophone()`
 * first. Aborting `signal` cancels a pending start and hangs up a call that connects afterwards.
 *
 * The service sends no transcripts yet, so `onTranscript` isn't called. `onCallerHeard` is, once.
 */
export async function startOwnCall(
  url: string,
  token: string,
  events: CallEvents,
  signal?: AbortSignal,
): Promise<VoiceCall> {
  if (signal?.aborted) throw new CallCancelled();
  const service = safeVoiceUrl(url);
  if (!service) throw new Error("This business's voice agent isn't set up correctly. Please tell the business.");
  let mic: MediaStream;
  try {
    mic = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  } catch {
    throw new MicBlockedError();
  }
  // TODO(V5, #84): ICE servers (STUN/TURN) from the voice service, for networks that block direct WebRTC.
  const pc = new RTCPeerConnection();
  const sound = new Audio();
  sound.autoplay = true;
  const stops: (() => void)[] = [];
  let started = false; // startOwnCall returned: from then on, endings go to the events
  let live = false;
  let hungUp = false; // the service closed the call: whatever the connection does next isn't a drop
  let ended = false;
  let endedBy: string | undefined; // why it ended before it started, if not the page cancelling
  let dropTimer: ReturnType<typeof setTimeout> | undefined;

  const close = () => {
    clearTimeout(dropTimer);
    stops.forEach((s) => s());
    pc.close();
    mic.getTracks().forEach((t) => t.stop());
    sound.srcObject = null;
  };
  const end = (problem?: string) => {
    if (ended) return;
    ended = true;
    endedBy = problem;
    signal?.removeEventListener("abort", stop);
    close();
    if (!started) return;
    if (problem) events.onError(problem);
    else events.onEnded();
  };
  const stop = () => end();
  /** The start can't go on: cancelled by the page, or the connection already ended. */
  const gone = () =>
    signal?.aborted ? new CallCancelled() : new Error(endedBy ?? "The call ended before it connected. Please try again.");

  let speaker: CallRole = "user";
  let loudAt = 0;
  pc.addEventListener("track", (e) => {
    const stream = e.streams[0] ?? new MediaStream([e.track]);
    sound.srcObject = stream;
    void sound.play().catch(() => {});
    stops.push(
      meter(stream, (level) => {
        events.onVolume(level);
        const now = Date.now();
        if (level > SPEAKING_LEVEL) {
          loudAt = now;
          if (speaker !== "assistant") events.onSpeaking((speaker = "assistant"));
        } else if (speaker === "assistant" && now - loudAt > QUIET_MS) {
          events.onSpeaking((speaker = "user"));
        }
      }),
    );
  });
  let heard = false;
  stops.push(
    meter(mic, (level) => {
      if (!heard && level > HEARD_LEVEL) {
        heard = true;
        events.onCallerHeard?.();
      }
    }),
  );
  pc.addEventListener("connectionstatechange", () => {
    if (hungUp) return; // the page is already ending
    const state = pc.connectionState;
    if (state === "connected") {
      clearTimeout(dropTimer);
      if (!live) {
        live = true;
        events.onLive();
      }
    } else if (state === "failed") {
      // Not a hang-up: say so, before or after it went live (review on #95).
      end(live ? DROPPED : NOT_CONNECTED);
    } else if (state === "closed") {
      end();
    } else if (state === "disconnected") {
      clearTimeout(dropTimer);
      // A lost connection stops here first: "failed" comes later. A real hang-up closes the data
      // channel (below), so what is left when the time runs out is a drop.
      dropTimer = setTimeout(() => end(live ? DROPPED : NOT_CONNECTED), DROP_WAIT_MS);
    }
  });
  signal?.addEventListener("abort", stop, { once: true });

  try {
    pc.addTransceiver(mic.getAudioTracks()[0]!, { direction: "sendrecv" });
    // The service closes this channel when it hangs up, at once. The connection's own state can't
    // tell a hang-up from a drop, and takes seconds to change.
    pc.createDataChannel("events").addEventListener("close", () => {
      hungUp = true;
      clearTimeout(dropTimer);
      dropTimer = setTimeout(() => end(live ? undefined : NOT_CONNECTED), LAST_WORDS_MS);
    });
    await pc.setLocalDescription(await pc.createOffer());
    await iceGathered(pc);
    if (ended) throw gone();
    const timeout = new AbortController();
    const timer = setTimeout(() => timeout.abort(), OFFER_TIMEOUT_MS);
    const cancel = () => timeout.abort();
    signal?.addEventListener("abort", cancel, { once: true });
    let res: Response;
    try {
      res = await fetch(`${service}/offer`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token, sdp: pc.localDescription?.sdp, type: "offer" }),
        signal: timeout.signal,
      });
    } catch {
      if (signal?.aborted) throw new CallCancelled();
      throw new Error("The voice service didn't answer. Check your internet and try again.");
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener("abort", cancel);
    }
    if (!res.ok) throw new Error(await refusal(res));
    const answer = (await res.json()) as RTCSessionDescriptionInit;
    if (ended) throw gone();
    await pc.setRemoteDescription({ type: "answer", sdp: answer.sdp });
  } catch (err) {
    const was = ended;
    end();
    throw signal?.aborted ? new CallCancelled() : was ? gone() : err;
  }
  if (ended) throw gone(); // cancelled, or the connection failed, while the answer was applied
  started = true;
  return { stop };
}
