/** The review page on a phone shows the outline or the lesson, never both. */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

import CourseReviewPage from '@/app/courses/[courseId]/review/page';
import * as courseBuilder from '@/lib/services/courseBuilder';
import { getCourse } from '@/lib/services/courses';

jest.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { accessToken: 'token', role: 'instructor' } } }),
}));
jest.mock('next/navigation', () => ({
  useParams: () => ({ courseId: 'course-1' }),
  useRouter: () => ({ push: jest.fn() }),
}));
jest.mock('@/components/ui/Toast', () => ({ useToast: () => ({ showToast: jest.fn() }) }));
jest.mock('@/lib/services/courses', () => ({ getCourse: jest.fn() }));
jest.mock('@/lib/services/courseBuilder');

const api = jest.mocked(courseBuilder);

beforeEach(() => {
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    value: () => ({
      matches: true,
      addEventListener: jest.fn(),
      removeEventListener: jest.fn(),
    }),
  });
  (getCourse as jest.Mock).mockResolvedValue({ id: 'course-1', title: 'Course' });
  const lesson = { id: 'l1', title: 'Mining', status: 'draft', sources: [], source_refs: [] };
  api.getOutline.mockResolvedValue({
    course_id: 'course-1',
    chapters: [{ id: 'c1', title: 'Basics', status: 'draft', lessons: [lesson, { ...lesson, id: 'l2', title: 'Wallets' }] }],
  } as never);
  api.getLessonContent.mockResolvedValue({
    ...lesson,
    content: 'Text',
    review_issues: [],
  } as never);
});

it('opens the lesson that is tapped, and keeps its unsaved text behind the outline', async () => {
  render(<CourseReviewPage />);

  fireEvent.click(await screen.findByRole('button', { name: 'Mining' }));
  fireEvent.change(await screen.findByDisplayValue('Text'), { target: { value: 'My text' } });

  fireEvent.click(screen.getByRole('button', { name: 'Outline' }));
  expect(screen.queryByDisplayValue('My text')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Mining' })).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: 'Mining' }));
  await waitFor(() => expect(screen.getByDisplayValue('My text')).toBeInTheDocument());
  expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled();
});

it('allows no second change of the outline while the first is on its way', async () => {
  api.editOutline.mockReturnValue(new Promise(() => {}));
  render(<CourseReviewPage />);
  fireEvent.click((await screen.findAllByTitle('Move lesson down'))[0]);

  fireEvent.click(screen.getByRole('button', { name: 'Lesson' }));
  fireEvent.click(screen.getByRole('button', { name: 'Outline' }));

  expect(screen.getAllByTitle('Move lesson down')[0]).toBeDisabled();
});
