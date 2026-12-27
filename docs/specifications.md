# BitPolito Academy — Functional Requirements

> **Status:** current as of the project realignment (supersedes the earlier PDF specification).
> Each requirement carries a verified implementation status. See [`overview.md`](overview.md) for
> vision and architecture.

## Status legend

| Badge | Meaning |
|---|---|
| ✅ **Implemented** | Present in the codebase and working as specified |
| 🟡 **Partial** | Implemented in part, or implemented differently from the original specification |
| 🔴 **Not implemented** | Scaffolding only, or absent |

Requirements 1–20 are the original specification. Requirements 21–27 document capabilities that
exist in the product but were never captured in the historical specification.

---

## Part I — Original requirements

### 1. Course workspace creation and document ingestion — ✅ Implemented

The system must allow users to create a dedicated course workspace and upload course materials,
including at least PDF and PPTX files. Each uploaded file must be associated with a specific course
and tracked as an individual document.

**Implementation.** Courses are created via the courses API and each becomes an isolated workspace
keyed by `course_id`. Upload accepts PDF, PPTX and DOCX (DOCX exceeds the original requirement).
Every file is persisted as a `CourseDocument` row with its own lifecycle.

---

### 2. Multi-file upload and per-file tracking — ✅ Implemented

The system must support multi-file upload with per-file lifecycle tracking, exposing upload
progress, backend processing status, success/failure state, a retry option, and clear error
messages.

**Implementation.** The upload component tracks each file until it is uploaded, two at a time; from
then on the document list follows its processing. A file over the limit of uploads per minute waits
one minute and is sent again. The browser asks before it closes or reloads the page while files are
still waiting or being sent; opening another page of the site does not stop them. The documents API
exposes processing status per document, supports retry and deletion, and surfaces actionable errors. A
processing panel and progress indicator render the state in the course workspace. Its numbers and
filters cover every document of the course.

`POST /api/documents/{id}/retry` accepts only a document that failed and answers `409` for any other.
"Reindex all" processes every document of the course again, whatever its state, including one left in
`processing` because its job was lost.

Changing course material is restricted to the course owner, instructors and admins: uploading a
document, retrying or re-indexing it, deleting it, and re-indexing a whole course
(`POST /api/courses/{id}/reindex`) return `403` for any other student. Enrolled students have read
access to the material (document list, status, detail, preview, structure and original file), and the
course workspace hides the upload panel, "Reindex all", "Students", "Review" and the per-document
delete action from them.

Deleting a document removes its original file, its extracted text, its BM25 entries and its QVAC
vectors, and clears the cached answers of the course. If QVAC does not confirm, the deletion still
succeeds and a warning is logged: retrieval drops any chunk whose document no longer exists. A text
that several documents share is stored once in QVAC, stays until all are deleted and is cited from one
that still exists. Reindexing a document replaces its vectors.

---

### 3. Document parsing and normalization — ✅ Implemented

The system must parse uploaded materials into a structured internal representation preserving
extracted text, page/slide segmentation, document hierarchy, source anchors, and enough structure
for downstream chunking, retrieval, and source-grounded UI.

**Implementation.** `pymupdf4llm` (PDF, page-chunked), `python-pptx` (per slide) and DOCX parsers
feed a normalisation stage. Tables in all three formats are kept in document order as Markdown rows. Parser-specific artefacts (LaTeX running headers, typesetting noise,
OCR noise) are cleaned. Docling is available as an opt-in parser — see requirement 25.

---

### 4. Structured document storage — ✅ Implemented

Parsed and normalized content must be stored so it can be inspected and reused by downstream
components, supporting both backend processing and UI-level source inspection.

**Implementation.** A normalized document schema is persisted and exposed through debug endpoints
(`/documents/{doc_id}/parsed`, `/documents/{doc_id}/chunks`) and a document preview page.

---

### 5. Hierarchical chunking — ✅ Implemented

Normalized content must be split into hierarchical chunks enriched with metadata: course, document,
section, page/slide, chunk identifier, chunk type.

**Implementation.** Parent-child hierarchical chunking with configurable overlap. Child chunks are
used for retrieval precision; parents provide context at generation time via parent expansion. All
required metadata fields are carried, plus dedicated chunk types (including formula/code blocks and
`past_exam`). A paragraph, code block or formula under 25 words is joined to the text before it, or after it
when it opens the section, in the same section and on the same page, so that its citation names the right
page. The result is a paragraph, or a table when it holds one; both are indexed by meaning. A text
without such a neighbour, for example a definition of one line, is a passage of its own with its heading.
When the search passage before a short text is full, the short text is indexed with the last words of that
passage. Separators, lone symbols and lone page numbers are dropped, and so is a heading without text. A
figure caption under 25 words that stands alone is dropped too; a longer one is stored, but is not a search
result. A file with nothing else is refused. A slide is kept from 3 words
besides its title, so short slides stay searchable under their own number; slides with only a title,
and repeated date, footer and slide number fields, are not indexed.

---

### 6. Retrieval-ready indexing — ✅ Implemented

Chunks must be indexed to support semantic retrieval and metadata-aware filtering, compatible with
the RAG pipeline and local execution constraints.

**Implementation.** Chunks are written as JSONL to the QVAC ingest directory and indexed into a
per-course QVAC workspace with a sidecar metadata map.
QVAC runs one ingestion batch at a time. If the upload worker retries an indexing request
while that same batch is running, both requests receive the result of the original batch.
When a document is processed again, its passages, keyword index and vectors are replaced by those of the
last run. The sources of the lessons follow their text to its new passages, and a source whose text is gone
is removed from the lesson. A failed run does not remove passages. While QVAC is unreachable, the earlier vectors stay
until the semantic index is retried.
Documents with a pending or failed semantic index are shown as keyword-only in the workspace.

---

### 7. Retrieval over course materials — ✅ Implemented

Given a user request, the system must return the most relevant candidate chunks and preserve their
source metadata.

**Implementation.** Dense retrieval over the course workspace returns chunks with full citation
metadata (document, page, slide, section, chunk and parent ids).

---

### 8. Retrieval refinement and evidence-pack assembly — 🟡 Partial

The system must refine retrieved candidates through ranking/reranking, redundancy removal,
evidence-pack assembly, and preservation of source anchors.

**Implementation.** All refinement primitives exist and are implemented to a high standard:
deduplication, action-specific boosting, cross-encoder reranking, MMR diversification, token-aware
truncation, parent expansion, and contextual compression.

Both the study actions and the conversational path run one shared pipeline
(`app/rag/retriever.py`): dense QVAC retrieval and BM25 sparse retrieval over a
`RAG_RETRIEVE_K` candidate pool, normalised fusion, cross-encoder reranking, MMR down to `RAG_TOP_K`,
and parent expansion. Action-specific boosting and two-hop retrieval stay in the study layer;
compression and the context token budget stay in the chat layer. For `compare` and `derive`, a
question that names two sides ("A vs B", "difference between A and B") gives one search for each
side, and each side gets half of the evidence budget. Every selected passage reaches the model with its
short text; the best ones get the text of their whole section instead, while it fits in one budget of
3200 tokens.

QVAC keeps the vectors in a TurboVec index (`workers/qvac-service/qvac.config.json`), which gives the
same results every time the same documents are ingested. The index `@qvac/rag` uses without this
setting searches 3 groups of vectors out of 16, formed from a random start. The old index
of a course is not used after the change and is deleted at the first ingest or deletion, so keyword
search works alone until "Reindex all".

QVAC keeps the citation data of a course in `{course_id}_turbovec.json` and replaces it in one step,
so an interrupted write loses nothing. While that file is damaged, only the keyword search finds
passages. The next document indexed is marked "Semantic indexing failed" and the damaged file is set
aside as `{course_id}_turbovec.json.damaged`. The index then starts again from empty, so the course
needs "Reindex all". If "Reindex all" itself finds the damage, its first document fails and needs one
more reindex.

The keyword index of a course records the version of the tokenizer that built it. After a tokenizer
change, an older index is rebuilt in memory from its saved corpus until the next ingest saves a new
one, so courses need no reindex. The index files are replaced in one step, so an interrupted ingest
leaves the earlier index. If the saved corpus cannot be read, the ingest ends in error and the file is
kept: the index is never rebuilt from one document.

**Gap.** The quality improvement for the study actions has not yet been measured with the RAG
evaluation suite (`services/ai/tests/test_rag.py`); no before/after numbers are recorded.

---

### 9. Evidence-pack contract — ✅ Implemented

A consistent intermediate structure must represent the final retrieval context, including the
original query, selected passages, final ordering, deduplicated passages, section/document
metadata, and citations or source anchors.

**Implementation.** The evidence pack is an explicit, well-modelled contract carrying query,
action, ranked chunks, candidate count, ordering, deduplicated passages, token estimate, truncation
flag, and source list. Each chunk carries a citation anchor. It also renders the numbered
`[ref_N]` context block consumed by generation.

---

### 10. Source-grounded study outputs — ✅ Implemented

Study outputs must be generated only from retrieved and filtered evidence, supporting at least
concept explanations, section summaries, open questions, quiz questions, and oral-exam prompts.

**Implementation.** All five output types are supported, plus derivations and comparisons. Prompts
instruct the model to answer using only the provided context and to state explicitly when the
answer is absent from it. When retrieval returns no evidence for an action that requires it, no
generation runs: the action answers "No relevant content found." with no citations, and that
result is not cached, so material uploaded later can answer the same request.

Retrieval failure is distinct from a successful search with no matches. If
retrieval fails, buffered Study requests return
HTTP 503 using the standard error envelope, with `RETRIEVAL_UNAVAILABLE`,
`RETRIEVAL_TIMEOUT`, or `RETRIEVAL_FAILED`. Streaming requests emit an `[ERROR]`
frame followed by `[DONE]`. The Study UI displays the service error and retry
guidance instead of claiming that no course passages matched. Neither failure
path generates an answer or caches the failure. A question in two parts keeps
the evidence of the part that succeeded.

If Study generation fails after streaming begins, the server emits an `[ERROR]`
frame with "Answer interrupted. Please retry." followed by `[DONE]`. A QVAC stream
ending without its completion marker or reporting an error is also a failure.
Partial answers are not cached or reported as completed action results. The UI
marks the partial output interrupted and offers Retry for the same action and
question. A browser connection ending without `[DONE]` also triggers this retry
path instead of silently accepting the truncated answer. A generation that hangs or
breaks before its first token is reported the same way, without a second attempt. If
the QVAC service refuses the stream, the server tries buffered generation once. If that
also fails or returns an empty answer, the stream emits an `[ERROR]` frame with "Answer
generation failed. Please try again." followed by `[DONE]`, and the UI offers the same
Retry. Buffered Study requests return HTTP 503 with `GENERATION_FAILED`. The failure is
not cached, and source passages are never presented as the generated answer. During Quiz and
Oral generation, the UI shows a progress message and displays the practice cards
on completion. Interrupted Quiz and Oral streams display the interruption and
retry option without exposing unfinished questions or answers.

After a reload in the middle of an answer the Study page keeps the thread, marks every unfinished
answer as interrupted and offers Retry for the last one. An action started from the document preview is taken out of the
address when it starts, so a reload or "Back" does not run it again. If the course cannot be
loaded, the page shows the error with Retry.

Lessons and answers are rendered as Markdown. Raw HTML in them stays text, images are replaced by
their description and links by their text and address: the content comes from the model and from
uploaded documents.

Generated course lessons are judged as a whole, including their learning objectives,
glossary definitions and self-check questions, against the complete selected source
passages. Glossary terms absent from those passages require manual review even if
the model judge approves the prose. Unsupported content or unavailable validation
leaves the lesson in `needs_review` rather than automatically publishing it.
The content prompt version invalidates previously generated lesson caches; existing
lessons must be regenerated to receive the updated checks.

---

### 11. Source linking and citation visibility — ✅ Implemented

Explicit links between generated outputs and original source material must be preserved, and users
must be able to inspect and navigate back to the relevant source location.

**Implementation.** The model emits inline `[ref_N]` markers which are parsed back into citation
objects carrying document, page, slide and section. The UI renders citation cards and a source pane
that navigates to the originating passage. An explanation repeats the rule on citations after
the question, because the model can forget it after a long text.
PowerPoint citation links open passages from the cited slide, even when the slide is outside
the initial document preview sample. Older PowerPoint links using a page parameter also
resolve by slide number. The "Chunks" view of a PDF works the same way: it
shows the passages of the cited page, or says that the page has no extracted text.

The preview shows the whole stored text of a document, in groups of 50 passages, with an outline of
all its sections. A passage longer than 10,000 characters is shown in several parts. It reads the
passages saved at ingestion, so documents uploaded earlier need no new ingestion. Separators,
lone symbols, lone page numbers and short lone figure captions are not stored and not shown.
Documents ingested before version 1.0 also miss their paragraphs under 25 words until they are processed again. A citation also carries
the id of its passage: "View in source" opens the group that holds it, marks the cited words and
scrolls to them. When the id is unknown, for example after a new ingestion, or belongs to another
document, the preview opens at the start. The short samples under "Course material" end at a word,
with "…" when the text is cut.

Original uploads are retained after ingestion until their document or course is
deleted. PDF previews fetch the source with the signed-in user's bearer token and
display a temporary browser object URL, preserving the requested page. Object URLs
are released when the preview closes or changes documents. Missing originals
(including files deleted by older ingestion versions) require re-uploading the
document; the viewer shows the error and offers a retry. API framing protections
remain enabled, and original-file responses disable caching.

---

### 12. Study action routing — ✅ Implemented

The system must support explicit study actions rather than generic chat behaviour, and must define
for each action whether retrieval, generation, and source grounding are required.

**Implementation.** A typed action registry declares exactly these properties per action, together
with description, output type and an example query, and is exposed to the frontend. The six
required actions are implemented, plus `derive` and `compare`.

On a short screen the answer keeps a minimum height and the study actions scroll away; the question
field stays on the screen, except on a very short one, such as a phone held sideways.

---

### 13. Minimal request dispatcher — ✅ Implemented

A minimal orchestration layer must route study requests, supporting retrieval-only flows,
retrieval + generation flows, fallback handling on failure, and structured request/response
handling.

**Implementation.** The dispatcher routes by registry metadata, supports a retrieval-only mode for
every action, reports generation failures as errors, validates input, and emits a structured
trace per request.

---

### 14. Course workspace and document management — ✅ Implemented

Users must be able to view uploaded documents, inspect processing and indexing status, navigate
course materials, and inspect parsed or processed outputs.

**Implementation.** The course workspace lists documents with status, exposes a processing detail
panel, a lesson navigator, and a parsed-document preview page.

---

### 15. Past exam ingestion and exam-oriented retrieval support — 🟡 Partial

Past exam material must be ingestible and usable to enrich retrieval, identify recurring or
high-impact topics, and support exam-oriented study flows.

**Implementation.** A `past_exam` chunk type exists and receives a relevance boost for the `quiz`
and `oral` actions, so past-exam content is favoured in exam-oriented flows.

**Gap.** There is no dedicated ingestion flow marking a document as a past exam, and no analysis
that identifies recurring or high-impact topics across exams. Currently the chunk type is not
populated by a user-facing path.

---

### 16. Evaluation and debugging support — ✅ Implemented

The system must expose enough internal visibility to evaluate retrieval quality and debug document
processing: processing status, parsed output samples, chunk samples, retrieval candidates, reranked
results, evidence-pack examples, and parser quality notes.

**Implementation.** A dedicated debug API (parsed output, chunks, retrieval candidates, evidence
packs, pipeline health) is exposed in development, backed by a debug page in the UI. A structured
dispatch trace is logged per request. An end-to-end RAG suite scores curated queries across
categories for baseline comparison.

---

### 17. Local-first execution — ✅ Implemented

The system must be runnable locally without requiring a cloud-only architecture.

**Implementation.** Embeddings and generation run locally through the QVAC service; no external API
key is required. SQLite is the development database. Generation can be disabled entirely for
memory-constrained machines, leaving retrieval fully functional.
Docker downloads the default model files from pinned HTTPS URLs. The native setup continues to
use the QVAC registry; Docker can opt into the registry too, including to reuse an existing cache.

The QVAC service listens as soon as it starts and loads its models in the background. Its
`GET /health` returns `status` (`loading`, `ready` or `failed`) and the state of each model, with
HTTP 200 only when every enabled model is ready and 503 otherwise. A route whose model is not ready
answers 503 with code `MODELS_NOT_READY`, so retrieval works as soon as the embedding model is
loaded. A failed load is logged, reported as `failed` and retried every 30 seconds, also when the
embedding model is loaded again after a failed ingest. At shutdown the service stops taking requests,
gives the running ones 5 seconds, then unloads the models, within Docker's limit of 10 seconds.

The API's `GET /health` reports the same state in `qvac`: `connected`, `loading`, `failed` or
`unreachable`. Study requests that need a model that is not ready return HTTP 503 with
`MODELS_NOT_READY` and chat answers with a message to that effect. When streaming, both send it as an
`[ERROR]` frame, so that the page offers "Retry". None is cached. A document ingested in the meantime is marked `qvac_pending`. The study page
polls this endpoint every 30 seconds and shows a different banner for loading, failed and
unreachable, which clears when the models are ready.

The service has no sign-in. Outside Docker it listens on `127.0.0.1` only, and it answers only to the
host names in `QVAC_ALLOWED_HOSTS`. It refuses course and document ids that are not plain identifiers
(HTTP 400) and bodies over 2 MB (413). The control tokens of the chat template reach the model as plain
text when they are part of a question or of a document.

A generation has no overall time limit. The QVAC service alone decides that the model hangs, after
`QVAC_STALL_TIMEOUT` seconds (600) without a token: it cancels the run and answers with an error
(HTTP 504, or an `[ERROR]` frame when streaming). Then the process ends, because the same engine would
fail the next requests too, and Docker starts it again. Until then a waiting or running request gets a
sign of life every 15 seconds: an SSE comment on `/stream`, and `102 Processing` on the JSON routes
for callers that send `X-Wait-For-Model`. The API gives up after 60 seconds of silence, which means
that the service itself is gone.

The embedding model takes one job at a time too. Searches and ingests share its queue, and an ingest
gives the model back after every 8 texts, so a search made meanwhile waits for one batch and not for
the whole document. A document has an hour for its indexing (`QVAC_INGEST_TIMEOUT`), which starts when
its turn comes. At the end the index of
the course is rebuilt, and a search waits for that too: about 2 seconds for 1,500 texts and 10 for
8,000.

When the caller of a generation route disconnects, the service cancels that run, or drops it if it
is still queued, so the model is free for the next request.

---

### 18. Course isolation — ✅ Implemented

Each course must be kept in a separate workspace so ingestion, retrieval, evidence packs, and
generated outputs remain course-specific.

**Implementation.** `course_id` is the workspace key throughout ingestion, retrieval, caching and
dispatch, with per-course indexes and metadata files.

---

### 19. Compatibility with QVAC-backed RAG workflows — ✅ Implemented

The system must be compatible with the QVAC-based RAG layer, with product-level logic defined above
the lower-level RAG utilities.

**Implementation.** The QVAC service exposes narrow retrieval and generation primitives; action
routing, evidence-pack structure and grounding behaviour live in the Python layer above it.

---

### 20. Extensibility for future study features — 🟡 Partial

The system must be structured so future features can be added without redesigning the core
ingestion, retrieval, and evidence-pack pipeline.

**Implementation.** The action registry, evidence-pack contract and layered service design make new
study actions and features straightforward to add.

**Gap.** The duplicated retrieval paths (requirement 8) mean retrieval improvements must currently
be applied twice, which works against extensibility until consolidated.

---

## Part II — Requirements not present in the historical specification

These capabilities exist in the product and are officially in scope, but were never specified.

### 21. Authentication, authorization and account security — ✅ Implemented

The system must authenticate users and protect its endpoints.

**Implementation.** JWT-based authentication with refresh, a token blacklist for revocation,
account lockout after repeated failures, `admin`/`student` roles, rate limiting, security headers
and audit middleware. Development accounts are seeded automatically, and seeding refuses to run
when `ENVIRONMENT=production`.

If Redis goes offline while an authenticated request is checking token or token
family revocation, the API stops the request and returns HTTP 503 with
`SESSION_VALIDATION_UNAVAILABLE`. The client can retry after Redis recovers.
A Redis that does not answer counts as offline after one second. The same holds when Redis is
offline while the API starts: with `REDIS_URL` set, sessions and lockouts are never kept in the
memory of one process.

NextAuth login and token refresh use the shared API base URL. In Docker,
`API_BASE_URL=http://api:8000/api` routes these server requests to the API service.
Only a refused refresh signs the user out: after a network error, HTTP 429 or 5xx the
session is kept and the next session read tries again.
The web app takes the lifetime of the access token from `expires_in`, which the API sends at sign-in
and at every refresh, so `ACCESS_TOKEN_EXPIRE_MINUTES` is set in the API only. It renews the token one
minute before the end, or halfway through a lifetime shorter than two minutes.
In the browser, `withRenewal` in `lib/api.ts` handles an access token that expires while a page
stays open: a request refused with HTTP 401 renews the session once and is sent again. This is
safe because every protected endpoint checks the token before it acts.
The pages do not ask for the session again when the user comes back to the tab: one failed request
would show them to a signed-in user as to a visitor, and lose what they typed.
When the user signs out in another tab, the Study page opens the sign-in page, which then comes
back to the same address. It first asks the server whether the session ended, because NextAuth
reports a lost connection in the same way.

Requests without a valid token are rate-limited by client address. Sign-up, login and token
refresh each allow 120 requests a minute per address, so that a class behind one public address
can sign in together. In Docker the API accepts `X-Forwarded-For` only from Caddy and the web
server, which have fixed addresses in the Compose network; for any other sender it counts the
address of the connection. Do not publish the port of `web` in production: its clients could
then choose the address that the API counts. With a CDN or load balancer in front of Caddy, set
Caddy's `trusted_proxies`, or all users count as one.

The authenticated top bar offers Sign out using the existing NextAuth session flow. The initials
next to it open the account page, where users change their password or delete their account:

- **Change the password.** It needs the current one. The user's other sessions end, this one stays.
- **Recover a forgotten password.** The login page links to a form that asks for the address. If an
  account has it, an email brings a link that works once and for 30 minutes. The answer is the same
  without an account, and an address gets at most 3 emails in 30 minutes. Setting the new password ends
  every session and the lockout. Without the SMTP settings the form says that recovery is not
  available, and there is no other way to set a forgotten password. After the change, the sign-in
  leads to the page the visitor had asked for, such as an invitation, if the link is opened in the
  same browser.
- **Delete the account.** It needs the password and cannot be undone. Quiz attempts, progress,
  badges, enrolments and certificates are deleted, so the codes of those certificates stop being valid. The
  courses the user created stay online without an owner: only instructors and admins can manage
  them. Ratings of answers stay, because they do not say who gave them. The only administrator
  cannot delete their account.

Wrong passwords on the account page count for the same lockout as the login. Redis keeps the time
from which older tokens of a user are refused.

Login distinguishes account lockout from general request throttling without promising
a retry in seconds; server diagnostics are not shown in the login error.

CORS permits `PATCH` requests from configured frontend origins so course, outline
and lesson edits can pass browser preflight checks. The editing endpoints still
require authentication and the right to manage the course (see below).

Any signed-in user can create a course and becomes its owner. The owner can run the whole course
builder in it: rename and delete the course; upload, retry, reindex and delete documents; generate
and edit the outline; generate, edit, approve and publish lessons, drafts included; and build chapter
tests. Instructors and admins can do the same in every course. A course without an owner is open to
instructors and admins only. Courses are not moderated.

**Who can read a course.** Its owner, the enrolled students, instructors and admins. Everybody else
gets the `404` of a course that does not exist, so an id reveals nothing. The rule covers everything
in a course: details, documents and their files, lessons, search, study actions, chat, quizzes,
chapter tests, progress, feedback, generation runs, claiming a certificate and the debug endpoints.
Enrolled students see the documents and the published lessons. A student who can no longer read a
course keeps their own attempts and certificates. The public check of a certificate code needs no
sign-in.

**How a student enrols.** Who manages a course chooses one of three settings, in "Students" on the
course page:

| Setting | Who sees the course in the list | How a student enrols |
|---|---|---|
| Private (default) | Owner and enrolled students | Nobody new can |
| With the link | Owner and enrolled students | Opens the link of the course, also shown as a QR code, and confirms |
| Open | Every signed-in user | Presses "Enrol" in the list |

Instructors and admins see every course. Before enrolling, the list shows only the title and the
description of an open course (`can_read` is `false`). The link (`/join/{code}`) names the course and
asks to confirm; a visitor who is not signed in signs in or signs up first and comes back to it. A
wrong link, a replaced one and the one of a private course get the same `404`, and a user can try 20
links per minute. The link keeps working while the course is open.

Who manages the course sees the name and email address of the enrolled students, and can remove one
or replace the link. The page tells students this before they enrol; those enrolled by the migration
were not told. Changing the setting or the link keeps the students already enrolled. Making a course
private discards its link. A removed student can enrol again while the course is open, or
with a link that still works: replace the link to prevent it. Only who manages the course receives
the link from the API.

Migration `0012` makes every existing course private and enrols the students who already have
progress, attempts or a certificate in it. Instructors and admins are not enrolled.

Reading uses `require_course_reader` and `check_course_reader` in
`app/middleware/course_access.py`. `tests/integration/test_course_access.py` takes the endpoints from
the OpenAPI schema and fails when one that takes the id of a course, or of something inside it, does
not check who is asking.

The endpoints that change a course use one check, `require_course_manager` in the same file, which
finds the course on the server from the course, document, chapter or lesson id in the URL.
Uploads are limited to 50 MB per file and 10 per minute per user; retry, reindex, outline generation
and content generation are also limited to 10 per minute per user. DOCX and PPTX files are limited
once unpacked too, to 10 MB of XML, SVG images included, and 100 MB in total.
`tests/integration/test_course_manager_authorization.py` asserts the result for the owner, another
student, both reviewer roles and an anonymous caller on each endpoint.

These endpoints use the shared authentication dependency before checking the
right to manage the course. Invalid, expired or revoked credentials return `401`
without changing documents or scheduling ingestion work.

Endpoint protection is asserted structurally rather than by convention:
`tests/integration/test_authorization_matrix.py` derives the endpoint list from the live OpenAPI
schema, so an endpoint added without authentication fails the build. Endpoints that are deliberately
public are listed explicitly in `PUBLIC_ENDPOINTS`, which makes publishing one a visible decision.

Two defects in this area were found and fixed by that suite: sixteen endpoints across the courses
and documents APIs declared no authentication at all, and logout blacklisted a refresh token whose
`jti` the refresh endpoint never checked — so a revoked token kept minting access tokens until it
expired on its own.

---

### 22. Course structure and study path — ✅ Implemented

The system must model a course as a navigable structure rather than a flat document bag.

**Implementation.** A `Course → Chapter → Lesson` hierarchy with resources, backed by repositories
and exposed through the courses API and lesson navigation UI.

---

### 23. Progress tracking and badges — ✅ Implemented

The system must track study progress and reward milestones.

**Implementation.** Progress is tracked at lesson, chapter and course level, with a progress API and
a badge system (definitions plus per-user awards) rendered in the UI. Course progress is computed
from the current data each time it is shown. It counts only the lessons students can see, meaning
published lessons in published chapters, so drafts do not block completion and a newly published
lesson lowers the percentage.

---

### 24. Assessment: quizzes and chapter tests — 🟡 Partially implemented

The system must let students take quizzes and chapter tests, and must record attempts and scores.

**Implementation.** Generated quizzes, questions, options, attempts and per-answer
records are persisted. Student-facing quiz responses omit correct-answer flags;
submission returns the score, passing result and corrections. Chapter tests have
a learner submission page. The passing threshold comes from `QUIZ_PASSING_SCORE`.

Course-filtered attempt history includes course quizzes, lesson quizzes through
their chapter, and chapter tests through their chapter. It remains restricted to
the authenticated learner's attempts.

The Study source pane links to a saved lesson quiz, which the page reads from
`GET /lessons/{id}/quiz`. Lesson quizzes and chapter
tests share one authenticated answer-submission form, which displays the server's
passing threshold, score and corrections. A missing saved quiz shows an explicit
unavailable state instead of submitting an ad-hoc Study action. After a failed attempt the student
can clear the answers and try again: only answers that are sent count as an attempt.

Students can open and attempt a lesson quiz only when the lesson and its chapter
are published, and a chapter test only when the chapter is published. Otherwise
the API answers `404`. The course owner, instructors and admins can also open unpublished ones.

**Gap.** The **Quiz** action on the study page is separate from all of this. It streams plain
text from the model (`POST /courses/{course_id}/study/stream`), and the browser parses that text
into question cards (`StudyOutput.tsx`). It creates no quiz and saves no attempt or score. The API
can generate and save a quiz on a topic (`POST /courses/{course_id}/quizzes/generate`), but the web
app does not call it.

**Quiz question quality (#134).** Lesson quizzes from the course builder and
topic quizzes from `POST /courses/{course_id}/quizzes/generate` generate
questions through an agent harness (`quiz_harness.py`) rather than a single
schema-validated model call. For a target of `N` questions, the harness runs:

1. **Plan** (1 call) — selects `N` `(chunk_id, cognitive_level)` targets from
   the available source passages, spread across distinct passages and
   cognitive levels (recall / application / analysis).
2. **Generate** (up to `N` calls) — one question per target, scoped to that
   target's single source passage.
3. **Critique** (up to `N` calls) — each generated question is checked
   against five criteria: the answer is entailed by the cited source chunk;
   every distractor is plausible but demonstrably wrong; exactly one option
   is defensible; the question is not answerable from general knowledge
   alone; the question does not duplicate another already accepted into the
   same quiz. A critique failure is recorded by the specific criterion it
   failed.
4. **Repair** (up to `2N` calls) — a question that fails critique is
   regenerated once, with the failed criteria fed back as explicit feedback,
   then re-critiqued. A question whose only fault is that general knowledge can
   answer it is kept: introductory lessons would have no quiz otherwise. Any other
   failure is final.

The loop is bounded by construction at `4*N + 1` calls (17 for the default
`N=4`), never unbounded. Every returned question carries a resolvable source
chunk id, now persisted on the `Question` row as well as in the API payload.
If the harness cannot reach the target count, it returns fewer questions
(or none) rather than malformed output, and reports why in a `trace` object
(targets planned, generated, rejected with reasons, repaired, final count,
calls used/budget), and the worker logs why the model gave no question. When a content run
leaves lessons without a quiz, the review page names them, so they can be regenerated before the
course is published. `POST /courses/{course_id}/quizzes/generate` returns this
`trace` as an additive field alongside the generated quiz; the course-builder
path logs it instead of surfacing it in the UI. A manual review of 20
generated questions against real course material is a follow-up to this
implementation, tracked in #134.

---

### 25. Completion certificates — 🟡 Partially implemented

The system must issue completion certificates and allow public verification by code.

**Implementation.** A student who has completed every published lesson of a course, and passed the
test of every published chapter that has one, can claim a certificate on the study page, which then
shows its code, also after a reload. The study page links to the chapter tests and shows which ones
are still to pass. The grade on the certificate is the average of the best passing scores; without
chapter tests there is no grade. A pass on an earlier version of a test counts. Progress is computed
when the certificate is requested. A certificate that was already issued stays valid when lessons or
tests are added later, and asking again returns the same one. Every course can give certificates,
whoever created it.

`GET /certificates/verify/{code}` is public and ignores letter case. It returns whether the
certificate is valid or revoked, the course name and the issue date, and nothing about the student.
Codes are 16 random hexadecimal characters.

Only admins can revoke a certificate. Deleting a course revokes all of its certificates. A student
whose certificate was revoked cannot get a new one for that course: the request fails with `409`.

**Gap.** The web app has no page to verify a code, only the API does.

---

### 26. Conversational Q&A with history — ✅ Implemented

Beyond explicit study actions, the system must support free-form follow-up questions with
conversational context.

**Implementation.** A chat endpoint accepts conversation history and answers through the full
hybrid retrieval pipeline, with token streaming to the client. The answer is in the
language of the question. See the consolidation note in requirement 8.

---

### 27. Performance, resilience and feedback — ✅ Implemented

The system must avoid recomputing identical work, degrade gracefully, and collect quality signals.

**Implementation.** A cache keyed by query, action and course short-circuits identical requests.
The cache of a course is cleared when a document is ingested, re-indexed or deleted.
An answer that was being written at that moment is shown, but not given to later requests. Chat and
study actions keep separate answers.
Background ingestion runs on a queue. Generation failures are reported with a retry
option and are not cached; retrieval-only mode keeps working without generation.
Students can submit feedback on answer quality, persisted for later analysis.

Only the identical question gets a stored answer, and only from the same course and action. These
are not stored:

- an answer to a follow-up, which depends on the conversation;
- a failure, or an answer without sources;
- the quiz on a topic (`quizzes_api.generate_quiz`): a student who asks again expects new questions,
  and a stored answer has no evidence pack to build them from;
- the generated outlines and lessons, which have their own check on the content (`content_hash`).

Stored answers are shared by the students of a course: no generation reads who is asking.

---

### 28. Manual course-outline editing — ✅ Implemented

Reviewers (the course owner, instructors and admins) must be able to correct a generated course
outline without regenerating it. They can rename, reorder, create and delete chapters and lessons;
move lessons between chapters; and merge or split chapters from the course review page. Every
operation is persisted immediately.

**Implementation.** The review page shows draft and published chapters, so lessons can still be corrected
and chapter tests built after publishing. Outline actions, open to those reviewers only, are applied
transactionally.
Moving a lesson keeps its generated content, quiz relationship and source references intact. Destructive
operations require explicit UI confirmation, and deleting a non-empty chapter requires the API
caller to either confirm cascading deletion or identify a destination chapter. Chapters and
lessons record whether and when a human modified them, and the review UI displays that provenance.

On a phone the review page shows the outline and the lesson in two tabs, and choosing a lesson opens
its tab. Opening another lesson asks first when the text of the current one is not saved. When a generation fails, the page says why in plain words; the exception is in the log only.

Document changes invalidate the outline, if the course has one, without deleting it. Lessons retain source snapshots with
document IDs and content hashes, so deletion and parser-driven chunk changes remain detectable.
Affected lessons and chapters are marked stale, reviewers can accept them or regenerate them, and
human-edited content requires explicit overwrite confirmation. Edits made while a generation run is
in progress are kept, and a run that fails leaves the existing outline unchanged. A lesson that the model bases on no
existing topic is left out. Stale lessons block publication,
and student-facing lesson lists expose published content only.

A generation clears the mark only when it read the present material. When a document is uploaded,
deleted or processed again during the run, the outline, or the lesson that uses it, still asks for a
review.

A course has one generation run at a time: a second request is refused until the first run ends.
The review page follows a run in progress also when it opens or reloads: it shows the progress, keeps
the buttons that start a generation disabled, and at the end reports the result and updates the content.
A generation run ends with the worker that executes it: the queue does not retry it, and the reviewer
starts it again (lessons already written are kept). While a job runs, its worker renews a two-minute
mark in Redis. When the mark expires, the API closes the run the next time the outline or the run is
read.

---

### 29. Server-side study session persistence — ✅ Implemented

Study history must survive logout, a browser change, or a different device — not live only in
`localStorage`, which is lost on cleared site data and never exists on a second device.

**Implementation.** `study_session` and `study_turn` tables persist each study interaction
(question, answer, citations, action, duration, model tier), scoped to one user and one course.
`POST /courses/{course_id}/study` and `/study/stream` accept an optional `session_id`; when given
and owned by the caller, the resulting turn is appended server-side (the streaming path persists
once the stream completes, never a partial answer). `GET/POST/DELETE
/courses/{course_id}/sessions[/{id}]` list, create, fetch and delete sessions, every lookup scoped
to the requesting user and course so a session_id from the wrong course or another user's session
is reported as not-found, never confirmed or leaked. The endpoints answer only users who can read
the course. Citations are stored with `doc_id`, `page`/
`slide`/`section` and `chunk_id`, so a restored turn still resolves to its exact source chunk.
Feedback submitted on a study answer can carry the turn's id (`AnswerFeedback.turn_id`, nullable,
`ON DELETE SET NULL`), tracing the signal back to what was actually asked — see requirement 27.

**Retention.** No automatic expiry: a session persists until the user explicitly deletes it (the
acceptance bar is "nothing is lost," not "everything is kept forever"). Deleting the account or the
course deletes its sessions too. Revisit this once storage volume or privacy
requirements call for a TTL; none have surfaced yet.

**Frontend.** The study workspace lazily creates a server session on first use per course,
tags every study action (buffered or streamed) with it, and keeps only the session's id in
`localStorage`, for each user of the browser, together with what the server does not have: free-form
chat, and older results not imported yet. On load it resumes that session and imports any remaining local results turn by turn.
A result leaves `localStorage` only once the server has stored it, so a failed import is retried on
the next load. A history panel lists, resumes and deletes past sessions for the current course.

**Not yet done.** Only study actions persist — the free-form chat (requirement 26) path is
unaffected. Streamed answers don't return a `turn_id` over SSE, so a streamed turn can't yet be
linked to feedback specifically (study actions have no feedback UI at all yet, buffered or
streamed — only the free-form chat path does).

---

## Summary

| Status | Count | Requirements |
|---|---|---|
| ✅ Implemented | 24 | 1, 2, 3, 4, 5, 6, 7, 9, 10, 11, 12, 13, 14, 16, 17, 18, 19, 21, 22, 23, 26, 27, 28, 29 |
| 🟡 Partial | 5 | 8, 15, 20, 24, 25 |
| 🔴 Not implemented | 0 | — |

The study core specified in Part I is substantially complete. The open work concentrates in two
areas: completing the
assessment and certificate layer (requirements 24 and 25), and building a real past-exam flow
(requirement 15).

---

## Configuration notes

Selected behaviours are configurable and their defaults matter when reading this document:

| Setting | Default | Effect |
|---|---|---|
| Generation enabled | on | Disable for retrieval-only mode on low-memory machines |
| Hybrid/HyDE query expansion | on | Expands the retrieval query |
| Query rewriting | off | Rewrites the raw question before dense retrieval |
| Context compression | off | Trims passages to relevant sentences before generation |
| Contextual chunking | off | Prepends generated context prefixes at ingest time |
| Semantic cache | on | Requires Redis |
| Docling parser | off | Opt-in higher-quality PDF parsing with fallback |

The full variable reference lives in the README and the configuration document.

### Interrupted document ingestion

When the API starts without Redis, documents left in processing are marked as
failed so the user can reindex them. With Redis, the worker owns those jobs and
an API restart leaves their status alone. Compose starts the worker when the
QVAC container starts. The worker waits for QVAC readiness before taking jobs
from Redis, including during a slow first model download.
