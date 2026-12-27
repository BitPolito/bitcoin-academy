/** The API sends the documents in pages, but the numbers and the filters are about the course. */
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';
import CourseWorkspacePage from '../../src/app/courses/[courseId]/page';

jest.mock('next/navigation', () => ({
  useParams: () => ({ courseId: 'course-1' }),
  useRouter: () => ({ push: jest.fn() }),
}));
jest.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { accessToken: 'tok', role: 'student' } } }),
}));
jest.mock('@/components/ui/Toast', () => ({ useToast: () => ({ showToast: jest.fn() }) }));
jest.mock('@/components/documents/DocumentProcessingPanel', () => ({
  DocumentProcessingPanel: () => null,
}));
jest.mock('@/lib/services/courses', () => ({
  getCourse: jest.fn(async () => ({ id: 'course-1', title: 'Bitcoin Basics' })),
}));

/** A course with 130 documents: the last one failed, the one before is being processed. */
const documents = Array.from({ length: 130 }, (_, i) => ({
  id: `doc-${i}`,
  filename: `file-${i}.pdf`,
  size: 1024,
  status: i === 129 ? 'error' : i === 128 ? 'processing' : 'ready',
  processing_stage: 'done',
  document_type: 'lecture',
}));

beforeEach(() => {
  global.fetch = jest.fn(async (url: string) => {
    const query = new URL(url).searchParams;
    const start = Number(query.get('cursor') ?? 0);
    const end = start + Number(query.get('limit'));
    return {
      ok: true,
      status: 200,
      json: async () => ({
        items: documents.slice(start, end),
        next_cursor: end < documents.length ? String(end) : null,
      }),
    };
  }) as unknown as typeof fetch;
});

it('counts and filters every document of the course', async () => {
  render(<CourseWorkspacePage />);
  expect(await screen.findByText(/^\d+ shown$/)).toHaveTextContent('130 shown');
  for (const [name, count] of Object.entries({ documents: 130, indexed: 128, processing: 1, failed: 1 }))
    expect(screen.getAllByText(name)[0].previousSibling).toHaveTextContent(
      new RegExp(`^${count}$`)
    );

  fireEvent.click(screen.getByRole('button', { name: 'Failed' }));
  expect(screen.getByText('file-129.pdf')).toBeInTheDocument();
  expect(screen.getByText('1 shown')).toBeInTheDocument();
});
