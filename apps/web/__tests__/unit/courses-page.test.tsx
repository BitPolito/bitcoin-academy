/** The course list: first load, paging, creation and what each failure leaves on screen. */
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useSession } from 'next-auth/react';

import CoursesPage from '@/app/courses/page';
import { getDocumentListRows } from '@/lib/api/documents';
import { createCourse, getCoursesPage } from '@/lib/services/courses';
import { enrolInCourse } from '@/lib/services/enrolment';

const push = jest.fn();
const router = { push };
const showToast = jest.fn();
jest.mock('next/navigation', () => ({ useRouter: () => router }));
jest.mock('next-auth/react', () => ({ useSession: jest.fn() }));
jest.mock('@/components/ui/Toast', () => ({ useToast: () => ({ showToast }) }));
jest.mock('@/lib/api/documents', () => ({ getDocumentListRows: jest.fn() }));
jest.mock('@/lib/services/enrolment', () => ({ enrolInCourse: jest.fn() }));
jest.mock('@/lib/services/courses', () => ({
  COURSES_PAGE_SIZE: 20,
  getCoursesPage: jest.fn(),
  createCourse: jest.fn(),
}));

const mockSession = useSession as jest.Mock;
const mockCourses = getCoursesPage as jest.Mock;
const mockDocs = getDocumentListRows as jest.Mock;

const signedIn = () => ({
  data: { user: { accessToken: 'tok', role: 'student' } },
  status: 'authenticated',
});
const page = (ids: number[], next_cursor: string | null = null) => ({
  items: ids.map((id) => ({ id, title: `Course ${id}` })),
  next_cursor,
});
const heading = (name: string) => screen.findByRole('heading', { name });
// The totals come before the cards, which repeat some of the labels.
const stat = (label: string) =>
  screen.getAllByText(label, { selector: 'div' })[0].previousElementSibling?.textContent;

beforeEach(() => {
  jest.clearAllMocks();
  mockSession.mockReturnValue(signedIn());
  mockCourses.mockReset().mockResolvedValue(page([1, 2]));
  mockDocs.mockReset().mockResolvedValue([]);
});

it('waits for the session, and sends a signed-out visitor to the login page', () => {
  mockSession.mockReturnValue({ data: null, status: 'loading' });
  const { rerender } = render(<CoursesPage />);
  expect(screen.queryByRole('heading')).not.toBeInTheDocument();

  mockSession.mockReturnValue({ data: null, status: 'unauthenticated' });
  rerender(<CoursesPage />);
  expect(push).toHaveBeenCalledWith('/login');
  expect(mockCourses).not.toHaveBeenCalled();
});

it('lists the courses with the totals of their documents', async () => {
  mockDocs.mockImplementation(async (id: string) =>
    id === '1'
      ? [{ status: 'ready' }, { status: 'uploading' }, { status: 'processing' }]
      : [{ status: 'error' }]
  );
  render(<CoursesPage />);

  expect((await heading('Course 1')).closest('a')).toHaveAttribute('href', '/courses/1');
  await screen.findByText('2 processing');
  expect(screen.getByText('1 failed')).toBeInTheDocument();
  expect(mockCourses).toHaveBeenCalledWith(undefined, 20, 'tok');
  expect(['courses', 'documents', 'indexed', 'processing'].map(stat)).toEqual(['2', '4', '1', '2']);
});

it('still lists a course whose documents cannot be read', async () => {
  mockDocs.mockImplementation(async (id: string) => {
    if (id === '1') throw new Error('down');
    return [{ status: 'ready' }];
  });
  render(<CoursesPage />);
  expect(await heading('Course 1')).toBeInTheDocument();
  await waitFor(() => expect(stat('documents')).toBe('1'));
});

it('shows why the list could not be loaded', async () => {
  mockCourses.mockRejectedValue(new Error('Service unavailable'));
  render(<CoursesPage />);
  expect(await screen.findByText('Service unavailable')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  expect(screen.queryByText(/first course/)).not.toBeInTheDocument();
});

describe('more courses than one page', () => {
  beforeEach(() => mockCourses.mockResolvedValueOnce(page([1], 'next')));

  it('appends the next page until there is none', async () => {
    mockCourses.mockResolvedValueOnce(page([2]));
    mockDocs.mockResolvedValue([{ status: 'ready' }]);
    render(<CoursesPage />);
    fireEvent.click(await screen.findByText('Load more courses'));

    expect(await heading('Course 2')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Course 1' })).toBeInTheDocument();
    expect(mockCourses).toHaveBeenLastCalledWith('next', 20, 'tok');
    expect(stat('indexed')).toBe('2');
    expect(screen.queryByText('Load more courses')).not.toBeInTheDocument();
  });

  it('keeps the loaded courses when the next page fails', async () => {
    mockCourses.mockRejectedValueOnce(new Error('down'));
    render(<CoursesPage />);
    fireEvent.click(await screen.findByText('Load more courses'));

    await waitFor(() => expect(showToast).toHaveBeenCalledWith(expect.any(String), 'err'));
    expect(screen.getByRole('heading', { name: 'Course 1' })).toBeInTheDocument();
    expect(screen.getByText('Load more courses')).toBeEnabled();
  });

  it('keeps the loaded pages when the browser checks the session again', async () => {
    mockCourses.mockResolvedValueOnce(page([2]));
    const { rerender } = render(<CoursesPage />);
    fireEvent.click(await screen.findByText('Load more courses'));
    await heading('Course 2');

    // NextAuth returns a new object with the same token when the window gets focus.
    mockSession.mockReturnValue(signedIn());
    rerender(<CoursesPage />);
    expect(mockCourses).toHaveBeenCalledTimes(2);
  });
});

describe('creating a course', () => {
  const title = () => screen.getByRole('textbox', { name: /course title/i });

  it('starts from the empty list and opens the new course', async () => {
    mockCourses.mockResolvedValue(page([]));
    (createCourse as jest.Mock).mockResolvedValue({ id: 9, title: 'Mining' });
    render(<CoursesPage />);

    fireEvent.click(await screen.findByRole('button', { name: /create your first course/i }));
    fireEvent.change(title(), { target: { value: 'Mining' } });
    fireEvent.click(screen.getByText('Create workspace →'));

    await waitFor(() => expect(push).toHaveBeenCalledWith('/courses/9'));
    expect(createCourse).toHaveBeenCalledWith('Mining', undefined, 'tok');
  });

  it('stays on the page and explains a refusal', async () => {
    (createCourse as jest.Mock).mockRejectedValue(new Error('Title already used'));
    render(<CoursesPage />);
    fireEvent.click(await screen.findByText('Create new course'));
    fireEvent.change(title(), { target: { value: 'Mining' } });
    fireEvent.click(screen.getByText('Create workspace →'));

    expect(await screen.findByText('Title already used')).toBeInTheDocument();
    expect(push).not.toHaveBeenCalled();
  });

  it('opens with the keyboard shortcut and closes with Escape', async () => {
    render(<CoursesPage />);
    await heading('Course 1');
    fireEvent.keyDown(window, { key: 'n', ctrlKey: true });
    expect(title()).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByText('Create a course workspace')).not.toBeInTheDocument();
  });
});

describe('an open course the user has not joined', () => {
  beforeEach(() => {
    mockCourses.mockResolvedValue({
      items: [{ id: 1, title: 'Mine', can_read: true }, { id: 2, title: 'Open one', can_read: false }],
      next_cursor: null,
    });
  });

  it('has a button to enrol instead of a link, and its documents are not requested', async () => {
    (enrolInCourse as jest.Mock).mockResolvedValue({ id: 2 });
    render(<CoursesPage />);

    expect((await heading('Mine')).closest('a')).toHaveAttribute('href', '/courses/1');
    expect((await heading('Open one')).closest('a')).toBeNull();
    expect(mockDocs.mock.calls.map(([id]) => id)).toEqual(['1']);

    fireEvent.click(screen.getByRole('button', { name: 'Enrol in Open one' }));
    await waitFor(() => expect(push).toHaveBeenCalledWith('/courses/2'));
    expect(enrolInCourse).toHaveBeenCalledWith('2', 'tok');
  });

  it('says so when enrolling fails, and can be tried again', async () => {
    (enrolInCourse as jest.Mock).mockRejectedValue(new Error('gone'));
    render(<CoursesPage />);
    const button = await screen.findByRole('button', { name: 'Enrol in Open one' });
    fireEvent.click(button);
    await waitFor(() =>
      expect(showToast).toHaveBeenCalledWith(expect.stringContaining('Could not enrol'), 'err')
    );
    expect(button).toBeEnabled();
    expect(push).not.toHaveBeenCalled();
  });
});
