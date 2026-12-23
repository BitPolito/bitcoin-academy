// Mirrors the backend reviewer guard on course material (upload, reindex, delete document).
const COURSE_MANAGER_ROLES = new Set(['admin', 'instructor']);

export function canManageCourses(role?: string | null): boolean {
  return !!role && COURSE_MANAGER_ROLES.has(role);
}

// Mirrors _require_course_manager in services/ai/app/api/courses_api.py (PATCH/DELETE /courses).
export function canEditCourse(
  course?: { owner_id?: string | null } | null,
  user?: { id?: string; role?: string | null } | null
): boolean {
  return canManageCourses(user?.role) || (!!user?.id && course?.owner_id === user.id);
}
