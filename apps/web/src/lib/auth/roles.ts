// Reviewers manage every course.
const COURSE_MANAGER_ROLES = new Set(['admin', 'instructor']);

export function canManageCourses(role?: string | null): boolean {
  return !!role && COURSE_MANAGER_ROLES.has(role);
}

// Mirrors can_manage_course in services/ai/app/middleware/course_access.py: the owner and the
// reviewers can change a course, its documents and its content.
export function canEditCourse(
  course?: { owner_id?: string | null } | null,
  user?: { id?: string; role?: string | null } | null
): boolean {
  return canManageCourses(user?.role) || (!!user?.id && course?.owner_id === user.id);
}
