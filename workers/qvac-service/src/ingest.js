import { readFileSync, writeFileSync, existsSync, mkdirSync, renameSync } from "fs";
import path from "path";
import { createHash, randomUUID } from "crypto";
import { embed, ragSaveEmbeddings, ragReindex, ragDeleteEmbeddings, ragListWorkspaces, ragCloseWorkspace, ragDeleteWorkspace } from "@qvac/sdk";
import { ModelStalledError } from "./completion.js";
import { requireEmbeddingModel, withEmbeddingModel } from "./embedding-queue.js";
import { reloadEmbeddingModel } from "./models.js";

const INGEST_DIR = process.env.QVAC_INGEST_DIR ?? "/qvac_ingest";
// Texts embedded in one turn of the model: a search waits for one batch, not for the document.
const EMBED_BATCH = 8;
const pendingIngests = new Map();
let ingestTail = Promise.resolve();

function metaPath(workspace) {
  return path.join(INGEST_DIR, `${workspace}_turbovec.json`);
}

function loadMeta(workspace) {
  const p = metaPath(workspace);
  if (!existsSync(p)) return {};
  const text = readFileSync(p, "utf-8");
  try {
    return JSON.parse(text);
  } catch (cause) {
    throw new Error(`The citation data of '${workspace}' is damaged. Use "Reindex all" to rebuild the course index.`, { cause });
  }
}

// A damaged file fails one ingest, so that the course owner sees an error, and is then
// set aside: without it, the next ingests ("Reindex all") build the index from zero.
function refuseDamagedMeta(workspace) {
  try {
    loadMeta(workspace);
  } catch (err) {
    if (err.cause instanceof SyntaxError) renameSync(metaPath(workspace), `${metaPath(workspace)}.damaged`);
    throw err;
  }
}

function saveMeta(workspace, meta) {
  // Create the directory on first use: a missing directory made every ingest
  // fail with ENOENT after the documents had already been embedded.
  mkdirSync(INGEST_DIR, { recursive: true });
  // Replaced in one step: a stop during the write leaves the old file whole.
  const tmp = `${metaPath(workspace)}.tmp`;
  writeFileSync(tmp, JSON.stringify(meta), { flush: true });
  renameSync(tmp, metaPath(workspace));
}

// Ingests and deletions run one at a time: both rewrite the workspace metadata.
function enqueue(task) {
  const job = ingestTail.then(task);
  ingestTail = job.catch(() => {});
  return job;
}

/**
 * Reads a JSONL file from the Python ingestion pipeline and indexes
 * paragraph-level chunks into a QVAC workspace.
 *
 * Only PARAGRAPH chunks are indexed — SECTION and MICRO chunks exist for
 * context expansion in the Python side but are not retrieval units here.
 * This matches the behavior of the old VerilocalEmbedder with ChromaDB.
 *
 * A sidecar `{workspace}_turbovec.json` file in QVAC_INGEST_DIR stores the
 * mapping from QVAC-assigned IDs to citation metadata (page, slide, section,
 * label, doc_id) so that query results can carry full citation information.
 *
 * @param {string}  jsonlPath  absolute path to the *_contingency.jsonl file
 * @param {string}  workspace  workspace name; use course_id for per-course isolation
 * @param {boolean} rebuild    drop the existing workspace before ingesting
 */
export async function ingestFromJsonl(jsonlPath, workspace, rebuild = false) {
  const key = JSON.stringify([workspace, path.resolve(jsonlPath), rebuild]);
  const pending = pendingIngests.get(key);
  if (pending) return pending;

  const job = enqueue(() => indexJsonl(jsonlPath, workspace, rebuild));
  pendingIngests.set(key, job);
  try {
    return await job;
  } finally {
    pendingIngests.delete(key);
  }
}

/**
 * Removes one document's vectors and citation metadata from a workspace.
 * A text shared with another document keeps its vector and is cited from there.
 *
 * @returns {Promise<number>} vectors removed
 */
export function deleteDocument(docId, workspace) {
  return enqueue(() => removeDocument(docId, workspace));
}

async function removeDocument(docId, workspace) {
  // An index made before TurboVec: nothing can cite it, and it still has the text to delete.
  if (!existsSync(metaPath(workspace))) await dropWorkspace(workspace);
  const meta = loadMeta(workspace);
  const ids = [];
  for (const [id, { shared_with = [], ...owner }] of Object.entries(meta)) {
    const [first, ...others] = [owner, ...shared_with].filter((o) => o.doc_id !== docId);
    if (first) {
      meta[id] = others.length ? { ...first, shared_with: others } : first;
    } else {
      ids.push(id);
      delete meta[id];
    }
  }
  // Vectors first: if this fails, the metadata still names their document.
  // The SDK refuses a workspace that does not exist: its vectors are already gone.
  if (ids.length > 0 && (await workspaceExists(workspace))) {
    await ragDeleteEmbeddings({ workspace, ids });
  }
  if (existsSync(metaPath(workspace))) saveMeta(workspace, meta);
  console.log(`[ingest] document '${docId}' removed from '${workspace}': ${ids.length} vectors`);
  return ids.length;
}

async function workspaceExists(workspace) {
  return (await ragListWorkspaces()).some((w) => w.name === workspace);
}

// The SDK refuses to delete an open workspace and to close one that is not open.
async function dropWorkspace(workspace) {
  const existing = (await ragListWorkspaces()).find((w) => w.name === workspace);
  if (!existing) return;
  if (existing.open) await ragCloseWorkspace({ workspace, deleteOnClose: true });
  else await ragDeleteWorkspace({ workspace });
  console.log(`[ingest] workspace '${workspace}' dropped`);
}

async function embedTexts(texts) {
  const documents = [];
  for (let i = 0; i < texts.length; i += EMBED_BATCH) {
    const batch = texts.slice(i, i + EMBED_BATCH);
    await withEmbeddingModel(async (modelId) => {
      const { embedding } = await embed({ modelId, text: batch });
      batch.forEach((content, j) =>
        documents.push({ id: randomUUID(), content, embedding: embedding[j], embeddingModelId: modelId }));
    });
  }
  return documents;
}

async function indexJsonl(jsonlPath, workspace, rebuild) {
  requireEmbeddingModel();

  const lines = readFileSync(jsonlPath, "utf-8")
    .split("\n")
    .filter(Boolean)
    .map((l) => JSON.parse(l));

  // Index all child chunks (paragraph + table) — parent chunks are stored in the Python DB.
  const indexableChunks = lines.filter(
    (c) => (c.chunk_type === "paragraph" || c.chunk_type === "table") && c.text.trim()
  );

  if (!rebuild) {
    refuseDamagedMeta(workspace);
    // Without its metadata, the index is one made before TurboVec: the SDK would keep using
    // it. Without its index, the metadata would be given to the wrong passages.
    if (!existsSync(metaPath(workspace)) || !(await workspaceExists(workspace))) {
      await dropWorkspace(workspace);
      saveMeta(workspace, {});
    }
    // A reindexed document may be parsed differently: a text it no longer has must not be
    // cited, and a text it kept must get the ids and the page of its new chunk.
    for (const docId of new Set(lines.map((c) => c.doc_id))) {
      if (docId) await removeDocument(docId, workspace);
    }
  }

  if (indexableChunks.length === 0) {
    console.warn("[ingest] no indexable chunks found in", jsonlPath);
    return;
  }

  if (rebuild) {
    await dropWorkspace(workspace);
    saveMeta(workspace, {});
  }

  console.log(`[ingest] indexing ${indexableChunks.length} chunks into '${workspace}'...`);

  let processed;
  try {
    const documents = await embedTexts(indexableChunks.map((c) => c.text));
    processed = await ragSaveEmbeddings({ workspace, documents });
    // Stored texts that nothing can cite, from an ingest that stopped before saving the
    // metadata or was made before text_hash: store them again.
    const meta = loadMeta(workspace);
    const unknown = processed
      .filter((p) => p.error === "Document already exists in database" && !meta[p.id]?.text_hash)
      .map((p) => p.id);
    if (unknown.length > 0) {
      const added = processed.filter((p) => p.status === "fulfilled").map((p) => p.id);
      await ragDeleteEmbeddings({ workspace, ids: [...unknown, ...added] });
      for (const id of unknown) delete meta[id];
      saveMeta(workspace, meta);
      processed = await ragSaveEmbeddings({ workspace, documents });
    }
  } catch (err) {
    if (err instanceof ModelStalledError) throw err; // server.js ends the process: a reload would hang too
    console.error(`[ingest] embedding failed for '${workspace}':`, err.message);
    // A failed batch leaves the SDK adapter unusable ("Adapter not initialized")
    // until the model is reloaded. The ingest error still reaches the caller.
    await withEmbeddingModel(reloadEmbeddingModel).catch((reloadErr) =>
      console.error("[ingest] embedding model reload failed:", reloadErr.message),
    );
    throw err;
  }

  // Build qvac_id → citation + BM25 cross-reference metadata.
  const existingMeta = loadMeta(workspace);
  // The SDK stores each text once. Its results list the texts repeated in this
  // batch, then the ones already stored, then the new ones.
  const storedHashes = new Set(Object.values(existingMeta).map((m) => m.text_hash));
  const batchHashes = new Set();
  const [repeated, stored, added] = [[], [], []];
  for (const c of indexableChunks) {
    const text_hash = createHash("sha256").update(c.text).digest("hex");
    const group = batchHashes.has(text_hash) ? repeated : storedHashes.has(text_hash) ? stored : added;
    batchHashes.add(text_hash);
    group.push({
      label: c.citation_label ?? "",
      page: c.citation_page ?? 0,
      slide: c.citation_slide ?? 0,
      section: c.citation_section ?? "",
      doc_id: c.doc_id ?? "",
      chunk_id: c.id ?? "",         // original chunk ID for BM25 cross-reference
      parent_id: c.parent_id ?? "", // parent chunk ID for context expansion
      text_hash,
    });
  }
  const entries = [...repeated, ...stored, ...added];
  processed.forEach((p, j) => {
    const entry = entries[j];
    if (!p.id || !entry) return;
    const owner = existingMeta[p.id];
    if (p.status === "fulfilled") {
      existingMeta[p.id] = entry;
    } else if (owner?.text_hash === entry.text_hash) {
      // Record the other documents with this text, so deleting one keeps the vector.
      const sharedWith = owner.shared_with ?? [];
      if (![owner, ...sharedWith].some((o) => o.doc_id === entry.doc_id)) {
        owner.shared_with = [...sharedWith, entry];
      }
    }
  });
  saveMeta(workspace, existingMeta);

  // The SDK searches only the last 50 vectors added to each of its 16 groups, until a reindex.
  await ragReindex({ workspace });

  console.log(`[ingest] done. processed: ${processed.length}`);
  return processed;
}
