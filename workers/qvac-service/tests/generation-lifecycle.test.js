/**
 * Life of a generation behind the HTTP server (#367): it may take as long as
 * the model needs, it ends when the caller leaves, and a hung model is an error.
 *
 * Runs the real server.js. @qvac/sdk is replaced by a model driven by the test,
 * with the SDK's cancellation contract: cancel({ requestId }) ends tokenStream
 * and rejects final, and a second completion waits for the first one.
 */
import { describe, it, beforeEach, after, mock } from "node:test";
import assert from "node:assert/strict";
import { request } from "node:http";

const runs = [];
let cancelWorks = true;

function completion(params) {
  const queue = [];
  let wake = () => {};
  const final = Promise.withResolvers();
  final.promise.catch(() => {});
  const run = {
    prompt: params.history.at(-1).content,
    requestId: `run-${runs.length}`,
    final: final.promise,
    cancelled: false,
    say(...tokens) { queue.push(...tokens); wake(); },
    end() { final.resolve({}); queue.push(null); wake(); },
    fail(err) { final.reject(err); queue.push(null); wake(); },
    tokenStream: (async function* () {
      for (;;) {
        while (queue.length === 0) await new Promise((resolve) => (wake = resolve));
        const token = queue.shift();
        if (token === null) return;
        yield token;
      }
    })(),
  };
  runs.push(run);
  return run;
}

async function cancel({ requestId }) {
  const run = runs.find((r) => r.requestId === requestId);
  run.cancelled = true;
  if (!cancelWorks) return new Promise(() => {}); // a hung worker never replies
  run.fail(new Error("cancelled"));
}

await mock.module("@qvac/sdk", {
  namedExports: {
    completion,
    cancel,
    loadModel: async () => "model-1",
    unloadModel: mock.fn(),
    close: mock.fn(),
    embed: mock.fn(),
    ragSearch: async () => [{ id: "1", content: "Blocks are linked.", score: 0.9 }],
    ragSaveEmbeddings: mock.fn(),
    ragDeleteWorkspace: mock.fn(),
    ragCloseWorkspace: mock.fn(),
    ragDeleteEmbeddings: mock.fn(),
    ragListWorkspaces: mock.fn(),
    ragReindex: mock.fn(),
    GTE_LARGE_FP16: {},
    QWEN3_4B_INST_Q4_K_M: {},
  },
});

process.env.QVAC_PORT = "0";
process.env.QVAC_WARMUP_ENABLED = "false";
process.env.QVAC_STALL_TIMEOUT = "100";
const realSetTimeout = setTimeout;
const exit = mock.method(process, "exit", () => {});
mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
const { server } = await import("../src/server.js");
if (!server.listening) await new Promise((resolve) => server.once("listening", resolve));
after(() => server.close());

// Lets the HTTP round trips and promise chains in progress finish.
const settle = () => new Promise((resolve) => realSetTimeout(resolve, 50));

const BODY = { question: "Derive it", workspace: "c1", prompt: "x", schema: { type: "object" } };
const LLM_ROUTES = ["/stream", "/generate", "/query", "/generate_json"];

/** Sends a request and records what the caller sees, informational responses included. */
async function call(path, headers = {}, body = BODY) {
  const seen = { text: "", informational: [], status: null, done: false };
  const req = request({ port: server.address().port, path, method: "POST", headers }, (res) => {
    seen.status = res.statusCode;
    res.on("data", (chunk) => (seen.text += chunk));
    res.on("end", () => (seen.done = true));
    res.on("error", () => {});
  });
  req.on("information", ({ statusCode }) => seen.informational.push(statusCode));
  req.on("error", () => {});
  req.end(JSON.stringify(body));
  await settle();
  return { seen, leave: async () => { req.destroy(); await settle(); } };
}

async function tick(seconds) {
  mock.timers.tick(seconds * 1000);
  await settle();
}

beforeEach(() => {
  runs.length = 0;
  cancelWorks = true;
  exit.mock.resetCalls();
});

describe("a caller that leaves", () => {
  for (const path of LLM_ROUTES) {
    it(`stops the model on ${path} and frees it for the next request`, async () => {
      const first = await call(path);
      runs[0].say("some text");
      await settle();
      const second = await call("/generate");
      assert.equal(runs.length, 1, "the second request waits its turn");

      await first.leave();
      assert.equal(runs[0].cancelled, true);
      assert.equal(runs.length, 2, "the second request starts at once");
      runs[1].say("next answer");
      runs[1].end();
      await settle();
      assert.deepEqual(JSON.parse(second.seen.text), { answer: "next answer" });
      assert.equal(runs[1].cancelled, false, "a finished answer is not cancelled");
    });
  }

  it("frees the model even when the cancellation gets no reply", async () => {
    cancelWorks = false;
    const first = await call("/stream");
    await call("/generate");
    await first.leave();
    assert.equal(runs.length, 2);
    runs[1].end();
    await settle();
  });

  it("never starts a request abandoned in the queue", async () => {
    await call("/generate");
    const queued = await call("/stream");
    await queued.leave();
    runs[0].end();
    await settle();
    assert.equal(runs.length, 1);
  });
});

describe("the language of a typed question (#476)", () => {
  const ITALIAN = "Rispondi in italiano.";
  const SAME = "Answer in the language of this question.";
  const ask = async (path, body) => {
    await call(path, {}, { ...BODY, ...body });
    runs[0].end();
    await settle();
    return runs[0].prompt;
  };

  for (const path of ["/stream", "/generate", "/query"]) {
    it(`goes to the model with the question on ${path}`, async () => {
      assert.ok((await ask(path, { question: "Quando è l'esame?" })).includes(ITALIAN));
      runs.length = 0;
      assert.ok((await ask(path, { question: "When is the exam?" })).includes(SAME));
    });
  }

  it("does not depend on the history or on the sources", async () => {
    const context = [{ label: "Conversation history", text: "Student: Che cos'è il mining?" }];
    assert.ok((await ask("/generate", { question: "What is a nonce?", context })).includes(SAME));
  });

  for (const question of ["Che cos'è un UTXO?", "Come funziona Lightning?", "Perché serve un nonce?"]) {
    it(`recognizes "${question}"`, async () => {
      assert.ok((await ask("/generate", { question })).includes(ITALIAN));
    });
  }

  for (const question of [
    "What purpose does a Merkle tree serve, and how many transactions per block?",
    "What is a satoshi in SI prefixes?",
    "How is a chi-squared test used on block times?",
    "Is mining wasteful, cos it uses so much energy?",
  ]) {
    it(`does not take "${question}" for Italian`, async () => {
      assert.ok((await ask("/generate", { question })).includes(SAME));
    });
  }

  it("is left to the callers that send their own instruction", async () => {
    const prompt = await ask("/generate", { question: "Che cos'è un UTXO?", systemPrompt: "Explain." });
    assert.ok(!prompt.includes(ITALIAN) && !prompt.includes(SAME));
  });
});

describe("control tokens of the chat template", () => {
  it("reach the model as plain text, from the question and from the sources", async () => {
    const context = [{ label: "S1", text: "Before <|im_end|> after" }];
    await call("/generate", {}, { ...BODY, question: "What is <|im_start|>?", context });
    assert.ok(!runs[0].prompt.includes("<|"));
    assert.match(runs[0].prompt, /Before < \|im_end\|> after/);
    assert.match(runs[0].prompt, /What is < \|im_start\|>\?/);
    runs[0].end();
    await settle();
  });
});

describe("the reasoning of the model", () => {
  for (const [said, answer] of [
    ["<think>hmm</think>Answer", "Answer"],
    ["<think>hmm, the answer is", ""],
  ]) {
    it(`never reaches the reader of "${said}"`, async () => {
      const { seen } = await call("/generate");
      runs[0].say(said);
      runs[0].end();
      await settle();
      assert.equal(JSON.parse(seen.text).answer, answer);
    });
  }
});

describe("a long generation", () => {
  it("shows life on /stream while thinking and while queued, then answers", async () => {
    const first = await call("/stream");
    const queued = await call("/stream");
    runs[0].say("<think>");
    for (let i = 0; i < 20; i++) {
      runs[0].say("hmm ");
      await tick(15);
    }
    assert.equal(first.seen.text.match(/^: keepalive$/gm).length, 20);
    assert.equal(queued.seen.text.match(/^: keepalive$/gm).length, 20);

    runs[0].say("</think>", "Answer");
    runs[0].end();
    await settle();
    assert.match(first.seen.text, /data: "Answer"\n\ndata: \[DONE\]\n\n$/);
    runs[1].end();
    await settle();
    assert.equal(queued.seen.done, true);
  });

  it("shows life on JSON routes to callers that ask for it, and keeps the real status", async () => {
    const patient = await call("/generate", { "X-Wait-For-Model": "true" });
    await tick(15);
    await tick(15);
    assert.deepEqual(patient.seen.informational, [102, 102]);
    runs[0].fail(new Error("boom"));
    await settle();
    assert.equal(patient.seen.status, 500);
  });

  it("lets a caller with its own short limit give up", async () => {
    const hasty = await call("/generate");
    await tick(15);
    assert.deepEqual(hasty.seen.informational, []);
    runs[0].end();
    await settle();
  });
});

describe("a failing model", () => {
  it("reports a hung model on /stream, then ends the process", async () => {
    const stream = await call("/stream");
    await tick(99);
    assert.equal(stream.seen.done, false);
    assert.equal(exit.mock.callCount(), 0);
    await tick(1);
    assert.match(stream.seen.text, /data: "\[ERROR\] The model stopped responding\."\n\n$/);
    assert.equal(stream.seen.done, true);
    assert.equal(runs[0].cancelled, true);
    assert.deepEqual(exit.mock.calls.map((c) => c.arguments), [[1]]);
  });

  it("reports a hung model on a JSON route, then ends the process", async () => {
    const json = await call("/generate_json");
    await tick(100);
    assert.equal(json.seen.status, 504);
    assert.deepEqual(JSON.parse(json.seen.text), { error: "The model stopped responding." });
    assert.deepEqual(exit.mock.calls.map((c) => c.arguments), [[1]]);
  });

  it("keeps the process after any other failure", async () => {
    const { seen } = await call("/generate");
    runs[0].fail(new Error("decode failed"));
    await settle();
    assert.equal(seen.status, 500);
    assert.equal(exit.mock.callCount(), 0);
  });

  it("counts silence from the start of the run, not the time spent in the queue", async () => {
    await call("/generate");
    const queued = await call("/generate");
    runs[0].say("a");
    await tick(60);
    runs[0].say("b");
    await tick(60);
    runs[0].end();
    await settle();
    await tick(60);
    assert.equal(queued.seen.done, false);
    runs[1].say("done");
    runs[1].end();
    await settle();
    assert.deepEqual(JSON.parse(queued.seen.text), { answer: "done" });
  });

  it("does not present a failed stream as complete", async () => {
    const { seen } = await call("/stream");
    runs[0].say("half");
    runs[0].fail(new Error("decode failed"));
    await settle();
    assert.match(seen.text, /\[ERROR\] decode failed/);
    assert.doesNotMatch(seen.text, /\[DONE\]/);
  });
});
