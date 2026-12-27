/**
 * Readiness of the HTTP server while the models load (#328).
 *
 * Runs the real server.js and models.js on a free port. @qvac/sdk is fully
 * mocked: each loadModel() call stays pending until the test settles it.
 */
import { after, describe, it, mock } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const TMP = mkdtempSync(join(tmpdir(), "qvac-readiness-"));
process.env.QVAC_INGEST_DIR = TMP;

const embed = mock.fn(async () => ({ embedding: [0.1] }));
const loads = [];
const realSetTimeout = setTimeout;

await mock.module("@qvac/sdk", {
  namedExports: {
    loadModel: () => new Promise((resolve, reject) => loads.push({ resolve, reject })),
    unloadModel: mock.fn(async () => {}),
    close: mock.fn(),
    embed,
    completion: mock.fn(() => ({
      text: Promise.resolve("Hi!"), // read by the warmup
      tokenStream: (async function* () { yield "Hi!"; })(),
      final: Promise.resolve({}),
    })),
    ragSearch: mock.fn(async () => []),
    ragSaveEmbeddings: mock.fn(),
    ragDeleteWorkspace: mock.fn(),
    ragCloseWorkspace: mock.fn(),
    ragDeleteEmbeddings: mock.fn(),
    ragListWorkspaces: mock.fn(async () => []),
    ragReindex: mock.fn(),
    GTE_LARGE_FP16: {},
    QWEN3_4B_INST_Q4_K_M: {},
  },
});

mock.timers.enable({ apis: ["setTimeout"] });
process.env.QVAC_PORT = "0";
const { server } = await import("../src/server.js");
if (!server.listening) await new Promise((resolve) => server.once("listening", resolve));
const base = `http://localhost:${server.address().port}`;

async function call(path, body) {
  const res = await fetch(base + path, body && { method: "POST", body: JSON.stringify(body) });
  return { status: res.status, body: await res.json() };
}

// Lets the promise chain in initModels() run after a load settles.
const settle = () => new Promise((resolve) => realSetTimeout(resolve, 20));

const QUESTION = { question: "What is a block?", workspace: "c1", prompt: "x", schema: {} };

describe("server readiness", () => {
  after(() => server.close());

  // The steps share one server and follow a real start, so they run in order.
  it("answers while the models load, without claiming to be ready", async () => {
    assert.deepEqual(await call("/health"), {
      status: 503,
      body: { status: "loading", models: { embedding: "loading", llm: "loading" } },
    });
  });

  for (const path of ["/ingest", "/retrieve", "/query", "/generate", "/stream", "/generate_json"]) {
    it(`refuses ${path} with a clear 503 while loading`, async () => {
      const { status, body } = await call(path, QUESTION);
      assert.equal(status, 503);
      assert.equal(body.code, "MODELS_NOT_READY");
      assert.match(body.error, /still loading/);
    });
  }

  it("reports a failed load and keeps answering", async () => {
    loads[0].reject(new Error("download interrupted"));
    await settle();

    const health = await call("/health");
    assert.equal(health.status, 503);
    assert.equal(health.body.status, "failed");
    assert.equal(health.body.models.embedding, "failed");

    const { status, body } = await call("/retrieve", QUESTION);
    assert.equal(status, 503);
    assert.match(body.error, /failed to load/);
  });

  it("retries a failed load, and serves retrieval once the embedding model is ready", async () => {
    mock.timers.tick(30_000);
    await settle();
    assert.equal(loads.length, 2);
    loads[1].resolve("emb-1");
    await settle();

    assert.deepEqual((await call("/health")).body, {
      status: "loading",
      models: { embedding: "ready", llm: "loading" },
    });
    assert.equal((await call("/retrieve", QUESTION)).status, 200);
    assert.equal((await call("/query", QUESTION)).status, 503);
    assert.equal((await call("/generate", QUESTION)).status, 503);
  });

  it("is healthy only once every model is ready", async () => {
    loads[2].resolve("llm-1");
    await settle();

    assert.deepEqual(await call("/health"), {
      status: 200,
      body: { status: "ready", models: { embedding: "ready", llm: "ready" } },
    });
    assert.deepEqual(await call("/generate", QUESTION), { status: 200, body: { answer: "Hi!" } });
  });

  it("answers 503 to the requests that were queued when a reload fails", async () => {
    const jsonlPath = join(TMP, "doc.jsonl");
    writeFileSync(jsonlPath, JSON.stringify({ chunk_type: "paragraph", text: "one" }));
    embed.mock.mockImplementationOnce(async () => { throw new Error("context overflow"); });
    const broken = call("/ingest", { jsonlPath, workspace: "c1" });
    while (loads.length < 4) await settle(); // the reload has started

    const queued = [call("/ingest", { jsonlPath, workspace: "c2" }), call("/retrieve", QUESTION)];
    await settle();
    loads[3].reject(new Error("load failed"));

    assert.equal((await broken).status, 500); // its own error, not the state of the model
    for (const { status, body } of await Promise.all(queued)) {
      assert.equal(status, 503);
      assert.equal(body.code, "MODELS_NOT_READY");
    }
  });
});
