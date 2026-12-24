'use client';

import Link from 'next/link';
import type { Course } from '@/lib/services/courses';

interface DocStats {
  total: number;
  ready: number;
  processing: number;
  error: number;
}

interface CourseCardProps {
  course: Course;
  stats?: DocStats | null;
  /** For an open course that the user has not joined: the card has a button instead of a link. */
  onEnrol?: () => void;
  enrolling?: boolean;
}

function Mini({ n, k, warn }: { n: number; k: string; warn?: boolean }) {
  return (
    <div className="text-center">
      <div className="text-xl tnum font-medium" style={warn ? { color: 'var(--color-warn)' } : {}}>
        {n}
      </div>
      <div className="font-mono text-[9px] tracking-[0.18em] uppercase opacity-70 mt-0.5">{k}</div>
    </div>
  );
}

const CARD = 'b-hard rounded-lg p-5 bg-white dark:bg-blue-dark/30';

export function CourseCard({ course, stats = null, onEnrol, enrolling }: CourseCardProps) {
  const failed = stats?.error ?? 0;
  const processing = stats?.processing ?? 0;
  const statusDot =
    failed > 0
      ? { color: 'var(--color-err)', label: `${failed} failed` }
      : processing > 0
        ? { color: 'var(--color-warn)', label: `${processing} processing` }
        : stats
          ? { color: 'var(--color-ok)', label: 'all indexed' }
          : { color: 'currentColor', label: 'ready' };

  const content = (
    <>
      {/* Top row */}
      <div className="flex items-center justify-between mb-3">
        <span className="font-mono text-[10px] tracking-[0.2em] uppercase opacity-70">
          {course.description ? course.description.slice(0, 20) : 'Course'}
        </span>
      </div>

      {/* Striped cover */}
      <div
        className="stripes b-thin rounded-md mb-4 relative overflow-hidden"
        style={{ aspectRatio: '16/7' }}
      >
        <div className="absolute inset-0 flex items-center justify-center">
          <span className="font-mono text-[10px] tracking-[0.18em] uppercase opacity-50">
            {course.title.slice(0, 16)}
          </span>
        </div>
        <div className="absolute top-1.5 left-1.5 w-2 h-2 border-l border-t border-current opacity-40" />
        <div className="absolute top-1.5 right-1.5 w-2 h-2 border-r border-t border-current opacity-40" />
        <div className="absolute bottom-1.5 left-1.5 w-2 h-2 border-l border-b border-current opacity-40" />
        <div className="absolute bottom-1.5 right-1.5 w-2 h-2 border-r border-b border-current opacity-40" />
      </div>

      <h3 className="text-lg font-medium leading-snug mb-1">{course.title}</h3>
      {course.description && (
        <div className="font-mono text-[11px] opacity-70 mb-3 line-clamp-1">
          {course.description}
        </div>
      )}

      {/* Doc stats grid */}
      {stats && (
        <div className="grid grid-cols-3 gap-2 mb-4">
          <Mini n={stats.total} k="docs" />
          <Mini n={stats.ready} k="indexed" />
          <Mini n={processing + failed} k="open" warn={failed > 0 || processing > 0} />
        </div>
      )}

      {/* Footer */}
      <div className="flex items-center b-thin-t pt-3 mt-auto">
        {onEnrol ? (
          <>
            <button
              className="btn-primary"
              onClick={onEnrol}
              disabled={enrolling}
              aria-label={`Enrol in ${course.title}`}
            >
              {enrolling ? 'Enrolling…' : 'Enrol'}
            </button>
            <span className="ml-3 text-xs opacity-70">
              Who manages the course will see your name and email address.
            </span>
          </>
        ) : (
          <span className="font-mono text-[11px] flex items-center gap-2">
            <span
              className="inline-block w-1.5 h-1.5 rounded-full flex-shrink-0"
              style={{ background: statusDot.color }}
            />
            {statusDot.label}
          </span>
        )}
      </div>
    </>
  );

  if (onEnrol) return <div className={CARD}>{content}</div>;
  return (
    <Link href={`/courses/${course.id}`} className={`${CARD} hover-card cursor-pointer block`}>
      {content}
    </Link>
  );
}
