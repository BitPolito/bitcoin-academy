"""The main pages in Chromium, for a student and a teacher. An error in the console is a failure."""
import re
import secrets
import time
from pathlib import Path

import pytest
from playwright.sync_api import BrowserContext, ConsoleMessage, Page, Request, expect

import documents
from stack import PASSWORD, SITE, wait_for

QUESTION = "How often is a new block found in the Lanterna network?"

expect.set_options(timeout=30_000)


@pytest.fixture
def errors(context: BrowserContext) -> list[str]:
    """What went wrong on any page. Chromium also logs each answer with a status of 400 or more."""
    found: list[str] = []

    def on_console(message: ConsoleMessage) -> None:
        if message.type == "error":
            found.append(f"console: {message.text} ({message.location['url']})")

    def on_request_failed(request: Request) -> None:
        # The router of Next.js cancels the page data (?_rsc=) that it no longer needs.
        if "_rsc=" in request.url and request.failure == "net::ERR_ABORTED":
            return
        found.append(f"request: {request.method} {request.url}: {request.failure}")

    context.on("console", on_console)
    context.on("requestfailed", on_request_failed)
    context.on("weberror", lambda error: found.append(f"page error: {error.error}"))
    return found


def _sign_up(page: Page, address: str = SITE) -> None:
    # Until the page has loaded its session, React may not listen to the clicks yet.
    page.goto(address, wait_until="networkidle")
    page.get_by_role("link", name="Create an account").click()
    # The sign-in page has an "Email address" too, and stays until the next one is ready.
    expect(page.get_by_role("heading", name="Create account")).to_be_visible()
    page.get_by_label("Email address").fill(f"release-{secrets.token_hex(6)}@example.com")
    page.get_by_label("Password", exact=True).fill(PASSWORD)
    page.get_by_label("Confirm password").fill(PASSWORD)
    page.get_by_role("button", name="Create account").click()


def _sign_out(page: Page) -> None:
    page.get_by_role("button", name="Sign out").click()
    expect(page).to_have_url(f"{SITE}/login")
    expect(page.get_by_role("heading", name="Sign in")).to_be_visible()


def _create_course(page: Page) -> str:
    # The first button is there while the list of courses is empty.
    page.get_by_role("button", name=re.compile("Create your first course|Create new course")).click()
    title = f"Course {secrets.token_hex(3)}"
    page.get_by_label("Course title").fill(title)
    page.get_by_role("button", name="Create workspace").click()
    expect(page.get_by_role("heading", name=title, level=1)).to_be_visible()
    return title


def _upload(page: Page, path: Path) -> None:
    with page.expect_file_chooser() as chooser:
        page.get_by_text("Click to upload").click()
    chooser.value.set_files(path)
    # The filter "Indexed" lists the documents that are ready.
    page.get_by_role("button", name="Indexed", exact=True).click()
    expect(page.get_by_text("1 shown")).to_be_visible(timeout=5 * 60_000)
    expect(page.get_by_text("Keyword only")).to_have_count(0)


def _generate(page: Page, what: str, minutes: int) -> float:
    """Generate the outline or the content on the review page. Returns how many seconds it took."""
    start = time.monotonic()
    page.get_by_role("button", name=f"Generate {what}", exact=True).click()
    running = page.get_by_role("button", name=f"Generating {what}")
    expect(running, f"the generation of the {what} did not start").to_be_visible()
    expect(running, f"the {what} was not ready after {minutes} minutes").to_have_count(
        0, timeout=minutes * 60_000
    )
    failure = page.get_by_text(f"{what} generation failed")
    assert not failure.count(), failure.inner_text()
    return time.monotonic() - start


def test_a_user_studies_a_document_in_the_browser(page: Page, errors, tmp_path, note):
    _sign_up(page)
    title = _create_course(page)

    page.get_by_role("link", name="Courses", exact=True).click()
    page.get_by_role("link", name=title).click()
    _upload(page, documents.write_pdf(tmp_path / "mining.pdf"))

    page.get_by_role("button", name="Study →").click()
    page.get_by_label("Message input").fill(QUESTION)
    page.get_by_role("button", name="Step-by-step derivation").click()
    sources = page.get_by_role("button", name=re.compile(r"Show \d+ source"))
    seen: set[str] = set()

    def answered() -> bool:
        seen.add(page.locator("body").inner_text())
        return sources.is_visible()

    wait_for("the answer", answered, minutes=10, every=0.2)
    note(f"browser: the page showed the answer in {len(seen)} steps")
    # An answer that comes in one piece changes the page three or four times.
    assert len(seen) > 8, "the answer did not appear progressively"
    sources.click()
    expect(page.get_by_text("View in source →").first).to_be_visible()

    # After a reload the page has to wait for its session before it asks for the course.
    page.reload(wait_until="networkidle")
    expect(page.get_by_text(title).first).to_be_visible()

    _sign_out(page)

    assert not errors, "\n".join(errors)


def test_a_teacher_builds_and_publishes_a_course_in_the_browser(page: Page, errors, tmp_path, note):
    # Every user can create courses, and reviews their own.
    _sign_up(page)
    title = _create_course(page)
    _upload(page, documents.write_pdf(tmp_path / "mining.pdf"))

    page.get_by_role("button", name="Review", exact=True).click()
    expect(page.get_by_role("heading", name=f"{title} — Course Review")).to_be_visible()
    note(f"browser: outline: {_generate(page, 'outline', minutes=30):.0f} s")
    expect(page.get_by_title("Delete lesson").first).to_be_visible()

    # The teacher keeps the first lesson only, or the generation takes hours.
    page.on("dialog", lambda dialog: dialog.accept())
    for name in ("Delete chapter", "Delete lesson"):
        buttons = page.get_by_title(name)
        for left in range(buttons.count() - 1, 0, -1):
            buttons.last.click()
            expect(buttons).to_have_count(left)
    note(f"browser: one lesson: {_generate(page, 'content', minutes=120):.0f} s")

    lesson = page.get_by_title("Delete lesson").locator("..").get_by_role("button").first
    lesson_title = lesson.inner_text()
    lesson.click()
    expect(page.get_by_role("heading", name=lesson_title, level=3)).to_be_visible()
    editor = page.get_by_placeholder("No content generated yet.")
    expect(editor, "the model wrote no lesson").not_to_have_value("")
    addition = f"Added by the teacher: {secrets.token_hex(6)}."
    editor.fill(f"{editor.input_value()}\n\n{addition}")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Saved.", exact=True)).to_be_visible()

    # The model may have approved its lesson already.
    approve = page.get_by_role("button", name="Approve", exact=True)
    if approve.is_enabled():
        approve.click()
    expect(approve).to_be_disabled()
    # Leaving the page before it has read the outline again would count as a failed request.
    with page.expect_response(re.compile("/outline$")):
        page.get_by_role("button", name="Publish course").click()
    expect(page.get_by_text("Published 1 chapter(s), 1 lesson(s).")).to_be_visible()
    expect(page.get_by_title("Open the chapter test")).to_be_visible()

    page.get_by_role("button", name="← Back").click()
    page.get_by_role("button", name="Students", exact=True).click()
    # Not check(): the choice changes only when the server has answered.
    page.get_by_role("radio", name="With the link").click()
    invitation = page.get_by_label("Link of the course", exact=True).input_value()
    page.get_by_role("button", name="Close", exact=True).click()

    # The teacher also sees drafts, a student only what is published.
    _sign_out(page)
    page.wait_for_load_state("networkidle")
    _sign_up(page, invitation)
    page.get_by_role("button", name="Enrol", exact=True).click()
    page.get_by_role("button", name="Study →").click()
    # The first one: the text of the lesson can have headings too.
    expect(page.get_by_role("heading", name=lesson_title, level=3).first).to_be_visible()
    expect(page.get_by_text(addition)).to_be_visible()

    # A generation can outlive the access token: the page renews it after one refusal.
    failures = [e for e in errors if not ("status of 401" in e and "/generation-runs/" in e)]
    assert not failures, "\n".join(failures)
