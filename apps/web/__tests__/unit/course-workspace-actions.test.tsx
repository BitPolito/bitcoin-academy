/**
 * What an instructor does in the course workspace: edit and delete the course,
 * manage its documents, and follow their processing.
 */
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, within } from '@testing-library/react';

import CourseWorkspacePage from '@/app/courses/[courseId]/page';
import {
  deleteDocument,
  getDocumentDetailView,
  getDocumentListPage,
  reindexCourse,
} from '@/lib/api/documents';
import { deleteCourse, getCourse, updateCourse } from '@/lib/services/courses';

const push = jest.fn();
const showToast = jest.fn();
jest.mock('next/navigation', () => ({
  useParams: () => ({ courseId: 'course-1' }),
  useRouter: () => ({ push }),
}));
jest.mock('next-auth/react', () => ({
  useSession: () => ({
    data: { user: { accessToken: 'tok', id: 'user-1', role: 'instructor' } },
    status: 'authenticated',
  }),
}));
jest.mock('@/components/ui/Toast', () => ({ useToast: () => ({ showToast }) }));
jest.mock('@/lib/services/courses', () => ({
  getCourse: jest.fn(),
  updateCourse: jest.fn(),
  deleteCourse: jest.fn(),
}));
jest.mock('@/lib/api/documents', () => ({
  getDocumentListPage: jest.fn(),
  getDocumentDetailView: jest.fn(),
  deleteDocument: jest.fn(),
  reindexCourse: jest.fn(),
}));

const mockDocs = getDocumentListPage as jest.Mock;
const mockDetail = getDocumentDetailView as jest.Mock;
const confirm = jest.fn();

const row = (id: string, over = {}) => ({
  id,
  filename: `${id}.pdf`,
  size: 2048,
  status: 'ready',
  processingStage: 'done',
  errorMessage: null,
  indexingStatus: 'indexed',
  documentType: 'lecture',
  updatedAt: '2026-12-01T10:00:00Z',
  ...over,
});
const active = (id: string) => row(id, { status: 'processing', processingStage: 'parsing' });
const list = (...items: unknown[]) => ({ items, next_cursor: null });

/** Render and let the first requests finish. */
const open = async () => {
  render(<CourseWorkspacePage />);
  await act(async () => {});
};
const click = (element: HTMLElement) =>
  act(async () => {
    fireEvent.click(element);
  });
// In steps of one poll: React applies updates only when each act() ends.
const wait = async (ms: number) => {
  for (let t = 0; t < ms; t += 5_000) await act(() => jest.advanceTimersByTimeAsync(5_000));
};
const inList = (filename: string) => screen.queryByText(filename, { selector: '.text-sm' });

beforeEach(() => {
  jest.useFakeTimers({ now: new Date('2026-12-01T10:03:00Z') });
  jest.resetAllMocks();
  window.confirm = confirm.mockReturnValue(true);
  (getCourse as jest.Mock).mockResolvedValue({
    id: 'course-1',
    title: 'Bitcoin Basics',
    description: 'First steps',
    owner_id: 'user-1',
  });
  mockDocs.mockResolvedValue(list(row('alpha'), row('beta')));
  mockDetail.mockImplementation(async (id: string) => ({
    id,
    status: 'ready',
    processingStage: 'done',
    pageCount: `pages of ${id}`,
  }));
});
afterEach(() => jest.useRealTimers());

describe('course', () => {
  it('explains why it cannot be opened', async () => {
    (getCourse as jest.Mock).mockRejectedValue(new Error('Course not found'));
    await open();
    expect(screen.getByText('Course not found')).toBeInTheDocument();
    expect(screen.queryByText('Study →')).not.toBeInTheDocument();
  });

  it('shows the new title after an edit', async () => {
    (updateCourse as jest.Mock).mockResolvedValue({ id: 'course-1', title: 'Bitcoin 2' });
    await open();
    await click(screen.getByText('Edit'));
    fireEvent.change(screen.getByRole('textbox', { name: /course title/i }), {
      target: { value: 'Bitcoin 2' },
    });
    await click(screen.getByText('Save changes →'));

    expect(updateCourse).toHaveBeenCalledWith('course-1', 'Bitcoin 2', 'First steps', 'tok');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Bitcoin 2');
    expect(screen.queryByText('Edit course')).not.toBeInTheDocument();
  });

  it('is deleted only after a confirmation', async () => {
    confirm.mockReturnValue(false);
    await open();
    await click(screen.getByText('Delete'));
    expect(deleteCourse).not.toHaveBeenCalled();
    expect(confirm).toHaveBeenCalledWith(expect.stringMatching(/^Delete the course "Bitcoin Basics"/));

    confirm.mockReturnValue(true);
    await click(screen.getByText('Delete'));
    expect(deleteCourse).toHaveBeenCalledWith('course-1', 'tok');
    expect(push).toHaveBeenCalledWith('/courses');
  });

  it('stays open with the reason when it cannot be deleted', async () => {
    (deleteCourse as jest.Mock).mockRejectedValue(new Error('Not allowed'));
    await open();
    await click(screen.getByText('Delete'));
    expect(showToast).toHaveBeenCalledWith('Not allowed', 'err');
    expect(push).not.toHaveBeenCalled();
    expect(screen.getByText('Delete')).toBeEnabled();
  });

  it.each([
    [{ enqueued: 2, skipped: 0 }, 'Queued 2 documents for re-ingestion.'],
    [{ enqueued: 1, skipped: 1 }, 'Queued 1 documents (1 skipped — file missing).'],
  ])('reports what a reindex queued: %j', async (result, message) => {
    (reindexCourse as jest.Mock).mockResolvedValue(result);
    await open();
    await click(screen.getByText('↺ Reindex all'));
    expect(showToast).toHaveBeenCalledWith(message, 'ok');
    expect(mockDocs).toHaveBeenCalledTimes(2);
  });

  it('reports a failed reindex and allows another try', async () => {
    (reindexCourse as jest.Mock).mockRejectedValue(new Error('down'));
    await open();
    await click(screen.getByText('↺ Reindex all'));
    expect(showToast).toHaveBeenCalledWith(expect.any(String), 'err');
    expect(screen.getByText('↺ Reindex all')).toBeEnabled();
  });
});

describe('documents', () => {
  it('filters by state and says when a view is empty', async () => {
    mockDocs.mockResolvedValue(list(row('alpha'), row('broken', { status: 'error' })));
    await open();
    await click(screen.getByRole('button', { name: 'Failed' }));
    expect(inList('broken.pdf')).toBeInTheDocument();
    expect(inList('alpha.pdf')).not.toBeInTheDocument();
    await click(screen.getByRole('button', { name: 'Processing' }));
    expect(screen.getByText('No documents in this view.')).toBeInTheDocument();
  });

  it('invites to upload when the course has none', async () => {
    mockDocs.mockResolvedValue(list());
    await open();
    expect(screen.getByText('No documents yet')).toBeInTheDocument();
    expect(screen.getByText(/PDF, PPTX, DOCX, MD or TXT file/)).toBeInTheDocument();
    expect(screen.getByText('Open viewer')).toBeDisabled();
  });

  it('does not claim the course is empty when the list cannot be read', async () => {
    mockDocs.mockRejectedValueOnce(new Error('down'));
    await open();
    expect(screen.queryByText('No documents yet')).not.toBeInTheDocument();
    await click(within(screen.getByRole('alert')).getByRole('button'));
    expect(inList('alpha.pdf')).toBeInTheDocument();
  });

  it('appends the next page, and keeps the first when it fails', async () => {
    mockDocs
      .mockResolvedValueOnce({ items: [row('alpha')], next_cursor: 'next' })
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValueOnce(list(row('beta')));
    await open();
    await click(screen.getByText('Load more documents'));
    expect(showToast).toHaveBeenCalledWith(expect.any(String), 'err');
    expect(inList('alpha.pdf')).toBeInTheDocument();

    await click(screen.getByText('Load more documents'));
    expect(mockDocs).toHaveBeenLastCalledWith('course-1', 'tok', 'next');
    expect(inList('alpha.pdf')).toBeInTheDocument();
    expect(inList('beta.pdf')).toBeInTheDocument();
    expect(screen.queryByText('Load more documents')).not.toBeInTheDocument();
  });

  describe('with a second page open', () => {
    const openTwoPages = async () => {
      mockDocs
        .mockResolvedValueOnce({ items: [active('alpha')], next_cursor: 'next' })
        .mockResolvedValueOnce({ items: [active('beta')], next_cursor: 'third' });
      await open();
      await click(screen.getByText('Load more documents'));
    };

    it('a refresh updates both pages and leaves the third for later', async () => {
      await openTwoPages();
      mockDocs.mockImplementation(async (_course, _token, cursor?: string) =>
        cursor === 'next'
          ? { items: [row('beta', { status: 'error' })], next_cursor: 'third' }
          : { items: [row('alpha')], next_cursor: 'next' }
      );
      await wait(5_000);

      expect(inList('alpha.pdf')).toBeInTheDocument();
      expect(inList('beta.pdf')).toBeInTheDocument();
      expect(screen.queryByText('Parsing…')).not.toBeInTheDocument();
      await click(inList('beta.pdf')!);
      expect(screen.getByText('FAILED')).toBeInTheDocument();
      expect(mockDocs).not.toHaveBeenCalledWith('course-1', 'tok', 'third');

      mockDocs.mockResolvedValue(list(row('gamma')));
      await click(screen.getByText('Load more documents'));
      expect(mockDocs).toHaveBeenLastCalledWith('course-1', 'tok', 'third');
      expect(inList('beta.pdf')).toBeInTheDocument();
      expect(inList('gamma.pdf')).toBeInTheDocument();
    });

    it('a page that could not be opened stays closed after a refresh', async () => {
      await openTwoPages();
      mockDocs.mockRejectedValueOnce(new Error('down'));
      await click(screen.getByText('Load more documents'));
      mockDocs.mockImplementation(async (_course, _token, cursor?: string) =>
        cursor === 'next'
          ? { items: [row('beta')], next_cursor: 'third' }
          : cursor === 'third'
            ? list(row('gamma'))
            : { items: [row('alpha')], next_cursor: 'next' }
      );
      await wait(5_000);
      expect(inList('beta.pdf')).toBeInTheDocument();
      expect(inList('gamma.pdf')).not.toBeInTheDocument();
    });

    it('a refresh that fails halfway keeps both pages', async () => {
      await openTwoPages();
      mockDocs
        .mockResolvedValueOnce({ items: [row('alpha')], next_cursor: 'next' })
        .mockRejectedValueOnce(new Error('down'));
      await wait(5_000);
      expect(screen.getByRole('alert')).toHaveTextContent('Could not load the documents.');
      expect(inList('alpha.pdf')).toBeInTheDocument();
      expect(inList('beta.pdf')).toBeInTheDocument();
    });
  });

  it('shows each document once when a page is opened during a refresh', async () => {
    const first = { items: [active('alpha')], next_cursor: 'next' };
    let finishRefresh!: (page: unknown) => void;
    let finishMore!: (page: unknown) => void;
    mockDocs
      .mockResolvedValueOnce(first)
      .mockReturnValueOnce(new Promise((resolve) => (finishRefresh = resolve)))
      .mockReturnValueOnce(new Promise((resolve) => (finishMore = resolve)))
      .mockResolvedValue(list(row('beta')));
    await open();
    await wait(5_000);
    await click(screen.getByText('Load more documents'));
    await act(async () => finishRefresh(first));
    await act(async () => finishMore(list(row('beta'))));

    expect(inList('alpha.pdf')).toBeInTheDocument();
    expect(screen.getAllByText('beta.pdf', { selector: '.text-sm' })).toHaveLength(1);
  });

  it('is deleted after a confirmation, and the list is read again', async () => {
    confirm.mockReturnValueOnce(false);
    await open();
    await click(screen.getAllByTitle('Delete document')[1]);
    expect(deleteDocument).not.toHaveBeenCalled();

    mockDocs.mockResolvedValue(list(row('alpha')));
    await click(screen.getAllByTitle('Delete document')[1]);
    expect(deleteDocument).toHaveBeenCalledWith('beta', 'tok');
    expect(inList('beta.pdf')).not.toBeInTheDocument();
  });

  it('stays in the list when it cannot be deleted', async () => {
    (deleteDocument as jest.Mock).mockRejectedValue(new Error('down'));
    await open();
    await click(screen.getAllByTitle('Delete document')[0]);
    expect(showToast).toHaveBeenCalledWith(expect.any(String), 'err');
    expect(screen.getAllByTitle('Delete document')[0]).toBeEnabled();
  });

  it('opens in the viewer', async () => {
    await open();
    await click(screen.getAllByTitle('Open preview')[1]);
    expect(push).toHaveBeenLastCalledWith('/courses/course-1/documents/beta/preview');
    // Opening a row does not select it: the header still acts on the selected one.
    await click(screen.getByText('Open viewer'));
    expect(push).toHaveBeenLastCalledWith('/courses/course-1/documents/alpha/preview');
  });

  it('never shows the details of the document selected before', async () => {
    let finishAlpha!: (detail: unknown) => void;
    mockDetail.mockReturnValueOnce(new Promise((resolve) => (finishAlpha = resolve)));
    await open();
    await click(inList('beta.pdf')!);
    await act(async () => finishAlpha({ id: 'alpha', pageCount: 'pages of alpha' }));
    expect(screen.getByText('pages of beta')).toBeInTheDocument();
    expect(screen.queryByText('pages of alpha')).not.toBeInTheDocument();
  });
});

describe('processing', () => {
  it('refreshes every five seconds until nothing is being processed', async () => {
    mockDocs.mockResolvedValueOnce(list(active('alpha')));
    await open();
    expect(screen.getByText('Parsing…')).toBeInTheDocument();
    expect(screen.getByText('· 3 min elapsed')).toBeInTheDocument();

    mockDocs.mockResolvedValue(list(row('alpha')));
    await wait(5_000);
    expect(screen.queryByText('Parsing…')).not.toBeInTheDocument();
    await wait(60_000);
    expect(mockDocs).toHaveBeenCalledTimes(2);
  });

  it('refreshes the details when the document moves on', async () => {
    mockDetail.mockResolvedValueOnce({ id: 'alpha', status: 'processing', pageCount: null });
    mockDocs.mockResolvedValueOnce(list(active('alpha'))).mockResolvedValue(list(row('alpha')));
    await open();
    expect(screen.queryByText('pages of alpha')).not.toBeInTheDocument();
    await wait(5_000);
    expect(screen.getByText('pages of alpha')).toBeInTheDocument();
  });

  it('keeps the list on screen during a refresh', async () => {
    mockDocs.mockResolvedValueOnce(list(active('alpha'))).mockReturnValue(new Promise(() => {}));
    await open();
    await wait(5_000);
    expect(mockDocs).toHaveBeenCalledTimes(2);
    expect(inList('alpha.pdf')).toBeInTheDocument();
  });

  it('keeps the list and tries again after a failed refresh', async () => {
    mockDocs
      .mockResolvedValueOnce(list(active('alpha')))
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValue(list(row('alpha')));
    await open();
    await wait(5_000);
    expect(inList('alpha.pdf')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('Could not load the documents.');
    await wait(5_000);
    expect(mockDocs).toHaveBeenCalledTimes(3);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('pauses after fifteen minutes, and really resumes on request', async () => {
    mockDocs.mockResolvedValue(list(active('alpha')));
    await open();
    await wait(16 * 60_000);
    const calls = mockDocs.mock.calls.length;
    await wait(60_000);
    expect(mockDocs).toHaveBeenCalledTimes(calls);

    await click(screen.getByText('Check again'));
    await wait(60_000);
    expect(mockDocs.mock.calls.length).toBeGreaterThanOrEqual(calls + 12);
    expect(screen.queryByText('Check again')).not.toBeInTheDocument();
  });

  it('shows why a document failed', async () => {
    mockDocs.mockResolvedValue(
      list(row('alpha', { status: 'error', errorMessage: 'The file is encrypted' }))
    );
    await open();
    expect(screen.getByText('The file is encrypted')).toBeInTheDocument();
    expect(screen.getByText('FAILED')).toBeInTheDocument();
  });
});
