import { describe, expect, it } from "vitest";
import { createLoader, type Resource } from "./loader";

/** A resource whose loads are settled by the test, one entry in `loads` per load started. */
function scripted<T>(key: string) {
  const loads: { signal: AbortSignal; resolve: (data: T) => void; reject: (why: Error) => void }[] =
    [];
  const resource: Resource<T> = {
    key,
    load: (signal) =>
      new Promise<T>((resolve, reject) => {
        loads.push({ signal, resolve, reject });
        signal.addEventListener("abort", () => reject(signal.reason));
      }),
  };
  return { resource, loads };
}

const settled = () => new Promise<void>((done) => setTimeout(done, 0));

describe("a shared load", () => {
  it("is made once however many ask, and tells each of them", async () => {
    const loader = createLoader();
    const { resource, loads } = scripted<string>("a");
    const told: string[] = [];
    loader.watch(resource, () => void told.push("first"));
    loader.watch({ ...resource }, () => void told.push("second"));
    expect(loader.read(resource)).toEqual({ state: "loading" });

    loads[0]?.resolve("done");
    await settled();
    expect(loads).toHaveLength(1);
    expect(loader.read(resource)).toEqual({ state: "ready", data: "done" });
    expect(told).toEqual(["first", "second"]);
  });

  it("keeps its result for the next one who asks", async () => {
    const loader = createLoader();
    const { resource, loads } = scripted<string>("a");
    const release = loader.watch(resource, () => undefined);
    loads[0]?.resolve("done");
    await settled();
    release();

    loader.watch(resource, () => undefined);
    expect(loader.read(resource)).toEqual({ state: "ready", data: "done" });
    expect(loads).toHaveLength(1);
  });

  it("is stopped when the last one asking goes away, and not before", async () => {
    const loader = createLoader();
    const { resource, loads } = scripted<string>("a");
    const first = loader.watch(resource, () => undefined);
    const second = loader.watch(resource, () => undefined);
    first();
    first();
    expect(loads[0]?.signal.aborted).toBe(false);
    second();
    expect(loads[0]?.signal.aborted).toBe(true);
    await settled();
    expect(loader.read(resource)).toEqual({ state: "loading" });

    loader.watch(resource, () => undefined);
    expect(loads).toHaveLength(2);
  });

  it("says what went wrong, and is tried again by the next one who asks", async () => {
    const loader = createLoader();
    const { resource, loads } = scripted<string>("a");
    const release = loader.watch(resource, () => undefined);
    loads[0]?.reject(new Error("The server answered 500."));
    await settled();
    expect(loader.read(resource)).toEqual({ state: "error", message: "The server answered 500." });

    release();
    loader.watch(resource, () => undefined);
    expect(loader.read(resource)).toEqual({ state: "loading" });
    expect(loads).toHaveLength(2);
  });

  it("is tried again on request for those who are still watching", async () => {
    const loader = createLoader();
    const { resource, loads } = scripted<string>("a");
    const states: string[] = [];
    loader.watch(resource, () => void states.push(loader.read(resource).state));
    loader.retry(resource);
    expect(loads).toHaveLength(1);

    loads[0]?.reject(new Error("no"));
    await settled();
    loader.retry(resource);
    loads[1]?.resolve("done");
    await settled();
    expect(states).toEqual(["error", "loading", "ready"]);
  });

  it("forgets the oldest results that nobody shows once it holds many", async () => {
    const loader = createLoader();
    const all = Array.from({ length: 150 }, (_unused, at) => scripted<number>(`k${at}`));
    const releases = all.map(({ resource, loads }, at) => {
      const release = loader.watch(resource, () => undefined);
      loads[0]?.resolve(at);
      return release;
    });
    await settled();
    for (const release of releases) release();
    const [oldest] = all;
    const newest = all.at(-1);
    if (!oldest || !newest) throw new Error("nothing was loaded");
    expect(loader.read(newest.resource)).toEqual({ state: "ready", data: 149 });
    expect(loader.read(oldest.resource)).toEqual({ state: "loading" });
  });

  it("stops everything and starts afresh when cleared", async () => {
    const loader = createLoader();
    const kept = scripted<string>("kept");
    const running = scripted<string>("running");
    loader.watch(kept.resource, () => undefined);
    kept.loads[0]?.resolve("done");
    await settled();
    loader.watch(running.resource, () => undefined);

    loader.clear();
    expect(running.loads[0]?.signal.aborted).toBe(true);
    expect(loader.read(kept.resource)).toEqual({ state: "loading" });
  });
});

describe("a load that uses another", () => {
  const pair = () => {
    const part = scripted<number>("part");
    const whole = (key: string): Resource<number> => ({
      key,
      load: async (_signal, use) => (await use(part.resource)) + 1,
    });
    return { part, whole };
  };

  it("shares it with every other load that does", async () => {
    const loader = createLoader();
    const { part, whole } = pair();
    loader.watch(whole("one"), () => undefined);
    loader.watch(whole("two"), () => undefined);
    part.loads[0]?.resolve(1);
    await settled();
    expect(part.loads).toHaveLength(1);
    expect(loader.read(whole("one"))).toEqual({ state: "ready", data: 2 });
    expect(loader.read(whole("two"))).toEqual({ state: "ready", data: 2 });
  });

  it("stops it too when it is stopped, unless someone else still waits for it", async () => {
    const loader = createLoader();
    const { part, whole } = pair();
    const one = loader.watch(whole("one"), () => undefined);
    const two = loader.watch(whole("two"), () => undefined);
    one();
    expect(part.loads[0]?.signal.aborted).toBe(false);
    two();
    expect(part.loads[0]?.signal.aborted).toBe(true);
  });

  it("fails with it, and tries it again when asked again", async () => {
    const loader = createLoader();
    const { part, whole } = pair();
    loader.watch(whole("one"), () => undefined);
    part.loads[0]?.reject(new Error("no"));
    await settled();
    expect(loader.read(whole("one"))).toEqual({ state: "error", message: "no" });

    loader.retry(whole("one"));
    part.loads[1]?.resolve(4);
    await settled();
    expect(loader.read(whole("one"))).toEqual({ state: "ready", data: 5 });
  });
});
