/** Searches and ingests share one embedding model, which refuses a second job. */
import { beforeEach, describe, it, mock } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

const TMP = mkdtempSync(join(tmpdir(), "qvac-embedding-queue-"));
process.env.QVAC_INGEST_DIR = TMP;
process.env.QVAC_STALL_TIMEOUT = "0.2";

let busy, events;
// Same rule as the SDK: a job is refused while another one runs.
async function job(name) {
  if (busy) throw new Error("Cannot set new job: a job is already set or being processed");
  busy = true;
  events.push(name);
  await sleep(2);
  busy = false;
}

const ragSearch = mock.fn(async ({ query }) => (await job(query), [{ id: query, content: query, score: 1 }]));
const loadModel = mock.fn(async () => (await job("load"), "model-1"));

await mock.module("@qvac/sdk", {
  namedExports: {
    embed: async ({ text }) => {
      await job("batch");
      if (text.includes("too long")) throw new Error("context overflow");
      return { embedding: [text].flat().map(() => [1]) };
    },
    ragSearch,
    ragSaveEmbeddings: async ({ documents }) => documents.map(({ id }) => ({ status: "fulfilled", id })),
    ragReindex: async () => {},
    ragListWorkspaces: async () => [],
    ragDeleteEmbeddings: async () => {},
    ragCloseWorkspace: async () => {},
    ragDeleteWorkspace: async () => {},
    loadModel,
    unloadModel: async () => job("unload"),
    completion: () => ({ text: Promise.resolve("") }),
    cancel: async () => {},
    close: async () => {},
    GTE_LARGE_FP16: {},
    QWEN3_4B_INST_Q4_K_M: {},
  },
});

const { initModels } = await import("../src/models.js");
const { retrieveChunks } = await import("../src/query.js");
const { ingestFromJsonl } = await import("../src/ingest.js");

busy = false;
events = [];
await initModels();

function writeTexts(texts) {
  const path = join(TMP, "doc.jsonl");
  writeFileSync(path, texts.map((text) => JSON.stringify({ chunk_type: "paragraph", text })).join("\n"));
  return path;
}

describe("the embedding model", () => {
  beforeEach(() => {
    busy = false;
    events = [];
  });

  it("answers all the searches made together", async () => {
    const questions = ["q1", "q2", "q3", "q4", "q5"];
    const results = await Promise.all(questions.map((q) => retrieveChunks(q, "WS")));
    assert.deepEqual(results.map(({ chunks }) => chunks[0].content), questions);
  });

  it("answers a search between two batches of an ingest", async () => {
    const ingest = ingestFromJsonl(writeTexts(Array.from({ length: 40 }, (_, i) => `text ${i}`)), "WS");
    while (!events.includes("batch")) await sleep(1);
    await retrieveChunks("question", "WS");
    assert.ok(events.indexOf("question") <= 2, events.join());
    await ingest;
    assert.equal(events.filter((e) => e === "batch").length, 5);
  });

  it("reloads after a failed ingest without disturbing a search", async () => {
    const ingest = ingestFromJsonl(writeTexts(["too long"]), "WS");
    const failed = assert.rejects(ingest, /context overflow/);
    const searches = Promise.all([1, 2, 3, 4].map((i) => sleep(i).then(() => retrieveChunks(`q${i}`, "WS"))));
    await failed;
    assert.equal((await searches).length, 4);
    assert.ok(events.includes("load"));
  });

  it("goes on after a search that never ends", async () => {
    ragSearch.mock.mockImplementationOnce(() => new Promise(() => {}));
    const stuck = assert.rejects(retrieveChunks("stuck", "WS"), { name: "ModelStalledError" });
    const next = retrieveChunks("next", "WS");
    await stuck;
    assert.equal((await next).chunks[0].content, "next");
  });
});
