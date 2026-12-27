import os from "node:os";
import {
  loadModel,
  unloadModel,
  close,
  embed,
  completion,
  GTE_LARGE_FP16,
  QWEN3_4B_INST_Q4_K_M,
} from "@qvac/sdk";

const useHttps = process.env.QVAC_MODEL_TRANSPORT === "https";
const EMB_HTTPS = "https://huggingface.co/ChristianAzinn/gte-large-gguf/resolve/f9fa5479908e72c2a8b9d6ba112911cd1e51be53/gte-large_fp16.gguf";
const LLM_HTTPS = "https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/bc640142c66e1fdd12af0bd68f40445458f3869b/Qwen3-4B-Q4_K_M.gguf";
const EMB_SRC = process.env.QVAC_EMB_SRC || (useHttps ? EMB_HTTPS : GTE_LARGE_FP16);
const LLM_SRC = useHttps ? LLM_HTTPS : QWEN3_4B_INST_Q4_K_M;
// Set QVAC_LLM_ENABLED=false to disable LLM generation (retrieval-only mode).
const LLM_ENABLED = process.env.QVAC_LLM_ENABLED !== "false";
// Context window for the LLM. Qwen3-4B supports up to 32K natively; 8192 costs
// ~+0.5 GB of KV cache over the old 4096 default and is required by the course
// builder (outline/lesson generation). Lower to 4096 on RAM-constrained hosts.
const LLM_CTX = parseInt(process.env.QVAC_LLM_CTX ?? "8192", 10);
// A model that is merely *loaded* still pays a one-time cost on its first
// real inference (KV-cache allocation, mmap page faults on the weight file,
// thread-pool spin-up) — the first user of the service would otherwise eat
// that latency. Run one throwaway inference per model right after loading it
// so that cost lands during startup instead of on someone's first answer
// (#328). Set QVAC_WARMUP_ENABLED=false to skip this (e.g. fast dev restarts).
const WARMUP_ENABLED = process.env.QVAC_WARMUP_ENABLED !== "false";

let embeddingModelId = null;
let llmModelId = null;

const LOAD_RETRY_MS = 30_000;
// Per model: "loading" | "ready" | "failed", or "disabled" for the LLM.
const modelStatus = { embedding: "loading", llm: LLM_ENABLED ? "loading" : "disabled" };

export function getModelStatus() {
  const states = Object.values(modelStatus);
  const status = ["failed", "loading"].find((s) => states.includes(s)) ?? "ready";
  return { status, models: { ...modelStatus } };
}

// Never rejects: the server is already listening, so a failed load (typically
// an interrupted download) is reported and retried instead of ending the
// process. The state stays "failed" until a retry succeeds.
async function _loadWithRetry(name, load) {
  for (;;) {
    try {
      await load();
      modelStatus[name] = "ready";
      return;
    } catch (err) {
      modelStatus[name] = "failed";
      console.error(`\n[qvac] loading ${name} model failed, retrying in ${LOAD_RETRY_MS / 1000}s:`, err.message);
      await new Promise((resolve) => setTimeout(resolve, LOAD_RETRY_MS));
    }
  }
}

async function _warmup(label, fn) {
  const started = Date.now();
  try {
    await fn();
    console.log(`[qvac] warmed up ${label} in ${Date.now() - started}ms`);
  } catch (err) {
    // Warmup is a latency optimization, not a correctness requirement — a
    // failed warmup call must not take the server down. The same call will
    // simply run (and fail, if something is really wrong) on first real use.
    console.warn(`[qvac] warmup of ${label} failed (continuing):`, err.message);
  }
}

export async function initModels() {
  await _loadWithRetry("embedding", _loadEmbedding);
  if (LLM_ENABLED) await _loadWithRetry("llm", _loadLlm);
}

async function _loadEmbedding() {
  console.log("[qvac] loading embedding model...");
  embeddingModelId = await loadModel({
    modelSrc: EMB_SRC,
    modelType: "embeddings",
    onProgress: (p) => process.stdout.write(`\r  ${p.percentage.toFixed(0)}%`),
  });
  console.log("\n[qvac] embedding model ready:", embeddingModelId);
  if (WARMUP_ENABLED) {
    await _warmup("embedding model", () => embed({ modelId: embeddingModelId, text: "warmup" }));
  }
}

// llama.cpp starts one thread per core of the machine, not of the container, and
// the threads over the CPU limit make every answer about twice as slow (#516).
function _threadLimit() {
  const cpus = os.availableParallelism();
  return cpus < os.cpus().length ? { threads: cpus } : {};
}

async function _loadLlm() {
  console.log(`[qvac] loading LLM (Qwen3-4B Q4_K_M, ctx_size=${LLM_CTX})...`);
  llmModelId = await loadModel({
    modelSrc: LLM_SRC,
    modelType: "llamacpp-completion",
    modelConfig: { ctx_size: LLM_CTX, ..._threadLimit() },
    onProgress: (p) => process.stdout.write(`\r  ${p.percentage.toFixed(0)}%`),
  });
  console.log("\n[qvac] LLM ready:", llmModelId);
  if (WARMUP_ENABLED) {
    await _warmup("LLM", async () => {
      const result = completion({
        modelId: llmModelId,
        history: [{ role: "user", content: "Hi /nothink" }],
        stream: false,
      });
      await result.text;
      // Without its libraries or driver the runtime leaves the GPU and does not report it.
      console.log(`[qvac] the LLM runs on: ${(await result.stats)?.backendDevice ?? "unknown"}`);
    });
  }
}

export async function shutdownModels() {
  if (llmModelId) await unloadModel({ modelId: llmModelId });
  if (embeddingModelId) await unloadModel({ modelId: embeddingModelId });
  await close();
}

export async function reloadEmbeddingModel() {
  console.warn("[qvac] reloading embedding model...");
  if (embeddingModelId) {
    await unloadModel({ modelId: embeddingModelId }).catch((err) =>
      console.warn("[qvac] unload of the failed embedding model failed:", err.message),
    );
  }
  try {
    embeddingModelId = await loadModel({
      modelSrc: EMB_SRC,
      modelType: "embeddings",
    });
  } catch (err) {
    embeddingModelId = null;
    modelStatus.embedding = "failed";
    _loadWithRetry("embedding", _loadEmbedding); // in the background, never rejects
    throw err;
  }
  console.log("[qvac] embedding model reloaded:", embeddingModelId);
  return embeddingModelId;
}

export function getEmbeddingModelId() { return embeddingModelId; }
export function getLlmModelId() { return llmModelId; }
export function getLlmCtxSize() { return LLM_CTX; }
