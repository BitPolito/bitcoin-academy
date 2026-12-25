'use client';

import { useEffect, useRef, useState, useCallback } from 'react';
import { useParams, useRouter } from 'next/navigation';
import { useSession } from 'next-auth/react';
import { getCourse, updateCourse, deleteCourse, type Course } from '@/lib/services/courses';
import { DocumentUpload } from '@/components/documents/DocumentUpload';
import { ErrorBoundary } from '@/components/ui/ErrorBoundary';
import { getDocumentListPage, deleteDocument, reindexCourse } from '@/lib/api/documents';
import type { DocumentListRow } from '@/lib/api/types';
import { DocumentProcessingPanel } from '@/components/documents/DocumentProcessingPanel';
import { useToast } from '@/components/ui/Toast';
import { EditCourseModal } from '@/components/courses/EditCourseModal';
import { EnrolmentModal } from '@/components/courses/EnrolmentModal';
import { ApiError } from '@/lib/api';
import { COURSE_NOT_FOUND } from '@/lib/services/enrolment';
import { canEditCourse } from '@/lib/auth/roles';

type DocFilter = 'all' | 'ready' | 'processing' | 'error';

// A READY document is always searchable by keyword; these flag a missing dense index.
const INDEXING_WARNINGS: Record<string, string> = {
  qvac_pending: 'Semantic index pending: the QVAC service was unreachable or still loading its models. Keyword search only until the document is reindexed.',
  qvac_failed: 'Semantic indexing failed: QVAC rejected this document. Keyword search only until the course manager presses "Reindex all", because other documents may be affected too.',
};

const FILTER_OPTIONS: { id: DocFilter; label: string }[] = [
  { id: 'all', label: 'All' },
  { id: 'ready', label: 'Indexed' },
  { id: 'processing', label: 'Processing' },
  { id: 'error', label: 'Failed' },
];

function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

const STATE_DOT: Record<string, string> = {
  ready: 'var(--color-ok)',
  processing: 'var(--color-warn)',
  uploading: 'var(--color-warn)',
  error: 'var(--color-err)',
};

const LIFECYCLE_STAGES = ['uploading', 'processing', 'ready'] as const;
const PROCESSING_SUBSTAGES = ['parsing', 'chunking', 'indexing'] as const;
const POLL_INTERVAL_MS = 5_000;
const POLL_TIMEOUT_MS = 15 * 60 * 1_000;

function useElapsedMinutes(startIso: string | null): number {
  const [elapsed, setElapsed] = useState(0);
  useEffect(() => {
    if (!startIso) return;
    const tick = () => setElapsed(Math.floor((Date.now() - new Date(startIso).getTime()) / 60_000));
    tick();
    const id = setInterval(tick, 30_000);
    return () => clearInterval(id);
  }, [startIso]);
  return elapsed;
}

function Lifecycle({
  status,
  processingStage,
  updatedAt,
}: {
  status: string;
  processingStage?: string;
  updatedAt?: string;
}) {
  const isActive = status === 'processing' || status === 'uploading';
  const elapsedMin = useElapsedMinutes(isActive ? (updatedAt ?? null) : null);
  const failed = status === 'error';
  const idx = failed ? -1 : (LIFECYCLE_STAGES as readonly string[]).indexOf(status);

  const subIdx = processingStage
    ? (PROCESSING_SUBSTAGES as readonly string[]).indexOf(processingStage)
    : -1;

  return (
    <div>
      {/* Top-level lifecycle: uploading → processing → ready */}
      <div className="flex items-center gap-1.5">
        {LIFECYCLE_STAGES.map((s, i) => {
          const done = !failed && i < idx;
          const here = !failed && i === idx;
          return (
            <div key={s} className="flex items-center gap-1.5 flex-1">
              <div
                className={`flex-1 h-7 b-thin rounded-sm flex items-center justify-center font-mono text-[10px] tracking-[0.16em] uppercase ${
                  done
                    ? 'bg-blue-dark text-white dark:bg-white dark:text-blue-dark'
                    : here
                      ? 'bg-blue-dark/10'
                      : 'opacity-40'
                }`}
              >
                {s}
              </div>
              {i < LIFECYCLE_STAGES.length - 1 && (
                <span className="opacity-40 mono text-[10px]">›</span>
              )}
            </div>
          );
        })}
        {failed && (
          <span className="ml-2 chip" style={{ color: 'var(--color-err)', border: '1px solid var(--color-err)' }}>
            FAILED
          </span>
        )}
      </div>

      {/* Sub-stage stepper — visible while processing */}
      {status === 'processing' && (
        <div className="mt-3">
          <div className="flex items-center gap-1">
            {PROCESSING_SUBSTAGES.map((sub, i) => {
              const subDone = i < subIdx;
              const subHere = i === subIdx;
              return (
                <div key={sub} className="flex items-center gap-1 flex-1">
                  <div
                    className={`flex-1 h-5 rounded-sm flex items-center justify-center font-mono text-[9px] tracking-[0.14em] uppercase transition-all ${
                      subDone
                        ? 'bg-blue-dark/60 text-white dark:bg-white/60 dark:text-blue-dark'
                        : subHere
                          ? 'bg-blue-dark/15 dotpulse-border'
                          : 'b-thin opacity-30'
                    }`}
                    style={subHere ? { border: '1px solid rgba(0,28,224,0.35)' } : undefined}
                  >
                    {subHere && (
                      <span
                        className="inline-block w-1 h-1 rounded-full dotpulse mr-1 flex-shrink-0"
                        style={{ background: 'var(--color-warn)' }}
                      />
                    )}
                    {sub}
                  </div>
                  {i < PROCESSING_SUBSTAGES.length - 1 && (
                    <span className="opacity-30 mono text-[9px]">›</span>
                  )}
                </div>
              );
            })}
            <div className="flex items-center gap-1 flex-1">
              <span className="opacity-30 mono text-[9px]">›</span>
              <div className="flex-1 h-5 b-thin rounded-sm flex items-center justify-center font-mono text-[9px] tracking-[0.14em] uppercase opacity-30">
                ready
              </div>
            </div>
          </div>
          <div className="mt-1.5 flex items-center gap-2 font-mono text-[10px] opacity-60">
            <span>
              {processingStage
                ? processingStage.charAt(0).toUpperCase() + processingStage.slice(1) + '…'
                : 'Processing…'}
            </span>
            {elapsedMin > 0 && <span className="opacity-70">· {elapsedMin} min elapsed</span>}
          </div>
        </div>
      )}

      {/* Uploading state */}
      {status === 'uploading' && (
        <div className="mt-2 flex items-center gap-2 font-mono text-[11px] opacity-70">
          <span
            className="inline-block w-1.5 h-1.5 rounded-full dotpulse flex-shrink-0"
            style={{ background: 'var(--color-warn)' }}
          />
          <span>Uploading…</span>
          {elapsedMin > 0 && <span className="opacity-60">· {elapsedMin} min</span>}
        </div>
      )}
    </div>
  );
}

export default function CourseWorkspacePage() {
  const params = useParams();
  const router = useRouter();
  const courseId = params.courseId as string;
  const { data: session } = useSession();
  const accessToken = session?.user?.accessToken;

  const { showToast } = useToast();
  const [course, setCourse] = useState<Course | null>(null);
  const canEdit = canEditCourse(course, session?.user);
  const [docs, setDocs] = useState<DocumentListRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [docsLoading, setDocsLoading] = useState(true);
  const [docsError, setDocsError] = useState(false);
  const [docsNextCursor, setDocsNextCursor] = useState<string | null>(null);
  const [docsLoadingMore, setDocsLoadingMore] = useState(false);
  const openPagesRef = useRef(1);
  const [error, setError] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [filter, setFilter] = useState<DocFilter>('all');
  const [refreshKey, setRefreshKey] = useState(0);
  const [reindexing, setReindexing] = useState(false);
  const [showEdit, setShowEdit] = useState(false);
  const [showEnrolment, setShowEnrolment] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [pollTimedOut, setPollTimedOut] = useState(false);
  const pollStartRef = useRef<number | null>(null);

  const refreshDocuments = useCallback(() => setRefreshKey((k) => k + 1), []);

  async function handleEdit(title: string, description?: string) {
    const updated = await updateCourse(courseId, title, description, accessToken);
    setCourse(updated);
  }

  async function handleDelete() {
    if (
      !confirm(
        `Delete the course "${course?.title}" and all its documents? This cannot be undone.`
      )
    )
      return;
    setDeleting(true);
    try {
      await deleteCourse(courseId, accessToken);
      router.push('/courses');
    } catch (err) {
      // Show the server's reason (e.g. a 403) instead of implying a retry will help.
      showToast(
        err instanceof Error && err.message ? err.message : 'Could not delete the course.',
        'err',
      );
      setDeleting(false);
    }
  }

  async function handleReindexAll() {
    if (reindexing) return;
    setReindexing(true);
    try {
      const { enqueued, skipped } = await reindexCourse(courseId, accessToken);
      showToast(
        skipped > 0
          ? `Queued ${enqueued} documents (${skipped} skipped — file missing).`
          : `Queued ${enqueued} documents for re-ingestion.`,
        'ok'
      );
      refreshDocuments();
    } catch {
      showToast('Could not start re-indexing. Try again.', 'err');
    } finally {
      setReindexing(false);
    }
  }

  // Every course endpoint requires a token, and useSession() is still loading on
  // the first render after a reload: fetching then only produces a stale 401.
  useEffect(() => {
    async function load() {
      try {
        const courseData = await getCourse(courseId, accessToken);
        setCourse(courseData);
        setError(null);
      } catch (err) {
        setError(
          err instanceof ApiError && err.status === 404
            ? COURSE_NOT_FOUND
            : err instanceof Error
              ? err.message
              : 'Failed to load course'
        );
      } finally {
        setLoading(false);
      }
    }
    if (courseId && accessToken) load();
  }, [courseId, accessToken]);

  useEffect(() => {
    async function loadDocs() {
      try {
        let page = await getDocumentListPage(courseId, accessToken);
        const items = [...page.items];
        // Read the ref at every step: "Load more" can open a page during a refresh.
        for (let loaded = 1; page.next_cursor && loaded < openPagesRef.current; loaded++) {
          page = await getDocumentListPage(courseId, accessToken, page.next_cursor);
          items.push(...page.items);
        }
        setDocs(items);
        setDocsNextCursor(page.next_cursor);
        setDocsError(false);
        // Functional update: auto-select the first row only when nothing is
        // selected, without making selectedId a dependency (that would refetch
        // the list on every row click).
        if (items.length > 0) {
          setSelectedId((current) => current ?? items[0].id);
        }
      } catch {
        // Keep the list: the next poll or the retry below replaces it.
        setDocsError(true);
      } finally {
        setDocsLoading(false);
      }
    }
    if (courseId && accessToken) loadDocs();
  }, [courseId, accessToken, refreshKey]);

  async function loadMoreDocuments() {
    if (!docsNextCursor || docsLoadingMore) return;
    setDocsLoadingMore(true);
    openPagesRef.current++;
    try {
      const page = await getDocumentListPage(courseId, accessToken, docsNextCursor);
      setDocs((current) => [
        ...current,
        ...page.items.filter((item) => !current.some((doc) => doc.id === item.id)),
      ]);
      setDocsNextCursor(page.next_cursor);
    } catch {
      openPagesRef.current--;
      showToast('Could not load more documents. Try again.', 'err');
    } finally {
      setDocsLoadingMore(false);
    }
  }

  // Auto-poll every 5s while documents are processing; stop after 15 min.
  useEffect(() => {
    const hasActive = docs.some((d) => d.status === 'processing' || d.status === 'uploading');
    if (!hasActive) {
      pollStartRef.current = null;
      return;
    }
    if (pollTimedOut) return;
    if (pollStartRef.current === null) pollStartRef.current = Date.now();
    const id = setInterval(() => {
      if (Date.now() - (pollStartRef.current ?? Date.now()) >= POLL_TIMEOUT_MS) {
        setPollTimedOut(true);
        clearInterval(id);
        return;
      }
      refreshDocuments();
    }, POLL_INTERVAL_MS);
    return () => clearInterval(id);
  }, [docs, pollTimedOut, refreshDocuments]);

  if (loading) {
    return (
      <main className="page-fade max-w-8xl mx-auto px-6 py-6">
        <div className="animate-pulse space-y-5">
          <div className="b-hard rounded-lg h-24 bg-blue-dark/5" />
          <div className="grid grid-cols-12 gap-5">
            <div className="col-span-7 space-y-3">
              <div className="h-32 b-hard rounded-lg bg-blue-dark/5" />
              <div className="h-64 b-hard rounded-lg bg-blue-dark/5" />
            </div>
            <div className="col-span-5 h-96 b-hard rounded-lg bg-blue-dark/5" />
          </div>
        </div>
      </main>
    );
  }

  if (error || !course) {
    return (
      <main className="max-w-8xl mx-auto px-6 py-6">
        <div
          className="b-hard rounded-lg p-6 text-center"
          style={{ borderColor: 'var(--color-err)', color: 'var(--color-err)' }}
        >
          <p className="text-sm">{error || 'Course not found'}</p>
          <button
            onClick={() => window.location.reload()}
            className="mt-3 text-sm font-medium underline"
          >
            Retry
          </button>
        </div>
      </main>
    );
  }

  const indexed = docs.filter((d) => d.status === 'ready').length;
  const processing = docs.filter(
    (d) => d.status === 'processing' || d.status === 'uploading'
  ).length;
  const failed = docs.filter((d) => d.status === 'error').length;

  const filtered = docs.filter((d) => {
    if (filter === 'all') return true;
    if (filter === 'ready') return d.status === 'ready';
    if (filter === 'processing') return d.status === 'processing' || d.status === 'uploading';
    if (filter === 'error') return d.status === 'error';
    return true;
  });

  const selected = docs.find((d) => d.id === selectedId) ?? null;

  return (
    <main className="page-fade max-w-8xl mx-auto px-6 py-6">
      {pollTimedOut && (
        <div
          className="mb-4 b-thin rounded-lg px-4 py-3 font-mono text-[11px] flex items-center gap-3"
          style={{ borderColor: 'var(--color-warn)', color: 'var(--color-warn)' }}
        >
          <span>
            Processing is taking longer than expected, so this page stopped checking for progress.
          </span>
          <button
            className="ml-auto underline opacity-80 hover:opacity-100"
            onClick={() => {
              pollStartRef.current = null;
              setPollTimedOut(false);
              refreshDocuments();
            }}
          >
            Check again
          </button>
        </div>
      )}
      {/* Course header */}
      <div className="b-hard rounded-lg bg-white dark:bg-blue-dark/30 px-6 py-5 mb-5 flex flex-col min-[1400px]:flex-row items-start gap-6">
        <div className="flex-1 min-w-0 max-w-full">
          <div className="flex items-center gap-2 font-mono text-[11px] tracking-[0.12em] uppercase opacity-70 mb-3">
            <span>Academy</span>
            <span className="opacity-40">/</span>
            <span>Courses</span>
            <span className="opacity-40">/</span>
            <span className="font-semibold opacity-100 truncate">{course.title}</span>
          </div>
          <h1 className="text-3xl font-medium leading-tight">{course.title}</h1>
          {course.description && (
            <p className="font-mono text-[11px] opacity-70 mt-1">{course.description}</p>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-4 sm:gap-6 border-blue-dark/18 dark:border-white/22 min-[1400px]:border-l min-[1400px]:pl-6">
          <Stat2 n={docs.length} k="documents" />
          <Stat2 n={indexed} k="indexed" />
          <Stat2 n={processing} k="processing" warn={processing > 0} />
          <Stat2 n={failed} k="failed" err={failed > 0} />
        </div>

        <div className="flex flex-wrap items-center gap-2 min-[1400px]:flex-shrink-0">
          <button
            className="btn-ghost"
            onClick={() =>
              selected && router.push(`/courses/${courseId}/documents/${selected.id}/preview`)
            }
            disabled={!selected}
          >
            Open viewer
          </button>
          {canEdit && (
            <button
              className="btn-ghost"
              onClick={handleReindexAll}
              disabled={reindexing || docs.length === 0}
              title="Re-ingest all documents (full parse → chunk → BM25 → QVAC)"
            >
              {reindexing ? 'Queuing…' : '↺ Reindex all'}
            </button>
          )}
          {canEdit && (
            <>
              <button
                className="btn-ghost"
                onClick={() => setShowEdit(true)}
                title="Edit course title and description"
              >
                Edit
              </button>
              <button
                className="btn-ghost"
                onClick={() => setShowEnrolment(true)}
                title="Choose who can enrol and see the enrolled students"
              >
                Students
              </button>
              <button
                className="btn-ghost"
                onClick={handleDelete}
                disabled={deleting}
                style={{ color: 'var(--color-err)' }}
                title="Delete course and all its documents"
              >
                {deleting ? 'Deleting…' : 'Delete'}
              </button>
            </>
          )}
          {canEdit && (
            <button
              className="btn-ghost"
              onClick={() => router.push(`/courses/${courseId}/review`)}
              title="Review AI-generated outline, lessons, and quizzes"
            >
              Review
            </button>
          )}
          <button className="btn-primary" onClick={() => router.push(`/courses/${courseId}/study`)}>
            Study →
          </button>
        </div>
      </div>

      {/* Two columns */}
      <div className="grid grid-cols-12 gap-5">
        {/* LEFT — upload + document list */}
        <div className="col-span-12 lg:col-span-7 space-y-5">
          {/* Upload zone — course owner and reviewers only, like the backend write endpoints */}
          {canEdit && (
            <div className="b-hard rounded-lg p-5 bg-white dark:bg-blue-dark/30">
              <div className="flex flex-wrap items-end justify-between b-thin-b pb-1.5 mb-3">
                <span className="font-mono text-[10px] tracking-[0.22em] uppercase opacity-70">
                  Upload · drop or click
                </span>
                <span className="font-mono text-[10px] tracking-[0.18em] uppercase opacity-60">
                  PDF · PPTX · DOCX · MD · TXT · ≤ 50 MB
                </span>
              </div>
              <ErrorBoundary>
                <DocumentUpload
                  courseId={courseId}
                  accessToken={accessToken}
                  onUploadComplete={refreshDocuments}
                />
              </ErrorBoundary>
            </div>
          )}

          {/* Filter bar */}
          <div className="flex flex-wrap items-center gap-2">
            {FILTER_OPTIONS.map((f) => (
              <button
                key={f.id}
                onClick={() => setFilter(f.id)}
                className={`font-mono text-[11px] tracking-[0.18em] uppercase px-2 sm:px-3 h-8 rounded-md transition-all ${
                  filter === f.id
                    ? 'bg-blue-dark text-white dark:bg-white dark:text-blue-dark'
                    : 'b-thin hover:bg-blue-dark/5'
                }`}
              >
                {f.label}
              </button>
            ))}
            <span className="ml-auto font-mono text-[11px] opacity-60">
              {filtered.length} shown
            </span>
          </div>

          {/* Document list */}
          <div className="b-hard rounded-lg bg-white dark:bg-blue-dark/30 overflow-hidden">
            <div className="grid grid-cols-[1fr_72px] sm:grid-cols-[1fr_100px_120px_56px] gap-3 px-4 py-2.5 b-thin-b font-mono text-[10px] tracking-[0.18em] uppercase opacity-70">
              <div>Document</div>
              <div className="hidden sm:block">Size</div>
              <div className="hidden sm:block">Status</div>
              <div />
            </div>

            {docsError && (
              <div role="alert" className="p-4 flex items-center gap-3 font-mono text-[11px]">
                <span className="opacity-60">Could not load the documents.</span>
                <button className="btn-ghost" onClick={refreshDocuments}>
                  Retry
                </button>
              </div>
            )}
            {docsLoading ? (
              <div className="p-6 space-y-3">
                {[1, 2, 3].map((i) => (
                  <div key={i} className="animate-pulse h-12 bg-blue-dark/5 rounded" />
                ))}
              </div>
            ) : docsError && docs.length === 0 ? null : filtered.length === 0 ? (
              filter === 'all' ? (
                <div className="p-10 text-center">
                  <div className="mx-auto w-10 h-10 b-thin rounded-md mb-4 stripes" />
                  <p className="font-medium mb-1">No documents yet</p>
                  <p className="font-mono text-[11px] opacity-60 leading-relaxed mb-4 max-w-xs mx-auto">
                    Drop a PDF, PPTX, DOCX, MD or TXT file in the area above, or click there to
                    choose one. Academy indexes it, and the AI tutor can then answer from it.
                  </p>
                </div>
              ) : (
                <div className="p-10 text-center font-mono text-[11px] opacity-60">
                  No documents in this view.
                </div>
              )
            ) : (
              <>
                {filtered.map((doc) => (
                  <DocRow
                    key={doc.id}
                    doc={doc}
                    selected={doc.id === selectedId}
                    onSelect={() => setSelectedId(doc.id)}
                    onOpen={() => router.push(`/courses/${courseId}/documents/${doc.id}/preview`)}
                    onDeleted={refreshDocuments}
                    canDelete={canEdit}
                    accessToken={accessToken}
                  />
                ))}
                {docsNextCursor && filter === 'all' && (
                  <div className="p-4 flex justify-center b-thin-t">
                    <button
                      className="btn-ghost"
                      onClick={loadMoreDocuments}
                      disabled={docsLoadingMore}
                    >
                      {docsLoadingMore ? 'Loading…' : 'Load more documents'}
                    </button>
                  </div>
                )}
              </>

            )}
          </div>
        </div>

        {/* RIGHT — document detail panel */}
        <div className="col-span-12 lg:col-span-5">
          <div className="b-hard rounded-lg bg-white dark:bg-blue-dark/30 sticky top-20">
            {selected ? (
              <>
                <div className="px-5 py-4 b-thin-b">
                  <div className="font-mono text-[10px] tracking-[0.22em] uppercase opacity-70 mb-1">
                    Document detail
                  </div>
                  <h3 className="font-medium leading-tight truncate">{selected.filename}</h3>
                  <div className="font-mono text-[11px] opacity-70 mt-1">
                    {selected.documentType || 'lecture'} · {formatSize(selected.size)}
                  </div>
                </div>
                <div className="p-5 space-y-5">
                  <div>
                    <div className="flex items-end justify-between b-thin-b pb-1.5 mb-3">
                      <span className="font-mono text-[10px] tracking-[0.22em] uppercase opacity-70">
                        Lifecycle
                      </span>
                    </div>
                    <Lifecycle
                      status={selected.status}
                      processingStage={selected.processingStage}
                      updatedAt={selected.updatedAt}
                    />
                  </div>

                  {selected.status === 'ready' &&
                    selected.indexingStatus &&
                    INDEXING_WARNINGS[selected.indexingStatus] && (
                      <div
                        role="status"
                        className="b-hard-1 rounded-md p-3"
                        style={{ borderColor: 'var(--color-warn)', color: 'var(--color-warn)' }}
                      >
                        <div className="font-mono text-[10px] tracking-[0.2em] uppercase mb-1">
                          Warning
                        </div>
                        <div className="font-mono text-[12px] leading-relaxed">
                          {INDEXING_WARNINGS[selected.indexingStatus]}
                        </div>
                      </div>
                    )}

                  {selected.status === 'error' && selected.errorMessage && (
                    <div
                      className="b-hard-1 rounded-md p-3"
                      style={{ borderColor: 'var(--color-err)', color: 'var(--color-err)' }}
                    >
                      <div className="font-mono text-[10px] tracking-[0.2em] uppercase mb-1">
                        Error
                      </div>
                      <div className="font-mono text-[12px] leading-relaxed">
                        {selected.errorMessage}
                      </div>
                    </div>
                  )}

                  <ErrorBoundary>
                    {/* A new key drops the details of another document or an earlier stage. */}
                    <DocumentProcessingPanel
                      key={`${selected.id}-${selected.processingStage}`}
                      documentId={selected.id}
                      accessToken={accessToken}
                      onViewPreview={() =>
                        router.push(`/courses/${courseId}/documents/${selected.id}/preview`)
                      }
                    />
                  </ErrorBoundary>

                  <div className="flex flex-wrap items-center gap-2 b-thin-t pt-4">
                    <button
                      className="btn-ghost"
                      onClick={() =>
                        router.push(`/courses/${courseId}/documents/${selected.id}/preview`)
                      }
                    >
                      Open in viewer →
                    </button>
                    <button
                      className="btn-primary"
                      onClick={() => router.push(`/courses/${courseId}/study`)}
                    >
                      Use in study
                    </button>
                  </div>
                </div>
              </>
            ) : (
              <div className="p-10 text-center">
                <div className="font-mono text-[10px] tracking-[0.22em] uppercase opacity-70 mb-1">
                  Document detail
                </div>
                <div className="font-mono text-[11px] opacity-50 mt-3">
                  Select a document to inspect it.
                </div>
              </div>
            )}
          </div>
        </div>
      </div>

      {showEdit && course && (
        <EditCourseModal course={course} onClose={() => setShowEdit(false)} onSave={handleEdit} />
      )}
      {showEnrolment && (
        <EnrolmentModal
          course={course}
          accessToken={accessToken}
          onClose={() => setShowEnrolment(false)}
        />
      )}
    </main>
  );
}

function Stat2({ n, k, warn, err }: { n: number; k: string; warn?: boolean; err?: boolean }) {
  const cls = err ? 'text-err' : warn ? 'text-warn' : '';
  return (
    <div className="text-center">
      <div className={`text-xl tnum font-medium ${cls}`}>{n}</div>
      <div className="font-mono text-[9px] tracking-[0.18em] uppercase opacity-70">{k}</div>
    </div>
  );
}

function DocRow({
  doc,
  selected,
  onSelect,
  onOpen,
  onDeleted,
  canDelete,
  accessToken,
}: {
  doc: DocumentListRow;
  selected: boolean;
  onSelect: () => void;
  onOpen: () => void;
  onDeleted?: () => void;
  canDelete: boolean;
  accessToken?: string;
}) {
  const { showToast } = useToast();
  const [deleting, setDeleting] = useState(false);
  const indexingWarning = doc.status === 'ready' && doc.indexingStatus
    ? INDEXING_WARNINGS[doc.indexingStatus]
    : undefined;
  const statusLabel = indexingWarning ? 'Keyword only' : doc.status;
  const dot = indexingWarning ? 'var(--color-warn)' : STATE_DOT[doc.status] || 'var(--color-idle)';
  const animated = doc.status === 'processing' || doc.status === 'uploading';

  async function handleDelete(e: React.MouseEvent) {
    e.stopPropagation();
    if (!confirm(`Delete "${doc.filename}"?`)) return;
    setDeleting(true);
    try {
      await deleteDocument(doc.id, accessToken);
      onDeleted?.();
    } catch {
      showToast('Could not delete document. Try again.', 'err');
      setDeleting(false);
    }
  }

  return (
    <div
      onClick={onSelect}
      className={`grid grid-cols-[1fr_72px] sm:grid-cols-[1fr_100px_120px_56px] gap-3 px-4 py-3 b-thin-b items-center cursor-pointer transition-colors group ${
        selected ? 'bg-blue-dark/8 dark:bg-white/10' : 'hover:bg-blue-dark/5 dark:hover:bg-white/5'
      }`}
    >
      <div className="flex items-center gap-3 min-w-0">
        <div className="w-8 h-10 b-thin stripes flex-shrink-0 rounded-sm" />
        <div className="min-w-0">
          <div className="text-sm font-medium truncate">{doc.filename}</div>
          <div className="font-mono text-[10px] opacity-60 mt-0.5 uppercase">
            {doc.documentType || 'lecture'}
            {indexingWarning && <span className="sm:hidden"> · {statusLabel}</span>}
          </div>
        </div>
      </div>

      <div className="hidden sm:block font-mono text-[11px] opacity-80 tnum">
        {formatSize(doc.size)}
      </div>

      <div className="hidden sm:block">
        <span className="chip" title={indexingWarning} style={{ color: dot, borderColor: dot, border: '1px solid' }}>
          <span
            className={`inline-block w-1.5 h-1.5 rounded-full ${animated ? 'dotpulse' : ''}`}
            style={{ background: dot }}
          />
          {statusLabel}
        </span>
      </div>

      <div className="flex items-center gap-1">
        <button
          onClick={(e) => {
            e.stopPropagation();
            onOpen();
          }}
          className="max-sm:p-2 font-mono text-sm opacity-60 hover:opacity-100"
          title="Open preview"
        >
          →
        </button>
        {canDelete && (
          <button
            onClick={handleDelete}
            disabled={deleting}
            className="opacity-0 group-hover:opacity-60 any-pointer-coarse:opacity-100 focus-visible:opacity-100 hover:!opacity-100 transition-opacity max-sm:p-2 p-1 rounded hover:bg-red-50 text-gray-400 hover:text-red-500 disabled:cursor-not-allowed"
            title="Delete document"
          >
            {deleting ? (
              <svg className="h-3.5 w-3.5 animate-spin" fill="none" viewBox="0 0 24 24">
                <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
                <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8H4z" />
              </svg>
            ) : (
              <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" strokeWidth={1.5} stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" d="M14.74 9l-.346 9m-4.788 0L9.26 9m9.968-3.21c.342.052.682.107 1.022.166m-1.022-.165L18.16 19.673a2.25 2.25 0 01-2.244 2.077H8.084a2.25 2.25 0 01-2.244-2.077L4.772 5.79m14.456 0a48.108 48.108 0 00-3.478-.397m-12 .562c.34-.059.68-.114 1.022-.165m0 0a48.11 48.11 0 013.478-.397m7.5 0v-.916c0-1.18-.91-2.164-2.09-2.201a51.964 51.964 0 00-3.32 0c-1.18.037-2.09 1.022-2.09 2.201v.916m7.5 0a48.667 48.667 0 00-7.5 0" />
              </svg>
            )}
          </button>
        )}
      </div>
    </div>
  );
}
