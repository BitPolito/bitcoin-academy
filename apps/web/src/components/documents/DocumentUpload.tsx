'use client';

import { useCallback, useRef, useState } from 'react';
import { uploadDocumentWithProgress } from '@/lib/api/documents';
import { ApiError } from '@/lib/api';
import type { MaterialType } from '@/lib/api/types';
import { useToast } from '@/components/ui/Toast';

// ── Constants ──────────────────────────────────────────────────────────────

const MAX_CONCURRENT = 2;
// The API counts uploads per minute.
const RATE_LIMIT_WAIT_MS = 60_000;
const ALLOWED_EXTS = ['.pdf', '.pptx', '.docx', '.md', '.txt'];
const ALLOWED_MIME_TYPES = new Set([
  'application/pdf',
  'application/vnd.openxmlformats-officedocument.presentationml.presentation',
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  'text/plain',
  'text/markdown',
  'text/x-markdown',
]);
// Browsers often report .md and .txt as octet-stream; trust the extension for those
const TEXT_EXTS = ['.md', '.txt'];
const MAX_SIZE_BYTES = 50 * 1024 * 1024;

const MATERIAL_TYPE_LABELS: Record<MaterialType, string> = {
  lecture: 'Lecture',
  past_exam: 'Past Exam',
  supplement: 'Supplement',
};

// ── Types ──────────────────────────────────────────────────────────────────

type UploadStatus = 'queued' | 'uploading' | 'uploaded' | 'failed';

interface UploadJob {
  id: string;
  file: File;
  documentType: MaterialType;
  status: UploadStatus;
  uploadPct: number;
  errorMessage?: string;
  limitReached?: boolean;
}

interface DocumentUploadProps {
  courseId: string;
  accessToken?: string;
  onUploadComplete?: () => void;
}

// ── Validation ─────────────────────────────────────────────────────────────

function isSupportedType(file: File): boolean {
  const ext = '.' + (file.name.split('.').pop() ?? '').toLowerCase();
  if (!ALLOWED_EXTS.includes(ext)) return false;
  // If the browser reports a MIME type it must match; empty string means undetected (trust extension)
  if (!file.type || ALLOWED_MIME_TYPES.has(file.type)) return true;
  return TEXT_EXTS.includes(ext) && file.type === 'application/octet-stream';
}

function validateFile(file: File): string | null {
  if (file.size > MAX_SIZE_BYTES) return 'File too large (max 50 MB)';
  return null;
}

// ── Standalone async runner (no stale closures) ────────────────────────────

async function runUpload(
  jobId: string,
  file: File,
  documentType: string,
  courseId: string,
  accessToken: string | undefined,
  setJobs: React.Dispatch<React.SetStateAction<UploadJob[]>>,
  onRelease: () => void,
  onComplete?: () => void
): Promise<void> {
  const patch = (p: Partial<UploadJob>) =>
    setJobs((prev) => prev.map((j) => (j.id === jobId ? { ...j, ...p } : j)));

  try {
    for (;;) {
      try {
        patch({ status: 'uploading', uploadPct: 0 });
        await uploadDocumentWithProgress(courseId, file, accessToken, documentType, (pct) =>
          patch({ uploadPct: pct })
        );
        break;
      } catch (err) {
        if (!(err instanceof ApiError && err.status === 429)) throw err;
        patch({ status: 'queued', limitReached: true });
        await new Promise((resolve) => setTimeout(resolve, RATE_LIMIT_WAIT_MS));
      }
    }
    patch({ status: 'uploaded' });
    onComplete?.();
  } catch (err) {
    patch({
      status: 'failed',
      errorMessage: err instanceof Error ? err.message : 'Upload failed',
    });
  } finally {
    onRelease();
  }
}

// ── JobRow ─────────────────────────────────────────────────────────────────

function JobRow({ job, onDismiss }: { job: UploadJob; onDismiss: () => void }) {
  const isTerminal = job.status === 'uploaded' || job.status === 'failed';
  const isFailed = job.status === 'failed';

  const stageLabel =
    job.status === 'uploading'
      ? `${job.uploadPct}%`
      : job.status === 'uploaded'
        ? 'Uploaded'
        : job.status === 'queued'
          ? 'Queued'
          : '';

  return (
    <div
      className={`flex flex-col gap-1.5 b-thin rounded-md px-3 py-2 text-sm ${
        isFailed
          ? 'border-red-500/40 bg-red-500/[0.03] dark:border-red-400/30 dark:bg-red-400/[0.04]'
          : ''
      }`}
    >
      <div className="flex items-center gap-2">
        {/* Status icon */}
        {job.status === 'uploaded' && (
          <svg
            className="h-4 w-4 flex-shrink-0 text-green-600 dark:text-green-400"
            fill="none"
            viewBox="0 0 24 24"
            strokeWidth={2}
            stroke="currentColor"
          >
            <path strokeLinecap="round" strokeLinejoin="round" d="M4.5 12.75l6 6 9-13.5" />
          </svg>
        )}
        {isFailed && (
          <svg
            className="h-4 w-4 flex-shrink-0 text-err"
            fill="none"
            viewBox="0 0 24 24"
            strokeWidth={2}
            stroke="currentColor"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              d="M12 9v3.75m9-.75a9 9 0 11-18 0 9 9 0 0118 0zm-9 3.75h.008v.008H12v-.008z"
            />
          </svg>
        )}
        {job.status === 'uploading' && (
          <svg
            className="h-4 w-4 flex-shrink-0 animate-spin opacity-50"
            fill="none"
            viewBox="0 0 24 24"
          >
            <circle
              className="opacity-25"
              cx="12"
              cy="12"
              r="10"
              stroke="currentColor"
              strokeWidth="4"
            />
            <path
              className="opacity-75"
              fill="currentColor"
              d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z"
            />
          </svg>
        )}
        {job.status === 'queued' && (
          <svg
            className="h-4 w-4 flex-shrink-0 opacity-35"
            fill="none"
            viewBox="0 0 24 24"
            strokeWidth={1.5}
            stroke="currentColor"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              d="M12 6v6h4.5m4.5 0a9 9 0 11-18 0 9 9 0 0118 0z"
            />
          </svg>
        )}

        {/* Filename */}
        <span className="truncate flex-1 font-mono text-[11px]">{job.file.name}</span>

        {/* Stage label */}
        <span
          className={`font-mono text-[10px] flex-shrink-0 ${
            isFailed
              ? 'text-err'
              : job.status === 'uploaded'
                ? 'text-green-600 dark:text-green-400'
                : 'opacity-50'
          }`}
        >
          {stageLabel}
        </span>

        {/* Dismiss */}
        {isTerminal && (
          <button
            onClick={onDismiss}
            aria-label="Dismiss"
            className="flex-shrink-0 opacity-35 hover:opacity-70 transition-opacity"
          >
            <svg
              className="h-3.5 w-3.5"
              fill="none"
              viewBox="0 0 24 24"
              strokeWidth={2}
              stroke="currentColor"
            >
              <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        )}
      </div>

      {/* Upload progress bar */}
      {job.status === 'uploading' && (
        <div className="h-1 w-full rounded-full bg-blue-dark/10 dark:bg-white/10 overflow-hidden">
          <div
            className="h-full rounded-full bg-blue-dark dark:bg-white transition-all duration-150"
            style={{ width: `${job.uploadPct}%` }}
          />
        </div>
      )}

      {job.status === 'queued' && job.limitReached && (
        <p className="font-mono text-[10px] opacity-75 pl-6">
          Upload limit reached. This file is sent again in a minute.
        </p>
      )}

      {/* Error message */}
      {isFailed && job.errorMessage && (
        <p className="font-mono text-[10px] text-err opacity-75 truncate pl-6">
          {job.errorMessage}
        </p>
      )}
    </div>
  );
}

// ── DocumentUpload ─────────────────────────────────────────────────────────

export function DocumentUpload({ courseId, accessToken, onUploadComplete }: DocumentUploadProps) {
  const { showToast } = useToast();
  const [jobs, setJobs] = useState<UploadJob[]>([]);
  const [isDragOver, setIsDragOver] = useState(false);
  const [selectedType, setSelectedType] = useState<MaterialType>('lecture');
  const inputRef = useRef<HTMLInputElement>(null);
  const activeRef = useRef(0);
  const pendingRef = useRef<Array<() => void>>([]);
  // Uploads go on after this component is gone, so the warning follows them and not the component.
  const warnBeforeLeaving = useCallback((e: BeforeUnloadEvent) => e.preventDefault(), []);

  const release = useCallback(() => {
    activeRef.current--;
    const next = pendingRef.current.shift();
    if (next) {
      activeRef.current++;
      next();
    }
    if (activeRef.current === 0) window.removeEventListener('beforeunload', warnBeforeLeaving);
  }, [warnBeforeLeaving]);

  const enqueue = useCallback(
    (fn: () => void) => {
      window.addEventListener('beforeunload', warnBeforeLeaving);
      if (activeRef.current < MAX_CONCURRENT) {
        activeRef.current++;
        fn();
      } else {
        pendingRef.current.push(fn);
      }
    },
    [warnBeforeLeaving]
  );

  const handleFiles = useCallback(
    (files: FileList | File[]) => {
      const fileArray = Array.from(files);
      if (fileArray.length === 0) return;

      // Type-gate: reject unsupported formats with a toast, never create a job for them
      const accepted: File[] = [];
      for (const file of fileArray) {
        if (!isSupportedType(file)) {
          showToast('Unsupported format. Use PDF, PPTX, DOCX, MD, or TXT.', 'err');
          continue;
        }
        accepted.push(file);
      }
      if (accepted.length === 0) return;

      const newJobs: UploadJob[] = accepted.map((file) => {
        const validationError = validateFile(file);
        return {
          id: crypto.randomUUID(),
          file,
          documentType: selectedType,
          status: (validationError ? 'failed' : 'queued') as UploadStatus,
          uploadPct: 0,
          errorMessage: validationError ?? undefined,
        };
      });

      setJobs((prev) => [...prev, ...newJobs]);

      for (const job of newJobs) {
        if (job.status === 'failed') continue;
        const { id, file, documentType } = job;
        enqueue(() => {
          void runUpload(
            id,
            file,
            documentType,
            courseId,
            accessToken,
            setJobs,
            release,
            onUploadComplete
          );
        });
      }
    },
    [selectedType, courseId, accessToken, enqueue, release, onUploadComplete, showToast]
  );

  const dismissJob = useCallback((jobId: string) => {
    setJobs((prev) => prev.filter((j) => j.id !== jobId));
  }, []);

  const clearDone = useCallback(() => {
    setJobs((prev) => prev.filter((j) => j.status !== 'uploaded' && j.status !== 'failed'));
  }, []);

  const onDrop = useCallback(
    (e: React.DragEvent) => {
      e.preventDefault();
      setIsDragOver(false);
      if (e.dataTransfer.files.length > 0) handleFiles(e.dataTransfer.files);
    },
    [handleFiles]
  );

  const doneCount = jobs.filter((j) => j.status === 'uploaded' || j.status === 'failed').length;

  return (
    <div>
      {/* Document type selector */}
      <div className="mb-3 flex gap-2">
        {(Object.entries(MATERIAL_TYPE_LABELS) as [MaterialType, string][]).map(([type, label]) => (
          <button
            key={type}
            onClick={() => setSelectedType(type)}
            className={`px-2.5 py-1 rounded text-xs font-mono transition-colors b-thin ${
              selectedType === type
                ? 'bg-blue-dark text-white dark:bg-white dark:text-blue-dark'
                : 'hover:bg-blue-dark/5 dark:hover:bg-white/10 opacity-70'
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      {/* Drop zone */}
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setIsDragOver(true);
        }}
        onDragLeave={() => setIsDragOver(false)}
        onDrop={onDrop}
        onClick={() => inputRef.current?.click()}
        className={`relative cursor-pointer rounded-lg border-2 border-dashed p-6 text-center transition-colors ${
          isDragOver
            ? 'border-blue-dark bg-blue-dark/5 dark:border-white dark:bg-white/5'
            : 'border-blue-dark/30 hover:border-blue-dark/60 bg-blue-dark/[0.02] dark:border-white/20 dark:hover:border-white/40'
        }`}
      >
        <input
          ref={inputRef}
          type="file"
          multiple
          accept=".pdf,.pptx,.docx,.md,.txt"
          className="sr-only"
          onChange={(e) => {
            if (e.target.files) handleFiles(e.target.files);
            e.target.value = '';
          }}
        />
        <svg
          className="mx-auto h-8 w-8 opacity-40"
          fill="none"
          viewBox="0 0 24 24"
          strokeWidth={1.5}
          stroke="currentColor"
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            d="M3 16.5v2.25A2.25 2.25 0 005.25 21h13.5A2.25 2.25 0 0021 18.75V16.5m-13.5-9L12 3m0 0l4.5 4.5M12 3v13.5"
          />
        </svg>
        <p className="mt-2 text-sm">
          <span className="font-medium ink">Click to upload</span>
          <span className="opacity-60"> or drag and drop</span>
        </p>
        <p className="mt-1 font-mono text-[10px] opacity-50">
          PDF · PPTX · DOCX · MD · TXT — max 50 MB — as {MATERIAL_TYPE_LABELS[selectedType]}
        </p>
      </div>

      {/* Job list */}
      {jobs.length > 0 && (
        <div className="mt-3 space-y-1.5">
          {jobs.map((job) => (
            <JobRow key={job.id} job={job} onDismiss={() => dismissJob(job.id)} />
          ))}
          {doneCount > 1 && (
            <button
              onClick={clearDone}
              className="w-full text-center font-mono text-[10px] opacity-40 hover:opacity-70 transition-opacity pt-0.5"
            >
              Clear done ({doneCount})
            </button>
          )}
        </div>
      )}
    </div>
  );
}
