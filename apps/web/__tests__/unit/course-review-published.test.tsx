import '@testing-library/jest-dom';
import type { ReactNode } from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

jest.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { accessToken: 'token', role: 'instructor' } } }),
}));
jest.mock('next/navigation', () => ({
  useParams: () => ({ courseId: 'course-1' }),
  useRouter: () => ({ push: jest.fn() }),
}));
jest.mock('@/components/study/SplitPane', () => ({
  SplitPane: ({ left, right }: { left: ReactNode; right: ReactNode }) => (
    <div>{left}{right}</div>
  ),
}));
const showToast = jest.fn();
jest.mock('@/components/ui/Toast', () => ({ useToast: () => ({ showToast }) }));
jest.mock('@/lib/services/courses', () => ({ getCourse: jest.fn() }));
jest.mock('@/lib/services/chapterTests', () => ({ generateChapterTest: jest.fn() }));
jest.mock('@/lib/services/courseBuilder');

import CourseReviewPage from '@/app/courses/[courseId]/review/page';
import { ApiError } from '@/lib/api';
import { getCourse } from '@/lib/services/courses';
import * as courseBuilder from '@/lib/services/courseBuilder';

const api = courseBuilder as jest.Mocked<typeof courseBuilder>;
let confirm: jest.SpyInstance;

const chapter = (id: string, status: string) => ({
  id,
  title: `Chapter ${id}`,
  status,
  is_human_modified: true,
  lessons: [{ id: `lesson-${id}`, title: `Lesson ${id}`, status, source_refs: [], sources: [] }],
});

async function review(...chapters: ReturnType<typeof chapter>[]) {
  api.getOutline.mockResolvedValue({
    course_id: 'course-1',
    chapters,
  } as unknown as courseBuilder.OutlineResponse);
  render(<CourseReviewPage />);
  await screen.findByText('Chapter P');
}

beforeEach(() => {
  jest.clearAllMocks();
  confirm = jest.spyOn(window, 'confirm').mockReturnValue(false);
  (getCourse as jest.Mock).mockResolvedValue({ id: 'course-1', title: 'Course' });
  api.getLessonContent.mockImplementation(
    async (id) =>
      ({ id, title: id, content: 'Text', status: 'published', source_refs: [], review_issues: [] }) as never
  );
});

afterEach(() => confirm.mockRestore());

it('offers to generate content only while there are drafts', async () => {
  await review(chapter('P', 'published'));
  expect(screen.getByRole('button', { name: 'Generate content' })).toBeDisabled();
});

it('warns that students can lose a published lesson before regenerating it', async () => {
  await review(chapter('P', 'published'), chapter('D', 'draft'));

  fireEvent.click(screen.getByRole('button', { name: 'Lesson P' }));
  fireEvent.click(await screen.findByRole('button', { name: '↺ Regenerate' }));
  expect(confirm).toHaveBeenLastCalledWith(expect.stringContaining('Students cannot read'));
  expect(api.generateContent).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole('button', { name: 'Lesson D' }));
  fireEvent.click(await screen.findByRole('button', { name: '↺ Regenerate' }));
  await waitFor(() => expect(api.generateContent).toHaveBeenCalled());
  expect(confirm).toHaveBeenCalledTimes(1);
});

it('says that deleting a published chapter or lesson deletes the progress of students', async () => {
  await review(chapter('P', 'published'), chapter('D', 'draft'));
  for (const title of ['Delete chapter', 'Delete lesson']) {
    const [published, draft] = screen.getAllByTitle(title);
    fireEvent.click(published);
    expect(confirm).toHaveBeenLastCalledWith(expect.stringContaining('lose their progress'));
    fireEvent.click(draft);
    expect(confirm).toHaveBeenLastCalledWith(expect.not.stringContaining('lose their progress'));
  }
});

it('says that merging a published chapter deletes its test and the results on it', async () => {
  await review(chapter('P', 'published'), chapter('Q', 'published'));
  fireEvent.click(screen.getAllByTitle('Merge into previous chapter')[1]);
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('results of students'));
});

it('generates the outline without asking when only published chapters were edited', async () => {
  api.generateOutline.mockResolvedValue({ run_id: 'run-1' } as never);
  await review(chapter('P', 'published'));
  fireEvent.click(screen.getByRole('button', { name: '↺ Regenerate outline' }));
  await waitFor(() =>
    expect(api.generateOutline).toHaveBeenCalledWith('course-1', 'token', false)
  );
  expect(confirm).not.toHaveBeenCalled();
});

it('shows why the API refuses an edit', async () => {
  confirm.mockReturnValue(true);
  api.editOutline.mockRejectedValue(new ApiError(422, 'Publish the draft one first.'));
  await review(chapter('P', 'published'), chapter('D', 'draft'));
  fireEvent.click(screen.getAllByTitle('Merge into previous chapter')[1]);
  await waitFor(() =>
    expect(showToast).toHaveBeenCalledWith('Publish the draft one first.', 'err')
  );
});
