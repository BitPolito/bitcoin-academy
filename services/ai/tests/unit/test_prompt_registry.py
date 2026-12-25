"""Unit tests for app/prompts/registry.py — P6.

The registry mirrors prompt text/version owned by each service module; these
tests mostly guard against regressions in that mirroring (wrong version
picked up, a prompt silently dropped) rather than testing prompt content
itself.
"""
import re

from app.prompts import get_prompt, list_prompts
from app.prompts.registry import Prompt


EXPECTED_NAMES = {
    "outline_map", "outline_reduce", "content_gen", "judge", "quiz_gen",
    "quiz_plan", "quiz_critique",
    "study_explain", "study_summarize", "study_open_questions", "study_quiz",
    "study_oral", "study_derive", "study_compare",
}


def test_list_prompts_covers_every_expected_entry():
    names = {p.name for p in list_prompts()}
    assert names == EXPECTED_NAMES


def test_list_prompts_sorted_by_name():
    names = [p.name for p in list_prompts()]
    assert names == sorted(names)


def test_no_prompt_contains_a_figure_that_an_answer_could_copy():
    """An example with "210 000 blocks" ended up in an answer (#477).

    Rules use small numbers ("5-8 bullet points"); a fact about Bitcoin has
    three digits or more, also when it is written with separators."""
    figure = re.compile(r"\d(?:[ ,.]?\d){2,}")
    found = {p.name: figure.findall(p.system) for p in list_prompts()}
    assert not any(found.values()), found


def test_get_prompt_returns_prompt_instance():
    p = get_prompt("content_gen")
    assert isinstance(p, Prompt)
    assert p.name == "content_gen"
    assert p.system  # non-empty


def test_get_prompt_raises_keyerror_for_unknown_name():
    import pytest
    with pytest.raises(KeyError, match="Unknown prompt"):
        get_prompt("does-not-exist")


def test_content_gen_version_matches_lesson_service_constant():
    from app.services import lesson_service
    assert get_prompt("content_gen").version == lesson_service.CONTENT_PROMPT_VERSION
    assert get_prompt("content_gen").system == lesson_service._CONTENT_SYSTEM


def test_judge_version_matches_lesson_service_constant():
    from app.services import lesson_service
    assert get_prompt("judge").version == lesson_service.CONTENT_PROMPT_VERSION
    assert get_prompt("judge").system == lesson_service._JUDGE_SYSTEM


def test_quiz_gen_version_matches_quiz_harness_constant():
    from app.services import quiz_harness
    assert get_prompt("quiz_gen").version == quiz_harness.GENERATE_PROMPT_VERSION
    assert get_prompt("quiz_gen").system == quiz_harness._GENERATE_SYSTEM


def test_quiz_plan_version_matches_quiz_harness_constant():
    from app.services import quiz_harness
    assert get_prompt("quiz_plan").version == quiz_harness.PLAN_PROMPT_VERSION
    assert get_prompt("quiz_plan").system == quiz_harness._PLAN_SYSTEM


def test_quiz_critique_version_matches_quiz_harness_constant():
    from app.services import quiz_harness
    assert get_prompt("quiz_critique").version == quiz_harness.CRITIQUE_PROMPT_VERSION
    assert get_prompt("quiz_critique").system == quiz_harness._CRITIQUE_SYSTEM


def test_outline_prompts_version_match_outline_service_constant():
    from app.services import outline_service
    assert get_prompt("outline_map").version == outline_service.OUTLINE_PROMPT_VERSION
    assert get_prompt("outline_reduce").version == outline_service.OUTLINE_PROMPT_VERSION


def test_study_prompts_mirror_study_service_dict():
    from app.services import study_service
    from app.schemas.study_schemas import StudyAction

    for action, text in study_service._SYSTEM_PROMPTS.items():
        entry = get_prompt(f"study_{action.value}")
        assert entry.system == text
        assert entry.version == study_service.STUDY_PROMPT_VERSION

    # RETRIEVE has no generation prompt (RAG-only action) — must not appear.
    assert StudyAction.RETRIEVE not in study_service._SYSTEM_PROMPTS


def test_content_hash_bump_reflected_via_registry(monkeypatch):
    """A version bump at the source constant must be visible through the
    registry on next lookup — proves there's no stale copy anywhere."""
    from app.services import lesson_service
    import app.prompts.registry as registry_module

    # Force a fresh registry build after monkeypatching the source constant.
    registry_module._registry_cache = None
    monkeypatch.setattr(lesson_service, "CONTENT_PROMPT_VERSION", "v99-test")
    try:
        assert get_prompt("content_gen").version == "v99-test"
    finally:
        registry_module._registry_cache = None  # avoid leaking into other tests
