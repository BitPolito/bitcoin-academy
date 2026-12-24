'use client';

import { useCallback, useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useParams, useSearchParams } from 'next/navigation';
import { useSession } from 'next-auth/react';
import type { ApiStudyResponse, StudyAction } from '@/lib/api/types';
import { getCourse, getCourseLessons, type Course, type Lesson } from '@/lib/services/courses';
import { getDocumentListRows } from '@/lib/api/documents';
import {
  getCourseProgress,
  markLessonComplete,
  type Badge,
  type CourseProgress,
} from '@/lib/services/progress';
import { SplitPane } from '@/components/study/SplitPane';
import { SourcePane } from '@/components/study/SourcePane';
import { OutputPane } from '@/components/study/OutputPane';
import { BadgeDisplay } from '@/components/ui/BadgeDisplay';
import { ErrorBoundary } from '@/components/ui/ErrorBoundary';
import { Spinner } from '@/components/ui/Spinner';
import { useToast } from '@/components/ui/Toast';
import {
  getMyCertificates,
  issueCertificate,
  type Certificate,
} from '@/lib/services/certificates';
import { fetchHealthStatus, type HealthStatus } from '@/lib/services/health';
import { ApiError } from '@/lib/api';
import { loginFromHere } from '@/lib/auth/callback';
import { openPage } from '@/lib/openPage';
import { COURSE_NOT_FOUND } from '@/lib/services/enrolment';

const QVAC_NOTICES: Partial<Record<HealthStatus['qvac'], string>> = {
  loading:
    'The AI models are loading. The first time, the download (about 3 GB) can take several minutes. This notice disappears when they are ready.',
  failed:
    'The AI models could not be loaded. The service tries again by itself. If the problem persists, tell the people who run the platform.',
  unreachable:
    'The AI service is temporarily unavailable. Answers may be incomplete.',
};

export default function StudyPage() {
  const userId = useSession().data?.user?.id;
  const [lastUserId, setLastUserId] = useState(userId);
  // A lost connection also ends the session for a moment: only another user starts a new page.
  if (userId && userId !== lastUserId) setLastUserId(userId);
  return <StudyContent key={lastUserId} />;
}

function StudyContent() {
  const params = useParams();
  const searchParams = useSearchParams();
  const courseId = params.courseId as string;
  const { data: session, status } = useSession();
  const accessToken = session?.user?.accessToken;
  const { showToast } = useToast();

  const initialQuery = searchParams.get('q') ?? '';
  const initialAction = (searchParams.get('action') as StudyAction) || null;

  const [course, setCourse] = useState<Course | null>(null);
  const [lessons, setLessons] = useState<Lesson[]>([]);
  const [selectedLesson, setSelectedLesson] = useState<Lesson | null>(null);
  const [completedLessons, setCompletedLessons] = useState<Set<string>>(new Set());
  const [courseProgress, setCourseProgress] = useState<CourseProgress | null>(null);
  const [newBadges, setNewBadges] = useState<Badge[]>([]);
  const [certificate, setCertificate] = useState<Certificate | null>(null);
  const [certLoading, setCertLoading] = useState(false);
  const [loading, setLoading] = useState(true);
  const [notFound, setNotFound] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [hasIndexedDocs, setHasIndexedDocs] = useState(false);
  const [lastActionResult, setLastActionResult] = useState<{
    result: ApiStudyResponse;
    lesson: Lesson | null;
  } | null>(null);
  const [qvacStatus, setQvacStatus] = useState<HealthStatus['qvac']>('unknown');

  const activeCitationDocIds = useMemo(() => {
    if (!lastActionResult) return new Set<string>();
    return new Set(
      lastActionResult.result.citations.map((c) => c.doc_id).filter(Boolean) as string[]
    );
  }, [lastActionResult]);

  const lastStudiedLessonId = lastActionResult?.lesson ? String(lastActionResult.lesson.id) : null;

  const handleActionResult = useCallback((result: ApiStudyResponse, lesson: Lesson | null) => {
    setLastActionResult({ result, lesson });
  }, []);

  // Signed out in another tab. NextAuth reports the same when it cannot read the session, for
  // example offline: only the answer of the server sends the student to the sign-in page.
  useEffect(() => {
    if (status !== 'unauthenticated') return;
    async function leave() {
      try {
        const response = await fetch('/api/auth/session');
        if (!response.ok) return;
        const { user } = await response.json();
        openPage(user ? window.location.pathname + window.location.search : loginFromHere());
      } catch {
        /* asked again when the connection is back or the student returns to this tab */
      }
    }
    const onVisible = () => {
      if (document.visibilityState === 'visible') void leave();
    };
    void leave();
    window.addEventListener('online', leave);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      window.removeEventListener('online', leave);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [status]);

  // Poll /health every 30 s; the banner follows the QVAC state and clears by itself.
  useEffect(() => {
    let cancelled = false;
    async function check() {
      try {
        const h = await fetchHealthStatus();
        if (!cancelled) setQvacStatus(h.qvac);
      } catch {
        if (!cancelled) setQvacStatus('unreachable');
      }
    }
    check();
    const id = setInterval(check, 30_000);
    return () => { cancelled = true; clearInterval(id); };
  }, []);

  useEffect(() => {
    async function load() {
      try {
        const [courseData, lessonsData, docs] = await Promise.all([
          getCourse(courseId, accessToken),
          getCourseLessons(courseId, accessToken),
          getDocumentListRows(courseId, accessToken),
        ]);
        setCourse(courseData);
        setLessons(lessonsData);
        // A renewed token loads the page again: keep the place of the student.
        setSelectedLesson(
          (current) => lessonsData.find((l) => l.id === current?.id) ?? lessonsData[0] ?? null,
        );
        setHasIndexedDocs(docs.some((d) => d.status === 'ready'));
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) setNotFound(true);
        else setLoadError(err instanceof Error ? err.message : 'Please try again.');
      } finally {
        setLoading(false);
      }
    }

    async function loadProgress() {
      try {
        // Loaded together, so the claim button does not flash before the certificate.
        const [p, certificates] = await Promise.all([
          getCourseProgress(courseId, accessToken),
          getMyCertificates(accessToken).catch(() => []),
        ]);
        setCertificate(certificates.find((c) => c.course_id === courseId) ?? null);
        setCourseProgress(p);
        if (p.completedLessonIds.length > 0) {
          setCompletedLessons(new Set(p.completedLessonIds));
        }
      } catch {
        /* non-critical */
      }
    }

    // After a reload the session is still loading: a request without a token only gets a 401.
    if (courseId && accessToken) {
      load();
      loadProgress();
    }
  }, [courseId, accessToken, attempt]);

  const handleClaimCertificate = useCallback(async () => {
    if (!accessToken || certLoading) return;
    setCertLoading(true);
    try {
      const cert = await issueCertificate(courseId, accessToken);
      setCertificate(cert);
    } catch (err) {
      showToast(err instanceof Error ? err.message : 'Could not issue the certificate.', 'err');
    } finally {
      setCertLoading(false);
    }
  }, [courseId, accessToken, certLoading, showToast]);

  const handleMarkComplete = useCallback(
    async (lesson: Lesson) => {
      if (!accessToken) return;
      const lessonId = String(lesson.id);
      try {
        const result = await markLessonComplete(lessonId, courseId, accessToken);
        setCompletedLessons((prev) => new Set([...prev, lessonId]));
        setCourseProgress(result.courseProgress);
        if (result.newBadges.length > 0) {
          setNewBadges(result.newBadges);
          setTimeout(() => setNewBadges([]), 5000);
        }
      } catch (err) {
        const reason = err instanceof Error ? ` ${err.message}` : '';
        showToast(`The lesson was not marked as complete.${reason}`, 'err');
      }
    },
    [courseId, accessToken, showToast]
  );

  const qvacNotice = QVAC_NOTICES[qvacStatus];
  const canClaimCertificate =
    courseProgress?.percent === 100 && courseProgress.chapterTests.every((t) => t.score !== null);

  if (loading) {
    return (
      <div className="h-[calc(100dvh-3.5rem-1px)] flex items-center justify-center">
        <Spinner size="md" label="Loading…" />
      </div>
    );
  }

  if (notFound) {
    return (
      <div className="h-[calc(100dvh-3.5rem-1px)] flex items-center justify-center p-6">
        <p className="text-sm">{COURSE_NOT_FOUND}</p>
      </div>
    );
  }

  // A reload that fails after the first one leaves the course on the screen.
  if (loadError && !course) {
    return (
      <div className="h-[calc(100dvh-3.5rem-1px)] flex items-center justify-center p-6">
        <div role="alert" className="text-center text-sm">
          <p className="font-medium mb-1">This course could not be loaded.</p>
          <p className="mb-4">{loadError}</p>
          <button
            onClick={() => {
              setLoadError(null);
              setLoading(true);
              setAttempt((n) => n + 1);
            }}
            className="btn-ghost text-sm"
          >
            Retry
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col h-[calc(100dvh-3.5rem-1px)]">
      {/* QVAC loading / unavailable banner */}
      {qvacNotice && (
        <div
          className="flex-shrink-0 flex items-center gap-3 px-6 py-2 font-mono text-[11px]"
          style={{ background: '#a55a0015', borderBottom: '1px solid var(--color-warn)', color: 'var(--color-warn)' }}
          role={qvacStatus === 'loading' ? 'status' : 'alert'}
        >
          <span
            className="inline-block w-1.5 h-1.5 rounded-full flex-shrink-0"
            style={{ background: 'var(--color-warn)' }}
          />
          {qvacNotice}
        </div>
      )}

      {/* Progress strip */}
      {courseProgress && (
        <div className="flex-shrink-0 px-6 py-2 bg-white dark:bg-blue-dark b-thin-b flex items-center gap-4">
          <span className="font-mono text-[10px] tracking-[0.18em] uppercase opacity-70 whitespace-nowrap">
            Progress
          </span>
          <div className="flex-1 h-1.5 b-thin overflow-hidden rounded-none">
            <div
              role="progressbar"
              aria-valuenow={courseProgress.percent}
              aria-valuemin={0}
              aria-valuemax={100}
              className="h-full bg-blue-dark dark:bg-white transition-all"
              style={{ width: `${courseProgress.percent}%` }}
            />
          </div>
          <span className="font-mono text-[11px] opacity-60 whitespace-nowrap">
            {courseProgress.completedCount}/{courseProgress.lessonCount}
          </span>
        </div>
      )}

      {/* Chapter tests: the certificate needs all of them */}
      {courseProgress && courseProgress.chapterTests.length > 0 && (
        <nav
          aria-label="Chapter tests"
          // On a phone they stay on one line, and the browser leaves a link cut by its edge there.
          onFocus={(e) => e.target.scrollIntoView({ block: 'nearest', inline: 'center' })}
          className="flex-shrink-0 flex max-md:overflow-x-auto max-md:whitespace-nowrap md:flex-wrap items-center gap-x-4 gap-y-1 px-6 py-2 b-thin-b bg-white dark:bg-blue-dark text-[12px]"
        >
          <span className="font-mono text-[10px] tracking-[0.18em] uppercase opacity-70">
            Chapter tests
          </span>
          {courseProgress.chapterTests.map((test) => (
            <Link
              key={test.chapterId}
              href={`/courses/${courseId}/chapters/${test.chapterId}/test`}
              className="underline"
            >
              {test.title} ({test.score === null ? 'to pass' : `${test.score}%`})
            </Link>
          ))}
        </nav>
      )}

      {/* Badge notification */}
      {newBadges.length > 0 && (
        <div className="flex-shrink-0 flex items-center gap-3 px-6 py-2 b-thin-b bg-white dark:bg-blue-dark">
          <span className="font-mono text-[10px] tracking-[0.18em] uppercase opacity-70">
            {newBadges.length === 1 ? 'Badge earned' : 'Badges earned'}
          </span>
          <div className="flex gap-2">
            {newBadges.map((badge) => (
              <BadgeDisplay key={badge.id} badge={badge} size="sm" />
            ))}
          </div>
        </div>
      )}

      {/* Certificate CTA — shown when the lessons and the chapter tests are done */}
      {canClaimCertificate && !certificate && (
        <div className="flex-shrink-0 flex items-center gap-4 px-6 py-2.5 b-thin-b bg-white dark:bg-blue-dark/20">
          <svg className="w-4 h-4 flex-shrink-0 opacity-70" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.5}>
            <path strokeLinecap="round" strokeLinejoin="round" d="M9 12.75L11.25 15 15 9.75M21 12c0 1.268-.63 2.39-1.593 3.068a3.745 3.745 0 01-1.043 3.296 3.745 3.745 0 01-3.296 1.043A3.745 3.745 0 0112 21c-1.268 0-2.39-.63-3.068-1.593a3.746 3.746 0 01-3.296-1.043 3.745 3.745 0 01-1.043-3.296A3.745 3.745 0 013 12c0-1.268.63-2.39 1.593-3.068a3.745 3.745 0 011.043-3.296 3.746 3.746 0 013.296-1.043A3.746 3.746 0 0112 3c1.268 0 2.39.63 3.068 1.593a3.746 3.746 0 013.296 1.043 3.746 3.746 0 011.043 3.296A3.745 3.745 0 0121 12z" />
          </svg>
          <span className="font-mono text-[11px] tracking-[0.14em] uppercase opacity-80 flex-1">
            Course completed. Get your certificate
          </span>
          <button
            onClick={handleClaimCertificate}
            disabled={certLoading}
            className="btn-primary text-sm py-1 px-3 disabled:opacity-60"
          >
            {certLoading ? 'Issuing…' : 'Get certificate'}
          </button>
        </div>
      )}

      {/* Certificate issued confirmation */}
      {certificate && (
        <div className="flex-shrink-0 flex items-center gap-4 px-6 py-2.5 b-thin-b bg-white dark:bg-blue-dark/20">
          <svg className="w-4 h-4 flex-shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.5} style={{ color: 'var(--color-ok)' }}>
            <path strokeLinecap="round" strokeLinejoin="round" d="M9 12.75L11.25 15 15 9.75M21 12c0 1.268-.63 2.39-1.593 3.068a3.745 3.745 0 01-1.043 3.296 3.745 3.745 0 01-3.296 1.043A3.745 3.745 0 0112 21c-1.268 0-2.39-.63-3.068-1.593a3.746 3.746 0 01-3.296-1.043 3.745 3.745 0 01-1.043-3.296A3.745 3.745 0 013 12c0-1.268.63-2.39 1.593-3.068a3.745 3.745 0 011.043-3.296 3.746 3.746 0 013.296-1.043A3.746 3.746 0 0112 3c1.268 0 2.39.63 3.068 1.593a3.746 3.746 0 013.296 1.043 3.746 3.746 0 011.043 3.296A3.745 3.745 0 0121 12z" />
          </svg>
          <span className="font-mono text-[11px] tracking-[0.14em] uppercase flex-1" style={{ color: 'var(--color-ok)' }}>
            Certificate issued. Verification code:
          </span>
          <span className="font-mono text-[12px] font-semibold tracking-widest opacity-80">
            {certificate.code}
          </span>
        </div>
      )}

      {/* Split pane */}
      <div className="flex-1 overflow-hidden">
        <SplitPane
          left={
            <SourcePane
              courseId={courseId}
              accessToken={accessToken}
              courseTitle={course?.title}
              lessons={lessons}
              selectedLesson={selectedLesson}
              completedLessons={completedLessons}
              onSelectLesson={setSelectedLesson}
              onMarkComplete={handleMarkComplete}
              activeCitationDocIds={activeCitationDocIds}
              lastStudiedLessonId={lastStudiedLessonId}
            />
          }
          right={
            <ErrorBoundary>
              <OutputPane
                // Another user can sign in from another tab: start again from their history.
                key={session?.user?.id}
                courseId={courseId}
                userId={session?.user?.id}
                accessToken={accessToken}
                selectedLesson={selectedLesson}
                hasIndexedDocs={hasIndexedDocs}
                initialQuery={initialQuery}
                initialAction={initialAction}
                onActionResult={handleActionResult}
              />
            </ErrorBoundary>
          }
          defaultLeftPercent={40}
        />
      </div>
    </div>
  );
}
