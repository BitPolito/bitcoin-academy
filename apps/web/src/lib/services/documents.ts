import { apiFetch } from '@/lib/api';
import type { CursorPage } from '@/lib/api/types';

export type DocumentStatus = 'uploading' | 'processing' | 'ready' | 'error';

export interface CourseDocument {
  id: string;
  filename: string;
  size: number;
  status: DocumentStatus;
  error_message?: string;
  created_at: string;
}

export async function getDocuments(
  courseId: string,
  accessToken?: string
): Promise<CourseDocument[]> {
  const documents: CourseDocument[] = [];
  let cursor: string | undefined;
  do {
    const params = new URLSearchParams({ limit: '100' });
    if (cursor) params.set('cursor', cursor);
    const page = await apiFetch<CursorPage<CourseDocument>>(
      `/courses/${courseId}/documents?${params}`,
      { accessToken }
    );
    documents.push(...page.items);
    cursor = page.next_cursor ?? undefined;
  } while (cursor);
  return documents;
}
