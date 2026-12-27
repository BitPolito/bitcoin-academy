'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { useParams, useRouter } from 'next/navigation';
import { useSession } from 'next-auth/react';
import { SplitPane, type PaneTab } from '@/components/study/SplitPane';
import { ErrorBoundary } from '@/components/ui/ErrorBoundary';
import { useToast } from '@/components/ui/Toast';
import { ApiError } from '@/lib/api';
import { getCourse, type Course } from '@/lib/services/courses';
import { COURSE_NOT_FOUND } from '@/lib/services/enrolment';
import { canEditCourse } from '@/lib/auth/roles';
import { generateChapterTest } from '@/lib/services/chapterTests';
import {
  approveLesson,
  editOutline,
  generateContent,
  generateOutline,
  getGenerationRun,
  getLessonContent,
  getOutline,
  patchLesson,
  publishCourse,
  type ChapterDraft,
  type GenerationRun,
  type LessonContent,
  type LessonDraft,
  type OutlineResponse,
} from '@/lib/services/courseBuilder';

const POLL_INTERVAL_MS = 3_000;

const STATUS_DOT: Record<string, string> = {
  published: 'var(--color-ok)',
  needs_review: 'var(--color-warn)',
  draft: 'var(--color-idle)',
};

const STATUS_LABEL: Record<string, string> = {
  published: 'Published',
  needs_review: 'Needs review',
  draft: 'Draft',
};

const PROGRESS_WARNING = 'Students also lose their progress on it. ';

const RUN_RESULT: Record<string, string> = { done: 'finished', error: 'failed' };

/** How far a run is, as " (3/12)": the other stages have internal names. */
function progress(stage?: string): string {
  const count = stage?.match(/\d+\/\d+/)?.[0];
  return count ? ` (${count})` : '';
}

function StatusChip({ status }: { status?: string }) {
  const s = status || 'draft';
  const dot = STATUS_DOT[s] || 'var(--color-idle)';
  return (
    <span className="chip" style={{ color: dot, borderColor: dot, border: '1px solid' }}>
      <span
        className="inline-block w-1.5 h-1.5 rounded-full flex-shrink-0"
        style={{ background: dot }}
      />
      {STATUS_LABEL[s] || s}
    </span>
  );
}

// ---------------------------------------------------------------------------
// Run polling — a course has one generation run at a time, of its outline or of its content
// ---------------------------------------------------------------------------

type RunKind = 'outline' | 'content';
type FollowedRun = Pick<GenerationRun, 'id' | 'status' | 'stage' | 'error_message'> & {
  kind?: RunKind;
};

const isUnfinished = (run?: Pick<GenerationRun, 'status'> | null) =>
  run?.status === 'queued' || run?.status === 'running';

/** What a run generates: only its stages tell, and not the first ("init") or the last ("done"). */
function kindOfStage(stage?: string): RunKind | undefined {
  if (stage?.startsWith('lesson_')) return 'content';
  return /^(map_|reduce|persist)/.test(stage ?? '') ? 'outline' : undefined;
}

const RUN_NAME = { outline: 'Outline generation', content: 'Content generation' };
const runName = (run: FollowedRun) => (run.kind ? RUN_NAME[run.kind] : 'Generation');

function usePollRun(accessToken: string | undefined, onEnd: (run: FollowedRun) => void) {
  const [run, setRun] = useState<FollowedRun | null>(null);
  // The run can end long after it starts: call what the page needs then, not at the start.
  const onEndRef = useRef(onEnd);
  useEffect(() => {
    onEndRef.current = onEnd;
  });

  /** Follows *next*, unless another run is still being followed. */
  const follow = useCallback((next: FollowedRun) => {
    const kind = next.kind ?? kindOfStage(next.stage);
    setRun((current) => (isUnfinished(current) ? current : { ...next, kind }));
  }, []);

  const runId = run?.id;
  const runKind = run?.kind;
  const isRunning = isUnfinished(run);
  useEffect(() => {
    if (!runId || !isRunning) return;

    let isStopped = false;
    const stop = () => {
      isStopped = true;
      clearInterval(timer);
    };
    const timer = setInterval(async () => {
      try {
        const latest = await getGenerationRun(runId, accessToken);
        if (isStopped) return;
        const updated = { ...latest, id: runId, kind: runKind ?? kindOfStage(latest.stage) };
        setRun(updated);
        if (!isUnfinished(updated)) {
          stop();
          onEndRef.current(updated);
        }
      } catch {
        /* transient — keep polling */
      }
    }, POLL_INTERVAL_MS);
    return stop;
  }, [runId, runKind, isRunning, accessToken]);

  return { run, isRunning, follow };
}

export default function CourseReviewPage() {
  const params = useParams();
  const router = useRouter();
  const courseId = params.courseId as string;
  const { data: session } = useSession();
  const accessToken = session?.user?.accessToken;
  const { showToast } = useToast();

  const [course, setCourse] = useState<Course | null>(null);
  const [outline, setOutline] = useState<OutlineResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [selectedLessonId, setSelectedLessonId] = useState<string | null>(null);
  const [lesson, setLesson] = useState<LessonContent | null>(null);
  const [lessonLoading, setLessonLoading] = useState(false);
  // The lesson chosen last: answers about any other one must not change the panel.
  const openLessonId = useRef<string | null>(null);
  const lastLoad = useRef(0);
  const regenerated = useRef<{ lessonId: string; text: string } | null>(null);
  const [editedContent, setEditedContent] = useState('');
  const hasUnsavedText =
    !!lesson && lesson.id === selectedLessonId && editedContent !== lesson.content;
  const [tab, setTab] = useState<PaneTab>('left');
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [publishing, setPublishing] = useState(false);

  const refreshOutline = useCallback(async () => {
    try {
      const data = await getOutline(courseId, accessToken);
      setOutline(data);
    } catch {
      showToast('Could not load outline.', 'err');
    }
  }, [courseId, accessToken, showToast]);

  const { run, isRunning, follow } = usePollRun(accessToken, (ended) => {
    const succeeded = ended.status === 'done';
    if (succeeded)
      showToast(
        ended.kind === 'outline' ? 'Outline generated.' : `${runName(ended)} finished.`,
        'ok'
      );
    refreshOutline();
    if (ended.kind === 'outline' || !selectedLessonId) return;
    // A run that fails may have written this lesson already. Unsaved text gives way only to
    // the regeneration of this lesson, and only if it is what the reviewer agreed to replace.
    const replaced = regenerated.current;
    const replaceText =
      succeeded && replaced?.lessonId === selectedLessonId && replaced.text === editedContent;
    loadLesson(selectedLessonId, { keepText: hasUnsavedText && !replaceText });
  });

  // A run started before this page opened, or elsewhere. An outline read before the end of a
  // run still shows it as running: do not follow that one again.
  const lastRun = outline?.generation_run;
  const runId = run?.id;
  useEffect(() => {
    if (lastRun && isUnfinished(lastRun) && lastRun.id !== runId) {
      regenerated.current = null;
      follow(lastRun);
    }
  }, [lastRun, runId, follow]);

  useEffect(() => {
    async function load() {
      try {
        const c = await getCourse(courseId, accessToken);
        if (canEditCourse(c, session?.user)) setOutline(await getOutline(courseId, accessToken));
        setCourse(c);
      } catch (err) {
        const isMissing = err instanceof ApiError && err.status === 404;
        setLoadError(isMissing ? null : err instanceof Error ? err.message : 'Please try again.');
        showToast('Could not load course.', 'err');
      } finally {
        setLoading(false);
      }
    }
    // Wait for the session: without a token the request can only fail with 401.
    if (courseId && accessToken) load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [courseId, accessToken, attempt]);

  async function loadLesson(lessonId: string, { keepText = false } = {}) {
    const load = ++lastLoad.current;
    openLessonId.current = lessonId;
    setSelectedLessonId(lessonId);
    if (!keepText) setLessonLoading(true);
    let data: LessonContent | null = null;
    try {
      data = await getLessonContent(lessonId, accessToken);
    } catch {
      showToast('Could not load lesson.', 'err');
    }
    if (load !== lastLoad.current) return;
    setLessonLoading(false);
    if (keepText) {
      if (data) setLesson(data);
      return;
    }
    setLesson(data);
    setEditedContent(data?.content ?? '');
  }

  function handleSelectLesson(lessonId: string) {
    const isOpen = lessonId === selectedLessonId;
    if (
      hasUnsavedText &&
      !isOpen &&
      !window.confirm('Open another lesson and lose the unsaved changes to this one?')
    )
      return;
    setTab('right');
    if (!(hasUnsavedText && isOpen)) loadLesson(lessonId);
  }

  /** The API explains a refused run (409: another one is active); other errors use *fallback*. */
  function reportStartError(err: unknown, fallback: string) {
    const isRefused = err instanceof ApiError && err.status === 409;
    showToast(isRefused ? err.message : fallback, 'err');
    if (isRefused) refreshOutline(); // it reports the active run, which the page then follows
  }

  async function handleGenerateOutline() {
    const hasHumanEdits = outline?.chapters.some(
      (chapter) =>
        chapter.status === 'draft' &&
        (chapter.is_human_modified || chapter.lessons.some((item) => item.is_human_modified))
    );
    if (hasHumanEdits && !window.confirm('Regenerate the full outline and replace manual edits?'))
      return;
    try {
      const { run_id } = await generateOutline(courseId, accessToken, !!hasHumanEdits);
      follow({ id: run_id, status: 'queued', kind: 'outline' });
      showToast('Outline generation started…', 'ok');
    } catch (err) {
      reportStartError(err, 'Could not start outline generation.');
    }
  }

  async function handleGenerateContent() {
    try {
      const { run_id } = await generateContent(courseId, undefined, accessToken);
      regenerated.current = null;
      follow({ id: run_id, status: 'queued', kind: 'content' });
      showToast('Content generation started…', 'ok');
    } catch (err) {
      reportStartError(err, 'Could not start content generation. Generate an outline first.');
    }
  }

  async function handleRegenerateLesson() {
    if (!selectedLessonId) return;
    const chapter = outline?.chapters.find((item) =>
      item.lessons.some(({ id }) => id === selectedLessonId)
    );
    const selected = chapter?.lessons.find((item) => item.id === selectedLessonId);
    const warnings = [
      (selected?.is_human_modified || hasUnsavedText) && 'Replace the manual edits to this lesson?',
      chapter?.status === 'published' &&
        'Students cannot read this lesson if the new text needs a review, until you approve it. Continue?',
    ].filter(Boolean);
    if (warnings.length && !window.confirm(warnings.join('\n\n'))) return;
    try {
      const { run_id } = await generateContent(
        courseId,
        [selectedLessonId],
        accessToken,
        !!selected?.is_human_modified
      );
      follow({ id: run_id, status: 'queued', kind: 'content' });
      regenerated.current = { lessonId: selectedLessonId, text: editedContent };
      showToast('Regenerating lesson…', 'ok');
    } catch (err) {
      reportStartError(err, 'Could not start regeneration.');
    }
  }

  async function handleSave() {
    if (!selectedLessonId || !lesson) return;
    setSaving(true);
    try {
      const updated = await patchLesson(selectedLessonId, { content: editedContent }, accessToken);
      if (openLessonId.current === selectedLessonId) {
        setLesson(updated);
        setEditedContent(updated.content);
      }
      showToast('Saved.', 'ok');
      refreshOutline();
    } catch {
      showToast('Could not save changes.', 'err');
    } finally {
      setSaving(false);
    }
  }

  async function handleApprove() {
    if (!selectedLessonId) return;
    try {
      await approveLesson(selectedLessonId, accessToken);
      showToast('Lesson approved.', 'ok');
      if (openLessonId.current === selectedLessonId) loadLesson(selectedLessonId);
      refreshOutline();
    } catch {
      showToast('Could not approve lesson.', 'err');
    }
  }

  async function handlePublishCourse() {
    setPublishing(true);
    try {
      const result = await publishCourse(courseId, accessToken);
      showToast(
        `Published ${result.published_chapters} chapter(s), ${result.published_lessons} lesson(s). ${result.skipped_chapters} pending review.`,
        result.skipped_chapters > 0 ? 'warn' : 'ok'
      );
      refreshOutline();
    } catch {
      showToast('Could not publish course.', 'err');
    } finally {
      setPublishing(false);
    }
  }

  if (loading) {
    return (
      <main className="page-fade max-w-8xl mx-auto px-6 py-6">
        <div className="animate-pulse space-y-5">
          <div className="b-hard rounded-lg h-16 bg-blue-dark/5" />
          <div className="h-96 b-hard rounded-lg bg-blue-dark/5" />
        </div>
      </main>
    );
  }

  if (!course) {
    return (
      <main className="max-w-8xl mx-auto px-6 py-6">
        <div
          className="b-hard rounded-lg p-6 text-center"
          style={{ borderColor: 'var(--color-err)', color: 'var(--color-err)' }}
        >
          <p className="text-sm">
            {loadError ? `This course could not be loaded. ${loadError}` : COURSE_NOT_FOUND}
          </p>
          {loadError && (
            <button
              onClick={() => {
                setLoading(true);
                setAttempt((n) => n + 1);
              }}
              className="mt-3 text-sm font-medium underline"
            >
              Retry
            </button>
          )}
        </div>
      </main>
    );
  }

  if (!canEditCourse(course, session?.user)) {
    return (
      <main className="max-w-8xl mx-auto px-6 py-6">
        <div className="b-hard rounded-lg p-6 text-center">
          <p className="text-sm">
            Only the course owner, an instructor or an admin can review this course.
          </p>
          <button
            className="btn-ghost mt-3"
            onClick={() => router.push(`/courses/${courseId}`)}
          >
            ← Back
          </button>
        </div>
      </main>
    );
  }

  const hasChapters = (outline?.chapters.length ?? 0) > 0;
  const hasDrafts = !!outline?.chapters.some((chapter) => chapter.status === 'draft');
  const lastRunStatus = lastRun && (run?.id === lastRun.id ? run : lastRun).status;
  const lastRunTime = lastRun?.finished_at ?? lastRun?.started_at;
  const isOutlineRunning = isRunning && run?.kind === 'outline';
  const isContentRunning = isRunning && run?.kind === 'content';

  return (
    <main className="page-fade max-w-8xl mx-auto px-6 py-6 md:h-[calc(100dvh-5rem)] flex flex-col">
      {/* Header */}
      <div className="b-hard rounded-lg bg-white dark:bg-blue-dark/30 px-6 py-4 mb-4 flex flex-col lg:flex-row lg:items-center gap-4 flex-shrink-0">
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 font-mono text-[11px] tracking-[0.12em] uppercase opacity-70 mb-1">
            <span>Academy</span>
            <span className="opacity-40">/</span>
            <span className="truncate">{course.title}</span>
            <span className="opacity-40">/</span>
            <span className="font-semibold opacity-100">Review</span>
          </div>
          <h1 className="text-xl font-medium leading-tight truncate">
            {course.title} — Course Review
          </h1>
        </div>

        <div className="flex flex-wrap items-center gap-2 lg:flex-shrink-0">
          <button
            className="btn-ghost"
            onClick={handleGenerateOutline}
            disabled={isRunning}
          >
            {isOutlineRunning
              ? `Generating outline…${progress(run?.stage)}`
              : hasChapters
                ? '↺ Regenerate outline'
                : 'Generate outline'}
          </button>
          <button
            className="btn-ghost"
            onClick={handleGenerateContent}
            disabled={!hasDrafts || isRunning}
          >
            {isContentRunning
              ? `Generating content…${progress(run?.stage)}`
              : 'Generate content'}
          </button>
          <button
            className="btn-primary"
            onClick={handlePublishCourse}
            disabled={!hasChapters || publishing}
          >
            {publishing ? 'Publishing…' : 'Publish course'}
          </button>
          <button className="btn-ghost" onClick={() => router.push(`/courses/${courseId}`)}>
            ← Back
          </button>
        </div>
      </div>

      {run?.status === 'error' && (
        <div
          className="mb-4 b-thin rounded-lg px-4 py-3 font-mono text-[11px] wrap-anywhere flex-shrink-0"
          style={{ borderColor: 'var(--color-err)', color: 'var(--color-err)' }}
        >
          {runName(run)} failed: {run.error_message}
        </div>
      )}
      {run?.status === 'done' && run.error_message && (
        <div
          role="status"
          className="mb-4 b-thin rounded-lg px-4 py-3 font-mono text-[11px] wrap-anywhere flex-shrink-0"
          style={{ borderColor: 'var(--color-warn)', color: 'var(--color-warn)' }}
        >
          {run.error_message}
        </div>
      )}
      {outline?.is_stale && hasChapters && (
        <div
          className="mb-4 b-thin rounded-lg px-4 py-3 text-sm wrap-anywhere flex-shrink-0"
          style={{ borderColor: 'var(--color-warn)', color: 'var(--color-warn)' }}
        >
          <strong>Outline needs review.</strong> {outline.stale_reason}
        </div>
      )}
      {lastRun && (
        <div className="mb-3 font-mono text-[10px] opacity-60 flex-shrink-0">
          Last generation: {lastRunTime && `${new Date(lastRunTime).toLocaleString()} · `}
          {lastRunStatus && (RUN_RESULT[lastRunStatus] ?? lastRunStatus)}
        </div>
      )}

      {/* Split view */}
      <div className="h-[75dvh] md:h-auto md:flex-1 min-h-80 b-hard rounded-lg bg-white dark:bg-blue-dark/30 overflow-hidden">
        <ErrorBoundary>
          <SplitPane
            defaultLeftPercent={32}
            tabNames={['Outline', 'Lesson']}
            tab={tab}
            onTabChange={setTab}
            left={
              <OutlineTree
                outline={outline}
                selectedLessonId={selectedLessonId}
                onSelectLesson={handleSelectLesson}
                editing={editing}
                onEditingChange={setEditing}
                accessToken={accessToken}
                showToast={showToast}
                courseId={courseId}
                onOutlineChange={setOutline}
              />
            }
            right={
              <LessonPanel
                lesson={lesson}
                loading={lessonLoading}
                editedContent={editedContent}
                onContentChange={setEditedContent}
                onSave={handleSave}
                onApprove={handleApprove}
                onRegenerate={handleRegenerateLesson}
                saving={saving}
                regenerating={isRunning && !isOutlineRunning}
                generating={isRunning}
              />
            }
          />
        </ErrorBoundary>
      </div>
    </main>
  );
}

// ---------------------------------------------------------------------------
// Outline tree (left pane)
// ---------------------------------------------------------------------------

/** In a narrow pane the buttons go below the title, with room for a finger. */
const NARROW_ROW =
  'flex items-center @max-[400px]:flex-wrap @max-[400px]:[&>button[title]]:p-2';

function NarrowRowBreak() {
  return <span className="hidden @max-[400px]:block basis-full" />;
}

function OutlineTree({
  outline,
  selectedLessonId,
  onSelectLesson,
  accessToken,
  showToast,
  courseId,
  onOutlineChange,
  editing,
  onEditingChange,
}: {
  outline: OutlineResponse | null;
  selectedLessonId: string | null;
  onSelectLesson: (id: string) => void;
  accessToken?: string;
  showToast: (message: string, type?: 'ok' | 'err' | 'warn') => void;
  courseId: string;
  onOutlineChange: (outline: OutlineResponse) => void;
  editing: boolean;
  onEditingChange: (editing: boolean) => void;
}) {
  const router = useRouter();
  const [generatingTestFor, setGeneratingTestFor] = useState<string | null>(null);

  async function apply(action: Parameters<typeof editOutline>[1]) {
    onEditingChange(true);
    try {
      onOutlineChange(await editOutline(courseId, action, accessToken));
      showToast('Outline saved.', 'ok');
    } catch (err) {
      // The API explains an edit that it refuses.
      const refused = err instanceof ApiError && err.status === 422;
      showToast(refused ? err.message : 'Could not update outline.', 'err');
    } finally {
      onEditingChange(false);
    }
  }

  function moveId(ids: string[], index: number, delta: number) {
    const next = [...ids];
    [next[index], next[index + delta]] = [next[index + delta], next[index]];
    return next;
  }

  async function handleGenerateTest(chapterId: string) {
    setGeneratingTestFor(chapterId);
    try {
      const test = await generateChapterTest(chapterId, accessToken);
      showToast(`Chapter test built: ${test.questions.length} question(s).`, 'ok');
    } catch {
      showToast('Could not build chapter test — publish lessons with quizzes first.', 'err');
    } finally {
      setGeneratingTestFor(null);
    }
  }

  if (!outline || outline.chapters.length === 0) {
    return (
      <div className="p-8 text-center">
        <div className="mx-auto w-10 h-10 b-thin rounded-md mb-4 stripes" />
        <p className="font-medium mb-1">No outline yet</p>
        <p className="font-mono text-[11px] opacity-60 leading-relaxed max-w-xs mx-auto">
          Click &quot;Generate outline&quot; to draft chapters and lessons from the indexed
          documents.
        </p>
      </div>
    );
  }

  return (
    <div className="p-2 @container">
      <button
        className="btn-ghost w-full mb-2"
        disabled={editing}
        onClick={() => {
          const title = window.prompt('Chapter title');
          if (title?.trim()) apply({ action: 'create_chapter', title: title.trim() });
        }}
      >
        + Add chapter
      </button>
      {outline.chapters.map((chapter: ChapterDraft, chapterIndex: number) => (
        <div key={chapter.id} className="mb-1">
          <div className={`${NARROW_ROW} gap-2 px-3 py-2 font-mono text-[11px] tracking-[0.08em] uppercase opacity-80`}>
            <StatusChip status={chapter.status} />
            {chapter.is_human_modified && <span title="Manually edited">✎</span>}
            {chapter.is_stale && <span title={chapter.stale_reason}>⚠</span>}
            <span className="truncate flex-1">{chapter.title}</span>
            <NarrowRowBreak />
            <button
              disabled={editing}
              title="Rename chapter"
              onClick={() => {
                const title = window.prompt('Chapter title', chapter.title);
                if (title?.trim())
                  apply({ action: 'rename_chapter', chapter_id: chapter.id, title: title.trim() });
              }}
            >
              ✎
            </button>
            <button
              disabled={editing || chapterIndex === 0}
              title="Move chapter up"
              onClick={() =>
                apply({
                  action: 'reorder_chapters',
                  ordered_ids: moveId(
                    outline.chapters.map((c) => c.id),
                    chapterIndex,
                    -1
                  ),
                })
              }
            >
              ↑
            </button>
            <button
              disabled={editing || chapterIndex === outline.chapters.length - 1}
              title="Move chapter down"
              onClick={() =>
                apply({
                  action: 'reorder_chapters',
                  ordered_ids: moveId(
                    outline.chapters.map((c) => c.id),
                    chapterIndex,
                    1
                  ),
                })
              }
            >
              ↓
            </button>
            <button
              disabled={editing || chapterIndex === 0}
              title="Merge into previous chapter"
              onClick={() => {
                const testWarning =
                  chapter.status === 'published'
                    ? ' Its chapter test and the results of students on it are deleted.'
                    : '';
                if (
                  window.confirm(`Merge “${chapter.title}” into the previous chapter?${testWarning}`)
                )
                  apply({
                    action: 'merge_chapters',
                    chapter_id: chapter.id,
                    target_chapter_id: outline.chapters[chapterIndex - 1].id,
                  });
              }}
            >
              Merge
            </button>
            <button
              disabled={editing}
              title="Delete chapter"
              onClick={() => {
                if (
                  window.confirm(
                    `Delete “${chapter.title}” and all its lessons and generated content? ${chapter.status === 'published' ? PROGRESS_WARNING : ''}This cannot be undone.`
                  )
                )
                  apply({
                    action: 'delete_chapter',
                    chapter_id: chapter.id,
                    delete_lessons: true,
                  });
              }}
            >
              ×
            </button>
            {chapter.status === 'published' && (
              <>
                <button
                  onClick={() => handleGenerateTest(chapter.id)}
                  disabled={generatingTestFor === chapter.id}
                  className="font-mono text-[10px] tracking-[0.1em] normal-case opacity-60 hover:opacity-100 flex-shrink-0"
                  title="Build a chapter test from this chapter's lesson quizzes"
                >
                  {generatingTestFor === chapter.id ? '…' : '⚙ Test'}
                </button>
                <button
                  onClick={() => router.push(`/courses/${courseId}/chapters/${chapter.id}/test`)}
                  className="font-mono text-[10px] normal-case opacity-60 hover:opacity-100 flex-shrink-0"
                  title="Open the chapter test"
                >
                  →
                </button>
              </>
            )}
          </div>
          <div className="pl-3">
            {chapter.lessons.map((lsn: LessonDraft, lessonIndex: number) => (
              <div
                key={lsn.id}
                className={`${NARROW_ROW} w-full text-left gap-1 px-3 py-2 rounded-md text-[13px] transition-colors ${
                  selectedLessonId === lsn.id
                    ? 'bg-blue-dark text-white dark:bg-white dark:text-blue-dark'
                    : 'hover:bg-blue-dark/5 dark:hover:bg-white/5'
                }`}
              >
                <span
                  className="inline-block w-1.5 h-1.5 rounded-full flex-shrink-0"
                  style={{ background: STATUS_DOT[lsn.status || 'draft'] || 'var(--color-idle)' }}
                />
                {lsn.is_human_modified && <span title="Manually edited">✎</span>}
                {lsn.is_stale && <span title={lsn.stale_reason}>⚠</span>}
                <button
                  className="truncate flex-1 text-left"
                  onClick={() => onSelectLesson(lsn.id)}
                >
                  {lsn.title}
                </button>
                <NarrowRowBreak />
                {lsn.is_stale && (
                  <button
                    disabled={editing}
                    title="Accept current lesson without regeneration"
                    onClick={() => apply({ action: 'accept_stale', lesson_id: lsn.id })}
                  >
                    Accept
                  </button>
                )}
                <button
                  disabled={editing}
                  title="Rename lesson"
                  onClick={() => {
                    const title = window.prompt('Lesson title', lsn.title);
                    if (title?.trim())
                      apply({ action: 'rename_lesson', lesson_id: lsn.id, title: title.trim() });
                  }}
                >
                  ✎
                </button>
                <button
                  disabled={editing || lessonIndex === 0}
                  title="Move lesson up"
                  onClick={() =>
                    apply({
                      action: 'reorder_lessons',
                      chapter_id: chapter.id,
                      ordered_ids: moveId(
                        chapter.lessons.map((l) => l.id),
                        lessonIndex,
                        -1
                      ),
                    })
                  }
                >
                  ↑
                </button>
                <button
                  disabled={editing || lessonIndex === chapter.lessons.length - 1}
                  title="Move lesson down"
                  onClick={() =>
                    apply({
                      action: 'reorder_lessons',
                      chapter_id: chapter.id,
                      ordered_ids: moveId(
                        chapter.lessons.map((l) => l.id),
                        lessonIndex,
                        1
                      ),
                    })
                  }
                >
                  ↓
                </button>
                <button
                  disabled={editing || outline.chapters.length < 2}
                  title="Move lesson to another chapter"
                  onClick={() => {
                    const target = window.prompt(
                      'Target chapter title',
                      outline.chapters.find((c) => c.id !== chapter.id)?.title
                    );
                    const targetChapter = outline.chapters.find(
                      (c) => c.id !== chapter.id && c.title.trim() === target?.trim()
                    );
                    if (target?.trim() && !targetChapter)
                      showToast(`No other chapter is called “${target.trim()}”.`, 'err');
                    if (targetChapter)
                      apply({
                        action: 'move_lesson',
                        lesson_id: lsn.id,
                        target_chapter_id: targetChapter.id,
                      });
                  }}
                >
                  Move
                </button>
                <button
                  disabled={editing || lessonIndex === 0}
                  title="Split chapter before this lesson"
                  onClick={() => {
                    const title = window.prompt('New chapter title', `${chapter.title} (split)`);
                    if (title?.trim())
                      apply({
                        action: 'split_chapter',
                        chapter_id: chapter.id,
                        title: title.trim(),
                        lesson_ids: chapter.lessons.slice(lessonIndex).map((l) => l.id),
                      });
                  }}
                >
                  Split
                </button>
                <button
                  disabled={editing}
                  title="Delete lesson"
                  onClick={() => {
                    if (
                      window.confirm(
                        `Delete “${lsn.title}”, including its content and quiz? ${chapter.status === 'published' ? PROGRESS_WARNING : ''}This cannot be undone.`
                      )
                    )
                      apply({ action: 'delete_lesson', lesson_id: lsn.id });
                  }}
                >
                  ×
                </button>
              </div>
            ))}
            <button
              className="w-full text-left px-3 py-2 font-mono text-[10px] opacity-60 hover:opacity-100"
              disabled={editing}
              onClick={() => {
                const title = window.prompt('Lesson title');
                if (title?.trim())
                  apply({ action: 'create_lesson', chapter_id: chapter.id, title: title.trim() });
              }}
            >
              + Add lesson
            </button>
          </div>
          {chapter.lessons.some((item) => item.sources.length > 0) && (
            <div className="px-6 pb-2 font-mono text-[9px] opacity-55">
              {chapter.lessons.flatMap((item) =>
                item.sources.map((source, i) => (
                  <a
                    key={`${item.id}-${source.chunk_id}`}
                    className="mr-2 underline"
                    href={`/courses/${courseId}/documents/${source.document_id}/preview?chunk=${source.chunk_id}`}
                  >
                    {item.title}: source {i + 1}
                  </a>
                ))
              )}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Lesson panel (right pane)
// ---------------------------------------------------------------------------

function LessonPanel({
  lesson,
  loading,
  editedContent,
  onContentChange,
  onSave,
  onApprove,
  onRegenerate,
  saving,
  regenerating,
  generating,
}: {
  lesson: LessonContent | null;
  loading: boolean;
  editedContent: string;
  onContentChange: (v: string) => void;
  onSave: () => void;
  onApprove: () => void;
  onRegenerate: () => void;
  saving: boolean;
  /** The run may replace this lesson. */
  regenerating: boolean;
  /** Any run is in progress: another one cannot start. */
  generating: boolean;
}) {
  if (loading) {
    return (
      <div className="p-6 space-y-3">
        <div className="animate-pulse h-6 w-1/2 bg-blue-dark/5 rounded" />
        <div className="animate-pulse h-40 bg-blue-dark/5 rounded" />
      </div>
    );
  }

  if (!lesson) {
    return (
      <div className="p-10 text-center font-mono text-[11px] opacity-50">
        Select a lesson from the outline to review it.
      </div>
    );
  }

  const isDirty = editedContent !== lesson.content;
  // Approving publishes the stored text, so it must be the one on screen.
  const canApprove = lesson.status !== 'published' && !!lesson.content.trim() && !isDirty;

  return (
    <div className="flex flex-col h-full">
      <div className="px-5 py-4 b-thin-b flex items-start gap-3 flex-shrink-0">
        <div className="flex-1 min-w-0">
          <h3 className="font-medium leading-tight truncate">{lesson.title}</h3>
          {lesson.description && (
            <p className="font-mono text-[11px] opacity-70 mt-1">{lesson.description}</p>
          )}
        </div>
        <StatusChip status={lesson.status} />
      </div>

      {lesson.review_issues.length > 0 && (
        <div
          className="mx-5 mt-4 b-thin rounded-md px-4 py-3 flex-shrink-0"
          style={{ borderColor: 'var(--color-warn)', color: 'var(--color-warn)' }}
        >
          <div className="font-mono text-[10px] tracking-[0.18em] uppercase mb-1.5">
            Groundedness issues
          </div>
          <ul className="text-[12px] leading-relaxed list-disc list-inside space-y-0.5">
            {lesson.review_issues.map((issue, i) => (
              <li key={i}>{issue}</li>
            ))}
          </ul>
        </div>
      )}

      <div className="p-5 flex-1 flex flex-col">
        <div className="flex items-end justify-between b-thin-b pb-1.5 mb-3 flex-shrink-0">
          <span className="font-mono text-[10px] tracking-[0.22em] uppercase opacity-70">
            Content
          </span>
          {lesson.source_refs.length > 0 && (
            <span className="font-mono text-[10px] opacity-50">
              {lesson.source_refs.length} source{lesson.source_refs.length !== 1 ? 's' : ''}
            </span>
          )}
        </div>
        <textarea
          value={editedContent}
          onChange={(e) => onContentChange(e.target.value)}
          readOnly={saving}
          className="flex-1 min-h-[240px] w-full resize-none rounded-md b-thin px-3 py-2 text-[13px] font-mono leading-relaxed bg-transparent outline-hidden focus:ring-1 focus:ring-blue-dark"
          placeholder="No content generated yet."
        />
      </div>

      <div className="px-5 py-4 b-thin-t flex flex-wrap items-center gap-2 flex-shrink-0">
        <button
          className="btn-primary"
          onClick={onSave}
          disabled={!isDirty || saving || regenerating}
          title={
            regenerating
              ? 'A regeneration is in progress — saving now would be overwritten when it finishes'
              : undefined
          }
        >
          {saving ? 'Saving…' : 'Save'}
        </button>
        <button className="btn-ghost" onClick={onApprove} disabled={!canApprove || regenerating}>
          Approve
        </button>
        <button className="btn-ghost" onClick={onRegenerate} disabled={generating}>
          {regenerating ? 'Regenerating…' : '↺ Regenerate'}
        </button>
        {!lesson.quiz && lesson.content && (
          <span className="ml-auto font-mono text-[10px]" style={{ color: 'var(--color-warn)' }}>
            No quiz: regenerate to try again
          </span>
        )}
        {lesson.quiz && (
          <span className="ml-auto font-mono text-[10px] opacity-60">
            Quiz: {lesson.quiz.questions.length} question
            {lesson.quiz.questions.length !== 1 ? 's' : ''}
          </span>
        )}
      </div>
    </div>
  );
}
