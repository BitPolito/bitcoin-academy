/**
 * Uploading, re-indexing, deleting and reviewing course material is open to the
 * course owner, instructors and admins on the backend (course_access.py), so the
 * workspace must not offer those actions to other students.
 */
import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';
import CourseWorkspacePage from '../../src/app/courses/[courseId]/page';

jest.mock('next/navigation', () => ({
  useParams: () => ({ courseId: 'course-1' }),
  useRouter: () => ({ push: jest.fn() }),
}));

jest.mock('next-auth/react', () => ({ useSession: jest.fn() }));

jest.mock('@/components/ui/Toast', () => ({ useToast: () => ({ showToast: jest.fn() }) }));

jest.mock('@/lib/services/courses', () => ({
  getCourse: jest.fn(),
  updateCourse: jest.fn(),
  deleteCourse: jest.fn(),
}));

jest.mock('@/lib/api/documents', () => ({
  getDocumentListRows: jest.fn(),
  deleteDocument: jest.fn(),
  reindexCourse: jest.fn(),
}));

import { useSession } from 'next-auth/react';
import { ApiError } from '@/lib/api';
import { getCourse } from '@/lib/services/courses';
import { getDocumentListRows } from '@/lib/api/documents';

const mockUseSession = useSession as jest.Mock;

function renderAs(role: string) {
  mockUseSession.mockReturnValue({
    data: { user: { accessToken: 'token-1', id: 'user-1', role } },
    status: 'authenticated',
  });
  return render(<CourseWorkspacePage />);
}

beforeEach(() => {
  jest.clearAllMocks();
  (getCourse as jest.Mock).mockResolvedValue({ id: 'course-1', title: 'Bitcoin Basics' });
  (getDocumentListRows as jest.Mock).mockResolvedValue([
    {
      id: 'doc-1',
      courseId: 'course-1',
      filename: 'whitepaper.pdf',
      fileType: 'pdf',
      size: 1024,
      status: 'ready',
      processingStage: 'done',
      isTerminal: true,
      errorMessage: null,
      documentType: 'lecture',
      createdAt: '2026-10-20T00:00:00Z',
      updatedAt: '2026-10-20T00:00:00Z',
    },
  ]);
});

function expectManagementControls() {
  expect(screen.getByText(/upload · drop or click/i)).toBeInTheDocument();
  expect(screen.getByText(/reindex all/i)).toBeInTheDocument();
  expect(screen.getByTitle('Delete document')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Review' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Students' })).toBeInTheDocument();
}

it.each([null, 'user-2'])('hides the controls from a student when the owner is %s', async (owner_id) => {
  (getCourse as jest.Mock).mockResolvedValue({ id: 'course-1', title: 'Bitcoin Basics', owner_id });
  renderAs('student');

  expect((await screen.findAllByText('whitepaper.pdf')).length).toBeGreaterThan(0);
  expect(screen.getByTitle('Open preview')).toBeInTheDocument();
  expect(screen.queryByText(/upload · drop or click/i)).not.toBeInTheDocument();
  expect(screen.queryByText(/reindex all/i)).not.toBeInTheDocument();
  expect(screen.queryByTitle('Delete document')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Review' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Students' })).not.toBeInTheDocument();
});

it('offers every control to the student who owns the course', async () => {
  (getCourse as jest.Mock).mockResolvedValue({
    id: 'course-1',
    title: 'Bitcoin Basics',
    owner_id: 'user-1',
  });
  renderAs('student');

  expect((await screen.findAllByText('whitepaper.pdf')).length).toBeGreaterThan(0);
  expectManagementControls();
});

it.each(['instructor', 'admin'])('offers every control to %s', async (role) => {
  renderAs(role);

  expect((await screen.findAllByText('whitepaper.pdf')).length).toBeGreaterThan(0);
  expectManagementControls();
});

it('tells a student who is not enrolled how to get in', async () => {
  (getCourse as jest.Mock).mockRejectedValue(new ApiError(404, 'Course not found'));
  renderAs('student');
  expect(await screen.findByText(/you are not enrolled in it/)).toBeInTheDocument();
});

it.each([['student', 0], ['instructor', 1]])('offers %s the retry of a failed document: %i', async (role, count) => {
  (getDocumentListRows as jest.Mock).mockResolvedValue([
    { id: 'doc-1', filename: 'scan.pdf', size: 1024, status: 'error', errorMessage: 'No text found' },
  ]);
  renderAs(role);
  expect(await screen.findByText('No text found')).toBeInTheDocument();
  expect(screen.queryAllByText('Retry processing')).toHaveLength(count);
});
