'use client';

import Link from 'next/link';
import { Suspense, useCallback, useEffect, useRef, useState, type Ref } from 'react';
import { useParams, useRouter, useSearchParams } from 'next/navigation';
import { useSession } from 'next-auth/react';
import { getDocumentPreviewView } from '@/lib/api/documents';
import { PdfPreview } from '@/components/documents/PdfPreview';
import type { DocumentPreviewView, ApiPreviewChunk, PreviewSection } from '@/lib/api/types';
import { cutText } from '@/lib/cutText';

type ViewMode = 'chunks' | 'pdf';

// ── Helpers ───────────────────────────────────────────────────────────────────

function isPdfFilename(name: string) {
  return name.toLowerCase().endsWith('.pdf');
}

// ── Spinner ───────────────────────────────────────────────────────────────────

function Spinner() {
  return (
    <div className="h-[calc(100dvh-3.5rem-1px)] flex items-center justify-center">
      <div className="w-5 h-5 rounded-full border-2 border-blue-dark border-t-transparent animate-spin" />
    </div>
  );
}

// ── Outline pane (3 col) ──────────────────────────────────────────────────────

function OutlinePane({
  sections,
  activePosition,
  onSelect,
}: {
  sections: PreviewSection[];
  activePosition: number;
  onSelect: (i: number) => void;
}) {
  const activeSection = [...sections].reverse().find((s) => s.position <= activePosition);

  return (
    <div className="h-full flex flex-col b-thin-r">
      <div className="flex-shrink-0 px-4 py-3 b-thin-b">
        <span className="font-mono text-[10px] tracking-[0.22em] uppercase opacity-70">
          Outline
        </span>
      </div>
      {sections.length === 0 ? (
        <div className="flex-1 flex items-center justify-center">
          <p className="font-mono text-[11px] opacity-50 text-center px-4">No sections found</p>
        </div>
      ) : (
        <nav className="flex-1 overflow-y-auto ws-scroll p-2">
          <ul className="space-y-0.5">
            {sections.map((s, i) => {
              const isActive = activeSection === s;
              return (
                <li key={s.position}>
                  <button
                    onClick={() => onSelect(s.position)}
                    className={`w-full text-left px-3 py-2 rounded text-[11px] font-mono transition-colors truncate ${
                      isActive
                        ? 'bg-blue-dark text-white dark:bg-white dark:text-blue-dark'
                        : 'hover:bg-blue-dark/5 dark:hover:bg-white/10 opacity-80'
                    }`}
                  >
                    {s.title || `Section ${i + 1}`}
                  </button>
                </li>
              );
            })}
          </ul>
        </nav>
      )}
    </div>
  );
}

// ── Center viewer (6 col) ─────────────────────────────────────────────────────

function ChunkText({
  chunk,
  citedRef,
}: {
  chunk: ApiPreviewChunk;
  citedRef: Ref<HTMLElement> | undefined;
}) {
  if (!chunk.cited_text) return chunk.text;
  const start = chunk.cited_at ?? 0;
  return (
    <>
      {chunk.text.slice(0, start)}
      <mark
        ref={citedRef}
        aria-label="Cited passage"
        className="scroll-mt-4 bg-amber-200 dark:bg-amber-500/40 text-inherit"
      >
        {chunk.cited_text}
      </mark>
      {chunk.text.slice(start + chunk.cited_text.length)}
    </>
  );
}

function ViewerPane({
  chunks,
  first,
  total,
  onSelect,
  activeIndex,
  fallbackText,
  emptyMessage,
}: {
  chunks: ApiPreviewChunk[];
  first: number;
  total: number;
  onSelect: (position: number) => void;
  activeIndex: number;
  fallbackText: string | null;
  emptyMessage: string;
}) {
  const activeRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    // A passage can be longer than the pane: show where it starts.
    activeRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }, [activeIndex, chunks]);

  if (chunks.length === 0) {
    return (
      <div className="h-full overflow-y-auto ws-scroll p-6">
        {fallbackText ? (
          <pre className="font-mono text-[12.5px] leading-relaxed whitespace-pre-wrap opacity-90">
            {fallbackText}
          </pre>
        ) : (
          <div className="flex items-center justify-center h-full">
            <div className="text-center">
              <div className="mx-auto w-10 h-10 b-thin rounded-md mb-4 stripes" />
              <p className="font-mono text-[11px] opacity-60">{emptyMessage}</p>
            </div>
          </div>
        )}
      </div>
    );
  }

  const next = first + chunks.length;
  const setActive = (el: HTMLElement | null) => {
    if (el) activeRef.current = el;
  };

  return (
    <div className="h-full overflow-y-auto ws-scroll px-6 py-4 space-y-3">
      {first > 0 && (
        <button onClick={() => onSelect(first - 1)} className="btn-ghost text-sm">
          ← Previous text
        </button>
      )}
      {chunks.map((chunk, i) => {
        const isActive = activeIndex === i;
        return (
          <div
            key={first + i}
            ref={isActive && !chunk.cited_text ? setActive : undefined}
            className={`scroll-mt-4 rounded-lg px-4 py-3 transition-all ${
              isActive
                ? 'bg-blue-dark/10 b-thin ring-1 ring-blue-dark/40 dark:ring-white/30'
                : 'b-thin'
            }`}
          >
            <div className="flex items-center gap-3 mb-2">
              <span
                className={`font-mono text-[10px] tracking-[0.18em] uppercase ${
                  isActive ? 'text-blue-dark dark:text-white font-semibold' : 'opacity-50'
                }`}
              >
                {chunk.label ?? `Chunk ${first + i + 1}`}
              </span>
              {chunk.section && (
                <span className="font-mono text-[10px] opacity-40 truncate">· {chunk.section}</span>
              )}
            </div>
            <p className="text-[13.5px] leading-relaxed whitespace-pre-wrap opacity-90">
              <ChunkText chunk={chunk} citedRef={isActive ? setActive : undefined} />
            </p>
          </div>
        );
      })}
      {next < total && (
        <button onClick={() => onSelect(next)} className="btn-ghost text-sm">
          Next text →
        </button>
      )}
    </div>
  );
}

// ── Chunk browser (3 col) ─────────────────────────────────────────────────────

function ChunkBrowser({
  chunks,
  first,
  total,
  activeIndex,
  onSelect,
  courseId,
}: {
  chunks: ApiPreviewChunk[];
  first: number;
  total: number;
  activeIndex: number;
  onSelect: (position: number) => void;
  courseId: string;
}) {
  const activeChunk = chunks[activeIndex];
  const context = activeChunk?.section || activeChunk?.label || `part ${first + activeIndex + 1}`;
  const explainUrl = `/courses/${courseId}/study?q=${encodeURIComponent(`Explain: ${context}`)}&action=explain`;
  const quizUrl = `/courses/${courseId}/study?q=${encodeURIComponent(`Quiz on: ${context}`)}&action=quiz`;

  return (
    <div className="h-full flex flex-col b-thin-l">
      <div className="flex-shrink-0 px-4 py-3 b-thin-b flex items-center justify-between">
        <span className="font-mono text-[10px] tracking-[0.22em] uppercase opacity-70">Chunks</span>
        <span className="font-mono text-[10px] opacity-50">{total}</span>
      </div>
      {chunks.length === 0 ? (
        <div className="flex-1 flex items-center justify-center">
          <p className="font-mono text-[11px] opacity-50 text-center px-4">No chunks to show</p>
        </div>
      ) : (
        <div className="flex-1 overflow-y-auto ws-scroll p-2 space-y-1">
          {chunks.map((chunk, i) => {
            const isActive = activeIndex === i;
            return (
              <button
                key={first + i}
                onClick={() => onSelect(first + i)}
                className={`w-full text-left rounded-md px-3 py-2 transition-colors ${
                  isActive
                    ? 'bg-blue-dark text-white dark:bg-white dark:text-blue-dark'
                    : 'b-thin hover:bg-blue-dark/5 dark:hover:bg-white/10'
                }`}
              >
                <div
                  className={`font-mono text-[10px] mb-0.5 truncate ${isActive ? 'opacity-80' : 'opacity-60'}`}
                >
                  {chunk.label ?? `Chunk ${first + i + 1}`}
                </div>
                <p className={`text-[11px] line-clamp-2 ${isActive ? 'opacity-90' : 'opacity-70'}`}>
                  {cutText(chunk.text, 90)}
                </p>
              </button>
            );
          })}
        </div>
      )}

      {chunks.length > 0 && (
        <div className="flex-shrink-0 b-thin-t p-2 space-y-1">
          <div className="font-mono text-[10px] tracking-[0.22em] uppercase opacity-50 px-2 py-1">
            Quick actions
          </div>
          <Link
            href={explainUrl}
            className="flex items-center gap-2 w-full text-left rounded-md px-3 py-2 font-mono text-[11px] b-thin hover:bg-blue-dark/5 dark:hover:bg-white/10 transition-colors"
          >
            <span className="opacity-60">∑</span>
            <span className="flex-1 truncate opacity-80">{context}</span>
            <span className="opacity-50 flex-shrink-0">explain →</span>
          </Link>
          <Link
            href={quizUrl}
            className="flex items-center gap-2 w-full text-left rounded-md px-3 py-2 font-mono text-[11px] b-thin hover:bg-blue-dark/5 dark:hover:bg-white/10 transition-colors"
          >
            <span className="opacity-60">▢</span>
            <span className="flex-1 truncate opacity-80">{context}</span>
            <span className="opacity-50 flex-shrink-0">quiz →</span>
          </Link>
        </div>
      )}
    </div>
  );
}

// ── Main content (needs useSearchParams → Suspense) ───────────────────────────

function PreviewContent() {
  const params = useParams();
  const router = useRouter();
  const searchParams = useSearchParams();
  const { data: session } = useSession();

  const courseId = params.courseId as string;
  const documentId = params.documentId as string;
  const accessToken = session?.user?.accessToken;

  const rawPage = Number(searchParams.get('slide') ?? searchParams.get('page'));
  const sourcePage = Number.isInteger(rawPage) && rawPage >= 1 && rawPage <= 2147483647
    ? rawPage
    : undefined;
  const pageParam = sourcePage ?? 1;
  const citedChunk = searchParams.get('chunk') ?? undefined;
  const positionParam = searchParams.get('position');
  const position = Math.min(2147483647, Math.max(0, parseInt(positionParam ?? '', 10) || 0));
  const request = `${documentId}?${searchParams}`;

  const [preview, setPreview] = useState<DocumentPreviewView | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [activeIndex, setActiveIndex] = useState(0);
  const [viewMode, setViewMode] = useState<ViewMode>('chunks');
  const didSetInitialView = useRef(false);
  const lastRequest = useRef('');
  const [failedToken, setFailedToken] = useState<string>();

  const load = useCallback(async () => {
    if (!accessToken) return;
    lastRequest.current = request;
    try {
      setError(null);
      setFailedToken(undefined);
      setLoading(true);
      const data = await getDocumentPreviewView(documentId, accessToken, {
        page: sourcePage,
        chunk: citedChunk,
        position,
      });
      if (lastRequest.current !== request) return;
      setPreview(data);
      const received = data.sampleChunks ?? [];
      const cited = received.findIndex((c) => c.cited_text);
      const asked = Math.min(position - data.firstPassage, received.length - 1);
      setActiveIndex(cited >= 0 ? cited : Math.max(0, asked));
      setLoading(false);
    } catch (err) {
      if (lastRequest.current !== request) return;
      setFailedToken(accessToken);
      setError(err instanceof Error ? err.message : 'Failed to load preview');
      setLoading(false);
    }
  }, [documentId, accessToken, sourcePage, citedChunk, position, request]);

  // A renewed token is not a new request, so the reader keeps the place in the text,
  // unless the request failed with the old one.
  useEffect(() => {
    const renewed = failedToken !== undefined && failedToken !== accessToken;
    if (lastRequest.current !== request || renewed) load();
  }, [load, request, failedToken, accessToken]);

  // PDF files open in the PDF view, unless the link names a place in the text but no page.
  useEffect(() => {
    if (preview && !didSetInitialView.current) {
      didSetInitialView.current = true;
      if (isPdfFilename(preview.filename) && (sourcePage || !(citedChunk || positionParam)))
        setViewMode('pdf');
    }
  }, [preview, sourcePage, citedChunk, positionParam]);

  if (loading && !preview) return <Spinner />;

  if (error || !preview) {
    return (
      <div className="h-[calc(100dvh-3.5rem-1px)] flex items-center justify-center p-8">
        <div className="b-thin rounded-lg p-6 text-center max-w-sm w-full">
          <p className="font-mono text-[11px] opacity-70 mb-4">
            {error ?? 'Preview not available'}
          </p>
          <div className="flex items-center justify-center gap-4">
            <button onClick={load} className="btn-ghost text-sm">
              Retry
            </button>
            <button
              onClick={() => router.push(`/courses/${courseId}`)}
              className="font-mono text-[11px] opacity-60 hover:opacity-100 transition-opacity"
            >
              ← Back
            </button>
          </div>
        </div>
      </div>
    );
  }

  const chunks = preview.sampleChunks ?? [];
  const first = preview.firstPassage;
  const total = preview.passageCount ?? chunks.length;
  const chunkCount = preview.passageCount ?? preview.chunkCount;
  const active = first + activeIndex;

  function goTo(target: number) {
    const index = target - first;
    if (index >= 0 && index < chunks.length) setActiveIndex(index);
    else router.replace(`/courses/${courseId}/documents/${documentId}/preview?position=${target}`);
  }

  const canShowPdf = isPdfFilename(preview.filename);

  return (
    <div className="h-[calc(100dvh-3.5rem-1px)] flex flex-col">
      {/* Header */}
      <div className="flex-shrink-0 b-thin-b px-5 py-3 flex flex-wrap items-center gap-x-4 gap-y-2 bg-white dark:bg-blue-dark/30">
        <button
          onClick={() => router.push(`/courses/${courseId}`)}
          className="flex items-center gap-1.5 font-mono text-[11px] opacity-60 hover:opacity-100 transition-opacity flex-shrink-0"
        >
          <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" strokeWidth={2.5} stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" d="M10.5 19.5L3 12m0 0l7.5-7.5M3 12h18" />
          </svg>
          Back
        </button>

        <div className="flex-1 min-w-0 basis-3/5 sm:basis-0 wrap-anywhere">
          <span className="font-medium text-sm">{preview.filename}</span>
          {(preview.pageCount != null || chunkCount != null) && (
            <span className="ml-3 font-mono text-[10px] opacity-50">
              {preview.pageCount != null ? `${preview.pageCount} pages` : ''}
              {preview.pageCount != null && chunkCount != null ? ' · ' : ''}
              {chunkCount != null ? `${chunkCount} chunks` : ''}
            </span>
          )}
        </div>

        {/* View mode toggle */}
        {canShowPdf && (
          <div className="flex items-center gap-0.5 b-thin rounded-md p-0.5 flex-shrink-0">
            {(['pdf', 'chunks'] as ViewMode[]).map((mode) => (
              <button
                key={mode}
                onClick={() => setViewMode(mode)}
                className={`px-3 py-1 rounded font-mono text-[10px] tracking-[0.16em] uppercase transition-colors ${
                  viewMode === mode
                    ? 'bg-blue-dark text-white dark:bg-white dark:text-blue-dark'
                    : 'opacity-60 hover:opacity-100'
                }`}
              >
                {mode === 'pdf' ? 'PDF' : 'Chunks'}
              </button>
            ))}
          </div>
        )}

        {/* Chunk navigator — only in chunks mode */}
        {viewMode === 'chunks' && chunks.length > 0 && (
          <div className="flex items-center gap-1 font-mono text-[11px] opacity-60 flex-shrink-0">
            <button
              onClick={() => goTo(active - 1)}
              disabled={active === 0}
              className="px-2 py-1 rounded b-thin disabled:opacity-30 hover:bg-blue-dark/5 transition-colors"
              aria-label="Previous chunk"
            >
              ‹
            </button>
            <span className="px-2 tabular-nums">
              {active + 1} / {total}
            </span>
            <button
              onClick={() => goTo(active + 1)}
              disabled={active === total - 1}
              className="px-2 py-1 rounded b-thin disabled:opacity-30 hover:bg-blue-dark/5 transition-colors"
              aria-label="Next chunk"
            >
              ›
            </button>
          </div>
        )}
      </div>

      {/* Body */}
      {viewMode === 'pdf' ? (
        <div className="flex-1 min-h-0">
          <PdfPreview documentId={documentId} page={pageParam} accessToken={accessToken} />
        </div>
      ) : (
        <div className="flex-1 min-h-0 grid grid-cols-12 grid-rows-1 bg-white dark:bg-blue-dark/20">
          <div className="hidden md:block md:col-span-3">
            <OutlinePane
              sections={preview.outline}
              activePosition={active}
              onSelect={goTo}
            />
          </div>
          <div className="col-span-12 md:col-span-6">
            <ViewerPane
              chunks={chunks}
              first={first}
              total={total}
              onSelect={goTo}
              activeIndex={activeIndex}
              fallbackText={preview.extractedTextPreview}
              emptyMessage={
                sourcePage
                  ? `No extracted text for page ${sourcePage}.`
                  : 'No content available yet.'
              }
            />
          </div>
          <div className="hidden md:block md:col-span-3">
            <ChunkBrowser
              chunks={chunks}
              first={first}
              total={total}
              activeIndex={activeIndex}
              onSelect={goTo}
              courseId={courseId}
            />
          </div>
        </div>
      )}
    </div>
  );
}

// ── Page export ───────────────────────────────────────────────────────────────

export default function DocumentPreviewPage() {
  return (
    <Suspense fallback={<Spinner />}>
      <PreviewContent />
    </Suspense>
  );
}
