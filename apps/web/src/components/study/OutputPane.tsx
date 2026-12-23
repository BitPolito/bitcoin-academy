'use client';

import Link from 'next/link';
import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { useToast } from '@/components/ui/Toast';
import { sendChatMessageStream, submitFeedback, type Citation, type HistoryEntry } from '@/lib/services/chat';
import { sendStudyAction, sendStudyActionStream } from '@/lib/services/study';
import {
  createStudySession,
  getStudySession,
  importStudyTurn,
} from '@/lib/services/studySessions';
import type {
  ApiCitationOut,
  ApiStudyResponse,
  ApiStudyTurnOut,
  StudyAction,
} from '@/lib/api/types';
import type { Lesson } from '@/lib/services/courses';
import { SessionHistoryPanel } from './SessionHistoryPanel';
import { StudyActionBar } from './StudyActionBar';
import { StudyOutput } from './StudyOutput';

// ── Types ─────────────────────────────────────────────────────────────────────

interface ChatMessage {
  role: 'user' | 'assistant';
  content: string;
  citations?: Citation[];
  showSources?: boolean;
}

interface ActionMessage {
  role: 'action-result';
  action: StudyAction;
  query: string;
  result: ApiStudyResponse;
  durationMs?: number;
  /** Stored in a server session, so it must not be kept (or imported) locally. */
  synced?: boolean;
}

interface ActionStreamingMessage {
  role: 'action-streaming';
  action: StudyAction;
  query: string;
  content: string;
  interrupted?: boolean;
}

type Message = ChatMessage | ActionMessage | ActionStreamingMessage;

// Only one study action streams at a time (the UI is locked while loading), so
// the in-flight message is the last action-streaming entry.
function replaceLastStreaming(
  messages: Message[],
  update: (m: ActionStreamingMessage) => Message,
): Message[] {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.role === 'action-streaming') {
      return [...messages.slice(0, i), update(m), ...messages.slice(i + 1)];
    }
  }
  return messages;
}

// Actions that stream tokens progressively. Every action with a generation
// step streams — RETRIEVE is the only one excluded, since it has no
// generation step at all (#327). QUIZ/ORAL's structured Q&A parsing
// (StudyOutput.tsx's parseQuizQuestion/parseOralOutput) runs on the fully
// accumulated text once the stream completes, exactly like every other action.
const STREAMING_ACTIONS = new Set<StudyAction>([
  'explain',
  'summarize',
  'derive',
  'compare',
  'open_questions',
  'quiz',
  'oral',
]);

interface OutputPaneProps {
  courseId: string;
  accessToken?: string;
  selectedLesson?: Lesson | null;
  hasIndexedDocs?: boolean;
  initialQuery?: string;
  initialAction?: StudyAction | null;
  onActionResult?: (result: ApiStudyResponse, lesson: Lesson | null) => void;
}

// ── Evidence Drawer ───────────────────────────────────────────────────────────

function ScoreBar({ score, rerank }: { score: number; rerank?: number }) {
  const r = rerank ?? score;
  return (
    <div className="flex items-center gap-2">
      <div className="flex-1 h-3 b-thin relative overflow-hidden">
        <div
          className="absolute inset-y-0 left-0 h-full opacity-30"
          style={{ width: `${score * 100}%`, background: '#001CE0' }}
        />
        <div
          className="absolute inset-y-0 left-0 h-full"
          style={{ width: `${r * 100}%`, background: '#001CE0' }}
        />
      </div>
      <span className="font-mono text-[10px] opacity-70 w-10 text-right tabular-nums">
        {r.toFixed(3)}
      </span>
    </div>
  );
}

function EvidenceDrawer({ citations }: { citations: ApiCitationOut[] }) {
  // Group by doc_id for "By source" section
  const byDoc: Record<string, { label: string; count: number }> = {};
  citations.forEach((c) => {
    const key = c.doc_id || 'unknown';
    if (!byDoc[key]) byDoc[key] = { label: c.label || c.doc_id || 'Unknown', count: 0 };
    byDoc[key].count++;
  });
  const total = citations.length || 1;
  const sources = Object.entries(byDoc).map(([, v]) => ({
    label: v.label,
    pct: Math.round((v.count / total) * 100),
  }));

  return (
    <div className="b-thin rounded-lg bg-white dark:bg-blue-dark/20 p-4">
      <div className="grid grid-cols-12 gap-3">
        {/* Passage cards */}
        <div className="col-span-12 lg:col-span-7 space-y-2">
          {citations.map((ev, i) => (
            <div key={i} className="b-thin rounded-md p-3">
              <div className="flex items-center gap-3 mb-1.5">
                <span className="font-mono text-[10px] opacity-70 w-5">[{i + 1}]</span>
                <span className="text-[12.5px] font-medium truncate flex-1">
                  {ev.label || ev.doc_id || 'Source'}
                </span>
                {ev.section && (
                  <span className="chip text-[10px]" style={{ border: '1px solid currentColor' }}>
                    {ev.section}
                  </span>
                )}
              </div>
              <div className="font-mono text-[10px] opacity-60 mb-2">
                {ev.page > 0 && `p.${ev.page}`}
                {ev.slide > 0 && ` · slide ${ev.slide}`}
                {` · score ${ev.score.toFixed(3)}`}
              </div>
              <p className="text-[12.5px] leading-snug opacity-90">{ev.snippet}</p>
              <ScoreBar score={ev.score} />
            </div>
          ))}
        </div>

        {/* Charts */}
        <div className="col-span-12 lg:col-span-5 space-y-3">
          {/* Score bars legend */}
          <div className="b-thin rounded-md p-3">
            <div className="font-mono text-[10px] tracking-[0.22em] uppercase opacity-70 mb-2">
              Score
            </div>
            <div className="space-y-1.5">
              {citations.map((ev, i) => (
                <div key={i} className="flex items-center gap-2">
                  <span className="font-mono text-[10px] opacity-70 w-5">[{i + 1}]</span>
                  <ScoreBar score={ev.score} />
                </div>
              ))}
            </div>
            <div className="flex items-center gap-3 pt-2 b-thin-t mt-2 font-mono text-[10px] opacity-70">
              <span>
                <span
                  className="inline-block w-2.5 h-2.5 align-middle mr-1"
                  style={{ background: '#001CE0' }}
                />
                retrieval score
              </span>
            </div>
          </div>

          {/* By source */}
          <div className="b-thin rounded-md p-3">
            <div className="font-mono text-[10px] tracking-[0.22em] uppercase opacity-70 mb-2">
              By source
            </div>
            <ul className="space-y-1.5">
              {sources.map((s, i) => (
                <li key={i}>
                  <div className="flex items-center justify-between font-mono text-[10px] mb-0.5">
                    <span className="truncate opacity-90">{s.label}</span>
                    <span className="opacity-70 tabular-nums ml-2">{s.pct}%</span>
                  </div>
                  <div className="h-1.5 b-thin overflow-hidden">
                    <div className="h-full" style={{ width: `${s.pct}%`, background: '#001CE0' }} />
                  </div>
                </li>
              ))}
            </ul>
          </div>
        </div>
      </div>
    </div>
  );
}

// ── Inspect Drawer ────────────────────────────────────────────────────────────

function InspectDrawer({ msg }: { msg: ActionMessage }) {
  const { action, query, result, durationMs } = msg;
  const lines = {
    'retrieval.trace': [
      `action: ${action}`,
      `query_length: ${query.length} chars`,
      `retrieval_used: ${result.retrieval_used}`,
      `chunks_found: ${result.citations.length}`,
      `generation: ${result.citations.length > 0 ? 'ran' : 'fallback'}`,
      `output_length: ${result.answer.length} chars`,
      durationMs != null ? `duration: ${durationMs}ms` : '(duration not tracked)',
    ],
    'evidence.json': [
      '{',
      `  "action": "${action}",`,
      `  "k": ${result.citations.length},`,
      `  "sources": [${[...new Set(result.citations.map((c) => c.doc_id || 'unknown'))].map((d) => `"${d}"`).join(', ')}],`,
      `  "avg_score": ${result.citations.length ? (result.citations.reduce((s, c) => s + c.score, 0) / result.citations.length).toFixed(3) : 0}`,
      '}',
    ],
    'output.meta': [
      `model: qvac-rag`,
      `answer_length: ${result.answer.length} chars`,
      `citations: ${result.citations.length}`,
      `retrieval_used: ${result.retrieval_used}`,
    ],
  };

  return (
    <div className="b-thin rounded-lg bg-white dark:bg-blue-dark/20 p-4 mt-2">
      <div className="font-mono text-[10px] tracking-[0.22em] uppercase opacity-70 mb-3">
        Inspect · debug · MVP-only
      </div>
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        {Object.entries(lines).map(([title, content]) => (
          <div key={title} className="b-thin rounded-md overflow-hidden">
            <div className="px-3 py-2 b-thin-b font-mono text-[10px] tracking-[0.22em] uppercase opacity-70">
              {title}
            </div>
            <pre className="font-mono text-[11px] leading-relaxed p-3 whitespace-pre-wrap m-0">
              {content.join('\n')}
            </pre>
          </div>
        ))}
      </div>
    </div>
  );
}

// ── Suggested next actions ────────────────────────────────────────────────────

const NEXT_ACTIONS: Array<{ action: StudyAction; glyph: string; label: string }> = [
  { action: 'derive', glyph: '∂', label: 'Derive / prove' },
  { action: 'quiz', glyph: '▢', label: 'Quiz me' },
  { action: 'oral', glyph: '◉', label: 'Oral follow-ups' },
];

// ── Main component ────────────────────────────────────────────────────────────

const STORAGE_PREFIX = 'study:';
const STORAGE_MAX_MESSAGES = 20;

function loadStoredMessages(courseId: string): Message[] {
  try {
    const raw = localStorage.getItem(`${STORAGE_PREFIX}${courseId}`);
    return raw ? (JSON.parse(raw) as Message[]) : [];
  } catch {
    return [];
  }
}

function saveMessages(courseId: string, msgs: Message[]) {
  try {
    // Exclude in-flight streaming messages — they have no `result` field and would
    // crash on restore if any code path accesses msg.result.
    const toSave = msgs
      .filter((m) => m.role !== 'action-streaming')
      .slice(-STORAGE_MAX_MESSAGES);
    localStorage.setItem(`${STORAGE_PREFIX}${courseId}`, JSON.stringify(toSave));
  } catch {
    /* storage unavailable */
  }
}

// ── Server-side session persistence (issue #136) ─────────────────────────────
// Study results live in the active server session. localStorage keeps the
// pointer to that session plus whatever the server does not have: free-form
// chat, and results from before this change that are not imported yet.

const ACTIVE_SESSION_PREFIX = 'study:activeSession:';

function activeSessionKey(courseId: string): string {
  return `${ACTIVE_SESSION_PREFIX}${courseId}`;
}

function loadActiveSessionId(courseId: string): string | null {
  try {
    return localStorage.getItem(activeSessionKey(courseId));
  } catch {
    return null;
  }
}

function saveActiveSessionId(courseId: string, sessionId: string) {
  try {
    localStorage.setItem(activeSessionKey(courseId), sessionId);
  } catch {
    /* storage unavailable */
  }
}

function clearActiveSessionId(courseId: string) {
  try {
    localStorage.removeItem(activeSessionKey(courseId));
  } catch {
    /* storage unavailable */
  }
}

const ACTION_PROMPT = /^\[(explain|summarize|retrieve|open_questions|quiz|oral|derive|compare)\] /;

/** Messages the server session does not hold: chat and results not imported yet. */
function unsyncedMessages(msgs: Message[]): Message[] {
  return msgs.filter((m) =>
    m.role === 'action-result'
      ? !m.synced
      : !(m.role === 'user' && ACTION_PROMPT.test(m.content)),
  );
}

function turnToCitations(citations: ApiCitationOut[]) {
  return citations.map((c) => ({
    doc_id: c.doc_id,
    doc_name: c.label,
    section: c.section || null,
    page: c.page || null,
    slide: c.slide || null,
    chunk_id: c.chunk_id || null,
    chunk_type: c.chunk_type || null,
    snippet: c.snippet,
  }));
}

function turnsToMessages(turns: ApiStudyTurnOut[]): ActionMessage[] {
  return turns.map((t) => ({
    role: 'action-result',
    action: t.action as StudyAction,
    query: t.query,
    durationMs: t.duration_ms ?? undefined,
    synced: true,
    result: {
      answer: t.answer,
      action: t.action,
      retrieval_used: t.citations.length > 0,
      turn_id: t.id,
      citations: t.citations.map((c) => ({
        snippet: c.snippet,
        score: 0,
        label: c.doc_name,
        page: c.page ?? 0,
        slide: c.slide ?? 0,
        section: c.section ?? '',
        doc_id: c.doc_id,
        chunk_id: c.chunk_id ?? '',
        chunk_type: c.chunk_type ?? '',
      })),
    },
  }));
}

export function OutputPane({
  courseId,
  accessToken,
  selectedLesson,
  hasIndexedDocs = true,
  initialQuery = '',
  initialAction = null,
  onActionResult,
}: OutputPaneProps) {
  const [messages, setMessages] = useState<Message[]>(() => loadStoredMessages(courseId));
  const [sessionRestored, setSessionRestored] = useState(() => loadStoredMessages(courseId).length > 0);
  const [input, setInput] = useState(initialQuery);
  const [loading, setLoading] = useState(false);
  const [activeAction, setActiveAction] = useState<StudyAction | null>(null);
  const [showEvidence, setShowEvidence] = useState(false);
  const [showInspect, setShowInspect] = useState(false);
  const [ragOnly, setRagOnly] = useState(false);
  const [feedbackSent, setFeedbackSent] = useState<Set<number>>(new Set());
  const bottomRef = useRef<HTMLDivElement>(null);
  const didAutoFireRef = useRef(false);
  const sessionIdRef = useRef<string>(typeof crypto !== 'undefined' ? crypto.randomUUID() : Math.random().toString(36));
  // Captures the index of the in-flight assistant message inside the functional
  // setMessages updater so it stays correct across React's concurrent-mode batching.
  const assistantIdxRef = useRef(-1);
  const [retryQuestion, setRetryQuestion] = useState<string | null>(null);
  const [retryAction, setRetryAction] = useState<{ action: StudyAction; query: string } | null>(null);
  const [copiedIdx, setCopiedIdx] = useState<number | null>(null);
  const [studySessionId, setStudySessionId] = useState<string | null>(null);
  const studySessionIdRef = useRef<string | null>(null);
  const [showHistory, setShowHistory] = useState(false);
  const sessionInitRef = useRef<Promise<string | null> | null>(null);

  function updateStudySessionId(id: string | null) {
    studySessionIdRef.current = id;
    setStudySessionId(id);
  }
  const { showToast } = useToast();

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, loading]);

  useEffect(() => {
    if (studySessionId) saveMessages(courseId, unsyncedMessages(messages));
    else if (messages.length > 0) saveMessages(courseId, messages);
  }, [courseId, messages, studySessionId]);

  // On mount: resume the active server session if there is one, and import any
  // results that exist only in localStorage. Each result leaves localStorage
  // once the server has it, so a failed import is retried on the next load.
  // Best-effort — a failure here must not block using study actions at all.
  useEffect(() => {
    let cancelled = false;

    async function resumeOrMigrate(): Promise<string | null> {
      const pointer = loadActiveSessionId(courseId);
      let detail = pointer
        ? await getStudySession(courseId, pointer, accessToken).catch(() => null)
        : null;
      if (cancelled) return null;
      if (pointer && !detail) clearActiveSessionId(courseId);

      const stored = loadStoredMessages(courseId);
      const pending = stored.filter((m): m is ActionMessage => m.role === 'action-result');
      if (!detail && pending.length === 0) return null;

      let sessionId: string;
      try {
        sessionId = detail?.id ?? (await createStudySession(courseId, undefined, accessToken)).id;
      } catch {
        return null;
      }
      if (cancelled) return null;
      saveActiveSessionId(courseId, sessionId);

      const imported = new Set<Message>();
      for (const m of pending) {
        try {
          await importStudyTurn(
            courseId,
            sessionId,
            {
              action: m.action,
              query: m.query,
              answer: m.result.answer,
              citations: turnToCitations(m.result.citations),
              duration_ms: m.durationMs ?? null,
            },
            accessToken,
          );
          imported.add(m);
          saveMessages(courseId, stored.filter((s) => !imported.has(s)));
        } catch {
          /* stays in localStorage; one failure must not abort the rest */
        }
        if (cancelled) return null;
      }
      if (imported.size > 0) {
        detail = await getStudySession(courseId, sessionId, accessToken).catch(() => null);
        if (cancelled) return null;
      }

      const restored = [
        ...unsyncedMessages(stored.filter((m) => !imported.has(m))),
        ...turnsToMessages(detail?.turns ?? []),
      ];
      // Keep anything the user sent while this was loading.
      setMessages((prev) => [...restored, ...prev.slice(stored.length)]);
      setSessionRestored(restored.length > 0);
      updateStudySessionId(sessionId);
      return sessionId;
    }

    sessionInitRef.current = resumeOrMigrate();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [courseId]);

  /** Resolve the active server session, creating one on first use if none exists yet. */
  async function ensureStudySession(): Promise<string | null> {
    if (studySessionIdRef.current) return studySessionIdRef.current;
    if (sessionInitRef.current) {
      const resolved = await sessionInitRef.current;
      if (resolved) return resolved;
      if (studySessionIdRef.current) return studySessionIdRef.current;
    }
    try {
      const created = await createStudySession(courseId, undefined, accessToken);
      saveActiveSessionId(courseId, created.id);
      updateStudySessionId(created.id);
      return created.id;
    } catch {
      return null;
    }
  }

  function leaveSession() {
    clearActiveSessionId(courseId);
    sessionInitRef.current = null;
    updateStudySessionId(null);
    setSessionRestored(false);
  }

  function startNewSession() {
    leaveSession();
    localStorage.removeItem(`${STORAGE_PREFIX}${courseId}`);
    setMessages([]);
  }

  // Last action result for drawers
  const lastActionResult = [...messages]
    .reverse()
    .find((m): m is ActionMessage => m.role === 'action-result');

  // Core send logic — shared by handleSend and handleRetry.
  // trimFailedPair: slice the last 2 messages (failed user + assistant) before appending.
  async function executeSend(question: string, opts?: { trimFailedPair?: boolean }) {
    const trimFailedPair = opts?.trimFailedPair ?? false;

    // Build history from current messages (exclude the failed pair when retrying).
    const baseMessages = trimFailedPair ? messages.slice(0, -2) : messages;
    const history: HistoryEntry[] = baseMessages
      .filter((m): m is ChatMessage => m.role === 'user' || m.role === 'assistant')
      .map((m) => ({ role: m.role as 'user' | 'assistant', content: m.content }));

    setLoading(true);
    setActiveAction(null);
    setRetryQuestion(null);
    setRetryAction(null);
    setSessionRestored(false);

    // Add user + empty assistant messages atomically; capture assistant index inside
    // the updater to avoid stale closure values in concurrent-mode React (A6).
    setMessages((prev) => {
      const base = trimFailedPair ? prev.slice(0, -2) : prev;
      assistantIdxRef.current = base.length + 1;
      return [...base, { role: 'user', content: question }, { role: 'assistant', content: '' }];
    });

    try {
      await sendChatMessageStream(
        courseId,
        question,
        (token) => {
          setMessages((prev) =>
            prev.map((m, mi) =>
              mi === assistantIdxRef.current && m.role === 'assistant'
                ? { ...m, content: m.content + token }
                : m
            )
          );
        },
        (citations) => {
          setMessages((prev) =>
            prev.map((m, mi) =>
              mi === assistantIdxRef.current && m.role === 'assistant' ? { ...m, citations } : m
            )
          );
        },
        accessToken,
        history,
      );
    } catch (err) {
      const errMsg = err instanceof Error ? err.message : '';
      const is429 = errMsg.includes('Troppe richieste');
      // Append error notice after any tokens already streamed (A9).
      setMessages((prev) =>
        prev.map((m, mi) =>
          mi === assistantIdxRef.current && m.role === 'assistant'
            ? {
                ...m,
                content:
                  (m.content ? m.content + '\n\n' : '') +
                  (errMsg ? `⚠ ${errMsg}` : '⚠ Could not complete response.'),
              }
            : m
        )
      );
      showToast(is429 ? 'Troppe richieste — riprova tra qualche secondo.' : 'Connection lost — try again.', 'warn');
      setRetryQuestion(question);
    } finally {
      setLoading(false);
    }
  }

  async function handleSend() {
    const question = input.trim();
    if (!question || loading) return;
    setInput('');
    await executeSend(question);
  }

  function handleRetry() {
    if (loading) return;
    if (retryAction) {
      void handleAction(retryAction.action, retryAction.query);
      return;
    }
    if (!retryQuestion || loading) return;
    executeSend(retryQuestion, { trimFailedPair: true });
  }

  async function handleAction(action: StudyAction, queryOverride?: string) {
    const query = queryOverride || input.trim() || selectedLesson?.title || 'this course material';
    setLoading(true);
    setActiveAction(action);
    setRetryQuestion(null);
    setRetryAction(null);
    setSessionRestored(false);
    setMessages((prev) => [...prev, { role: 'user', content: `[${action}] ${query}` }]);
    const t0 = Date.now();
    // Best-effort: a session that fails to create still lets the action run,
    // it just isn't persisted server-side (see StudyDispatchRequest.session_id).
    const studySessionIdForThisTurn = await ensureStudySession();

    // Streaming path: every action except RETRIEVE (see STREAMING_ACTIONS).
    // Loading spinner stays until first token; then replaced by progressive streaming message.
    if (STREAMING_ACTIONS.has(action) && !ragOnly) {
      let streamingCitations: ApiCitationOut[] = [];
      // The answer is accumulated here, outside React state, and every updater
      // below is pure: StrictMode invokes updaters twice in development, and an
      // updater with side effects dropped every streamed token.
      let answer = '';

      try {
        await sendStudyActionStream(
          courseId,
          action,
          query,
          (token) => {
            const isFirstToken = answer === '';
            answer += token;
            const content = answer;
            setMessages((prev) =>
              isFirstToken
                ? [...prev, { role: 'action-streaming', action, query, content }]
                : replaceLastStreaming(prev, (m) => ({ ...m, content }))
            );
            // Stop the loading skeleton once streaming begins
            setLoading(false);
          },
          (citations) => {
            streamingCitations = citations;
          },
          accessToken,
          ragOnly,
          studySessionIdForThisTurn ?? undefined,
        );
      } catch (err) {
        const msg = err instanceof Error ? err.message : 'Study action failed.';
        if (msg.includes('Troppe richieste')) showToast('Troppe richieste — riprova tra qualche secondo.', 'warn');
        setMessages((prev) => [
          ...(answer ? replaceLastStreaming(prev, (m) => ({ ...m, interrupted: true })) : prev),
          { role: 'assistant', content: `Error: ${msg}` },
        ]);
        setRetryAction({ action, query });
        setLoading(false);
        setActiveAction(null);
        return;
      }

      const durationMs = Date.now() - t0;

      if (!answer) {
        setMessages((prev) => [...prev, { role: 'assistant', content: 'No response received.' }]);
        setLoading(false);
        setActiveAction(null);
        return;
      }

      // Replace the action-streaming message with the final action-result.
      const finalResult: ApiStudyResponse = {
        answer,
        citations: streamingCitations,
        retrieval_used: streamingCitations.length > 0,
        action,
      };
      const resultMessage: ActionMessage = {
        role: 'action-result', action, query, result: finalResult, durationMs,
        synced: studySessionIdForThisTurn !== null,
      };
      setMessages((prev) => replaceLastStreaming(prev, () => resultMessage));

      if (streamingCitations.length > 0) setShowEvidence(true);
      // Notify parent (lesson progress, analytics) — same contract as buffered path.
      onActionResult?.(finalResult, selectedLesson ?? null);
      setLoading(false);
      setActiveAction(null);
      return;
    }

    // Buffered path: RETRIEVE (no generation step) or ragOnly (skips generation too).
    try {
      const result = await sendStudyAction(
        courseId, action, query, accessToken, ragOnly, studySessionIdForThisTurn ?? undefined,
      );
      const durationMs = Date.now() - t0;
      setMessages((prev) => [
        ...prev,
        { role: 'action-result', action, query, result, durationMs, synced: Boolean(result.turn_id) },
      ]);
      if (result.citations.length > 0) setShowEvidence(true);
      onActionResult?.(result, selectedLesson ?? null);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Study action failed.';
      if (err instanceof Error && msg.includes('Troppe richieste')) {
        showToast('Troppe richieste — riprova tra qualche secondo.', 'warn');
      }
      setMessages((prev) => [
        ...prev,
        { role: 'assistant', content: `Error: ${msg}` },
      ]);
    } finally {
      setLoading(false);
      setActiveAction(null);
    }
  }

  // Auto-fire when arriving from preview quick actions (?q=...&action=...)
  useEffect(() => {
    if (
      didAutoFireRef.current ||
      !initialQuery ||
      !initialAction ||
      !hasIndexedDocs ||
      !accessToken
    )
      return;
    didAutoFireRef.current = true;
    handleAction(initialAction, initialQuery);
    // handleAction is recreated each render — intentionally not listed to avoid loops.
    // This effect re-evaluates only when auth/docs status changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasIndexedDocs, accessToken]);

  function handleKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  }

  const placeholder = selectedLesson
    ? `Ask about "${selectedLesson.title}" or pick an action above…`
    : 'Ask a question, or type a topic and pick a study action above…';

  const evidenceCitations = lastActionResult?.result?.citations ?? [];

  return (
    <div className="h-full flex flex-col bg-white dark:bg-blue-dark/30">
      {/* Header */}
      <div className="flex-shrink-0 px-5 py-3 b-thin-b flex items-center gap-3">
        <span className="mono text-[10px] tracking-[0.22em] uppercase opacity-70">AI Tutor</span>
        {selectedLesson && (
          <span className="font-medium text-sm truncate">{selectedLesson.title}</span>
        )}
        {lastActionResult && (
          <div className="ml-auto flex items-center gap-1">
            <button
              onClick={() => {
                setShowEvidence((v) => !v);
                setShowInspect(false);
              }}
              className={`font-mono text-[10px] tracking-[0.18em] uppercase px-2.5 h-7 rounded-md transition-all ${
                showEvidence
                  ? 'bg-blue-dark text-white dark:bg-white dark:text-blue-dark'
                  : 'b-thin hover:bg-blue-dark/5'
              }`}
            >
              {showEvidence ? '▾' : '▸'} Evidence · {evidenceCitations.length}
            </button>
            <button
              onClick={() => {
                setShowInspect((v) => !v);
                setShowEvidence(false);
              }}
              className={`font-mono text-[10px] tracking-[0.18em] uppercase px-2.5 h-7 rounded-md transition-all ${
                showInspect
                  ? 'bg-blue-dark text-white dark:bg-white dark:text-blue-dark'
                  : 'b-thin hover:bg-blue-dark/5'
              }`}
            >
              {showInspect ? '▾' : '▸'} Inspect
            </button>
          </div>
        )}
      </div>

      {/* Action bar */}
      <StudyActionBar
        onAction={handleAction}
        activeAction={activeAction}
        loading={loading}
        hasIndexedDocs={hasIndexedDocs}
      />

      {/* Message thread */}
      <div className="flex-1 overflow-y-auto p-4 space-y-4 ws-scroll">
        {/* Session restored banner */}
        {sessionRestored && messages.length > 0 && (
          <div className="flex items-center gap-3 b-thin rounded-md px-3 py-2 font-mono text-[11px] opacity-70">
            <span>Sessione precedente ripristinata</span>
            <button onClick={startNewSession} className="ml-auto underline hover:opacity-100">
              Ricomincia da zero
            </button>
          </div>
        )}

        {/* Empty states */}
        {messages.length === 0 && !hasIndexedDocs && (
          <div className="flex items-center justify-center h-full">
            <div className="text-center max-w-xs">
              <div className="mx-auto w-10 h-10 b-thin rounded-md mb-4 stripes" />
              <p className="font-medium mb-1">No documents indexed yet</p>
              <p className="font-mono text-[11px] opacity-60 leading-relaxed mb-4">
                Upload course material in the Workspace to enable study actions.
              </p>
              <Link href={`/courses/${courseId}`} className="btn-ghost text-sm inline-flex">
                Go to Workspace →
              </Link>
            </div>
          </div>
        )}
        {messages.length === 0 && hasIndexedDocs && (
          <div className="flex items-center justify-center h-full">
            <div className="text-center max-w-xs">
              <div className="mx-auto w-10 h-10 b-thin rounded-md mb-4 stripes" />
              <p className="font-mono text-[11px] opacity-60 leading-relaxed mb-4">
                Scrivi un argomento qui sotto e scegli un&apos;azione di studio — o fai una domanda libera.
              </p>
              <div className="flex flex-wrap justify-center gap-2">
                {(['summarize', 'explain', 'quiz'] as const).map((a) => (
                  <button
                    key={a}
                    onClick={() => handleAction(a)}
                    disabled={loading}
                    className="btn-ghost text-xs py-1 px-2.5 disabled:opacity-40"
                  >
                    {a === 'summarize' ? '≡' : a === 'explain' ? 'Σ' : '▢'} {a.charAt(0).toUpperCase() + a.slice(1)}
                  </button>
                ))}
              </div>
            </div>
          </div>
        )}

        {messages.map((msg, i) => {
          const isLast = i === messages.length - 1;

          if (msg.role === 'action-streaming') {
            const isPracticeAction = msg.action === 'quiz' || msg.action === 'oral';
            return (
              <div key={i} className="space-y-2">
                <div className="inline-flex items-center gap-1.5">
                  <span className="chip" style={{ border: '1px solid currentColor' }}>
                    {msg.action.replace('_', ' ')}
                  </span>
                  <span className="font-mono text-[11px] opacity-60 truncate max-w-48">{msg.query}</span>
                  <span className={`font-mono text-[10px] opacity-40 ml-1 ${msg.interrupted ? '' : 'animate-pulse'}`}>
                    {msg.interrupted ? 'Interrupted' : '…'}
                  </span>
                </div>
                {isPracticeAction ? (
                  !msg.interrupted && (
                    <p role="status" className="b-thin rounded-lg p-4 text-sm">
                      Preparing practice questions…
                    </p>
                  )
                ) : (
                  <div className="b-thin rounded-lg p-4">
                    <div className="md-prose"><ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.content}</ReactMarkdown></div>
                  </div>
                )}
              </div>
            );
          }

          if (msg.role === 'action-result') {
            return (
              <div key={i} className="space-y-2">
                <div className="inline-flex items-center gap-1.5 w-full">
                  <span className="chip" style={{ border: '1px solid currentColor' }}>
                    {msg.action.replace('_', ' ')}
                  </span>
                  <span className="font-mono text-[11px] opacity-60 truncate max-w-48">
                    {msg.query}
                  </span>
                  <button
                    onClick={() => {
                      navigator.clipboard.writeText(msg.result.answer).then(() => {
                        setCopiedIdx(i);
                        setTimeout(() => setCopiedIdx((v) => (v === i ? null : v)), 2000);
                      });
                    }}
                    className="ml-auto w-6 h-6 flex items-center justify-center rounded b-thin opacity-50 hover:opacity-100 transition-opacity text-sm flex-shrink-0"
                    title="Copia risposta"
                  >
                    {copiedIdx === i ? '✓' : '⎘'}
                  </button>
                </div>
                <div className="b-thin rounded-lg p-4">
                  <StudyOutput
                    result={msg.result}
                    courseId={courseId}
                  />
                </div>

                {/* Suggested next actions — only on last result */}
                {isLast && (
                  <div className="pt-1">
                    <div className="font-mono text-[10px] tracking-[0.22em] uppercase opacity-70 mb-2">
                      Suggested next actions
                    </div>
                    <div className="flex flex-wrap gap-2">
                      {NEXT_ACTIONS.filter((n) => n.action !== msg.action).map((n) => (
                        <button
                          key={n.action}
                          onClick={() => handleAction(n.action, msg.query)}
                          disabled={loading}
                          className="btn-ghost text-sm disabled:opacity-40"
                        >
                          {n.glyph} {n.label}
                        </button>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            );
          }

          return (
            <div
              key={i}
              className={`flex ${msg.role === 'user' ? 'justify-end' : 'justify-start'}`}
            >
              <div
                className={`max-w-[85%] rounded-lg px-4 py-3 ${
                  msg.role === 'user'
                    ? 'bg-blue-dark text-white'
                    : 'b-thin bg-white dark:bg-blue-dark/40'
                }`}
              >
                {/* Chat renders as plain text — the LLM system prompt requests no Markdown. */}
                <p className="text-sm whitespace-pre-wrap leading-relaxed">{msg.content}</p>
                {msg.role === 'assistant' && msg.citations && msg.citations.length > 0 && (
                  <div className="mt-2">
                    <button
                      onClick={() =>
                        setMessages((prev) =>
                          prev.map((m, mi) =>
                            mi === i && m.role === 'assistant'
                              ? { ...m, showSources: !m.showSources }
                              : m
                          )
                        )
                      }
                      className="flex items-center gap-1 font-mono text-[10px] tracking-[0.14em] uppercase opacity-60 hover:opacity-100 transition-opacity"
                    >
                      <svg
                        className={`h-2.5 w-2.5 transition-transform ${msg.showSources ? 'rotate-90' : ''}`}
                        fill="none"
                        viewBox="0 0 24 24"
                        strokeWidth={2.5}
                        stroke="currentColor"
                      >
                        <path strokeLinecap="round" strokeLinejoin="round" d="M8.25 4.5l7.5 7.5-7.5 7.5" />
                      </svg>
                      {msg.showSources ? 'Hide' : 'Show'} {msg.citations.length} source{msg.citations.length !== 1 ? 's' : ''}
                    </button>
                    {msg.showSources && (
                      <div className="mt-2 space-y-2">
                        {msg.citations.map((citation, ci) => (
                          <div
                            key={ci}
                            className="b-thin rounded-md px-3 py-2 bg-white dark:bg-blue-dark/20"
                          >
                            <p className="text-xs line-clamp-3 leading-relaxed opacity-90">
                              &ldquo;{citation.snippet}&rdquo;
                            </p>
                            <p className="mt-1 font-mono text-[10px] opacity-60">
                              score · {Math.round(citation.score * 100)}%
                            </p>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
                {msg.role === 'assistant' && (
                  <div className="mt-2 flex items-center gap-1">
                    {feedbackSent.has(i) ? (
                      <span className="font-mono text-[10px] opacity-50 transition-opacity">Thanks for the feedback</span>
                    ) : (
                      <>
                        {([1, -1] as const).map((rating) => (
                          <button
                            key={rating}
                            onClick={async () => {
                              const prevMsg = messages[i - 1];
                              const question = prevMsg?.role === 'user' ? prevMsg.content : '';
                              try {
                                await submitFeedback(courseId, sessionIdRef.current, question, msg.content, rating, accessToken);
                                setFeedbackSent((prev) => new Set([...prev, i]));
                              } catch {
                                showToast('Could not save feedback.', 'err');
                              }
                            }}
                            className="w-6 h-6 flex items-center justify-center rounded b-thin opacity-50 hover:opacity-100 transition-opacity text-sm"
                            title={rating === 1 ? 'Helpful' : 'Not helpful'}
                          >
                            {rating === 1 ? '↑' : '↓'}
                          </button>
                        ))}
                      </>
                    )}
                    <button
                      onClick={() => {
                        navigator.clipboard.writeText(msg.content).then(() => {
                          setCopiedIdx(i);
                          setTimeout(() => setCopiedIdx((v) => (v === i ? null : v)), 2000);
                        });
                      }}
                      className="ml-auto w-6 h-6 flex items-center justify-center rounded b-thin opacity-50 hover:opacity-100 transition-opacity text-sm"
                      title="Copia risposta"
                    >
                      {copiedIdx === i ? '✓' : '⎘'}
                    </button>
                  </div>
                )}
                {msg.role === 'assistant' && (retryQuestion !== null || retryAction !== null) && isLast && (
                  <div className="mt-2 pt-2 b-thin-t">
                    <button
                      onClick={handleRetry}
                      disabled={loading}
                      className="font-mono text-[10px] tracking-[0.14em] uppercase opacity-60 hover:opacity-100 transition-opacity disabled:cursor-not-allowed"
                    >
                      ↺ Retry
                    </button>
                  </div>
                )}
              </div>
            </div>
          );
        })}

        {loading && (
          <div className="flex justify-start w-full" aria-live="polite" aria-label="Loading response">
            <div className="b-thin rounded-lg px-4 py-3 w-full max-w-[85%] space-y-2">
              <p className="font-mono text-[10px] tracking-[0.22em] uppercase opacity-60 mb-1">
                {ragOnly ? 'Retrieving…' : 'Retrieving · generating…'}
              </p>
              <div
                className="h-1.5 rounded bar-stripes"
                style={{ background: '#001CE0', opacity: 0.6 }}
              />
              <div className="h-2 rounded bg-blue-dark/10 animate-pulse w-4/5 mt-1" />
              <div className="h-2 rounded bg-blue-dark/10 animate-pulse w-3/5" />
            </div>
          </div>
        )}

        <div ref={bottomRef} />
      </div>

      {/* Evidence / Inspect drawers */}
      {showEvidence && evidenceCitations.length > 0 && (
        <div className="flex-shrink-0 b-thin-t p-4 max-h-80 overflow-y-auto ws-scroll">
          <EvidenceDrawer citations={evidenceCitations} />
        </div>
      )}
      {showInspect && lastActionResult && (
        <div className="flex-shrink-0 b-thin-t p-4 max-h-64 overflow-y-auto ws-scroll">
          <InspectDrawer msg={lastActionResult} />
        </div>
      )}

      {/* Input area */}
      <div className="flex-shrink-0 b-thin-t p-4">
        {/* Scope chips */}
        <div className="flex items-center gap-2 mb-2">
          <span className="chip text-[10px]" style={{ border: '1px solid currentColor' }}>
            ⌖ scope · all course docs
          </span>
          <button
            onClick={() => setRagOnly((v) => !v)}
            title={ragOnly ? 'RAG-only mode active — click to enable LLM generation' : 'Enable RAG-only mode (no LLM)'}
            className={`chip text-[10px] transition-all ${
              ragOnly
                ? 'bg-blue-dark text-white dark:bg-white dark:text-blue-dark'
                : 'opacity-60 hover:opacity-100'
            }`}
            style={{ border: '1px solid currentColor' }}
          >
            ⌖ RAG only
          </button>
          <div className="relative">
            <button
              onClick={() => setShowHistory((v) => !v)}
              title="Past study sessions for this course"
              className="chip text-[10px] opacity-60 hover:opacity-100 transition-opacity"
              style={{ border: '1px solid currentColor' }}
            >
              ⏱ History
            </button>
            {showHistory && (
              <SessionHistoryPanel
                courseId={courseId}
                accessToken={accessToken}
                currentSessionId={studySessionId}
                onClose={() => setShowHistory(false)}
                onResume={async (sessionId) => {
                  try {
                    const detail = await getStudySession(courseId, sessionId, accessToken);
                    setMessages((prev) => [
                      ...unsyncedMessages(prev),
                      ...turnsToMessages(detail.turns),
                    ]);
                    setSessionRestored(detail.turns.length > 0);
                    updateStudySessionId(detail.id);
                    saveActiveSessionId(courseId, detail.id);
                  } catch {
                    showToast('Could not load that session.', 'err');
                  }
                  setShowHistory(false);
                }}
                onDeletedCurrent={() => {
                  leaveSession();
                  setMessages(unsyncedMessages);
                }}
              />
            )}
          </div>
          {lastActionResult && (
            <span className="ml-auto font-mono text-[10px] opacity-50">
              {lastActionResult.result.citations.length} sources ·{' '}
              {lastActionResult.durationMs != null ? `${lastActionResult.durationMs}ms` : 'done'}
            </span>
          )}
        </div>
        <div className="flex gap-3">
          <textarea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder={placeholder}
            rows={2}
            disabled={loading}
            aria-label="Message input"
            className="flex-1 resize-none rounded-md b-thin px-3 py-2 text-sm placeholder-blue-dark/40 dark:placeholder-white/40 bg-transparent outline-hidden focus:ring-1 focus:ring-blue-dark dark:focus:ring-white disabled:opacity-50"
          />
          <button
            onClick={handleSend}
            disabled={!input.trim() || loading}
            aria-label="Send message"
            className="flex-shrink-0 inline-flex items-center justify-center h-10 w-10 self-end btn-primary rounded-lg disabled:opacity-40 disabled:cursor-not-allowed"
          >
            <svg
              className="h-5 w-5"
              fill="none"
              viewBox="0 0 24 24"
              strokeWidth={2}
              stroke="currentColor"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                d="M6 12L3.269 3.126A59.768 59.768 0 0121.485 12 59.77 59.77 0 013.27 20.876L5.999 12zm0 0h7.5"
              />
            </svg>
          </button>
        </div>
        <p className="mt-1.5 font-mono text-[10px] opacity-50">
          Enter to send · Shift+Enter for new line
        </p>
      </div>
    </div>
  );
}
