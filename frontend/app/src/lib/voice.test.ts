import { describe, expect, it, vi } from "vitest";

import { type CallEvents, startCall, vapiClass } from "./voice";

const sdk = vi.hoisted(() => ({ on: {} as Record<string, (e: unknown) => void> }));
vi.mock("@vapi-ai/web", () => ({
  default: class {
    on(name: string, listener: (e: unknown) => void) {
      sdk.on[name] = listener;
    }
    async start() {}
    async stop() {}
  },
}));

class FakeVapi {}

describe("vapiClass", () => {
  it("takes the class from an ES module default", () => {
    expect(vapiClass({ default: FakeVapi })).toBe(FakeVapi);
  });

  it("takes it from a CommonJS default wrapped once more (the production build)", () => {
    expect(vapiClass({ default: { default: FakeVapi, __esModule: true } })).toBe(FakeVapi);
  });

  it("says so in plain words when there is no class", () => {
    expect(() => vapiClass({ default: {} })).toThrow("The voice library didn't load");
  });
});

describe("startCall", () => {
  it("passes on an error that ends the call, not one the SDK carries on from", async () => {
    const onError = vi.fn();
    await startCall("pk", "asst", { onLive: vi.fn(), onEnded: vi.fn(), onSpeaking: vi.fn(), onVolume: vi.fn(), onTranscript: vi.fn(), onError } as CallEvents);
    sdk.on.error!({ type: "audio-processing-setup-error", error: { message: "KrispInitError: Canceled" } });
    sdk.on.error!({ type: "audio-observer-setup-error", error: { message: "no observer" } });
    expect(onError).not.toHaveBeenCalled();
    sdk.on.error!({ type: "daily-error", error: { message: "Meeting has ended" } });
    expect(onError).toHaveBeenCalledWith("Meeting has ended");
  });
});
