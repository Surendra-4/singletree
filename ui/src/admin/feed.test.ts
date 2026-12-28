import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createFeed, type Read } from "./feed";

/** A page that can be hidden and shown. */
function fakePage() {
  let visible = true;
  const listeners = new Set<() => void>();
  return {
    get visibilityState(): DocumentVisibilityState {
      return visible ? "visible" : "hidden";
    },
    addEventListener: (_: string, listener: () => void) => void listeners.add(listener),
    removeEventListener: (_: string, listener: () => void) => void listeners.delete(listener),
    show(next: boolean) {
      visible = next;
      for (const listener of listeners) listener();
    },
    listeners,
  };
}

/** A read that counts, and fails when told to. */
function counter() {
  const state = { reads: 0, failing: false };
  const read: Read<number> = async () => {
    state.reads += 1;
    if (state.failing) throw new Error("no answer");
    return state.reads;
  };
  return { state, read };
}

const later = (ms: number) => vi.advanceTimersByTimeAsync(ms);

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe("a feed", () => {
  it("reads at once, and again a while after each answer", async () => {
    const page = fakePage();
    const { state, read } = counter();
    const feed = createFeed(read, 5000, undefined, () => page);
    feed.start();
    await later(0);
    expect(feed.get()).toMatchObject({ data: 1, error: null });
    await later(4999);
    expect(state.reads).toBe(1);
    await later(1);
    expect(state.reads).toBe(2);
    expect(feed.get().data).toBe(2);
  });

  it("reads nothing while the tab is hidden, and at once when it shows after a while", async () => {
    const page = fakePage();
    const { state, read } = counter();
    const feed = createFeed(read, 5000, undefined, () => page);
    feed.start();
    await later(0);
    page.show(false);
    await later(60_000);
    expect(state.reads).toBe(1);
    page.show(true);
    await later(0);
    expect(state.reads).toBe(2);
  });

  it("waits out the rest of the time when the tab shows again soon", async () => {
    const page = fakePage();
    const { state, read } = counter();
    const feed = createFeed(read, 5000, undefined, () => page);
    feed.start();
    await later(0);
    page.show(false);
    await later(2000);
    page.show(true);
    await later(2999);
    expect(state.reads).toBe(1);
    await later(1);
    expect(state.reads).toBe(2);
  });

  it("begins when a tab that was opened hidden is first shown", async () => {
    const page = fakePage();
    page.show(false);
    const { state, read } = counter();
    createFeed(read, 5000, undefined, () => page).start();
    await later(20_000);
    expect(state.reads).toBe(0);
    page.show(true);
    await later(0);
    expect(state.reads).toBe(1);
  });

  it("keeps the last answer when a read fails, says so, and recovers", async () => {
    const page = fakePage();
    const { state, read } = counter();
    const onError = vi.fn();
    const feed = createFeed(read, 5000, onError, () => page);
    feed.start();
    await later(0);
    const first = feed.get().at;
    state.failing = true;
    await later(5000);
    expect(feed.get()).toMatchObject({ data: 1, at: first });
    expect(feed.get().error).toBeInstanceOf(Error);
    expect(onError).toHaveBeenCalledOnce();
    state.failing = false;
    await later(5000);
    expect(feed.get()).toMatchObject({ data: 3, error: null });
  });

  it("drops the read in flight for one that is asked for now", async () => {
    const page = fakePage();
    let aborted = false;
    const slow: Read<string> = (signal) =>
      new Promise((done) => {
        signal.addEventListener("abort", () => {
          aborted = true;
          done("too late");
        });
      });
    const feed = createFeed(slow, 5000, undefined, () => page);
    feed.start();
    feed.refresh(async () => "asked");
    await later(0);
    expect(aborted).toBe(true);
    expect(feed.get().data).toBe("asked");
  });

  it("stops when it is told to, and reads nothing after", async () => {
    const page = fakePage();
    const { state, read } = counter();
    const feed = createFeed(read, 5000, undefined, () => page);
    const stop = feed.start();
    await later(0);
    stop();
    feed.refresh();
    page.show(true);
    await later(60_000);
    expect(state.reads).toBe(1);
    expect(page.listeners.size).toBe(0);
  });
});
