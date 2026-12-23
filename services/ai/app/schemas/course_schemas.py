"""Pydantic schemas for course DTOs."""
from typing import List, Optional

from pydantic import BaseModel, ConfigDict


class LessonSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    content: Optional[str] = None


class CourseSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    description: Optional[str] = None
    owner_id: Optional[str] = None
    # False only in the list, for an open course that the user has not joined.
    can_read: bool = True


class CourseWithLessonsSchema(CourseSchema):
    lessons: List[LessonSchema] = []
