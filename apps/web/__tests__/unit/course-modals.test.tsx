/** Create and edit course dialogs: validation, saving, failures and closing. */
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { CreateCourseModal } from '@/components/courses/CreateCourseModal';
import { EditCourseModal } from '@/components/courses/EditCourseModal';

const course = { id: 1, title: 'Bitcoin', description: 'Basics' };
const submit = jest.fn();
const onClose = jest.fn();

const dialogs = [
  {
    name: 'create',
    // Inline callbacks, as the pages pass them: a new function on every render.
    ui: () => <CreateCourseModal onClose={() => onClose()} onCreate={submit} />,
    button: 'Create workspace →',
  },
  {
    name: 'edit',
    ui: () => <EditCourseModal course={course} onClose={() => onClose()} onSave={submit} />,
    button: 'Save changes →',
  },
];

const title = () => screen.getByRole('textbox', { name: /course title/i });
const description = () => screen.getByRole('textbox', { name: /description/i });

beforeEach(() => {
  jest.clearAllMocks();
  submit.mockResolvedValue(undefined);
});

describe.each(dialogs)('$name course dialog', ({ ui, button }) => {
  it('submits trimmed values', async () => {
    render(ui());
    fireEvent.change(title(), { target: { value: '  Mining  ' } });
    fireEvent.change(description(), { target: { value: ' Hash rate ' } });
    fireEvent.click(screen.getByText(button));
    await waitFor(() => expect(submit).toHaveBeenCalledWith('Mining', 'Hash rate'));
  });

  it('does not submit a blank title, also with Enter', () => {
    render(ui());
    fireEvent.change(title(), { target: { value: '   ' } });
    expect(screen.getByText(button)).toBeDisabled();
    fireEvent.keyDown(title(), { key: 'Enter' });
    expect(screen.getByText('Course title is required.')).toBeInTheDocument();
    expect(submit).not.toHaveBeenCalled();
  });

  it('submits once with Enter, however often it is pressed', async () => {
    submit.mockReturnValue(new Promise(() => {}));
    render(ui());
    fireEvent.change(title(), { target: { value: 'Mining' } });
    fireEvent.keyDown(title(), { key: 'Enter' });
    fireEvent.keyDown(title(), { key: 'Enter' });
    expect(submit).toHaveBeenCalledTimes(1);
  });

  it('shows the reason of a failure, keeps the text and allows another try', async () => {
    submit.mockRejectedValueOnce(new Error('Not allowed.'));
    render(ui());
    fireEvent.change(title(), { target: { value: 'Mining' } });
    fireEvent.click(screen.getByText(button));

    expect(await screen.findByText('Not allowed.')).toBeInTheDocument();
    expect(title()).toHaveValue('Mining');
    expect(onClose).not.toHaveBeenCalled();

    fireEvent.click(screen.getByText(button));
    await waitFor(() => expect(submit).toHaveBeenCalledTimes(2));
  });

  it('closes with Escape, the close button, Cancel and the backdrop, not from inside', () => {
    const { container } = render(ui());
    fireEvent.click(title());
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.keyDown(window, { key: 'Escape' });
    fireEvent.click(screen.getByText('×'));
    fireEvent.click(screen.getByText('Cancel'));
    fireEvent.click(container.firstElementChild!);
    expect(onClose).toHaveBeenCalledTimes(4);
  });

  it('keeps the cursor where the user types when the page renders again', async () => {
    const { rerender } = render(ui());
    expect(title()).toHaveFocus();
    await userEvent.type(description(), ' and more');
    rerender(ui());
    expect(description()).toHaveFocus();
  });
});

describe('edit course dialog', () => {
  it('starts from the current values and closes after saving', async () => {
    render(dialogs[1].ui());
    expect(title()).toHaveValue('Bitcoin');
    expect(description()).toHaveValue('Basics');
    fireEvent.click(screen.getByText('Save changes →'));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });

  it('can clear the description', async () => {
    // The API leaves out-of-body fields unchanged, so an empty value must be sent.
    render(dialogs[1].ui());
    fireEvent.change(description(), { target: { value: '' } });
    fireEvent.click(screen.getByText('Save changes →'));
    await waitFor(() => expect(submit).toHaveBeenCalledWith('Bitcoin', ''));
  });
});
