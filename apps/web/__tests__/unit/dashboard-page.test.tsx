import { redirect } from 'next/navigation';
import DashboardPage from '@/app/dashboard/page';

jest.mock('next/navigation', () => ({ redirect: jest.fn() }));

it('sends the reader to the course list', () => {
  DashboardPage();
  expect(redirect).toHaveBeenCalledWith('/courses');
});
