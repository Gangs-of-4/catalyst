import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { usePolling } from "./use-polling";

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

const wait = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
const tabReturns = () => act(async () => void document.dispatchEvent(new Event("visibilitychange")));

describe("usePolling", () => {
  it("keeps one loop when the tab comes back during a request", async () => {
    const signals: AbortSignal[] = [];
    const slow = (signal: AbortSignal) => {
      signals.push(signal);
      return new Promise((done) => setTimeout(done, 1000));
    };
    function Probe() {
      usePolling(slow, 5000);
      return null;
    }
    render(<Probe />);
    for (let i = 0; i < 4; i++) {
      await wait(500);
      await tabReturns();
    }
    expect(signals).toHaveLength(5); // it still runs at once on every return
    expect(signals.map((s) => s.aborted)).toEqual([true, true, true, true, false]);

    await wait(60_000);
    expect(signals.length - 5).toBe(10); // one every 6 s (1 s to answer, 5 s between), not five
  });
});
