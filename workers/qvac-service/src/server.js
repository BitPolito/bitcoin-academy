import { createServer } from "http";
import { initModels, shutdownModels, getModelStatus } from "./models.js";
import { ingestFromJsonl, deleteDocument } from "./ingest.js";
import { queryRag, retrieveChunks, generateFromContext, streamFromContext } from "./query.js";
import { generateJson, LlmDisabledError, JsonGenerationError } from "./generate-json.js";
import { ModelStalledError } from "./completion.js";

const PORT = parseInt(process.env.QVAC_PORT ?? "3001", 10);

// Models each route needs before it can answer.
const REQUIRED_MODELS = {
  "/ingest": ["embedding"],
  "/retrieve": ["embedding"],
  "/query": ["embedding", "llm"],
  "/generate": ["llm"],
  "/stream": ["llm"],
  "/generate_json": ["llm"],
};

// How often a waiting caller hears from the service. The API gives up after
// GENERATION_TIMEOUT (qvac_router.py) of silence, which must stay longer.
const HEARTBEAT_MS = 15_000;

// Tells the caller that its request is still queued or running. JSON routes use
// 102 Processing, which keeps the final status free, and only on request:
// callers with a short limit of their own must still time out.
function startHeartbeat(req, res) {
  if (!REQUIRED_MODELS[req.url]?.includes("llm")) return;
  const timer = setInterval(() => {
    if (res.writableEnded) return;
    if (res.headersSent) res.write(": keepalive\n\n");
    else if (req.headers["x-wait-for-model"]) res.writeProcessing();
  }, HEARTBEAT_MS);
  res.on("close", () => clearInterval(timer));
}

// Error for a route whose model is loading or failed to load, or null when it
// can run. A disabled LLM passes: those routes have their own answer for it.
function notReadyError(url) {
  const { models } = getModelStatus();
  const name = REQUIRED_MODELS[url]?.find((m) => ["loading", "failed"].includes(models[m]));
  if (!name) return null;
  const label = name === "llm" ? "language" : name;
  const reason = models[name] === "failed" ? "failed to load, see the QVAC service log" : "is still loading";
  return { error: `The ${label} model ${reason}. Try again in a few minutes.`, code: "MODELS_NOT_READY" };
}

// Workspace and document ids become file names and SDK storage paths.
const SAFE_ID = /^[\w-]+$/;

// Reads the full request body and parses it as JSON.
function readBody(req) {
  return new Promise((resolve, reject) => {
    let data = "";
    req.setEncoding("utf8"); // keeps a character whole when it arrives in two chunks
    req.on("data", (chunk) => (data += chunk));
    req.on("end", () => {
      try { resolve(JSON.parse(data)); }
      catch (e) { reject(new Error("Invalid JSON in request body")); }
    });
    req.on("error", reject);
  });
}

function send(res, status, body) {
  res.writeHead(status, { "Content-Type": "application/json" });
  res.end(JSON.stringify(body));
}

export const server = createServer(async (req, res) => {
  // Aborted when the caller leaves, so the model stops working for nobody.
  const abandoned = new AbortController();
  const { signal } = abandoned;
  res.on("close", () => abandoned.abort());
  try {
    const notReady = notReadyError(req.url);
    if (notReady) return send(res, 503, notReady);
    startHeartbeat(req, res);

    // POST /ingest  { jsonlPath: string, workspace: string, rebuild?: boolean }
    // Called by FastAPI after the Python ingestion pipeline writes a JSONL file.
    if (req.method === "POST" && req.url === "/ingest") {
      const { jsonlPath, workspace, rebuild = false } = await readBody(req);
      await ingestFromJsonl(jsonlPath, workspace, rebuild);
      return send(res, 200, { ok: true });
    }

    // DELETE /documents/{doc_id}?workspace={workspace}
    // Removes one document's vectors and citation metadata. Returns { ok, deleted }.
    if (req.method === "DELETE" && req.url.startsWith("/documents/")) {
      const { pathname, searchParams } = new URL(req.url, "http://localhost");
      const docId = pathname.slice("/documents/".length);
      const workspace = searchParams.get("workspace") ?? "";
      if (!SAFE_ID.test(docId) || !SAFE_ID.test(workspace)) {
        return send(res, 400, { error: "invalid document id or workspace" });
      }
      return send(res, 200, { ok: true, deleted: await deleteDocument(docId, workspace) });
    }

    // POST /query  { question: string, workspace: string, topK?: number, topKGenerate?: number }
    // topK: chunks to retrieve (default 5); topKGenerate: chunks sent to LLM (default = topK).
    // Returns { answer: string, sources: [{ score, snippet, label, page, slide, section, doc_id }] }.
    if (req.method === "POST" && req.url === "/query") {
      const { question, workspace, topK = 5, topKGenerate } = await readBody(req);
      const result = await queryRag(question, workspace, topK, topKGenerate ?? topK, signal);
      return send(res, 200, result);
    }

    // POST /retrieve  { question: string, workspace: string, topK?: number }
    // Dense retrieval only — returns raw chunks for Python-side hybrid search + reranking.
    // Returns { chunks: [{ id, chunk_id, content, score, label, page, slide, section, doc_id, parent_id }] }
    if (req.method === "POST" && req.url === "/retrieve") {
      const { question, workspace, topK = 20 } = await readBody(req);
      const result = await retrieveChunks(question, workspace, topK);
      return send(res, 200, result);
    }

    // POST /generate  { question: string, context: [{ label: string, text: string }],
    //                   systemPrompt?: string, preserveMarkdown?: boolean, enableThinking?: boolean }
    // LLM generation from pre-built parent context — no retrieval.
    // systemPrompt overrides the default; omit to use the BitPolito Academy default.
    // preserveMarkdown: skip _stripMarkdown (pass true for structured study action output).
    // enableThinking: omit /nothink suffix (pass true for DERIVE to use Qwen3 reasoning).
    // Returns { answer: string }
    if (req.method === "POST" && req.url === "/generate") {
      const { question, context = [], systemPrompt = null, preserveMarkdown = false, enableThinking = false } = await readBody(req);
      const result = await generateFromContext(question, context, systemPrompt, { preserveMarkdown, enableThinking, signal });
      return send(res, 200, result);
    }

    // POST /stream  { question: string, context: [{ label, text }], systemPrompt?: string,
    //                enableThinking?: boolean }
    // Server-Sent Events stream — writes tokens as "data: <token>\n\n" until done,
    // and a ": keepalive" comment every 15 s from the moment the request arrives.
    // Client should consume with EventSource or fetch + ReadableStream.
    // Note: preserveMarkdown is not needed here — streaming tokens are never stripped.
    if (req.method === "POST" && req.url === "/stream") {
      const { question, context = [], systemPrompt = null, enableThinking = false } = await readBody(req);
      res.writeHead(200, {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "Transfer-Encoding": "chunked",
      });
      try {
        for await (const token of streamFromContext(question, context, systemPrompt, { enableThinking, signal })) {
          res.write(`data: ${JSON.stringify(token)}\n\n`);
        }
        res.write("data: [DONE]\n\n");
      } catch (err) {
        res.write(`data: ${JSON.stringify("[ERROR] " + err.message)}\n\n`);
      }
      return res.end();
    }

    // POST /generate_json  { prompt: string, schema: object, context?: [{ label?, text }],
    //                        systemPrompt?: string, maxRetries?: number, generationParams?: object }
    // Schema-validated JSON generation (course builder: outlines, lesson metadata, judges).
    // Returns 200 { json, attempts } — json is guaranteed to validate against schema.
    // 422 when the model cannot produce valid JSON after retries (body has errors + raw).
    // 503 when the LLM is disabled (QVAC_LLM_ENABLED=false).
    if (req.method === "POST" && req.url === "/generate_json") {
      const { prompt, schema, context = [], systemPrompt = null, maxRetries, generationParams } = await readBody(req);
      try {
        const result = await generateJson({ prompt, schema, context, systemPrompt, maxRetries, generationParams, signal });
        return send(res, 200, result);
      } catch (err) {
        if (err instanceof LlmDisabledError) {
          return send(res, 503, { error: err.message });
        }
        if (err instanceof JsonGenerationError) {
          return send(res, 422, { error: err.message, errors: err.errors, raw: err.raw, attempts: err.attempts });
        }
        throw err;
      }
    }

    // GET /health — { status: "loading" | "ready" | "failed", models: { embedding, llm } }.
    // 200 only when every enabled model is ready: container health checks use the
    // HTTP status, FastAPI reads the body to tell loading from failed.
    if (req.method === "GET" && req.url === "/health") {
      const health = getModelStatus();
      return send(res, health.status === "ready" ? 200 : 503, health);
    }

    send(res, 404, { error: "not found" });
  } catch (err) {
    if (signal.aborted) return; // nobody left to answer
    console.error("[server] error:", err.message);
    // The model was lost while this request waited for it.
    if (err.code === "MODELS_NOT_READY") return send(res, 503, { error: err.message, code: err.code });
    send(res, err instanceof ModelStalledError ? 504 : 500, { error: err.message });
  }
});

// Docker kills the container 10 seconds after SIGTERM.
const DRAIN_MS = 5_000;
const EXIT_MS = 9_000;

// Stop taking requests, let the running ones finish, then unload the models.
process.on("SIGTERM", async () => {
  console.log("[server] shutting down...");
  setTimeout(() => process.exit(0), EXIT_MS).unref();
  // A connection the API keeps open would bring new requests and hold up the shutdown.
  setInterval(() => server.closeIdleConnections(), 100).unref();
  await new Promise((resolve) => {
    server.close(resolve);
    setTimeout(resolve, DRAIN_MS).unref();
  });
  await shutdownModels().catch((err) => console.error("[server] model unload failed:", err.message));
  process.exit(0);
});

server.listen(PORT, () => {
  console.log(`[qvac-service] listening on http://localhost:${PORT}, models loading`);
});

initModels().then(() => console.log("[qvac-service] all models ready"));
