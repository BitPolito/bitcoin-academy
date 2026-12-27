/** The page of a course link: it names the course and enrols only after a confirmation. */
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useSession } from 'next-auth/react';

import JoinCoursePage from '@/app/join/[code]/page';
import { ApiError } from '@/lib/api';
import { getInvitation, joinWithLink } from '@/lib/services/enrolment';

const push = jest.fn();
jest.mock('next/navigation', () => ({
  useParams: () => ({ code: 'abc' }),
  useRouter: () => ({ push }),
}));
jest.mock('next-auth/react', () => ({ useSession: jest.fn() }));
jest.mock('@/components/ui/TopBar', () => ({ TopBar: () => null }));
jest.mock('@/lib/services/enrolment', () => ({
  getInvitation: jest.fn(),
  joinWithLink: jest.fn(),
}));

const mockInvitation = getInvitation as jest.Mock;
const mockJoin = joinWithLink as jest.Mock;
const invitation = { course_id: 'c1', title: 'Mining', description: null, can_read: false };

beforeEach(() => {
  jest.clearAllMocks();
  (useSession as jest.Mock).mockReturnValue({ data: { user: { accessToken: 'tok' } } });
  mockInvitation.mockResolvedValue(invitation);
  mockJoin.mockResolvedValue({ id: 'c1' });
});

it('names the course and enrols only when the student confirms', async () => {
  render(<JoinCoursePage />);
  expect(await screen.findByRole('heading', { name: 'Mining' })).toBeInTheDocument();
  expect(screen.getByText(/will see your name and email/)).toBeInTheDocument();
  expect(mockInvitation).toHaveBeenCalledWith('abc', 'tok');
  expect(mockJoin).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole('button', { name: 'Enrol' }));
  await waitFor(() => expect(push).toHaveBeenCalledWith('/courses/c1'));
  expect(mockJoin).toHaveBeenCalledWith('abc', 'tok');
});

it('leads to the course somebody who can already read it', async () => {
  mockInvitation.mockResolvedValue({ ...invitation, can_read: true });
  render(<JoinCoursePage />);
  expect(await screen.findByRole('link', { name: /open the course/i })).toHaveAttribute(
    'href',
    '/courses/c1'
  );
  expect(screen.queryByRole('button', { name: 'Enrol' })).not.toBeInTheDocument();
});

it('explains a link that does not work', async () => {
  mockInvitation.mockRejectedValue(new ApiError(404, 'Course link not found'));
  render(<JoinCoursePage />);
  expect(await screen.findByRole('alert')).toHaveTextContent('This link does not work');
  expect(screen.getByRole('link', { name: /your courses/i })).toHaveAttribute('href', '/courses');
});

it('lets the student try again when enrolling fails', async () => {
  mockJoin.mockRejectedValue(new Error('Service unavailable'));
  render(<JoinCoursePage />);
  const button = await screen.findByRole('button', { name: 'Enrol' });
  fireEvent.click(button);
  expect(await screen.findByRole('alert')).toHaveTextContent('Service unavailable');
  expect(button).toBeEnabled();
  expect(push).not.toHaveBeenCalled();
});
