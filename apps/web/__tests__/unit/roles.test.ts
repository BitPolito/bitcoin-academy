/**
 * Course material is restricted server-side to admins and instructors, and
 * PATCH/DELETE /courses also to the course owner. The UI must agree, or students are offered actions
 * that always fail with 403.
 */
import { canEditCourse, canManageCourses } from '@/lib/auth/roles';

describe('canManageCourses', () => {
  it.each(['admin', 'instructor'])('allows %s', (role) => {
    expect(canManageCourses(role)).toBe(true);
  });

  it('denies students', () => {
    expect(canManageCourses('student')).toBe(false);
  });

  it('denies a missing or unknown role', () => {
    expect(canManageCourses(undefined)).toBe(false);
    expect(canManageCourses('')).toBe(false);
    expect(canManageCourses('superuser')).toBe(false);
  });
});

describe('canEditCourse', () => {
  const student = { id: 'u1', role: 'student' };

  it('allows the owner and reviewers', () => {
    expect(canEditCourse({ owner_id: 'u1' }, student)).toBe(true);
    expect(canEditCourse({ owner_id: 'u2' }, { id: 'u1', role: 'instructor' })).toBe(true);
  });

  it('denies other students, also when the course or the user has no id', () => {
    expect(canEditCourse({ owner_id: 'u2' }, student)).toBe(false);
    expect(canEditCourse({ owner_id: null }, student)).toBe(false);
    expect(canEditCourse({}, { role: 'student' })).toBe(false);
    expect(canEditCourse(null, student)).toBe(false);
    expect(canEditCourse({ owner_id: 'u1' }, undefined)).toBe(false);
  });
});
