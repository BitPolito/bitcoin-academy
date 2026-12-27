'use client';

import { useEffect, useState } from 'react';
import { QRCodeSVG } from 'qrcode.react';

import type { Course } from '@/lib/services/courses';
import {
  getEnrolment,
  removeStudent,
  replaceCourseLink,
  setCourseAccess,
  type CourseAccess,
  type EnrolledStudent,
  type EnrolmentSettings,
} from '@/lib/services/enrolment';

interface EnrolmentModalProps {
  course: Course;
  accessToken?: string;
  onClose: () => void;
}

const OPTIONS: { value: CourseAccess; label: string; hint: string }[] = [
  { value: 'private', label: 'Private', hint: 'Nobody new can enrol.' },
  { value: 'link', label: 'With the link', hint: 'Who opens the link of the course can enrol.' },
  { value: 'open', label: 'Open', hint: 'Every signed-in user sees the course and can enrol.' },
];

function studentName(student: EnrolledStudent): string {
  return student.display_name || student.email || 'Student without a name';
}

export function EnrolmentModal({ course, accessToken, onClose }: EnrolmentModalProps) {
  const courseId = String(course.id);
  const [settings, setSettings] = useState<EnrolmentSettings | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState<string | null>(null);

  useEffect(() => {
    getEnrolment(courseId, accessToken)
      .then(setSettings)
      .catch(() => setError('Could not load the enrolment settings. Close and try again.'));
  }, [courseId, accessToken]);

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === 'Escape') onClose();
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  async function change(request: Promise<EnrolmentSettings>) {
    setBusy(true);
    setError(null);
    try {
      setSettings(await request);
    } catch (err) {
      setError(err instanceof Error && err.message ? err.message : 'Could not save. Try again.');
    } finally {
      setBusy(false);
    }
  }

  async function copy(link: string) {
    try {
      await navigator.clipboard.writeText(link);
      setCopied(link);
    } catch {
      setError('Could not copy the link. Select it and copy it by hand.');
    }
  }

  function replaceLink() {
    if (!confirm('Replace the link? The one you have shared stops working.')) return;
    void change(replaceCourseLink(courseId, accessToken));
  }

  function remove(student: EnrolledStudent) {
    if (!confirm(`Remove ${studentName(student)} from the course?`)) return;
    void change(removeStudent(courseId, student.user_id, accessToken));
  }

  const link =
    settings?.access === 'link' && settings.join_code
      ? `${window.location.origin}/join/${settings.join_code}`
      : null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-6"
      style={{ background: 'rgba(0,28,224,0.18)' }}
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="enrolment-title"
        className="b-hard rounded-lg bg-white dark:bg-blue-dark w-full max-w-xl max-h-full overflow-y-auto p-7"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-4 mb-5">
          <h2 id="enrolment-title" className="text-2xl font-medium">
            Who can enrol in {course.title}
          </h2>
          <button
            autoFocus
            onClick={onClose}
            aria-label="Close"
            className="font-mono text-lg opacity-50 hover:opacity-100 leading-none"
          >
            ×
          </button>
        </div>

        {error && (
          <div role="alert" className="mb-4 text-sm text-err">
            {error}
          </div>
        )}
        {!settings && !error && <p className="font-mono text-[11px] opacity-60">Loading…</p>}

        {settings && (
          <>
            <fieldset disabled={busy} className="space-y-3 mb-5">
              <legend className="sr-only">Who can enrol</legend>
              {OPTIONS.map(({ value, label, hint }) => (
                <label key={value} className="flex items-start gap-3 cursor-pointer">
                  <input
                    type="radio"
                    name="access"
                    className="mt-1"
                    checked={settings.access === value}
                    onChange={() => change(setCourseAccess(courseId, value, accessToken))}
                  />
                  <span>
                    <span className="font-medium">{label}</span>
                    <span className="block text-sm opacity-70">{hint}</span>
                  </span>
                </label>
              ))}
            </fieldset>

            {link && (
              <div className="b-thin-t pt-4 mb-5">
                <input
                  readOnly
                  value={link}
                  aria-label="Link of the course"
                  onFocus={(e) => e.target.select()}
                  className="w-full h-10 px-3 b-hard rounded-md bg-transparent font-mono text-[12px]"
                />
                <div className="flex items-center gap-2 mt-3">
                  <button className="btn-primary" onClick={() => copy(link)}>
                    {copied === link ? 'Copied' : 'Copy link'}
                  </button>
                  <button className="btn-ghost" onClick={replaceLink} disabled={busy}>
                    Replace link
                  </button>
                </div>
                <QRCodeSVG
                  value={link}
                  size={192}
                  marginSize={4}
                  title="QR code of the link"
                  className="mt-4"
                />
              </div>
            )}

            <div className="b-thin-t pt-4">
              <h3 className="font-medium mb-1">Enrolled students ({settings.students.length})</h3>
              <p className="text-sm opacity-70 mb-3">
                They stay enrolled when you change the setting or the link.
              </p>
              <ul>
                {settings.students.map((student) => (
                  <li key={student.user_id} className="flex items-center gap-3 py-2 b-thin-t">
                    <span className="flex-1 min-w-0">
                      <span className="block truncate">{studentName(student)}</span>
                      {student.display_name && student.email && (
                        <span className="block truncate font-mono text-[11px] opacity-70">
                          {student.email}
                        </span>
                      )}
                    </span>
                    <button
                      className="btn-ghost"
                      onClick={() => remove(student)}
                      disabled={busy}
                      aria-label={`Remove ${studentName(student)}`}
                    >
                      Remove
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
