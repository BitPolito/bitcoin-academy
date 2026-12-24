/** Document preview: PDF or extracted chunks, opened at the cited page or slide. */
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useSession } from 'next-auth/react';

import DocumentPreviewPage from '@/app/courses/[courseId]/documents/[documentId]/preview/page';
import { getDocumentPreviewView } from '@/lib/api/documents';

const push = jest.fn();
const replace = jest.fn();
let query = '';
jest.mock('next/navigation', () => ({
  useParams: () => ({ courseId: 'c1', documentId: 'd1' }),
  useRouter: () => ({ push, replace }),
  useSearchParams: () => new URLSearchParams(query),
}));
jest.mock('next-auth/react', () => ({ useSession: jest.fn() }));
jest.mock('@/lib/api/documents', () => ({ getDocumentPreviewView: jest.fn() }));
// The PDF viewer has its own tests; here only the page it is asked for matters.
jest.mock('@/components/documents/PdfPreview', () => ({
  PdfPreview: ({ documentId, page }: { documentId: string; page: number }) => (
    <div>{`PDF ${documentId} page ${page}`}</div>
  ),
}));

const mockPreview = getDocumentPreviewView as jest.Mock;
const chunk = (n: number, section: string | null) => ({ text: `Text ${n}`, label: null, section });
const preview = (over = {}) => ({
  id: 'd1',
  filename: 'notes.md',
  extractedTextPreview: null,
  pageCount: null,
  chunkCount: 3,
  sections: null,
  sampleChunks: [chunk(1, 'Keys'), chunk(2, 'Keys'), chunk(3, 'Blocks & fees')],
  firstPassage: 0,
  passageCount: null,
  outline: [
    { title: 'Keys', position: 0 },
    { title: 'Blocks & fees', position: 2 },
  ],
  ...over,
});
const position = () => screen.getByText(/^\d+ \/ \d+$/).textContent;

beforeEach(() => {
  jest.clearAllMocks();
  query = '';
  window.HTMLElement.prototype.scrollIntoView = jest.fn();
  (useSession as jest.Mock).mockReturnValue({ data: { user: { accessToken: 'tok' } } });
  mockPreview.mockReset().mockResolvedValue(preview());
});

describe('text documents', () => {
  it('moves through the chunks and stops at both ends', async () => {
    render(<DocumentPreviewPage />);
    const previous = await screen.findByLabelText('Previous chunk');
    const next = screen.getByLabelText('Next chunk');
    expect(position()).toBe('1 / 3');
    expect(previous).toBeDisabled();

    fireEvent.click(next);
    fireEvent.click(next);
    expect(position()).toBe('3 / 3');
    expect(next).toBeDisabled();
    fireEvent.click(previous);
    expect(position()).toBe('2 / 3');
  });

  it('jumps to a section and studies it', async () => {
    render(<DocumentPreviewPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Blocks & fees' }));
    expect(position()).toBe('3 / 3');

    const explain = new URL(
      screen.getByRole('link', { name: /explain/ }).getAttribute('href')!,
      'http://x'
    );
    expect(explain.pathname).toBe('/courses/c1/study');
    expect(explain.searchParams.get('q')).toBe('Explain: Blocks & fees');
    expect(explain.searchParams.get('action')).toBe('explain');
    expect(screen.getByRole('link', { name: /quiz/ })).toHaveAttribute(
      'href',
      expect.stringContaining('action=quiz')
    );
  });

  it('opens a chunk from the chunk list', async () => {
    render(<DocumentPreviewPage />);
    fireEvent.click(await screen.findByRole('button', { name: /Chunk 2/ }));
    expect(position()).toBe('2 / 3');
  });

  it('has no PDF view', async () => {
    render(<DocumentPreviewPage />);
    expect(await screen.findByText('notes.md')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'PDF' })).not.toBeInTheDocument();
  });

  it.each([
    ['The raw text', 'The raw text'],
    [null, 'No content available yet.'],
  ])('without chunks, shows the extracted text %j', async (extractedTextPreview, shown) => {
    mockPreview.mockResolvedValue(preview({ sampleChunks: null, extractedTextPreview }));
    render(<DocumentPreviewPage />);
    expect(await screen.findByText(shown)).toBeInTheDocument();
    expect(screen.queryByLabelText('Next chunk')).not.toBeInTheDocument();
  });
});

describe('a citation', () => {
  const cited = (text: string, cited_text: string) => ({
    ...chunk(0, null),
    text,
    cited_text,
    cited_at: text.lastIndexOf(cited_text),
  });

  it('opens with the cited words marked and in view', async () => {
    query = 'page=1&chunk=d1_p0061_c0002';
    mockPreview.mockResolvedValue(
      preview({
        sampleChunks: [chunk(1, 'Keys'), cited('The cited words. Before. The cited words. After.', 'The cited words.')],
        firstPassage: 60,
        passageCount: 62,
      })
    );
    render(<DocumentPreviewPage />);
    const mark = await screen.findByLabelText('Cited passage');
    expect(mark).toHaveTextContent('The cited words.');
    expect(mark.parentElement).toHaveTextContent('The cited words. Before. The cited words. After.');
    expect(mark.previousSibling).toHaveTextContent('The cited words. Before.');
    expect(position()).toBe('62 / 62');
    const scrolled = (window.HTMLElement.prototype.scrollIntoView as jest.Mock).mock.contexts;
    expect(scrolled.at(-1)).toBe(mark);
    expect(mockPreview).toHaveBeenCalledWith('d1', 'tok', {
      page: 1,
      chunk: 'd1_p0061_c0002',
      position: 0,
    });
  });

  it('moves to a second citation of the same document', async () => {
    query = 'chunk=a';
    mockPreview.mockImplementation((_id, _token, { chunk: id }) =>
      Promise.resolve(preview({ sampleChunks: [cited('First part. Second part.', id === 'a' ? 'First part.' : 'Second part.')] }))
    );
    const { rerender } = render(<DocumentPreviewPage />);
    expect(await screen.findByLabelText('Cited passage')).toHaveTextContent('First part.');
    query = 'chunk=b';
    rerender(<DocumentPreviewPage />);
    await waitFor(() =>
      expect(screen.getByLabelText('Cited passage')).toHaveTextContent('Second part.')
    );
  });

  it('keeps the PDF view for a citation with a page', async () => {
    query = 'page=5&chunk=d1_p0001_c0000';
    mockPreview.mockResolvedValue(
      preview({ filename: 'Book.pdf', sampleChunks: [cited('Mining rewards', 'Mining')] })
    );
    render(<DocumentPreviewPage />);
    expect(await screen.findByText('PDF d1 page 5')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Chunks' }));
    expect(screen.getByLabelText('Cited passage')).toHaveTextContent('Mining');
  });

  it('opens the text of a PDF when the link names a passage and no page', async () => {
    query = 'chunk=d1_p0001';
    mockPreview.mockResolvedValue(
      preview({ filename: 'Book.pdf', sampleChunks: [cited('Mining rewards', 'Mining rewards')] })
    );
    render(<DocumentPreviewPage />);
    expect(await screen.findByLabelText('Cited passage')).toHaveTextContent('Mining rewards');
  });

  it('opens the start of the document when the passage no longer exists', async () => {
    query = 'chunk=gone';
    render(<DocumentPreviewPage />);
    expect((await screen.findAllByText('Text 1')).length).toBeGreaterThan(0);
    expect(position()).toBe('1 / 3');
    expect(screen.queryByLabelText('Cited passage')).not.toBeInTheDocument();
  });
});

describe('a long document', () => {
  const group = (first: number) =>
    preview({
      sampleChunks: [chunk(first + 1, null), chunk(first + 2, null)],
      firstPassage: first,
      passageCount: 5,
      outline: [
        { title: 'Keys', position: 0 },
        { title: 'Fees', position: 4 },
      ],
    });
  const target = () => replace.mock.lastCall?.[0];

  it('reads on past the passages that were sent', async () => {
    query = 'position=2';
    mockPreview.mockResolvedValue(group(2));
    render(<DocumentPreviewPage />);
    expect(await screen.findByText('3 / 5')).toBeInTheDocument();
    expect(screen.getByText('5 chunks')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Next text →' }));
    expect(target()).toBe('/courses/c1/documents/d1/preview?position=4');
    fireEvent.click(screen.getByRole('button', { name: '← Previous text' }));
    expect(target()).toBe('/courses/c1/documents/d1/preview?position=1');
    fireEvent.click(screen.getByRole('button', { name: 'Fees' }));
    expect(target()).toBe('/courses/c1/documents/d1/preview?position=4');
    fireEvent.click(screen.getByLabelText('Previous chunk'));
    expect(target()).toBe('/courses/c1/documents/d1/preview?position=1');
  });

  it('goes on from the last passage of a group to the next group', async () => {
    query = 'position=3';
    mockPreview.mockResolvedValue(group(2));
    render(<DocumentPreviewPage />);
    expect(await screen.findByText('4 / 5')).toBeInTheDocument();
    expect(screen.getByLabelText('Next chunk')).toBeEnabled();
    fireEvent.click(screen.getByLabelText('Next chunk'));
    expect(target()).toBe('/courses/c1/documents/d1/preview?position=4');
  });

  it.each([
    ['position=99', 99, '4 / 5'],
    ['position=-3', 0, '3 / 5'],
    ['position=99999999999', 2147483647, '4 / 5'],
    ['position=abc', 0, '3 / 5'],
  ])('accepts %s', async (value, sent, shown) => {
    query = value;
    mockPreview.mockResolvedValue(group(2));
    render(<DocumentPreviewPage />);
    expect(await screen.findByText(shown)).toBeInTheDocument();
    expect(mockPreview).toHaveBeenCalledWith('d1', 'tok', { position: sent });
  });

  it('keeps the text of a PDF open when a position is reloaded', async () => {
    query = 'position=0';
    mockPreview.mockResolvedValue({ ...group(0), filename: 'Book.pdf' });
    render(<DocumentPreviewPage />);
    expect(await screen.findByText('1 / 5')).toBeInTheDocument();
    expect(screen.queryByText('PDF d1 page 1')).not.toBeInTheDocument();
  });

  it('shows the last place asked for when an earlier answer comes later', async () => {
    const answers: Record<number, (value: unknown) => void> = {};
    mockPreview.mockImplementation(
      (_id, _token, place) => new Promise((resolve) => (answers[place.position] = resolve))
    );
    query = 'position=0';
    const { rerender } = render(<DocumentPreviewPage />);
    query = 'position=2';
    rerender(<DocumentPreviewPage />);
    await act(async () => answers[2](group(2)));
    await act(async () => answers[0](group(0)));
    expect(position()).toBe('3 / 5');
  });

  it('asks again when the session was renewed while the old one was refused', async () => {
    let refuse: (error: Error) => void = () => {};
    mockPreview.mockImplementationOnce(() => new Promise((_, reject) => (refuse = reject)));
    const { rerender } = render(<DocumentPreviewPage />);
    (useSession as jest.Mock).mockReturnValue({ data: { user: { accessToken: 'new' } } });
    rerender(<DocumentPreviewPage />);
    expect(mockPreview).toHaveBeenCalledTimes(1);
    await act(async () => refuse(new Error('Session expired')));
    expect(await screen.findByText('notes.md')).toBeInTheDocument();
    expect(mockPreview).toHaveBeenCalledTimes(2);
    expect(mockPreview.mock.calls[1][1]).toBe('new');
  });

  it('keeps the place in the text when the session is renewed', async () => {
    const { rerender } = render(<DocumentPreviewPage />);
    fireEvent.click(await screen.findByLabelText('Next chunk'));
    (useSession as jest.Mock).mockReturnValue({ data: { user: { accessToken: 'new' } } });
    rerender(<DocumentPreviewPage />);
    await waitFor(() => expect(position()).toBe('2 / 3'));
    expect(mockPreview).toHaveBeenCalledTimes(1);
  });
});

describe('PDF documents', () => {
  beforeEach(() => mockPreview.mockResolvedValue(preview({ filename: 'Book.PDF', pageCount: 9 })));

  it('opens the original at the cited page and can switch to the chunks', async () => {
    query = 'page=5';
    render(<DocumentPreviewPage />);
    expect(await screen.findByText('PDF d1 page 5')).toBeInTheDocument();
    expect(screen.getByText('9 pages · 3 chunks')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Chunks' }));
    expect(screen.queryByText('PDF d1 page 5')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Next chunk')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'PDF' }));
    expect(screen.getByText('PDF d1 page 5')).toBeInTheDocument();
  });

  it('highlights a chunk of the cited page', async () => {
    query = 'page=40';
    mockPreview.mockResolvedValue(
      preview({
        filename: 'Book.pdf',
        sampleChunks: [
          { text: 'Mining rewards', label: 'p. 40', section: null },
          { text: 'Halving', label: 'p. 40', section: null },
        ],
      })
    );
    render(<DocumentPreviewPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Chunks' }));
    expect(mockPreview).toHaveBeenCalledWith('d1', 'tok', { page: 40, position: 0 });
    expect(position()).toBe('1 / 2');
  });

  it('says when the cited page has no text', async () => {
    query = 'page=40';
    mockPreview.mockResolvedValue(preview({ filename: 'Book.pdf', sampleChunks: [] }));
    render(<DocumentPreviewPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Chunks' }));
    expect(screen.getByText('No extracted text for page 40.')).toBeInTheDocument();
  });

  it.each(['page=0', 'page=-2', 'page=1.5', 'page=abc', 'page=99999999999', ''])(
    'opens the first page for %j',
    async (value) => {
      query = value;
      render(<DocumentPreviewPage />);
      expect(await screen.findByText('PDF d1 page 1')).toBeInTheDocument();
      expect(mockPreview).toHaveBeenCalledWith('d1', 'tok', { page: undefined, position: 0 });
    }
  );
});

it.each(['slide=7', 'page=7'])('asks the server for the cited slide (%s)', async (value) => {
  query = value;
  mockPreview.mockResolvedValue(
    preview({
      filename: 'deck.pptx',
      sampleChunks: [
        { text: 'Lightning', label: 'Slide 7', section: null },
        { text: 'Channels', label: 'Slide 7', section: null },
      ],
    })
  );
  render(<DocumentPreviewPage />);
  expect((await screen.findAllByText('Slide 7')).length).toBeGreaterThan(0);
  expect(mockPreview).toHaveBeenCalledWith('d1', 'tok', { page: 7, position: 0 });
  await waitFor(() => expect(position()).toBe('1 / 2'));
});

it('explains a failure, and can try again or go back', async () => {
  mockPreview.mockRejectedValueOnce(new Error('Document not found'));
  render(<DocumentPreviewPage />);
  expect(await screen.findByText('Document not found')).toBeInTheDocument();
  fireEvent.click(screen.getByText('← Back'));
  expect(push).toHaveBeenCalledWith('/courses/c1');

  fireEvent.click(screen.getByText('Retry'));
  expect(await screen.findByText('notes.md')).toBeInTheDocument();
});

it('waits for the session before asking for a protected document', async () => {
  (useSession as jest.Mock).mockReturnValue({ data: null });
  const { rerender } = render(<DocumentPreviewPage />);
  expect(mockPreview).not.toHaveBeenCalled();
  (useSession as jest.Mock).mockReturnValue({ data: { user: { accessToken: 'tok' } } });
  rerender(<DocumentPreviewPage />);
  await waitFor(() => expect(mockPreview).toHaveBeenCalledTimes(1));
  expect(await screen.findByText('notes.md')).toBeInTheDocument();
});
