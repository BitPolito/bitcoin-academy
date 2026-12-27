/**
 * Document API client: list paging, preview requests and the upload, which uses
 * XMLHttpRequest because fetch does not report upload progress.
 */
import { waitFor } from '@testing-library/react';

import {
  getDocumentDetailView,
  getDocumentListRows,
  getDocumentPreviewView,
  uploadDocumentWithProgress,
} from '@/lib/api/documents';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;

const json = (body: unknown) => ({ ok: true, status: 200, json: async () => body }) as Response;

const item = (over: Record<string, unknown> = {}) => ({
  id: 'doc-1',
  course_id: 'course-1',
  filename: 'slides.pdf',
  mime_type: 'application/pdf',
  size: 10,
  status: 'ready',
  processing_stage: 'done',
  error_message: null,
  document_type: 'lecture',
  created_at: '',
  updated_at: '',
  ...over,
});

beforeEach(() => mockFetch.mockReset());

describe('document list', () => {
  it('follows the cursor until every document is loaded', async () => {
    mockFetch
      .mockResolvedValueOnce(json({ items: [item()], next_cursor: 'next' }))
      .mockResolvedValueOnce(json({ items: [item({ id: 'doc-2' })], next_cursor: null }));

    const rows = await getDocumentListRows('course-1', 'tok');

    expect(rows.map((r) => r.id)).toEqual(['doc-1', 'doc-2']);
    expect(mockFetch.mock.calls[1][0]).toContain('cursor=next');
  });

  it.each([
    ['notes.pptx', 'application/vnd.openxmlformats-officedocument.presentationml.presentation', 'PPTX'],
    ['notes.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'DOCX'],
    ['notes.txt', 'text/plain', 'TXT'],
    ['notes.md', null, 'MD'],
  ])('labels %s (%s) as %s', async (filename, mime_type, label) => {
    mockFetch.mockResolvedValue(json({ items: [item({ filename, mime_type })], next_cursor: null }));
    expect((await getDocumentListRows('course-1'))[0].fileType).toBe(label);
  });
});

describe('document detail and preview', () => {
  it.each([
    ['{"title":"Bitcoin"}', { title: 'Bitcoin' }],
    ['not json', null],
    [null, null],
  ])('reads the metadata %s without failing', async (metadata_json, expected) => {
    mockFetch.mockResolvedValue(json(item({ metadata_json })));
    expect((await getDocumentDetailView('doc-1')).normalizedMetadata).toEqual(expected);
  });

  it('asks for one page only when a page is given', async () => {
    mockFetch.mockResolvedValue(json({ id: 'doc-1', filename: 'a.pptx', sample_chunks: [] }));
    await getDocumentPreviewView('doc-1', 'tok', { page: 3 });
    await getDocumentPreviewView('doc-1', 'tok');
    expect(mockFetch.mock.calls[0][0]).toMatch(/\/documents\/doc-1\/preview\?page=3$/);
    expect(mockFetch.mock.calls[1][0]).toMatch(/\/documents\/doc-1\/preview$/);
    await getDocumentPreviewView('doc-1', 'tok', { chunk: 'a_p0001', position: 0 });
    expect(mockFetch.mock.calls[2][0]).toMatch(/\/preview\?chunk=a_p0001&position=0$/);
  });
});

describe('uploadDocumentWithProgress', () => {
  const originalXhr = global.XMLHttpRequest;
  let xhr: FakeXhr;

  class FakeXhr {
    status = 0;
    responseText = '';
    headers: Record<string, string> = {};
    body?: FormData;
    open = jest.fn();
    private listeners: Record<string, (e?: unknown) => void> = {};
    private progress: (e: unknown) => void = () => {};
    upload = {
      addEventListener: (_: string, fn: (e: unknown) => void) => {
        this.progress = fn;
      },
    };
    constructor() {
      xhr = this;
    }
    addEventListener(type: string, fn: () => void) {
      this.listeners[type] = fn;
    }
    setRequestHeader(name: string, value: string) {
      this.headers[name] = value;
    }
    send(body: FormData) {
      this.body = body;
    }
    sent(loaded: number, total: number) {
      this.progress({ lengthComputable: true, loaded, total });
    }
    fire(type: string) {
      this.listeners[type]();
    }
    respond(status: number, body: string) {
      this.status = status;
      this.responseText = body;
      this.fire('load');
    }
  }

  beforeEach(() => {
    global.XMLHttpRequest = FakeXhr as unknown as typeof XMLHttpRequest;
  });
  afterAll(() => {
    global.XMLHttpRequest = originalXhr;
  });

  const onProgress = jest.fn();
  const upload = (token = 'tok') =>
    uploadDocumentWithProgress('course-1', new File(['x'], 'a.pdf'), token, 'past_exam', onProgress);

  it('sends the file with its type and token, and reports the progress', async () => {
    const result = upload();
    xhr.sent(1, 3);
    xhr.respond(201, JSON.stringify(item()));

    await expect(result).resolves.toMatchObject({ id: 'doc-1' });
    expect(xhr.open).toHaveBeenCalledWith(
      'POST',
      expect.stringMatching(/\/courses\/course-1\/documents$/)
    );
    expect(xhr.headers.Authorization).toBe('Bearer tok');
    expect((xhr.body!.get('file') as File).name).toBe('a.pdf');
    expect(xhr.body!.get('document_type')).toBe('past_exam');
    expect(onProgress).toHaveBeenCalledWith(33);
  });

  it('sends the file again with a renewed token when the first one expired', async () => {
    mockFetch.mockResolvedValue(json({ user: { accessToken: 'tok-2' } }));
    const result = upload('expired');
    const first = xhr;
    first.respond(401, JSON.stringify({ detail: 'Invalid or expired token' }));
    await waitFor(() => expect(xhr).not.toBe(first));
    xhr.respond(201, JSON.stringify(item()));

    await expect(result).resolves.toMatchObject({ id: 'doc-1' });
    expect(xhr.headers.Authorization).toBe('Bearer tok-2');
    expect((xhr.body!.get('file') as File).name).toBe('a.pdf');
  });

  it.each([
    ['the API error body', 415, { error: { message: 'Unsupported file type.' } }, 'Unsupported file type.'],
    ['the size limit body', 413, { detail: 'Request body exceeds 50 MB.' }, 'Request body exceeds 50 MB.'],
    ['a body without a message', 500, {}, 'Something went wrong. Please try again.'],
  ])('explains a refused upload from %s', async (_name, status, body, message) => {
    const result = upload();
    xhr.respond(status, JSON.stringify(body));
    await expect(result).rejects.toThrow(message);
    await expect(result).rejects.toMatchObject({ status });
  });

  it('reports a proxy error page and an unreadable success', async () => {
    const refused = upload();
    xhr.respond(502, '<html>');
    await expect(refused).rejects.toThrow('The service cannot be reached.');
    const unreadable = upload();
    xhr.respond(200, '<html>');
    await expect(unreadable).rejects.toThrow('Invalid server response');
  });

  it.each([
    ['error', 'The service cannot be reached. Please try again in a few minutes.'],
    ['abort', 'Upload aborted'],
  ])('rejects on %s instead of leaving the upload pending', async (event, message) => {
    const result = upload();
    xhr.fire(event);
    await expect(result).rejects.toThrow(message);
  });
});
