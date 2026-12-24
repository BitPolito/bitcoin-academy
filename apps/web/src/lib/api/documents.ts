import { apiFetch, ApiError, authorizedFetch, errorMessageFromBody, withRenewal } from '@/lib/api';

const _API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL ||
  (process.env.NEXT_PUBLIC_API_URL
    ? `${process.env.NEXT_PUBLIC_API_URL}/api`
    : 'http://localhost:8000/api');
import type {
  ApiDocumentListItem,
  ApiDocumentDetail,
  ApiDocumentPreview,
  ApiDocumentStatusResponse,
  DocumentListRow,
  DocumentDetailView,
  DocumentPreviewView,
  CursorPage,
} from './types';
import { toDocumentListRow, toDocumentDetailView, toDocumentPreviewView } from './adapters';

// ── Raw API calls (wire types) ──────────────────────────────────────────

export async function fetchDocumentsList(
  courseId: string,
  accessToken?: string,
  cursor?: string,
  limit = 20
): Promise<CursorPage<ApiDocumentListItem>> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (cursor) params.set('cursor', cursor);
  return apiFetch<CursorPage<ApiDocumentListItem>>(`/courses/${courseId}/documents?${params}`, {
    accessToken,
  });
}

export async function fetchDocumentStatus(
  documentId: string,
  accessToken?: string
): Promise<ApiDocumentStatusResponse> {
  return apiFetch<ApiDocumentStatusResponse>(`/documents/${documentId}/status`, {
    accessToken,
  });
}

export async function fetchDocumentDetail(
  documentId: string,
  accessToken?: string
): Promise<ApiDocumentDetail> {
  return apiFetch<ApiDocumentDetail>(`/documents/${documentId}`, {
    accessToken,
  });
}

/** What to read: a page or slide, a cited passage, or the text from a position. None: a short sample. */
interface PreviewPlace {
  page?: number;
  chunk?: string;
  position?: number;
}

export async function fetchDocumentPreview(
  documentId: string,
  accessToken?: string,
  place: PreviewPlace = {}
): Promise<ApiDocumentPreview> {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(place))
    if (value !== undefined) params.set(name, String(value));
  const query = params.toString();
  return apiFetch<ApiDocumentPreview>(`/documents/${documentId}/preview${query && `?${query}`}`, {
    accessToken,
  });
}

/** Fetch bytes with auth; an iframe cannot attach the session's bearer token. */
export async function fetchDocumentPdf(
  documentId: string,
  accessToken: string,
  signal?: AbortSignal
): Promise<Blob> {
  const response = await authorizedFetch(
    `${_API_BASE}/documents/${encodeURIComponent(documentId)}/file`,
    accessToken,
    { signal, cache: 'no-store' }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new ApiError(
      response.status,
      errorMessageFromBody(body) ?? `Could not load PDF (${response.status}).`
    );
  }
  const pdf = await response.blob();
  if (pdf.type !== 'application/pdf') throw new Error('The source is not a PDF.');
  return pdf;
}

export async function retryDocument(
  documentId: string,
  accessToken?: string
): Promise<ApiDocumentStatusResponse> {
  return apiFetch<ApiDocumentStatusResponse>(`/documents/${documentId}/retry`, {
    method: 'POST',
    accessToken,
  });
}

export async function reindexCourse(
  courseId: string,
  accessToken?: string
): Promise<{ enqueued: number; skipped: number }> {
  return apiFetch<{ enqueued: number; skipped: number }>(`/courses/${courseId}/reindex`, {
    method: 'POST',
    accessToken,
  });
}

export async function deleteDocument(
  documentId: string,
  accessToken?: string
): Promise<{ message: string }> {
  return apiFetch<{ message: string }>(`/documents/${documentId}`, {
    method: 'DELETE',
    accessToken,
  });
}

export async function uploadDocumentWithProgress(
  courseId: string,
  file: File,
  accessToken: string | undefined,
  documentType: string,
  onProgress: (pct: number) => void
): Promise<ApiDocumentListItem> {
  const formData = new FormData();
  formData.append('file', file);
  formData.append('document_type', documentType);

  const send = (token?: string) =>
    new Promise<XMLHttpRequest>((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', `${_API_BASE}/courses/${courseId}/documents`);
      if (token) xhr.setRequestHeader('Authorization', `Bearer ${token}`);

      xhr.upload.addEventListener('progress', (e) => {
        if (e.lengthComputable) onProgress(Math.round((e.loaded / e.total) * 100));
      });
      xhr.addEventListener('load', () => resolve(xhr));
      xhr.addEventListener('error', () => reject(new Error('Network error during upload')));
      xhr.addEventListener('abort', () => reject(new Error('Upload aborted')));

      xhr.send(formData);
    });

  const { status, responseText } = await withRenewal(accessToken, send);
  if (status >= 200 && status < 300) {
    try {
      return JSON.parse(responseText) as ApiDocumentListItem;
    } catch {
      throw new Error('Invalid server response');
    }
  }
  let message = `Upload failed (${status})`;
  try {
    message = errorMessageFromBody(JSON.parse(responseText)) ?? message;
  } catch {
    /* use default message */
  }
  throw new Error(message);
}

// ── Adapted calls (UI types) ───────────────────────────────────────────

export async function getDocumentListRows(
  courseId: string,
  accessToken?: string
): Promise<DocumentListRow[]> {
  const rows: DocumentListRow[] = [];
  let cursor: string | undefined;
  do {
    const page = await getDocumentListPage(courseId, accessToken, cursor, 100);
    rows.push(...page.items);
    cursor = page.next_cursor ?? undefined;
  } while (cursor);
  return rows;
}

export async function getDocumentListPage(
  courseId: string,
  accessToken?: string,
  cursor?: string,
  limit = 20
): Promise<CursorPage<DocumentListRow>> {
  const page = await fetchDocumentsList(courseId, accessToken, cursor, limit);
  return { ...page, items: page.items.map(toDocumentListRow) };
}

export async function getDocumentDetailView(
  documentId: string,
  accessToken?: string
): Promise<DocumentDetailView> {
  const item = await fetchDocumentDetail(documentId, accessToken);
  return toDocumentDetailView(item);
}

export async function getDocumentPreviewView(
  documentId: string,
  accessToken?: string,
  place?: PreviewPlace
): Promise<DocumentPreviewView> {
  const item = await fetchDocumentPreview(documentId, accessToken, place);
  return toDocumentPreviewView(item);
}
