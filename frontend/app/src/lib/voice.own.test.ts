// startOwnCall: the browser side of a call on our own voice service (ADR-0040, issue #85).
// jsdom has no WebRTC, so the peer connection, the microphone and the audio element are fakes.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CallCancelled, type CallEvents, MicBlockedError, safeVoiceUrl, startOwnCall } from "./voice";

class FakePeer extends EventTarget {
  static last: FakePeer;
  connectionState = "new";
  iceGatheringState = "complete";
  localDescription: { type: string; sdp: string } | null = null;
  remote: RTCSessionDescriptionInit | null = null;
  closed = false;
  channel = new EventTarget();
  constructor() {
    super();
    FakePeer.last = this;
  }
  addTransceiver() {}
  createDataChannel() {
    return this.channel;
  }
  async createOffer() {
    return { type: "offer", sdp: "v=0 offer" };
  }
  async setLocalDescription(d: { type: string; sdp: string }) {
    this.localDescription = d;
  }
  async setRemoteDescription(d: RTCSessionDescriptionInit) {
    this.remote = d;
  }
  close() {
    this.closed = true;
  }
  become(state: string) {
    this.connectionState = state;
    this.dispatchEvent(new Event("connectionstatechange"));
  }
}

const track = { stop: vi.fn() };
const mic = { getTracks: () => [track], getAudioTracks: () => [track] };

function events(): CallEvents & Record<string, ReturnType<typeof vi.fn>> {
  return {
    onLive: vi.fn(),
    onEnded: vi.fn(),
    onSpeaking: vi.fn(),
    onVolume: vi.fn(),
    onTranscript: vi.fn(),
    onError: vi.fn(),
    onCallerHeard: vi.fn(),
  };
}

const answer = () =>
  new Response(JSON.stringify({ type: "answer", sdp: "v=0 answer" }), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  track.stop.mockReset();
  vi.stubGlobal("RTCPeerConnection", FakePeer);
  vi.stubGlobal("navigator", { mediaDevices: { getUserMedia: vi.fn(async () => mic) } });
  vi.stubGlobal(
    "Audio",
    class {
      autoplay = false;
      srcObject: unknown = null;
      play() {
        return Promise.resolve();
      }
    },
  );
  fetchMock = vi.fn(async () => answer());
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("startOwnCall", () => {
  it("sends the token with the offer and applies the service's answer", async () => {
    const ev = events();
    await startOwnCall("https://voice.example.test/", "tok.sig", ev);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("https://voice.example.test/offer");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({ token: "tok.sig", sdp: "v=0 offer", type: "offer" });
    expect(FakePeer.last.remote).toEqual({ type: "answer", sdp: "v=0 answer" });
  });

  it("goes live once connected and ends once, whoever hangs up", async () => {
    const ev = events();
    const call = await startOwnCall("https://voice.example.test", "t", ev);
    FakePeer.last.become("connected");
    FakePeer.last.become("connected");
    expect(ev.onLive).toHaveBeenCalledTimes(1);
    call.stop();
    FakePeer.last.become("closed");
    expect(ev.onEnded).toHaveBeenCalledTimes(1);
    expect(FakePeer.last.closed).toBe(true);
    expect(track.stop).toHaveBeenCalled(); // the microphone is released
  });

  it("ends when the service closes the call", async () => {
    const ev = events();
    await startOwnCall("https://voice.example.test", "t", ev);
    FakePeer.last.become("connected");
    FakePeer.last.become("closed");
    expect(ev.onEnded).toHaveBeenCalledTimes(1);
    expect(ev.onError).not.toHaveBeenCalled();
  });

  it("reports a connection that fails before it went live", async () => {
    const ev = events();
    await startOwnCall("https://voice.example.test", "t", ev);
    FakePeer.last.become("failed");
    expect(ev.onError).toHaveBeenCalledWith(expect.stringMatching(/couldn't connect/));
    expect(ev.onEnded).not.toHaveBeenCalled();
  });

  it("says the call dropped when a live connection fails, instead of a quiet hang-up", async () => {
    const ev = events();
    await startOwnCall("https://voice.example.test", "t", ev);
    FakePeer.last.become("connected");
    FakePeer.last.become("failed");
    expect(ev.onError).toHaveBeenCalledWith(expect.stringMatching(/dropped/));
    expect(ev.onEnded).not.toHaveBeenCalled();
    expect(track.stop).toHaveBeenCalled();
  });

  it("says the call dropped when a live connection stays disconnected", async () => {
    // What a browser does when the internet goes: "disconnected", and "failed" only much later.
    const ev = events();
    await startOwnCall("https://voice.example.test", "t", ev);
    FakePeer.last.become("connected");
    vi.useFakeTimers();
    FakePeer.last.become("disconnected");
    vi.advanceTimersByTime(3900);
    expect(ev.onError).not.toHaveBeenCalled();
    vi.advanceTimersByTime(200);
    expect(ev.onError).toHaveBeenCalledWith(expect.stringMatching(/dropped/));
    expect(ev.onEnded).not.toHaveBeenCalled();
    expect(track.stop).toHaveBeenCalled();
  });

  it("carries on when a disconnected connection comes back", async () => {
    const ev = events();
    await startOwnCall("https://voice.example.test", "t", ev);
    FakePeer.last.become("connected");
    vi.useFakeTimers();
    FakePeer.last.become("disconnected");
    vi.advanceTimersByTime(2000);
    FakePeer.last.become("connected");
    vi.advanceTimersByTime(10_000);
    expect(ev.onError).not.toHaveBeenCalled();
    expect(ev.onEnded).not.toHaveBeenCalled();
  });

  it.each(["disconnected", "failed", "connected"])("still ends quietly if the state turns %s right after a hang-up", async (state) => {
    const ev = events();
    await startOwnCall("https://voice.example.test", "t", ev);
    FakePeer.last.become("connected");
    vi.useFakeTimers();
    FakePeer.last.channel.dispatchEvent(new Event("close"));
    vi.advanceTimersByTime(100);
    FakePeer.last.become(state);
    vi.advanceTimersByTime(300);
    expect(ev.onEnded).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(10_000);
    expect(ev.onEnded).toHaveBeenCalledTimes(1);
    expect(ev.onError).not.toHaveBeenCalled();
  });

  it("ends quietly when the service hangs up, even if the connection then goes away", async () => {
    const ev = events();
    await startOwnCall("https://voice.example.test", "t", ev);
    FakePeer.last.become("connected");
    vi.useFakeTimers();
    FakePeer.last.channel.dispatchEvent(new Event("close"));
    vi.advanceTimersByTime(400);
    FakePeer.last.become("disconnected");
    vi.advanceTimersByTime(10_000);
    expect(ev.onEnded).toHaveBeenCalledTimes(1);
    expect(ev.onError).not.toHaveBeenCalled();
  });

  it("shows the service's own sentence when it refuses the call, and releases the microphone", async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: "All lines are busy. Please try again in a minute." }), {
        status: 503,
        headers: { "Content-Type": "application/json" },
      }),
    );
    await expect(startOwnCall("https://voice.example.test", "t", events())).rejects.toThrow("All lines are busy");
    expect(FakePeer.last.closed).toBe(true);
    expect(track.stop).toHaveBeenCalled();
  });

  it("says the service didn't answer when the request fails", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await expect(startOwnCall("https://voice.example.test", "t", events())).rejects.toThrow("didn't answer");
  });

  it("throws MicBlockedError when the microphone is refused", async () => {
    vi.stubGlobal("navigator", {
      mediaDevices: {
        getUserMedia: vi.fn(async () => {
          throw new Error("denied");
        }),
      },
    });
    await expect(startOwnCall("https://voice.example.test", "t", events())).rejects.toBeInstanceOf(MicBlockedError);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("cancels a start the page gave up on, and hangs up nothing it didn't start", async () => {
    const ctrl = new AbortController();
    fetchMock.mockImplementationOnce(async () => {
      ctrl.abort();
      throw new DOMException("aborted", "AbortError");
    });
    const ev = events();
    await expect(startOwnCall("https://voice.example.test", "t", ev, ctrl.signal)).rejects.toBeInstanceOf(
      CallCancelled,
    );
    expect(FakePeer.last.closed).toBe(true);
    expect(ev.onEnded).not.toHaveBeenCalled();
  });

  it("only calls a voice service over https, or http on this computer", async () => {
    expect(safeVoiceUrl("https://voice.example.test/")).toBe("https://voice.example.test");
    expect(safeVoiceUrl("http://localhost:7861")).toBe("http://localhost:7861");
    expect(safeVoiceUrl("http://127.0.0.1:7861/")).toBe("http://127.0.0.1:7861");
    expect(safeVoiceUrl("http://voice.example.test")).toBeNull();
    expect(safeVoiceUrl("javascript:alert(1)")).toBeNull();
    expect(safeVoiceUrl("not a url")).toBeNull();
    await expect(startOwnCall("http://voice.example.test", "t", events())).rejects.toThrow("isn't set up");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("resumes a suspended audio context, as Safari starts it", async () => {
    const resume = vi.fn(async () => {});
    vi.stubGlobal(
      "AudioContext",
      class {
        state = "suspended";
        resume = resume;
        createAnalyser() {
          return { fftSize: 0, getByteTimeDomainData() {} };
        }
        createMediaStreamSource() {
          return { connect() {} };
        }
        close() {
          return Promise.resolve();
        }
      },
    );
    const call = await startOwnCall("https://voice.example.test", "t", events());
    expect(resume).toHaveBeenCalled();
    call.stop();
  });

  it("never starts when already cancelled", async () => {
    const ctrl = new AbortController();
    ctrl.abort();
    await expect(startOwnCall("https://voice.example.test", "t", events(), ctrl.signal)).rejects.toBeInstanceOf(
      CallCancelled,
    );
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
