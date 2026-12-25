import { ModelStalledError, STALL_MS } from "./completion.js";
import { getEmbeddingModelId } from "./models.js";

let tail = Promise.resolve();

/** Id of the loaded embedding model. Without one, server.js answers 503 with this code. */
export function requireEmbeddingModel() {
  const modelId = getEmbeddingModelId();
  if (modelId) return modelId;
  throw Object.assign(new Error("Embedding model not loaded. Try again in a few minutes."), { code: "MODELS_NOT_READY" });
}

/**
 * Gives the embedding model to one task at a time: the SDK refuses a second job.
 * Keep each task short, because a student's search waits for the one before it.
 *
 * @template T
 * @param {(modelId: string) => Promise<T>} task  gets the model loaded when its turn comes
 * @returns {Promise<T>}
 */
export function withEmbeddingModel(task) {
  const job = tail.then(async () => {
    let timer;
    const stalled = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new ModelStalledError()), STALL_MS);
    });
    try {
      return await Promise.race([task(requireEmbeddingModel()), stalled]);
    } finally {
      clearTimeout(timer);
    }
  });
  tail = job.catch(() => {});
  return job;
}
