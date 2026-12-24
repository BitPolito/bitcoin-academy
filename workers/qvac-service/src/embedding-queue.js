import { ModelStalledError, STALL_MS } from "./completion.js";
import { getEmbeddingModelId } from "./models.js";

let tail = Promise.resolve();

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
      return await Promise.race([task(getEmbeddingModelId()), stalled]);
    } finally {
      clearTimeout(timer);
    }
  });
  tail = job.catch(() => {});
  return job;
}
