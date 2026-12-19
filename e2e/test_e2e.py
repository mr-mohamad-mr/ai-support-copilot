"""End to end in a real browser: an owner creates a workspace and signs in,
uploads a document in Admin, creates a widget key and allowlists a website
origin, and a visitor on that website asks the widget a question and gets
a cited answer. A website that is not on the allowlist is refused."""

from __future__ import annotations

import itertools
import re

from playwright.sync_api import Page, expect

from .conftest import PASSWORD

RETURNS_DOC = (
    "Returns Policy\n\n"
    "You can return any unused item within 30 days of delivery for a full refund. "
    "Refunds are issued to the original payment method within 5 business days "
    "of us receiving the return. Every order includes a prepaid return label."
)

_ids = itertools.count(1)


def _register(page: Page, app_url: str) -> str:
    """Create a fresh workspace through the UI; returns its username."""
    n = next(_ids)
    username = f"owner{n}"
    page.goto(app_url + "/#/login")
    page.get_by_role("tab", name="Create workspace").click()
    page.get_by_label("Company / workspace name").fill(f"E2E Shop {n}")
    page.locator("#reg-username").fill(username)
    page.locator("#reg-password").fill(PASSWORD)
    page.get_by_role("button", name="Create workspace", exact=True).last.click()
    expect(page.locator("#toast")).to_have_text("Workspace created — signed in.")
    expect(page.locator("#tenant-name")).to_contain_text(f"{username} (owner)")
    return username


def _upload(page: Page, app_url: str) -> None:
    page.goto(app_url + "/#/admin")
    page.get_by_label("Title").fill("Returns Policy")
    page.get_by_label("Content").fill(RETURNS_DOC)
    page.get_by_role("button", name="Add document").click()
    expect(page.locator("#toast")).to_contain_text("Document added: Returns Policy")
    expect(page.locator("#doc-table-body tr")).to_have_count(1)
    expect(page.locator("#doc-table-body")).to_contain_text("Returns Policy")


def _widget_key(page: Page, origin: str) -> str:
    page.get_by_role("button", name="Create widget key").click()
    key_input = page.get_by_label("Your new widget key (copy it now)")
    expect(key_input).to_have_value(re.compile(r"^wk_"))
    key = key_input.input_value()
    page.get_by_label("Allowed website origins (one per line)").fill(origin)
    page.get_by_role("button", name="Save origins").click()
    expect(page.locator("#toast")).to_have_text("Allowed origins saved.")
    return key


def _host_page(site_dir, app_url: str, key: str, name: str) -> str:
    (site_dir / name).write_text(
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<title>Shop</title></head><body><h1>Our shop</h1>"
        f"<script src='{app_url}/static/js/widget.js' data-api='{app_url}' "
        f"data-widget-key='{key}' data-title='Need help?'></script></body></html>",
        encoding="utf-8",
    )
    return name


def test_sign_out_and_sign_in_again(page: Page, app_url):
    username = _register(page, app_url)
    page.get_by_role("button", name="Sign out").click()
    expect(page.locator("#view-login")).to_be_visible()
    page.locator("#login-form").get_by_label("Username").fill(username)
    page.locator("#login-form").get_by_label("Password").fill(PASSWORD)
    page.locator("#login-form").get_by_role("button", name="Sign in").click()
    expect(page.locator("#toast")).to_have_text("Signed in.")
    expect(page.locator("#view-chat")).to_be_visible()
    assert page.js_errors == []


def test_sign_out_clears_the_previous_users_chat(page: Page, app_url):
    _register(page, app_url)
    _upload(page, app_url)
    page.goto(app_url + "/#/chat")
    page.get_by_label("Your question").fill("How do I get a refund for an item?")
    page.get_by_role("button", name="Send").click()
    expect(page.locator("#chat-log .message.assistant")).to_have_count(1)
    expect(page.locator("#conv-list li")).to_have_count(1)
    page.get_by_role("button", name="Sign out").click()
    _register(page, app_url)  # a different workspace in the same tab
    expect(page.locator("#chat-log .message")).to_have_count(0)
    expect(page.locator("#chat-empty")).to_be_visible()
    expect(page.locator("#conv-list li")).to_have_count(0)


def test_wrong_password_is_refused(page: Page, app_url):
    username = _register(page, app_url)
    page.get_by_role("button", name="Sign out").click()
    page.locator("#login-form").get_by_label("Username").fill(username)
    page.locator("#login-form").get_by_label("Password").fill("not-the-password")
    page.locator("#login-form").get_by_role("button", name="Sign in").click()
    expect(page.locator("#toast")).to_contain_text("Sign-in failed")
    expect(page.locator("#view-login")).to_be_visible()


def test_upload_then_chat_in_app_cites_document(page: Page, app_url):
    _register(page, app_url)
    _upload(page, app_url)
    page.get_by_role("navigation", name="Main").get_by_role("button", name="Chat").click()
    page.get_by_label("Your question").fill("How do I get a refund for an item?")
    page.get_by_role("button", name="Send").click()
    log = page.get_by_role("log", name="Chat messages")
    expect(log.locator(".message.assistant")).to_have_count(1)
    expect(log.locator(".message.assistant")).to_contain_text("Returns Policy")
    assert page.js_errors == []


def test_widget_on_allowlisted_origin_answers_with_citation(
    page: Page, app_url, site_url, site_dir
):
    _register(page, app_url)
    _upload(page, app_url)
    key = _widget_key(page, site_url)
    name = _host_page(site_dir, app_url, key, "allowed.html")

    page.goto(f"{site_url}/{name}")
    page.get_by_role("button", name="Open support chat").click()
    dialog = page.get_by_role("dialog", name="Need help?")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_label("Your question")).to_be_focused()
    dialog.get_by_label("Your question").fill("How many days do I have to return an item?")
    dialog.get_by_role("button", name="Send").click()
    answer = dialog.locator(".message.assistant")
    expect(answer).to_have_count(1)
    expect(answer).to_contain_text("30 days")
    expect(answer.locator(".citations")).to_contain_text("[1] Returns Policy")

    # A follow-up continues the same visitor conversation.
    dialog.get_by_label("Your question").fill("What is the weather on Mars?")
    dialog.get_by_role("button", name="Send").click()
    expect(answer).to_have_count(2)
    expect(answer.nth(1).get_by_role("alert")).to_contain_text("a human agent will follow up")

    # Escape closes the panel and returns focus to the launcher.
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("button", name="Open support chat")).to_be_focused()
    assert page.js_errors == []

    # The staff side sees the widget conversation.
    page.goto(app_url + "/#/admin")
    expect(page.locator("#admin-conv-list")).to_contain_text("How many days")


def test_widget_on_unlisted_origin_is_refused(page: Page, app_url, site_url, site_dir):
    _register(page, app_url)
    _upload(page, app_url)
    key = _widget_key(page, "https://shop.example.com")  # not the test site
    name = _host_page(site_dir, app_url, key, "unlisted.html")

    page.goto(f"{site_url}/{name}")
    page.get_by_role("button", name="Open support chat").click()
    dialog = page.get_by_role("dialog", name="Need help?")
    dialog.get_by_label("Your question").fill("How many days do I have to return an item?")
    dialog.get_by_role("button", name="Send").click()
    answer = dialog.locator(".message.assistant")
    expect(answer).to_have_count(1)
    expect(answer).to_contain_text("couldn't reach support")
    expect(answer).not_to_contain_text("30 days")
