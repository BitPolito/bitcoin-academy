"""Lesson content generation service — Phase 3 of the course builder.

For each draft lesson:
  1. Load the source parent chunks anchored in lesson.source_refs_json.
  2. Call /generate_json to produce Markdown content + objectives + glossary + self_check.
  3. Run a groundedness judge (second LLM pass) that reads the content and sources,
     returning {faithful: bool, issues: [str]}.
  4. Persist content into Lesson.content; set status "published" or "needs_review".
  5. Generate a lesson quiz (3-4 MCQ) and persist to Quiz/Question/OptionChoice tables.

Caching: content_hash = SHA256(sorted source_refs + lesson.title + CONTENT_PROMPT_VERSION).
If the hash matches the stored one and content is non-empty, the lesson is skipped.

All LLM calls go through qvac_structured.generate_json.
"""
import hashlib
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy.orm import Session

from app.db.models import (
    Chapter,
    ChunkParent,
    GenerationRun,
    GenerationRunStatus,
    Lesson,
    Quiz,
    QuizScope,
)
from app.services import quiz_generation
from app.services.generation_run_service import ends_run, failure_message, now_iso
from app.services.generation_run_service import update_run as _update_run
from app.services.outline_staleness_service import (
    accept_item,
    clear_resolved,
    documents_in_progress,
    source_snapshot,
)
from app.services.qvac_structured import (
    LlmDisabledError,
    StructuredGenerationError,
    generate_json,
)

logger = logging.getLogger(__name__)

CONTENT_PROMPT_VERSION = "v2"

# Max parent chunks to include in the generation context (token-budget guard).
MAX_CONTEXT_CHUNKS = 3

# ---------------------------------------------------------------------------
# JSON schemas
# ---------------------------------------------------------------------------

_CONTENT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": ["content", "objectives", "glossary", "self_check"],
    "properties": {
        "content": {"type": "string"},
        "objectives": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
            "maxItems": 4,
        },
        "glossary": {
            "type": "array",
            "minItems": 0,
            "maxItems": 8,
            "items": {
                "type": "object",
                "required": ["term", "definition"],
                "properties": {
                    "term": {"type": "string"},
                    "definition": {"type": "string"},
                },
            },
        },
        "self_check": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 2,
            "maxItems": 3,
        },
    },
}

_JUDGE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": ["faithful", "issues"],
    "properties": {
        "faithful": {"type": "boolean"},
        "issues": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 0,
            "maxItems": 5,
        },
    },
}

# Quiz generation is owned by the quiz_harness module (plan -> generate ->
# critique -> repair), reached through quiz_generation.generate_quiz_questions
# — shared with the study-page ad-hoc quiz endpoint (see quizzes_api.py).
# Keeping a single generator avoids the free-text-parsing/DB-persisted split
# that used to exist between the two call sites.

# ---------------------------------------------------------------------------
# System prompts
# ---------------------------------------------------------------------------

_CONTENT_SYSTEM = (
    "You are an expert course author at BitPolito Academy. "
    "Write a complete, pedagogically structured lesson from the provided source material.\n"
    "RULES:\n"
    "1. Use ONLY the information in the provided source passages — never inject external knowledge.\n"
    "2. Use only technical terminology present in the provided source passages.\n"
    "3. Cite every factual claim as [ref_N] where N is the 1-based passage index.\n"
    "4. Write 3–5 focused paragraphs: introduction → key concepts → synthesis.\n"
    "5. Do NOT open with generic phrases like 'In this lesson' or 'Based on the context'.\n"
    "6. Objectives: 2–4 specific, measurable learning outcomes (verb + concept).\n"
    "7. Glossary: include only technical terms that appear in the source.\n"
    "8. Self-check: 2–3 concise questions a student should answer after reading."
)

_JUDGE_SYSTEM = (
    "You are a groundedness judge for educational content. "
    "Your task is to verify that the lesson content is faithful to the provided source passages.\n"
    "RULES:\n"
    "1. Check whether claims marked [ref_N] are actually supported by the corresponding passage.\n"
    "2. Flag claims that contradict the source, exaggerate, or introduce information not in the text.\n"
    "3. Minor rephrasing of source text is acceptable if meaning is preserved.\n"
    "4. Check ALL lesson sections, including objectives, glossary definitions, and self-checks, "
    "whether or not they include citation markers.\n"
    "5. Return faithful=true only if every factual claim is supported by the source."
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def compute_content_hash(lesson: Lesson) -> str:
    """SHA256 of (sorted source_refs + lesson.title + prompt_version)."""
    refs: List[str] = []
    if lesson.source_refs_json:
        try:
            refs = json.loads(lesson.source_refs_json)
        except json.JSONDecodeError:
            pass
    payload = json.dumps(sorted(refs)) + lesson.title + CONTENT_PROMPT_VERSION
    return hashlib.sha256(payload.encode()).hexdigest()


_ISSUES_COMMENT_RE = re.compile(r"\n\n<!-- groundedness_issues:\n(.*?)\n-->", re.DOTALL)


def extract_issues(content: str) -> Tuple[str, List[str]]:
    """Split lesson.content into (clean_markdown, groundedness_issues).

    process_lesson() embeds judge issues as an HTML comment so nothing is
    lost, but a comment isn't fit for a student-facing response — the review
    UI (content_api.py) needs the issues as a structured list and the content
    without the comment.
    """
    match = _ISSUES_COMMENT_RE.search(content)
    if not match:
        return content, []
    issues = [
        line[2:].strip() for line in match.group(1).splitlines() if line.strip().startswith("-")
    ]
    clean = content[: match.start()] + content[match.end():]
    return clean, issues


def _load_context(lesson: Lesson, db: Session) -> Tuple[List[str], List[Dict[str, str]]]:
    """Return (source_ref_ids, context_items) for the lesson.

    Context items follow the /generate convention: {"label": str, "text": str}.
    Capped at MAX_CONTEXT_CHUNKS to stay within the 8K token budget.
    """
    if not lesson.source_refs_json:
        return [], []
    try:
        chunk_ids: List[str] = json.loads(lesson.source_refs_json)
    except json.JSONDecodeError:
        return [], []

    chunk_ids = chunk_ids[:MAX_CONTEXT_CHUNKS]
    rows = {
        r.id: r
        for r in db.query(ChunkParent).filter(ChunkParent.id.in_(chunk_ids)).all()
    }
    context_items: List[Dict[str, str]] = []
    used_ids: List[str] = []
    for cid in chunk_ids:
        if cid in rows:
            context_items.append({"label": cid, "text": rows[cid].text, "chunk_id": cid})
            used_ids.append(cid)
    return used_ids, context_items


# ---------------------------------------------------------------------------
# Content generation
# ---------------------------------------------------------------------------

async def _generate_content(
    lesson: Lesson, context_items: List[Dict[str, str]]
) -> Dict[str, Any]:
    """Call /generate_json to produce lesson content + metadata."""
    prompt = (
        f'Write a complete lesson titled: "{lesson.title}".\n'
        f"Description: {lesson.description or lesson.title}\n\n"
        "Produce: lesson content (Markdown with [ref_N] citations), "
        "learning objectives, glossary of key terms, and self-check questions."
    )
    return await generate_json(
        prompt,
        _CONTENT_SCHEMA,
        context=context_items,
        system_prompt=_CONTENT_SYSTEM,
        generation_params={"temp": 0.2},
        task_type="content_gen",
    )


# ---------------------------------------------------------------------------
# Groundedness judge
# ---------------------------------------------------------------------------

async def _judge_groundedness(
    content: str, context_items: List[Dict[str, str]]
) -> Dict[str, Any]:
    """Check that the lesson content is faithful to its source passages."""
    prompt = (
        "Review this lesson content for faithfulness to the provided source passages.\n\n"
        f"LESSON CONTENT:\n{content}\n\n"
        "Check every section, including learning objectives, glossary, and self-check questions. "
        "Are all factual claims supported, including claims without [ref_N] markers? "
        "List any unsupported or exaggerated claims and glossary entries as issues."
    )
    return await generate_json(
        prompt,
        _JUDGE_SCHEMA,
        context=context_items,
        system_prompt=_JUDGE_SYSTEM,
        generation_params={"temp": 0.1},
        task_type="judge",
    )


# ---------------------------------------------------------------------------
# Quiz generation
# ---------------------------------------------------------------------------

async def _generate_quiz_data(
    lesson: Lesson, context_items: List[Dict[str, str]]
) -> Optional[Dict[str, Any]]:
    """Run the quiz_harness plan/generate/critique/repair loop (via
    quiz_generation.generate_quiz_questions) to produce MCQ quiz data."""
    return await quiz_generation.generate_quiz_questions(lesson.title, context_items)


def _persist_quiz(lesson: Lesson, quiz_data: Dict[str, Any], db: Session) -> Optional[str]:
    """Write Quiz / Question / OptionChoice rows linked to the lesson."""
    quiz = quiz_generation.persist_quiz(
        db,
        quiz_data.get("questions", []),
        scope=QuizScope.LESSON,
        title=f"Quiz: {lesson.title[:80]}",
        lesson_id=lesson.id,
    )
    return quiz.id if quiz else None


# ---------------------------------------------------------------------------
# Single-lesson orchestrator
# ---------------------------------------------------------------------------

def _changed_since(initial_content: Optional[str], lesson_id: str, db: Session) -> bool:
    """Whether someone wrote or deleted the lesson during a model call, which takes minutes."""
    stored = db.query(Lesson.content).filter(Lesson.id == lesson_id).first()
    if stored is not None and stored.content == initial_content:
        return False
    logger.info("lesson %s: changed during generation — keeping the stored version", lesson_id)
    return True


async def process_lesson(lesson_id: str, db: Session, replace_edited: bool = False) -> str:
    """Generate content, run groundedness judge, generate quiz for one lesson.

    Returns the final lesson status: "published", "needs_review", or "skipped".
    The lesson is skipped if:
      - it no longer exists
      - its content_hash is unchanged (already generated from the same sources)
      - its content was edited by hand, unless *replace_edited* is set and the edit is
        older than the run
    """
    lesson = db.query(Lesson).filter(Lesson.id == lesson_id).first()
    if lesson is None:
        logger.info("lesson %s: deleted since the run started — skipping", lesson_id)
        return "skipped"

    initial_content = lesson.content
    title = lesson.title  # the row may be gone at the end
    # Naming a lesson clears its hash, and saving an edit during the run sets it again.
    replace = replace_edited and lesson.content_hash is None
    if lesson.is_human_modified and initial_content and not replace:
        logger.info("lesson %s: edited by hand — skipping", lesson_id)
        return "skipped"

    # ---- Cache check ----
    current_hash = compute_content_hash(lesson)
    if lesson.content_hash == current_hash and lesson.content:
        logger.info("lesson %s: cache hit — skipping", lesson_id)
        return "skipped"

    # ---- Load context ----
    since = now_iso()
    in_progress = documents_in_progress(db, lesson.chapter.course_id)
    used_ids, context_items = _load_context(lesson, db)
    read_ids = {source["document_id"] for source in source_snapshot(db, used_ids)}
    if not context_items:
        logger.warning("lesson %s: no source refs — marking needs_review", lesson_id)
        lesson.status = "needs_review"
        db.commit()
        return "needs_review"

    # ---- Content generation ----
    try:
        result = await _generate_content(lesson, context_items)
    except LlmDisabledError:
        raise
    except StructuredGenerationError as exc:
        logger.warning("lesson %s: content generation failed: %s", lesson_id, exc)
        if _changed_since(initial_content, lesson_id, db):
            return "skipped"
        lesson.status = "needs_review"
        db.commit()
        return "needs_review"

    content = result.get("content", "")
    objectives = result.get("objectives", [])
    glossary = result.get("glossary", [])
    self_check = result.get("self_check", [])

    if not content.strip():
        if _changed_since(initial_content, lesson_id, db):
            return "skipped"
        lesson.status = "needs_review"
        db.commit()
        return "needs_review"

    # Assemble every student-visible section before judging it.
    full_content = content

    if objectives:
        obj_lines = "\n".join(f"- {o}" for o in objectives)
        full_content += f"\n\n## Learning Objectives\n{obj_lines}"

    if glossary:
        gloss_lines = "\n".join(f"**{g['term']}**: {g['definition']}" for g in glossary)
        full_content += f"\n\n## Glossary\n{gloss_lines}"

    if self_check:
        sc_lines = "\n".join(f"{i+1}. {q}" for i, q in enumerate(self_check))
        full_content += f"\n\n## Self-Check\n{sc_lines}"

    # The glossary contract requires terms to occur in the source. Enforce it
    # independently of the model judge, which can incorrectly approve additions.
    source_text = " ".join(" ".join(item["text"] for item in context_items).casefold().split())
    glossary_issues = []
    for entry in glossary:
        term = " ".join(entry["term"].casefold().split())
        if not term or not re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", source_text):
            glossary_issues.append(f"Glossary term absent from source: {entry['term']}")

    # ---- Groundedness judge ----
    try:
        verdict = await _judge_groundedness(full_content, context_items)
        faithful = verdict.get("faithful") is True
        issues = list(verdict.get("issues", []))
    except (LlmDisabledError, StructuredGenerationError, httpx.HTTPError) as exc:
        logger.warning("lesson %s: judge failed (%s) — review required", lesson_id, exc)
        faithful = False
        issues = ["Groundedness validation could not be completed; manual review required."]

    issues.extend(glossary_issues)
    faithful = faithful and not issues
    final_status = "published" if faithful else "needs_review"

    if _changed_since(initial_content, lesson_id, db):
        return "skipped"

    # ---- Persist content ----
    if issues:
        issues_lines = "\n".join(f"- {iss}" for iss in issues)
        full_content += f"\n\n<!-- groundedness_issues:\n{issues_lines}\n-->"

    lesson.content = full_content
    lesson.content_hash = current_hash
    lesson.status = final_status
    lesson.source_snapshot_json = json.dumps(source_snapshot(db, used_ids))
    # A source that changed after it was read, or was about to, still asks for a review.
    # The change comes from another session, so read the mark again.
    db.flush()
    db.refresh(lesson, ["is_stale", "stale_at"])
    if lesson.is_stale and (lesson.stale_at or "") < since and read_ids.isdisjoint(in_progress):
        accept_item(lesson)
        clear_resolved(db, lesson.chapter.course_id)
    db.commit()

    # ---- Quiz ----
    try:
        quiz_data = await _generate_quiz_data(lesson, context_items)
        if quiz_data:
            _persist_quiz(lesson, quiz_data, db)
    except LlmDisabledError:
        raise
    except Exception as exc:
        db.rollback()  # otherwise the next commit would save half a quiz
        logger.warning("lesson %s: quiz generation failed: %s", lesson_id, exc)

    logger.info(
        "lesson %s (%s): status=%s faithful=%s",
        lesson_id,
        title[:40],
        final_status,
        faithful,
    )
    return final_status


# ---------------------------------------------------------------------------
# Course-level orchestrator
# ---------------------------------------------------------------------------

@ends_run
async def generate_course_content(
    course_id: str,
    db: Session,
    run_id: str,
    lesson_ids: Optional[List[str]] = None,
) -> None:
    """Process draft lessons for a course sequentially.

    If *lesson_ids* is given, only those lessons are processed and each has
    its content_hash cleared first — this is the "regenerate this lesson"
    path from the review UI, and must bypass the cache-hit skip in
    process_lesson() or a re-request would be a silent no-op. Without
    lesson_ids, all draft lessons in the course are processed except those
    with content edited by hand (the initial generation path from
    POST /content/generate).

    Updates GenerationRun status/stage at each step for frontend polling.
    """
    run = db.query(GenerationRun).filter(GenerationRun.id == run_id).first()
    if run is None:
        raise ValueError(f"GenerationRun {run_id} not found")

    _update_run(run, db, GenerationRunStatus.RUNNING, "init")

    query = (
        db.query(Lesson)
        .join(Chapter, Lesson.chapter_id == Chapter.id)
        .filter(Chapter.course_id == course_id)
        .order_by(Chapter.order_index, Lesson.order_index)
    )
    if lesson_ids:
        lessons = query.filter(Lesson.id.in_(lesson_ids)).all()
        for lesson in lessons:
            lesson.content_hash = None
        db.commit()
    else:
        # Content edited by hand is replaced only when its lesson is named explicitly
        # (the API asks for confirmation then). process_lesson checks it again, for the
        # edits made during the run.
        lessons = [
            lesson for lesson in query.filter(Chapter.status == "draft").all()
            if not (lesson.is_human_modified and lesson.content)
        ]

    if not lessons:
        _update_run(
            run, db, GenerationRunStatus.ERROR,
            error="No lessons to generate: the course has no drafts, or all were edited by hand",
        )
        return

    # Plain IDs: a lesson deleted during the run cannot be read from its row any more.
    pending_ids = [lesson.id for lesson in lessons]
    total = len(pending_ids)
    published = 0
    needs_review = 0
    skipped = 0

    for idx, lesson_id in enumerate(pending_ids):
        _update_run(run, db, GenerationRunStatus.RUNNING, f"lesson_{idx + 1}/{total}")
        try:
            result = await process_lesson(lesson_id, db, replace_edited=bool(lesson_ids))
            if result == "published":
                published += 1
            elif result == "needs_review":
                needs_review += 1
            else:
                skipped += 1
        except LlmDisabledError as exc:
            logger.warning("lesson %s: language model turned off (%s)", lesson_id, exc)
            _update_run(run, db, GenerationRunStatus.ERROR, error=failure_message(exc))
            return
        except Exception as exc:
            logger.exception("lesson %s: unexpected error", lesson_id)
            _update_run(run, db, GenerationRunStatus.ERROR, error=failure_message(exc))
            return

    without_quiz = [
        title
        for (title,) in db.query(Lesson.title)
        .filter(Lesson.id.in_(pending_ids), Lesson.content != "", ~Lesson.quizzes.any())
        .order_by(Lesson.order_index)
    ]
    _update_run(
        run, db, GenerationRunStatus.DONE, "done",
        error=f"No quiz could be written for: {', '.join(without_quiz)}. Regenerate these lessons to try again."
        if without_quiz else None,
    )
    logger.info(
        "content generation done: course=%s published=%d needs_review=%d skipped=%d",
        course_id, published, needs_review, skipped,
    )


# ---------------------------------------------------------------------------
# Publication
# ---------------------------------------------------------------------------

def publish_course(course_id: str, db: Session) -> Dict[str, int]:
    """Mark chapters and lessons as published.

    Only chapters where every lesson is 'published' (not needs_review) are
    published. Chapters with any needs_review lesson remain draft.

    Returns counts: {published_chapters, published_lessons, skipped_chapters}.
    """
    chapters = (
        db.query(Chapter)
        .filter(Chapter.course_id == course_id, Chapter.status == "draft")
        .all()
    )

    published_chapters = 0
    published_lessons = 0
    skipped_chapters = 0

    for chapter in chapters:
        lessons = db.query(Lesson).filter(Lesson.chapter_id == chapter.id).all()
        if not lessons:
            skipped_chapters += 1
            continue

        # A chapter publishes only when EVERY lesson is already "published" and
        # none is stale. Anything else — "needs_review", still "draft" with empty
        # content because it was never processed, or regenerated from changed
        # sources since review — blocks the chapter; otherwise students would
        # open a published chapter onto a blank or unreviewed lesson body.
        blocking = [ls for ls in lessons if ls.status != "published" or ls.is_stale]

        if blocking:
            skipped_chapters += 1
            continue

        published_lessons += len(lessons)
        chapter.status = "published"
        published_chapters += 1

    db.commit()
    return {
        "published_chapters": published_chapters,
        "published_lessons": published_lessons,
        "skipped_chapters": skipped_chapters,
    }
