'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import { useParams, useRouter } from 'next/navigation';
import { useSession } from 'next-auth/react';

import { TopBar } from '@/components/ui/TopBar';
import { ApiError } from '@/lib/api';
import { getInvitation, joinWithLink, type CourseInvitation } from '@/lib/services/enrolment';

function reason(err: unknown): string {
  if (err instanceof ApiError && err.status === 404) {
    return 'This link does not work. It may have been replaced: ask who sent it to you for a new one.';
  }
  return err instanceof Error && err.message ? err.message : 'Could not open the link. Try again.';
}

// The proxy sends a signed-out visitor to the sign-in page, and back here afterwards.
export default function JoinCoursePage() {
  const { code } = useParams<{ code: string }>();
  const router = useRouter();
  const { data: session } = useSession();
  const accessToken = session?.user?.accessToken;
  const [course, setCourse] = useState<CourseInvitation | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [joining, setJoining] = useState(false);

  useEffect(() => {
    if (!accessToken) return;
    getInvitation(code, accessToken)
      .then(setCourse)
      .catch((err) => setError(reason(err)));
  }, [code, accessToken]);

  async function handleJoin() {
    setJoining(true);
    setError(null);
    try {
      const joined = await joinWithLink(code, accessToken);
      router.push(`/courses/${joined.id}`);
    } catch (err) {
      setError(reason(err));
      setJoining(false);
    }
  }

  return (
    <div className="min-h-screen bg-surface dark:bg-blue-dark">
      <TopBar />
      <main className="page-fade max-w-xl mx-auto px-6 py-16">
        <div className="b-hard rounded-lg p-7 bg-white dark:bg-blue-dark/30">
          {course ? (
            <>
              <p className="font-mono text-[11px] tracking-[0.12em] uppercase opacity-70 mb-3">
                {course.can_read ? 'You can already open this course' : 'You are invited to'}
              </p>
              <h1 className="text-3xl font-medium leading-tight">{course.title}</h1>
              {course.description && <p className="mt-2 opacity-80">{course.description}</p>}
              {course.can_read ? (
                <Link href={`/courses/${course.course_id}`} className="btn-primary mt-6">
                  Open the course →
                </Link>
              ) : (
                <>
                  <p className="text-sm opacity-70 mt-4">
                    Who manages the course will see your name and email address.
                  </p>
                  <button className="btn-primary mt-6" onClick={handleJoin} disabled={joining}>
                    {joining ? 'Enrolling…' : 'Enrol'}
                  </button>
                </>
              )}
            </>
          ) : (
            !error && <p className="font-mono text-[11px] opacity-60">Opening the link…</p>
          )}
          {error && (
            <div role="alert" className="mt-4 text-sm text-err">
              {error}
            </div>
          )}
          {error && !course && (
            <Link href="/courses" className="btn-ghost mt-6">
              Go to your courses
            </Link>
          )}
        </div>
      </main>
    </div>
  );
}
