/**
 * HTTP tests for the DELETE /documents route and the request body in src/server.js.
 * Models, ingest and the SDK are mocked: no model is loaded.
 */
import { describe, it, before, after, beforeEach, mock } from "node:test";
import assert from "node:assert/strict";
import { request } from "node:http";
import { setTimeout as sleep } from "node:timers/promises";

const deleteDocument = mock.fn(async () => 2);
const retrieveChunks = mock.fn(async () => ({ chunks: [] }));
const mockModule = (file, namedExports) =>
  mock.module(import.meta.resolve(`../src/${file}`), { namedExports });

await mockModule("models.js", { initModels: async () => {}, shutdownModels: async () => {}, getModelStatus: () => ({ models: {} }) });
await mockModule("ingest.js", { ingestFromJsonl: async () => {}, deleteDocument });
await mockModule("query.js", {
  queryRag: async () => {}, retrieveChunks,
  generateFromContext: async () => {}, streamFromContext: async () => {},
});
await mockModule("generate-json.js", {
  generateJson: async () => {}, LlmDisabledError: class extends Error {}, JsonGenerationError: class extends Error {},
});

await mockModule("completion.js", { ModelStalledError: class extends Error {} });

describe("server", () => {
  let server;
  let base;

  before(async () => {
    process.env.QVAC_PORT = "0";
    ({ server } = await import("../src/server.js"));
    if (!server.listening) await new Promise((resolve) => server.once("listening", resolve));
    base = `http://localhost:${server.address().port}`;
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

  for (const path of ["/ingest", "/retrieve", "/query"]) {
    for (const workspace of ["../other", "", undefined, ["course_1"]]) {
      it(`rejects ${path} for the workspace ${JSON.stringify(workspace)}`, async () => {
        const calls = retrieveChunks.mock.callCount();
        const res = await fetch(base + path, { method: "POST", body: JSON.stringify({ workspace }) });
        assert.equal(res.status, 400);
        assert.equal(retrieveChunks.mock.callCount(), calls);
      });
    }
  }

  // fetch() does not let a caller choose the Host header.
  const statusFor = (host) => new Promise((resolve, reject) => {
    request(`${base}/missing`, { headers: { host } }, (res) => { res.resume(); resolve(res.statusCode); })
      .on("error", reject).end();
  });

  for (const host of ["localhost", "LOCALHOST:3001", "127.0.0.1:3001", "qvac:3001"]) {
    it(`answers to the host ${host}`, async () => assert.equal(await statusFor(host), 404));
  }
  for (const host of ["example.com", "localhost.example.com:3001", "localhost:3001@example.com"]) {
    it(`refuses the host ${host}`, async () => assert.equal(await statusFor(host), 403));
  }

  it("listens on this computer only, unless told otherwise", () => {
    assert.equal(server.address().address, "127.0.0.1");
  });

  it("refuses a body over 2 MB, and accepts one just below", async () => {
    const send = (size) => fetch(`${base}/retrieve`, {
      method: "POST", body: JSON.stringify({ workspace: "c1", question: "a".repeat(size) }),
    });
    assert.equal((await send(2 * 1024 * 1024)).status, 413);
    assert.equal((await send(2 * 1024 * 1024 - 100)).status, 200);
  });

  it("keeps an accented letter that arrives in two pieces", async () => {
    const body = Buffer.from(JSON.stringify({ question: "Perché?", workspace: "course_1" }));
    const cut = body.indexOf(0xc3) + 1; // between the two bytes of the letter
    const req = request(`${base}/retrieve`, { method: "POST" });
    const answered = new Promise((resolve, reject) => req.on("response", resolve).on("error", reject));
    req.write(body.subarray(0, cut));
    await sleep(50);
    req.end(body.subarray(cut));
    (await answered).resume();
    assert.equal(retrieveChunks.mock.calls.at(-1).arguments[0], "Perché?");
  });
});
