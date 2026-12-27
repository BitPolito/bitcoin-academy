/** The enrolment dialog: the setting, the link with its QR code, and the enrolled students. */
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

import { EnrolmentModal } from '@/components/courses/EnrolmentModal';
import {
  getEnrolment,
  removeStudent,
  replaceCourseLink,
  setCourseAccess,
} from '@/lib/services/enrolment';

jest.mock('@/lib/services/enrolment', () => ({
  getEnrolment: jest.fn(),
  removeStudent: jest.fn(),
  replaceCourseLink: jest.fn(),
  setCourseAccess: jest.fn(),
}));

const load = getEnrolment as jest.Mock;
const writeText = jest.fn();
const onClose = jest.fn();
const ada = { user_id: 'u1', email: 'ada@example.com', display_name: 'Ada', enrolled_at: '' };
const settings = (access: string, join_code: string | null = null, students = [ada]) => ({
  access,
  join_code,
  students,
});
const show = () =>
  render(
    <EnrolmentModal course={{ id: 1, title: 'Mining' }} accessToken="tok" onClose={onClose} />
  );
const link = () => screen.queryByRole('textbox', { name: 'Link of the course' });
const url = (code: string) => `${window.location.origin}/join/${code}`;

beforeEach(() => {
  jest.clearAllMocks();
  jest.spyOn(window, 'confirm').mockReturnValue(true);
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
  writeText.mockReset().mockResolvedValue(undefined);
  load.mockResolvedValue(settings('link', 'abc'));
});

it('shows the link only when the course is joined with the link', async () => {
  load.mockResolvedValue(settings('private', 'abc'));
  (setCourseAccess as jest.Mock).mockResolvedValue(settings('link', 'abc'));
  show();

  expect(await screen.findByRole('radio', { name: /private/i })).toBeChecked();
  expect(link()).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole('radio', { name: /with the link/i }));
  await waitFor(() => expect(link()).toHaveValue(url('abc')));
  expect(screen.getByTitle('QR code of the link')).toBeInTheDocument();
  expect(setCourseAccess).toHaveBeenCalledWith('1', 'link', 'tok');
});

it('copies the link, and says how to do it by hand when the browser refuses', async () => {
  show();
  fireEvent.click(await screen.findByRole('button', { name: 'Copy link' }));
  expect(await screen.findByRole('button', { name: 'Copied' })).toBeInTheDocument();
  expect(writeText).toHaveBeenCalledWith(url('abc'));

  writeText.mockRejectedValue(new Error('denied'));
  fireEvent.click(screen.getByRole('button', { name: 'Copied' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('copy it by hand');
});

it('replaces the link only after a confirmation', async () => {
  (replaceCourseLink as jest.Mock).mockResolvedValue(settings('link', 'new'));
  (window.confirm as jest.Mock).mockReturnValueOnce(false);
  show();
  const button = await screen.findByRole('button', { name: 'Replace link' });

  fireEvent.click(button);
  expect(replaceCourseLink).not.toHaveBeenCalled();

  fireEvent.click(button);
  await waitFor(() => expect(link()).toHaveValue(url('new')));
});

it('removes a student only after a confirmation', async () => {
  (removeStudent as jest.Mock).mockResolvedValue(settings('link', 'abc', []));
  (window.confirm as jest.Mock).mockReturnValueOnce(false);
  show();
  const button = await screen.findByRole('button', { name: 'Remove Ada' });
  expect(screen.getByText('ada@example.com')).toBeInTheDocument();

  fireEvent.click(button);
  expect(removeStudent).not.toHaveBeenCalled();

  fireEvent.click(button);
  expect(await screen.findByText('Enrolled students (0)')).toBeInTheDocument();
  expect(removeStudent).toHaveBeenCalledWith('1', 'u1', 'tok');
});

it('keeps the old setting on screen when a change is refused', async () => {
  (setCourseAccess as jest.Mock).mockRejectedValue(new Error('Service unavailable'));
  show();
  fireEvent.click(await screen.findByRole('radio', { name: /^open/i }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Service unavailable');
  expect(screen.getByRole('radio', { name: /with the link/i })).toBeChecked();
});

it('says when the settings cannot be loaded, and closes with Escape', async () => {
  load.mockRejectedValue(new Error('down'));
  show();
  expect(await screen.findByRole('alert')).toHaveTextContent('Could not load');
  fireEvent.keyDown(window, { key: 'Escape' });
  expect(onClose).toHaveBeenCalled();
});
