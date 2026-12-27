/** Shutdown of src/server.js: requests first, then the models, within Docker's 10 seconds. */
import { afterEach, beforeEach, describe, it, mock } from "node:test";
import assert from "node:assert/strict";

const mockModule = (file, namedExports) =>
  mock.module(import.meta.resolve(`../src/${file}`), { namedExports });

let events, answer, started, unload;

await mockModule("models.js", {
  initModels: async () => {},
  shutdownModels: () => { events.push("unload"); return unload; },
  getModelStatus: () => ({ models: {} }),
});
await mockModule("ingest.js", { ingestFromJsonl: async () => {}, deleteDocument: async () => {} });
await mockModule("query.js", {
  retrieveChunks: () => { started.resolve(); return answer.promise; },
  queryRag: async () => {}, generateFromContext: async () => {}, streamFromContext: async () => {},
});
await mockModule("generate-json.js", {
  generateJson: async () => {}, LlmDisabledError: class extends Error {}, JsonGenerationError: class extends Error {},
});
await mockModule("completion.js", { ModelStalledError: class extends Error {} });

const realSetTimeout = setTimeout;
const settle = () => new Promise((resolve) => realSetTimeout(resolve, 20));
let runs = 0;

describe("SIGTERM", () => {
  let server, base, exited;

  beforeEach(async () => {
    events = [];
    answer = Promise.withResolvers();
    started = Promise.withResolvers();
    exited = Promise.withResolvers();
    unload = Promise.resolve();
    mock.method(process, "exit", () => { events.push("exit"); exited.resolve(); });
    process.env.QVAC_PORT = "0";
    ({ server } = await import(`../src/server.js?run=${runs++}`));
    if (!server.listening) await new Promise((resolve) => server.once("listening", resolve));
    base = `http://localhost:${server.address().port}`;
  });

  // Waits for the server to close, so that a late exit does not count in the next test.
  afterEach(async () => {
    mock.timers.reset();
    process.removeAllListeners("SIGTERM");
    const closed = new Promise((resolve) => server.close(resolve));
    server.closeAllConnections();
    await closed;
    process.exit.mock.restore();
  });

  const retrieve = () => fetch(`${base}/retrieve`, { method: "POST", body: '{"workspace":"c1"}' });

  it("refuses new requests and finishes the running one before it unloads the models", async () => {
    const running = retrieve().then((res) => res.json());
    await started.promise;
    process.emit("SIGTERM");
    await settle();
    assert.deepEqual(events, []);
    await assert.rejects(retrieve());

    answer.resolve({ chunks: [] });
    assert.deepEqual(await running, { chunks: [] });
    const answered = Date.now();
    await exited.promise;
    assert.deepEqual(events, ["unload", "exit"]);
    assert.ok(Date.now() - answered < 1_000, "waited for an idle connection");
  });

  it("does not wait for a long request beyond 5 seconds", async () => {
    retrieve().catch(() => {});
    await started.promise;
    mock.timers.enable({ apis: ["setTimeout"] });
    process.emit("SIGTERM");
    mock.timers.tick(4_999);
    await settle();
    assert.deepEqual(events, []);
    mock.timers.tick(1);
    await settle();
    assert.deepEqual(events, ["unload", "exit"]);
  });

  it("exits before Docker kills it when the models do not unload", async () => {
    unload = new Promise(() => {});
    mock.timers.enable({ apis: ["setTimeout"] });
    process.emit("SIGTERM");
    await settle();
    assert.deepEqual(events, ["unload"]);
    mock.timers.tick(9_000);
    assert.deepEqual(events, ["unload", "exit"]);
  });

  it("exits when the unload fails", async () => {
    unload = Promise.reject(new Error("worker gone"));
    process.emit("SIGTERM");
    await exited.promise;
    assert.deepEqual(events, ["unload", "exit"]);
  });
});
