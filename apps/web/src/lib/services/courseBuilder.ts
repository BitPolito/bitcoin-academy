import { apiFetch } from '@/lib/api';

// ---------------------------------------------------------------------------
// Types — mirror services/ai/app/schemas/outline_schemas.py and content_api.py
// ---------------------------------------------------------------------------

export interface LessonDraft {
  id: string;
  title: string;
  description?: string;
  status?: string;
  order_index: number;
  source_refs: string[];
  sources: { chunk_id: string; document_id: string; content_hash: string }[];
  is_human_modified: boolean;
  human_modified_at?: string;
  is_stale: boolean;
  stale_reason?: string;
}

export interface ChapterDraft {
  id: string;
  title: string;
  description?: string;
  status?: string;
  order_index: number;
  lessons: LessonDraft[];
  is_human_modified: boolean;
  human_modified_at?: string;
  is_stale: boolean;
  stale_reason?: string;
}

export interface OutlineResponse {
  course_id: string;
  run_id?: string;
  chapters: ChapterDraft[];
  is_stale: boolean;
  stale_reason?: string;
  generation_run?: GenerationRun;
}

export interface GenerationRun {
  id: string;
  course_id: string;
  status: 'queued' | 'running' | 'done' | 'error';
  stage?: string;
  error_message?: string;
  prompt_version?: string;
  started_at?: string;
  finished_at?: string;
  created_at: string;
}

export interface LessonQuizOption {
  id: string;
  label: string;
}

export interface LessonQuizQuestion {
  id: string;
  prompt: string;
  order_index: number;
  options: LessonQuizOption[];
}

export interface LessonQuiz {
  id: string;
  title?: string;
  passing_score: number;
  questions: LessonQuizQuestion[];
}

export interface LessonContent {
  id: string;
  title: string;
  description?: string;
  content: string;
  status?: string;
  order_index: number;
  source_refs: string[];
  review_issues: string[];
  quiz?: LessonQuiz | null;
}

export interface PublishResult {
  published_chapters: number;
  published_lessons: number;
  skipped_chapters: number;
}

// ---------------------------------------------------------------------------
// Outline
// ---------------------------------------------------------------------------

export async function getOutline(courseId: string, accessToken?: string): Promise<OutlineResponse> {
  return apiFetch<OutlineResponse>(`/courses/${courseId}/outline`, { accessToken });
}

export async function generateOutline(
  courseId: string,
  accessToken?: string,
  confirmHumanOverwrite = false
): Promise<{ run_id: string; status: string }> {
  return apiFetch(`/courses/${courseId}/outline/generate`, {
    method: 'POST',
    body: { confirm_human_overwrite: confirmHumanOverwrite },
    accessToken,
  });
}

export type OutlineAction = {
  action:
    | 'create_chapter'
    | 'create_lesson'
    | 'rename_chapter'
    | 'rename_lesson'
    | 'reorder_chapters'
    | 'reorder_lessons'
    | 'move_lesson'
    | 'merge_chapters'
    | 'split_chapter'
    | 'delete_chapter'
    | 'delete_lesson'
    | 'accept_stale';
  chapter_id?: string;
  lesson_id?: string;
  target_chapter_id?: string;
  title?: string;
  description?: string;
  ordered_ids?: string[];
  lesson_ids?: string[];
  delete_lessons?: boolean;
};

export async function editOutline(
  courseId: string,
  action: OutlineAction,
  accessToken?: string
): Promise<OutlineResponse> {
  return apiFetch<OutlineResponse>(`/courses/${courseId}/outline/actions`, {
    method: 'POST',
    body: action,
    accessToken,
  });
}

// ---------------------------------------------------------------------------
// Content generation
// ---------------------------------------------------------------------------

export async function generateContent(
  courseId: string,
  lessonIds?: string[],
  accessToken?: string,
  confirmHumanOverwrite = false
): Promise<{ run_id: string; status: string; draft_lessons: number }> {
  return apiFetch(`/courses/${courseId}/content/generate`, {
    method: 'POST',
    body: lessonIds
      ? { lesson_ids: lessonIds, confirm_human_overwrite: confirmHumanOverwrite }
      : {},
    accessToken,
  });
}

export async function publishCourse(
  courseId: string,
  accessToken?: string
): Promise<PublishResult> {
  return apiFetch<PublishResult>(`/courses/${courseId}/publish`, {
    method: 'POST',
    accessToken,
  });
}

export async function getGenerationRun(
  runId: string,
  accessToken?: string
): Promise<GenerationRun> {
  return apiFetch<GenerationRun>(`/generation-runs/${runId}`, { accessToken });
}

// ---------------------------------------------------------------------------
// Lesson review
// ---------------------------------------------------------------------------

export async function getLessonContent(
  lessonId: string,
  accessToken?: string
): Promise<LessonContent> {
  return apiFetch<LessonContent>(`/lessons/${lessonId}/content`, { accessToken });
}

/** The quiz alone, for any signed-in user; `getLessonContent` is for reviewers only. */
export async function getLessonQuiz(lessonId: string, accessToken?: string): Promise<LessonQuiz> {
  return apiFetch<LessonQuiz>(`/lessons/${lessonId}/quiz`, { accessToken });
}

export async function patchLesson(
  lessonId: string,
  data: { title?: string; description?: string; content?: string },
  accessToken?: string
): Promise<LessonContent> {
  return apiFetch<LessonContent>(`/lessons/${lessonId}`, {
    method: 'PATCH',
    body: data,
    accessToken,
  });
}

export async function approveLesson(
  lessonId: string,
  accessToken?: string
): Promise<{ id: string; status: string }> {
  return apiFetch(`/lessons/${lessonId}/approve`, {
    method: 'POST',
    accessToken,
  });
}
