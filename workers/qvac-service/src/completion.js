/** Runs completions on the LLM, one at a time, and stops the ones that hang or are abandoned. */
import { withLlmLock, withLlmLockGen } from "./llm-queue.js";

// The only limit on a generation: seconds without a token. It must cover the
// slowest prompt, because the model is silent while it reads one.
export const STALL_MS = Number(process.env.QVAC_STALL_TIMEOUT || 600) * 1000;

export class ModelStalledError extends Error {
  constructor() {
    super("The model stopped responding.");
    this.name = "ModelStalledError";
  }
}

// The tokenizer reads "<|" in a message as the start of a control token of the chat template.
function plainText(history) {
  return history.map((m) => ({ ...m, content: m.content.replaceAll("<|", "< |") }));
}

async function* runCompletion(params, signal) {
  signal?.throwIfAborted(); // abandoned while it waited in the queue
  const { cancel, completion } = await import("@qvac/sdk");

  // Streamed even when the caller wants the whole text: tokens are the proof of life.
  const run = completion({ ...params, history: plainText(params.history), stream: true });

  const interrupted = Promise.withResolvers();
  interrupted.promise.catch(() => {});
  const stalled = () => interrupted.reject(new ModelStalledError());
  const abandoned = () => interrupted.reject(signal.reason);

  let timer = setTimeout(stalled, STALL_MS);
  signal?.addEventListener("abort", abandoned);
  let ended = false;
  try {
    for (;;) {
      const { done, value } = await Promise.race([run.tokenStream.next(), interrupted.promise]);
      if (done) break;
      clearTimeout(timer);
      timer = setTimeout(stalled, STALL_MS);
      yield value;
    }
    ended = true;
    await run.final; // tokenStream also ends normally when the model fails
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", abandoned);
    // Not awaited: a hung worker never replies. The SDK starts the next
    // completion only once this one has stopped.
    if (!ended) {
      cancel({ requestId: run.requestId }).catch((err) =>
        console.warn("[qvac] cancel failed:", err.message),
      );
    }
  }
}

/** Yields the tokens of a completion. Aborting *signal* stops the model. */
export function streamCompletion(params, signal) {
  return withLlmLockGen(() => runCompletion(params, signal));
}

/** Resolves to the whole text of a completion. Aborting *signal* stops the model. */
export function completeText(params, signal) {
  return withLlmLock(async () => {
    let text = "";
    for await (const token of runCompletion(params, signal)) text += token;
    return text;
  });
}
