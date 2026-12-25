/** What the user sees, and can do, after a page or a part of it crashes. */
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';

import CoursesError from '@/app/courses/error';
import DashboardError from '@/app/dashboard/error';
import GlobalError from '@/app/error';
import { ErrorBoundary } from '@/components/ui/ErrorBoundary';

const error = new Error('secret: relation "users" does not exist');
let logged: jest.SpyInstance;
beforeEach(() => {
  logged = jest.spyOn(console, 'error').mockImplementation(() => {});
});
afterEach(() => logged.mockRestore());

it.each([
  ['app', GlobalError],
  ['courses', CoursesError],
  ['dashboard', DashboardError],
])('the %s error page hides the details, logs them and can try again', (_name, Page) => {
  const reset = jest.fn();
  const { container } = render(<Page error={error} reset={reset} />);
  expect(container).toHaveTextContent('Something went wrong');
  expect(container).not.toHaveTextContent('secret');
  expect(logged).toHaveBeenCalledWith(expect.any(String), error);
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
  expect(reset).toHaveBeenCalledTimes(1);
});

describe('ErrorBoundary', () => {
  let broken: boolean;
  const Part = () => {
    if (broken) throw error;
    return <p>part</p>;
  };
  beforeEach(() => {
    broken = true;
  });

  it('keeps the rest of the page and shows the part again after a retry', () => {
    render(
      <>
        <p>page</p>
        <ErrorBoundary>
          <Part />
        </ErrorBoundary>
      </>
    );
    expect(screen.getByText('page')).toBeInTheDocument();
    expect(screen.queryByText('part')).not.toBeInTheDocument();

    broken = false;
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(screen.getByText('part')).toBeInTheDocument();
  });

  it('shows the given fallback', () => {
    render(
      <ErrorBoundary fallback={<p>fallback</p>}>
        <Part />
      </ErrorBoundary>
    );
    expect(screen.getByText('fallback')).toBeInTheDocument();
  });
});
