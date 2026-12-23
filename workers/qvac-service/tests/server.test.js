/**
 * HTTP tests for the DELETE /documents route in src/server.js.
 * Models, ingest and the SDK are mocked: no model is loaded.
 */
import { describe, it, before, after, beforeEach, mock } from "node:test";
import assert from "node:assert/strict";
import { Server } from "node:http";

const deleteDocument = mock.fn(async () => 2);
const mockModule = (file, namedExports) =>
  mock.module(import.meta.resolve(`../src/${file}`), { namedExports });

await mockModule("models.js", { initModels: async () => {}, shutdownModels: async () => {} });
await mockModule("ingest.js", { ingestFromJsonl: async () => {}, deleteDocument });
await mockModule("query.js", {
  queryRag: async () => {}, retrieveChunks: async () => {},
  generateFromContext: async () => {}, streamFromContext: async () => {},
});
await mockModule("generate-json.js", {
  generateJson: async () => {}, LlmDisabledError: class extends Error {}, JsonGenerationError: class extends Error {},
});

describe("DELETE /documents/:id", () => {
  let server;
  let base;

  before(async () => {
    // server.js neither exports its server nor accepts a free port: capture both here.
    const listen = Server.prototype.listen;
    mock.method(Server.prototype, "listen", function (_port, callback) {
      server = this;
      return listen.call(this, 0, "127.0.0.1", callback);
    });
    await import("../src/server.js");
    if (!server.listening) await new Promise((resolve) => server.once("listening", resolve));
    base = `http://127.0.0.1:${server.address().port}`;
  });

  after(() => {
    server.close();
    server.closeAllConnections();
  });

  beforeEach(() => deleteDocument.mock.resetCalls());

  const remove = (path) => fetch(base + path, { method: "DELETE" });

  it("deletes the document from the requested workspace", async () => {
    const res = await remove("/documents/doc-1?workspace=course_1");
    assert.equal(res.status, 200);
    assert.deepEqual(await res.json(), { ok: true, deleted: 2 });
    assert.deepEqual(deleteDocument.mock.calls[0].arguments, ["doc-1", "course_1"]);
  });

  for (const path of [
    "/documents/doc-1",
    "/documents/doc-1?workspace=",
    "/documents/doc-1?workspace=..%2Fother",
    "/documents/?workspace=course_1",
    "/documents/a%2Fb?workspace=course_1",
  ]) {
    it(`rejects ${path}`, async () => {
      assert.equal((await remove(path)).status, 400);
      assert.equal(deleteDocument.mock.calls.length, 0);
    });
  }

  it("reports a failed deletion", async () => {
    deleteDocument.mock.mockImplementationOnce(async () => { throw new Error("disk failure"); });
    assert.equal((await remove("/documents/doc-1?workspace=course_1")).status, 500);
  });
});
