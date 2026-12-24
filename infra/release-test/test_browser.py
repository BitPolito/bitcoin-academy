"""The main pages in Chromium, as a student uses them. An error in the console is a failure."""
import re
import secrets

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


def test_a_user_studies_a_document_in_the_browser(page: Page, errors, tmp_path, note):
    # Until the page has loaded its session, React may not listen to the clicks yet.
    page.goto(SITE, wait_until="networkidle")
    page.get_by_role("link", name="Create an account").click()
    # The sign-in page has an "Email address" too, and stays until the next one is ready.
    expect(page.get_by_role("heading", name="Create account")).to_be_visible()
    page.get_by_label("Email address").fill(f"release-{secrets.token_hex(6)}@example.com")
    page.get_by_label("Password", exact=True).fill(PASSWORD)
    page.get_by_label("Confirm password").fill(PASSWORD)
    page.get_by_role("button", name="Create account").click()

    # The first button is there while the list of courses is empty.
    page.get_by_role("button", name=re.compile("Crea il tuo primo corso|Create new course")).click()
    title = f"Course {secrets.token_hex(3)}"
    page.get_by_label("Course title").fill(title)
    page.get_by_role("button", name="Create workspace").click()
    expect(page.get_by_role("heading", name=title, level=1)).to_be_visible()

    page.get_by_role("link", name="Courses", exact=True).click()
    page.get_by_role("link", name=title).click()
    with page.expect_file_chooser() as chooser:
        page.get_by_text("Click to upload").click()
    chooser.value.set_files(documents.write_pdf(tmp_path / "mining.pdf"))
    # The filter "Indexed" lists the documents that are ready.
    page.get_by_role("button", name="Indexed", exact=True).click()
    expect(page.get_by_text("1 shown")).to_be_visible(timeout=5 * 60_000)
    expect(page.get_by_text("Keyword only")).to_have_count(0)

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

    page.get_by_role("button", name="Sign out").click()
    expect(page).to_have_url(f"{SITE}/login")
    expect(page.get_by_role("heading", name="Sign in")).to_be_visible()

    assert not errors, "\n".join(errors)
