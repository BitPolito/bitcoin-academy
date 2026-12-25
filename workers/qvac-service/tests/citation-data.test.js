/**
 * The file with the citation data of a course: an interrupted write and a damaged file.
 * @qvac/sdk is replaced by a small store with the same rules; no model is loaded.
 */
import { describe, it, beforeEach, mock } from "node:test";
import assert from "node:assert/strict";
import fs, { existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";

const TMP = mkdtempSync(join(tmpdir(), "qvac-citation-data-"));
process.env.QVAC_INGEST_DIR = TMP;
const META = join(TMP, "course_turbovec.json");

let vectors; // id -> text, or null when the workspace does not exist

await mock.module("@qvac/sdk", {
  namedExports: {
    embed: async ({ text }) => ({ embedding: text.map(() => [1]) }),
    ragSaveEmbeddings: async ({ documents }) => {
      vectors ??= new Map();
      return documents.map(({ id, content }) => {
        vectors.set(id, content);
        return { status: "fulfilled", id };
      });
    },
    ragSearch: async () => [...vectors].map(([id, content]) => ({ id, content, score: 1 })),
    ragDeleteEmbeddings: async ({ ids }) => ids.forEach((id) => vectors.delete(id)),
    ragListWorkspaces: async () => (vectors ? [{ name: "course", open: false }] : []),
    ragDeleteWorkspace: async () => { vectors = null; },
    ragCloseWorkspace: async () => {},
    ragReindex: async () => {},
    completion: () => {},
  },
});
await mock.module(import.meta.resolve("../src/models.js"), {
  namedExports: {
    getEmbeddingModelId: () => "emb",
    getLlmModelId: () => null,
    reloadEmbeddingModel: async () => "emb",
  },
});

const { ingestFromJsonl, deleteDocument } = await import("../src/ingest.js");
const { retrieveChunks } = await import("../src/query.js");

function ingest(docId, rebuild = false) {
  const path = join(TMP, `${docId}.jsonl`);
  writeFileSync(path, JSON.stringify({ chunk_type: "paragraph", text: `text of ${docId}`, id: `${docId}_c0`, doc_id: docId }));
  return ingestFromJsonl(path, "course", rebuild);
}

// Chunk cited for each stored text; "" is a text that nothing can cite.
const cited = async () => (await retrieveChunks("q", "course")).chunks.map((c) => c.chunk_id).sort();

describe("citation data", () => {
  beforeEach(async () => {
    vectors = null;
    fs.rmSync(META, { force: true });
    fs.rmSync(`${META}.damaged`, { force: true });
    await ingest("a");
    await ingest("b");
  });

  const damage = () => writeFileSync(META, readFileSync(META, "utf-8").slice(0, -20));

  it("survives a write that stops in the middle", async () => {
    const write = fs.writeFileSync;
    const stopped = mock.method(fs, "writeFileSync", (path, data, options) => {
      if (!String(path).includes("_turbovec")) return write(path, data, options);
      write(path, data.slice(0, data.length / 2), options);
      throw new Error("stopped");
    });
    syncBuiltinESMExports();
    try {
      await assert.rejects(ingest("c"), /stopped/);
    } finally {
      stopped.mock.restore();
      syncBuiltinESMExports();
    }
    assert.deepEqual(Object.values(JSON.parse(readFileSync(META, "utf-8"))).map((m) => m.chunk_id), ["a_c0", "b_c0"]);
  });

  it("refuses an update on a damaged file, touches no vector and keeps a copy", async () => {
    damage();
    const damaged = readFileSync(META, "utf-8");
    await assert.rejects(ingest("c"), /citation data of 'course' is damaged.*Reindex all/);
    assert.deepEqual([...vectors.values()], ["text of a", "text of b"]);
    assert.equal(readFileSync(`${META}.damaged`, "utf-8"), damaged);
  });

  it("is rebuilt by indexing every document again after the error", async () => {
    damage();
    await assert.rejects(ingest("c"), /damaged/);
    for (const doc of ["a", "b", "c"]) await ingest(doc);
    assert.deepEqual(await cited(), ["a_c0", "b_c0", "c_c0"]);
  });

  it("does not stop an explicit rebuild", async () => {
    damage();
    await ingest("a", true);
    assert.deepEqual(await cited(), ["a_c0"]);
  });

  // The API only logs a failed removal, so the next ingest must still report the damage.
  it("refuses a removal on a damaged file and leaves the file for the next ingest to report", async () => {
    damage();
    await assert.rejects(deleteDocument("a", "course"), /damaged/);
    assert.ok(existsSync(META));
    assert.equal(vectors.size, 2);
    await assert.rejects(ingest("c"), /damaged/);
  });

  it("does not set aside a file that it cannot read", async () => {
    fs.rmSync(META);
    fs.mkdirSync(META); // reading a directory fails with EISDIR
    try {
      await assert.rejects(ingest("c"), { code: "EISDIR" });
      assert.ok(existsSync(META));
    } finally {
      fs.rmdirSync(META);
    }
  });

  it("logs a damaged file during a search, which goes on without citations", async (t) => {
    damage();
    const log = t.mock.method(console, "error", () => {});
    assert.deepEqual(await cited(), ["", ""]);
    assert.match(log.mock.calls[0].arguments.join(" "), /citation data of 'course'/);
  });
});
