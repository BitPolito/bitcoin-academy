/**
 * Unit tests for src/ingest.js.
 *
 * @qvac/sdk and src/models.js are fully mocked — no model download happens.
 * Tests run against JSONL data written to a temp directory.
 */
import { describe, it, beforeEach, mock } from "node:test";
import assert from "node:assert/strict";
import { writeFileSync, mkdirSync, readFileSync, rmSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

// ---------------------------------------------------------------------------
// Temp directory — must be created and registered BEFORE ingest.js is
// imported, because INGEST_DIR is evaluated at module-load time.
// ---------------------------------------------------------------------------

const TMP = join(tmpdir(), `qvac-ingest-test-${Date.now()}`);
mkdirSync(TMP, { recursive: true });
process.env.QVAC_INGEST_DIR = TMP;

// ---------------------------------------------------------------------------
// SDK mock — registered before ingest.js is imported
// ---------------------------------------------------------------------------

const mockEmbed = mock.fn(async ({ text }) => ({ embedding: text.map((t) => [t.length]) }));
const mockSave = mock.fn(async () => [
  { status: "fulfilled", id: "qvac-id-1" },
  { status: "fulfilled", id: "qvac-id-2" },
]);
const mockRagDeleteWorkspace = mock.fn(async () => {});
const mockRagReindex = mock.fn(async () => ({ reindexed: true }));
const mockRagCloseWorkspace = mock.fn(async () => {});
const mockRagDeleteEmbeddings = mock.fn(async () => {});
const mockRagListWorkspaces = mock.fn(async () => [{ name: "WS1", open: false }]);

await mock.module("@qvac/sdk", {
  namedExports: {
    embed: mockEmbed,
    ragSaveEmbeddings: mockSave,
    ragDeleteWorkspace: mockRagDeleteWorkspace,
    ragReindex: mockRagReindex,
    ragCloseWorkspace: mockRagCloseWorkspace,
    ragDeleteEmbeddings: mockRagDeleteEmbeddings,
    ragListWorkspaces: mockRagListWorkspaces,
    ragSearch: mock.fn(),
    completion: mock.fn(),
    loadModel: mock.fn(),
    unloadModel: mock.fn(),
    startQVACProvider: mock.fn(),
    stopQVACProvider: mock.fn(),
    close: mock.fn(),
    GTE_LARGE_FP16: {},
    QWEN3_4B_INST_Q4_K_M: {},
  },
});

// models.js mock — use mock.fn() so individual tests can override the return value
const mockGetEmbeddingModelId = mock.fn(() => "test-emb-id");
const mockReloadEmbeddingModel = mock.fn(async () => "test-emb-id-2");

await mock.module(import.meta.resolve("../src/models.js"), {
  namedExports: {
    getEmbeddingModelId: mockGetEmbeddingModelId,
    getLlmModelId: () => null,
    initModels: mock.fn(),
    shutdownModels: mock.fn(),
    reloadEmbeddingModel: mockReloadEmbeddingModel,
  },
});

const { ingestFromJsonl, deleteDocument } = await import("../src/ingest.js");
const { ModelStalledError } = await import("../src/completion.js");

// ---------------------------------------------------------------------------
// Fixture helpers
// ---------------------------------------------------------------------------

function writeJsonl(name, chunks) {
  const path = join(TMP, name);
  writeFileSync(path, chunks.map((c) => JSON.stringify(c)).join("\n"));
  return path;
}

function readMeta(workspace) {
  return JSON.parse(readFileSync(join(TMP, `${workspace}_turbovec.json`), "utf-8"));
}

const savedTexts = () => mockSave.mock.calls[0].arguments[0].documents.map((d) => d.content);

const PARA  = { chunk_type: "paragraph", text: "Bitcoin uses UTXO." };
const PARA2 = { chunk_type: "paragraph", text: "Proof-of-work secures the chain." };
const TABLE = { chunk_type: "table",     text: "| Col1 | Col2 |\n| A    | B    |" };
const SEC   = { chunk_type: "section",   text: "1. Transactions" };
const MICRO = { chunk_type: "micro",     text: "UTXO." };

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("ingestFromJsonl", () => {
  beforeEach(() => {
    mockEmbed.mock.resetCalls();
    mockSave.mock.resetCalls();
    mockRagDeleteWorkspace.mock.resetCalls();
    mockRagReindex.mock.resetCalls();
    mockRagCloseWorkspace.mock.resetCalls();
    mockGetEmbeddingModelId.mock.resetCalls();
    // Restore default implementation after any per-test override
    mockGetEmbeddingModelId.mock.restore?.();
  });

  // --- happy path ---

  it("saves each text with its own embedding", async () => {
    // More texts than one batch, all of different length.
    const texts = Array.from({ length: 20 }, (_, i) => "x".repeat(i + 1));
    await ingestFromJsonl(writeJsonl("basic.jsonl", texts.map((text) => ({ ...PARA, text }))), "WS1");
    assert.equal(mockSave.mock.calls.length, 1);
    const { documents } = mockSave.mock.calls[0].arguments[0];
    assert.deepEqual(documents.map((d) => [d.content, d.embedding]), texts.map((text) => [text, [text.length]]));
    assert.equal(new Set(documents.map((d) => d.id)).size, 20);
    assert.ok(documents.every((d) => d.embeddingModelId === "test-emb-id"));
  });

  it("leaves out a chunk without text", async () => {
    await ingestFromJsonl(writeJsonl("blank.jsonl", [{ ...PARA, text: " \n" }, PARA2]), "WS1");
    assert.deepEqual(savedTexts(), [PARA2.text]);
  });

  it("saves in the workspace", async () => {
    const path = writeJsonl("ws.jsonl", [PARA]);
    await ingestFromJsonl(path, "BTC_2025");
    assert.equal(mockSave.mock.calls[0].arguments[0].workspace, "BTC_2025");
  });

  it("shares an in-flight result with a retry and queues other documents", async () => {
    const start = Promise.withResolvers();
    const finish = Promise.withResolvers();
    const result = [];
    mockSave.mock.mockImplementationOnce(async () => {
      start.resolve();
      return finish.promise;
    });
    const source = writeJsonl("same-document.jsonl", [PARA]);
    const other = writeJsonl("other-document.jsonl", [PARA2]);
    const running = ingestFromJsonl(source, "WS1");
    await start.promise;
    const retry = ingestFromJsonl(source, "WS1");
    const queued = ingestFromJsonl(other, "WS2");
    await Promise.resolve();
    assert.equal(mockSave.mock.calls.length, 1);
    finish.resolve(result);
    assert.equal(await running, result);
    assert.equal(await retry, result);
    await queued;
    assert.equal(mockSave.mock.calls.length, 2);
    assert.equal(mockSave.mock.calls[1].arguments[0].workspace, "WS2");
  });

  it("accepts a retry after an ingest fails", async () => {
    mockSave.mock.mockImplementationOnce(async () => { throw new Error("failure"); });
    const source = writeJsonl("retry-after-failure.jsonl", [PARA]);
    await assert.rejects(ingestFromJsonl(source, "WS1"), /failure/);
    await ingestFromJsonl(source, "WS1");
    assert.equal(mockSave.mock.calls.length, 2);
  });

  it("embeds with the loaded model", async () => {
    const path = writeJsonl("model.jsonl", [PARA]);
    await ingestFromJsonl(path, "WS1");
    assert.equal(mockEmbed.mock.calls[0].arguments[0].modelId, "test-emb-id");
  });

  it("returns what the SDK stored", async () => {
    const path = writeJsonl("result.jsonl", [PARA]);
    const result = await ingestFromJsonl(path, "WS1");
    assert.equal(result.length, 2);
    assert.equal(result[0].status, "fulfilled");
  });

  // --- filtering ---

  it("indexes paragraph and table chunks — discards section and micro", async () => {
    const path = writeJsonl("mixed.jsonl", [PARA, TABLE, SEC, MICRO]);
    await ingestFromJsonl(path, "WS1");
    assert.deepEqual(savedTexts(), [PARA.text, TABLE.text]);
  });

  it("indexes all paragraph chunks when multiple are present", async () => {
    const path = writeJsonl("multi.jsonl", [PARA, SEC, PARA2, MICRO]);
    await ingestFromJsonl(path, "WS1");
    assert.deepEqual(savedTexts(), [PARA.text, PARA2.text]);
  });

  it("indexes table chunks alongside paragraphs", async () => {
    const path = writeJsonl("with-table.jsonl", [PARA, TABLE]);
    await ingestFromJsonl(path, "WS1");
    assert.deepEqual(savedTexts(), [PARA.text, TABLE.text]);
  });

  it("saves nothing when no indexable chunks are found", async () => {
    const path = writeJsonl("no-para.jsonl", [SEC, MICRO]);
    await ingestFromJsonl(path, "WS1");
    assert.equal(mockSave.mock.calls.length, 0);
  });

  // --- rebuild flag ---

  it("calls ragDeleteWorkspace before ingesting when rebuild=true", async () => {
    const path = writeJsonl("rebuild.jsonl", [PARA]);
    await ingestFromJsonl(path, "WS1", true);
    assert.equal(mockRagDeleteWorkspace.mock.calls.length, 1);
    assert.equal(mockRagDeleteWorkspace.mock.calls[0].arguments[0].workspace, "WS1");
  });

  it("calls ragDeleteWorkspace before saving (order matters)", async () => {
    const callOrder = [];
    mockRagDeleteWorkspace.mock.mockImplementationOnce(async () => {
      callOrder.push("delete");
    });
    mockSave.mock.mockImplementationOnce(async () => {
      callOrder.push("ingest");
      return [];
    });

    const path = writeJsonl("order.jsonl", [PARA]);
    await ingestFromJsonl(path, "WS1", true);
    assert.deepEqual(callOrder, ["delete", "ingest"]);
  });

  it("does not call ragDeleteWorkspace when rebuild=false", async () => {
    const path = writeJsonl("no-rebuild.jsonl", [PARA]);
    await ingestFromJsonl(path, "WS1", false);
    assert.equal(mockRagDeleteWorkspace.mock.calls.length, 0);
  });

  it("does not call ragDeleteWorkspace by default (rebuild defaults to false)", async () => {
    const path = writeJsonl("default-rebuild.jsonl", [PARA]);
    await ingestFromJsonl(path, "WS1");
    assert.equal(mockRagDeleteWorkspace.mock.calls.length, 0);
  });

  // --- vector index ---

  it("rebuilds the vector index after every ingest", async () => {
    let vectorsSaved = false;
    mockSave.mock.mockImplementationOnce(async () => {
      vectorsSaved = true;
      return [];
    });
    mockRagReindex.mock.mockImplementationOnce(async () => {
      assert.ok(vectorsSaved);
      return { reindexed: true };
    });

    await ingestFromJsonl(writeJsonl("reindex.jsonl", [PARA]), "WS1");
    assert.deepEqual(mockRagReindex.mock.calls.map((c) => c.arguments[0]), [{ workspace: "WS1" }]);
  });

  it("reports a failed rebuild, and keeps the citations of the saved vectors", async () => {
    mockRagReindex.mock.mockImplementationOnce(async () => {
      throw new Error("disk full");
    });

    const path = writeJsonl("reindex-fails.jsonl", [PARA]);
    await assert.rejects(() => ingestFromJsonl(path, "WS_REINDEX"), /disk full/);
    assert.ok(existsSync(join(TMP, "WS_REINDEX_turbovec.json")));
  });

  it("keeps citation metadata when an open workspace is rebuilt", async (t) => {
    // Same rules as the SDK: an ingest opens the workspace, an open workspace
    // cannot be deleted, and a stored document is rejected as a duplicate.
    let exists = false;
    let open = false;
    mockRagListWorkspaces.mock.mockImplementation(async () => (exists ? [{ name: "WS_OPEN", open }] : []));
    mockRagDeleteWorkspace.mock.mockImplementation(async () => {
      if (open) throw new Error("RAG workspace 'WS_OPEN' is currently in use. Close it first.");
      if (!exists) throw new Error("RAG workspace not found: WS_OPEN");
      exists = false;
    });
    mockRagCloseWorkspace.mock.mockImplementation(async ({ deleteOnClose }) => {
      if (!open) throw new Error("RAG workspace 'WS_OPEN' is not open");
      open = false;
      if (deleteOnClose) exists = false;
    });
    const ingest = async () => {
      const status = exists ? "rejected" : "fulfilled";
      exists = open = true;
      return [{ status, id: "id-1" }];
    };
    t.after(() => {
      mockRagListWorkspaces.mock.mockImplementation(async () => [{ name: "WS1", open: false }]);
      mockRagDeleteWorkspace.mock.mockImplementation(async () => {});
      mockRagCloseWorkspace.mock.mockImplementation(async () => {});
    });

    const path = writeJsonl("rebuild-open.jsonl", [{ ...PARA, id: "chunk-1", doc_id: "doc-1" }]);
    for (let i = 0; i < 2; i++) {
      mockSave.mock.mockImplementationOnce(ingest);
      await ingestFromJsonl(path, "WS_OPEN", true);
      assert.equal(readMeta("WS_OPEN")["id-1"]?.chunk_id, "chunk-1");
    }
  });

  for (const [open, drop] of [[true, mockRagCloseWorkspace], [false, mockRagDeleteWorkspace]]) {
    it(`fails and keeps the metadata when a workspace with open=${open} cannot be dropped`, async () => {
      const path = writeJsonl("drop-fails.jsonl", [{ ...PARA, id: "chunk-1" }]);
      await ingestFromJsonl(path, "WS1");
      const before = readMeta("WS1");
      mockSave.mock.resetCalls();
      mockRagListWorkspaces.mock.mockImplementationOnce(async () => [{ name: "WS1", open }]);
      drop.mock.mockImplementationOnce(async () => { throw new Error("disk failure"); });

      await assert.rejects(ingestFromJsonl(path, "WS1", true), /disk failure/);
      assert.equal(mockSave.mock.calls.length, 0);
      assert.deepEqual(readMeta("WS1"), before);
    });
  }

  // --- guard: model not loaded ---

  it("throws when embedding model is not loaded", async () => {
    // Override just for this call
    mockGetEmbeddingModelId.mock.mockImplementationOnce(() => null);
    const path = writeJsonl("no-model.jsonl", [PARA]);
    await assert.rejects(
      () => ingestFromJsonl(path, "WS1"),
      (err) => {
        assert.ok(err.message.includes("Embedding model not loaded"));
        return true;
      }
    );
  });

  // --- ingest directory ---

  it("creates a missing ingest directory instead of failing with ENOENT", async () => {
    // Locally QVAC_INGEST_DIR used to default to /qvac_ingest, which does not
    // exist: every ingest embedded the chunks and then failed writing metadata.
    const source = join(tmpdir(), `qvac-ingest-src-${Date.now()}.jsonl`);
    writeFileSync(source, JSON.stringify(PARA));
    rmSync(TMP, { recursive: true, force: true });

    await ingestFromJsonl(source, "WS_NEW_DIR");

    assert.ok(existsSync(join(TMP, "WS_NEW_DIR_turbovec.json")));
  });

  // --- recovery after an embedding failure ---

  it("reloads the embedding model and rethrows when an embedding fails", async () => {
    mockReloadEmbeddingModel.mock.resetCalls();
    mockEmbed.mock.mockImplementationOnce(async () => {
      throw new Error("context overflow");
    });

    const path = writeJsonl("crash.jsonl", [PARA]);
    await assert.rejects(() => ingestFromJsonl(path, "WS1"), /context overflow/);
    assert.equal(mockReloadEmbeddingModel.mock.calls.length, 1);
  });

  it("does not reload a model that hangs, because the reload would hang too", async () => {
    mockReloadEmbeddingModel.mock.resetCalls();
    mockEmbed.mock.mockImplementationOnce(async () => {
      throw new ModelStalledError();
    });

    const path = writeJsonl("stalled.jsonl", [PARA]);
    await assert.rejects(() => ingestFromJsonl(path, "WS1"), ModelStalledError);
    assert.equal(mockReloadEmbeddingModel.mock.calls.length, 0);
  });

  it("rethrows the ingest error even when the reload fails", async () => {
    mockEmbed.mock.mockImplementationOnce(async () => {
      throw new Error("context overflow");
    });
    mockReloadEmbeddingModel.mock.mockImplementationOnce(async () => {
      throw new Error("load failed");
    });

    const path = writeJsonl("crash-reload.jsonl", [PARA]);
    await assert.rejects(() => ingestFromJsonl(path, "WS1"), /context overflow/);
  });

  it("does not reload the model when the ingest succeeds", async () => {
    mockReloadEmbeddingModel.mock.resetCalls();
    const path = writeJsonl("ok.jsonl", [PARA]);
    await ingestFromJsonl(path, "WS1");
    assert.equal(mockReloadEmbeddingModel.mock.calls.length, 0);
  });
});

describe("deleteDocument", () => {
  let vectors; // id -> text, as stored by the SDK
  let nextId;

  beforeEach(() => {
    vectors = new Map();
    nextId = 0;
    mockRagDeleteEmbeddings.mock.resetCalls();
    mockRagListWorkspaces.mock.mockImplementation(async () =>
      ["DEL1", "DEL2", "DEL3", "DEL4", "DEL5", "DEL6", "AGAIN", "OLD", "OLD2", "STOPPED", "LOST", "EMPTY"].map((name) => ({ name, open: true })));
    mockRagDeleteEmbeddings.mock.mockImplementation(async ({ ids }) => ids.forEach((id) => vectors.delete(id)));
    // Same rules as the SDK: a text is stored once, and the results list texts
    // repeated in the batch, then texts already stored, then new ones.
    mockSave.mock.mockImplementation(async ({ documents }) => {
      const repeated = [], stored = [], added = [];
      const batch = new Map();
      for (const { content: text } of documents) {
        if (batch.has(text)) { repeated.push({ status: "rejected", id: batch.get(text) }); continue; }
        const existing = [...vectors].find(([, t]) => t === text)?.[0];
        const id = existing ?? `v${nextId++}`;
        batch.set(text, id);
        if (existing) stored.push({ status: "rejected", id, error: "Document already exists in database" });
        else added.push({ status: "fulfilled", id, text });
      }
      for (const { id, text } of added) vectors.set(id, text);
      return [...repeated, ...stored, ...added];
    });
  });

  const ingestDoc = (docId, texts, workspace) =>
    ingestFromJsonl(
      writeJsonl(`${docId}.jsonl`, texts.map((text, i) => (
        { chunk_type: "paragraph", text, id: `${docId}_c${i}`, doc_id: docId, citation_page: i + 1 }))),
      workspace,
    );
  // text -> chunk_id cited for it
  const citations = (workspace) => {
    const meta = readMeta(workspace);
    return Object.fromEntries([...vectors].map(([id, text]) => [text, meta[id]?.chunk_id]));
  };

  it("removes only the vectors and metadata of the document", async () => {
    await ingestDoc("a", ["one", "two"], "DEL1");
    await ingestDoc("b", ["three"], "DEL1");

    assert.equal(await deleteDocument("a", "DEL1"), 2);

    assert.deepEqual(mockRagDeleteEmbeddings.mock.calls[0].arguments[0], { workspace: "DEL1", ids: ["v0", "v1"] });
    assert.deepEqual(citations("DEL1"), { three: "b_c0" });
    assert.deepEqual(Object.keys(readMeta("DEL1")), ["v2"]);
  });

  it("keeps a text shared with another document and cites that document", async () => {
    await ingestDoc("a", ["shared", "only a"], "DEL2");
    await ingestDoc("b", ["only b", "shared"], "DEL2");
    assert.deepEqual(citations("DEL2"), { shared: "a_c0", "only a": "a_c1", "only b": "b_c0" });

    await deleteDocument("a", "DEL2");
    assert.deepEqual(citations("DEL2"), { shared: "b_c1", "only b": "b_c0" });

    await deleteDocument("b", "DEL2");
    assert.equal(vectors.size, 0);
    assert.deepEqual(readMeta("DEL2"), {});
  });

  it("forgets a deleted document that only shared the texts of another", async () => {
    await ingestDoc("a", ["shared"], "DEL3");
    await ingestDoc("b", ["shared"], "DEL3");
    await deleteDocument("b", "DEL3");
    assert.deepEqual(citations("DEL3"), { shared: "a_c0" });
    await deleteDocument("a", "DEL3");
    assert.equal(vectors.size, 0);
  });

  it("cites the right chunk when a text is repeated in the document", async () => {
    await ingestDoc("a", ["one", "one", "two"], "DEL4");
    assert.deepEqual(citations("DEL4"), { one: "a_c0", two: "a_c2" });
  });

  it("replaces the vectors of a document ingested again with other chunks", async () => {
    await ingestDoc("a", ["old", "one", "two"], "AGAIN");
    await ingestDoc("a", ["new", "two", "one"], "AGAIN");
    assert.deepEqual(citations("AGAIN"), { new: "a_c0", two: "a_c1", one: "a_c2" });
  });

  it("removes the vectors of a document that has no text to index any more", async () => {
    await ingestDoc("a", ["one"], "EMPTY");
    await ingestFromJsonl(writeJsonl("a.jsonl", [{ chunk_type: "code", text: "x = 1", doc_id: "a" }]), "EMPTY");
    assert.equal(vectors.size, 0);
  });

  it("deletes an index made before TurboVec together with the document", async () => {
    vectors.set("old", "one");
    mockRagListWorkspaces.mock.mockImplementation(async () => [{ name: "BEFORE2", open: false }]);
    mockRagDeleteWorkspace.mock.mockImplementationOnce(async () => vectors.clear());
    await deleteDocument("a", "BEFORE2");
    assert.equal(vectors.size, 0);
  });

  it("replaces an index made before TurboVec", async () => {
    vectors.set("old", "one"); // from a document deleted before the change
    mockRagListWorkspaces.mock.mockImplementation(async () => [{ name: "BEFORE", open: false }]);
    mockRagDeleteWorkspace.mock.mockImplementationOnce(async () => vectors.clear());
    await ingestDoc("a", ["one", "two"], "BEFORE");
    assert.deepEqual(citations("BEFORE"), { one: "a_c0", two: "a_c1" });
    await ingestDoc("b", ["three"], "BEFORE");
    assert.deepEqual(citations("BEFORE"), { one: "a_c0", two: "a_c1", three: "b_c0" });
  });

  it("cites the right chunks after the index is lost", async () => {
    await ingestDoc("a", ["one", "two"], "LOST");
    vectors.clear();
    mockRagListWorkspaces.mock.mockImplementationOnce(async () => []);
    await ingestDoc("b", ["new", "one"], "LOST");
    await ingestDoc("a", ["two", "one"], "LOST");
    assert.deepEqual(citations("LOST"), { new: "b_c0", one: "b_c1", two: "a_c0" });
  });

  it("cites the right chunks after an ingest made before text_hash was saved", async () => {
    await ingestDoc("a", ["one", "two"], "OLD");
    const meta = readMeta("OLD");
    for (const entry of Object.values(meta)) delete entry.text_hash;
    writeFileSync(join(TMP, "OLD_turbovec.json"), JSON.stringify(meta));
    await ingestDoc("a", ["new", "one", "two"], "OLD");
    assert.deepEqual(citations("OLD"), { new: "a_c0", one: "a_c1", two: "a_c2" });
  });

  it("cites the right chunks when another document from before text_hash has the same text", async () => {
    await ingestDoc("a", ["one", "two"], "OLD2");
    const meta = readMeta("OLD2");
    for (const entry of Object.values(meta)) delete entry.text_hash;
    writeFileSync(join(TMP, "OLD2_turbovec.json"), JSON.stringify(meta));
    await ingestDoc("b", ["new", "two", "last"], "OLD2");
    assert.deepEqual(citations("OLD2"), { one: "a_c0", new: "b_c0", two: "b_c1", last: "b_c2" });
  });

  it("repairs an ingest that stopped before its metadata was saved", async () => {
    writeFileSync(join(TMP, "STOPPED_turbovec.json"), "{}");
    vectors.set("orphan-1", "one").set("orphan-2", "two");
    await ingestDoc("a", ["one", "two", "three"], "STOPPED");
    assert.deepEqual(citations("STOPPED"), { one: "a_c0", two: "a_c1", three: "a_c2" });
  });

  it("does not call the SDK for an unknown document", async () => {
    assert.equal(await deleteDocument("missing", "DEL_EMPTY"), 0);
    assert.equal(mockRagDeleteEmbeddings.mock.calls.length, 0);
  });

  it("waits for a running ingest of the same document", async () => {
    const ingest = ingestDoc("a", ["one"], "DEL5");
    const removal = deleteDocument("a", "DEL5");
    await ingest;
    assert.equal(await removal, 1);
    assert.equal(vectors.size, 0);
  });

  it("keeps the metadata and accepts new work when the SDK fails", async () => {
    await ingestDoc("a", ["one"], "DEL6");
    mockRagDeleteEmbeddings.mock.mockImplementationOnce(async () => { throw new Error("disk failure"); });
    await assert.rejects(deleteDocument("a", "DEL6"), /disk failure/);
    assert.deepEqual(citations("DEL6"), { one: "a_c0" });
    assert.equal(await deleteDocument("a", "DEL6"), 1);
  });
});
