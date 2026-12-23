/**
 * Readiness with QVAC_LLM_ENABLED=false (#328). Separate file because the
 * variable is read once at import time (see model-warmup.test.js).
 */
import { it, mock } from "node:test";
import assert from "node:assert/strict";

await mock.module("@qvac/sdk", {
  namedExports: {
    loadModel: mock.fn(async () => "emb-1"),
    unloadModel: mock.fn(),
    close: mock.fn(),
    embed: mock.fn(async () => ({ embedding: [0.1] })),
    completion: mock.fn(),
    GTE_LARGE_FP16: {},
    QWEN3_4B_INST_Q4_K_M: {},
  },
});

process.env.QVAC_LLM_ENABLED = "false";
const { initModels, getModelStatus } = await import("../src/models.js");

it("is ready without an LLM when generation is disabled", async () => {
  await initModels();

  assert.deepEqual(getModelStatus(), {
    status: "ready",
    models: { embedding: "ready", llm: "disabled" },
  });
});
