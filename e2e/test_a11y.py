"""Accessibility checks in a real browser (web interface guidelines audit):
skip link, keyboard-only tab navigation, visible focus rings, inline field
errors, Enter-to-send, live regions, the widget styling itself on a
foreign origin, and WCAG AA text contrast on the rendered pages."""

from __future__ import annotations

import re

from playwright.sync_api import Page, expect

from .test_e2e import _host_page, _register, _upload, _widget_key

# Computes the WCAG contrast ratio of every visible element that has its
# own text, against its effective background (ancestor backgrounds
# alpha-blended down to the page). Returns the elements below `minimum`.
CONTRAST_JS = """
(minimum) => {
  const parse = (c) => {
    const m = c.match(/rgba?\\(([^)]+)\\)/);
    if (!m) return [0, 0, 0, 0];
    const p = m[1].split(/[ ,/]+/).filter(Boolean).map(Number);
    return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
  };
  const blend = (top, under) => {
    const a = top[3];
    return [0, 1, 2].map((i) => top[i] * a + under[i] * (1 - a)).concat(1);
  };
  const background = (el) => {
    const layers = [];
    for (let n = el; n; n = n.parentElement) {
      const bg = parse(getComputedStyle(n).backgroundColor);
      if (bg[3] > 0) layers.push(bg);
      if (bg[3] >= 1) break;
    }
    let out = [255, 255, 255, 1];
    for (let i = layers.length - 1; i >= 0; i--) out = blend(layers[i], out);
    return out;
  };
  const lum = (c) => {
    const ch = c.slice(0, 3).map((v) => {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
  };
  const opacity = (el) => {
    let o = 1;
    for (let n = el; n; n = n.parentElement) o *= Number(getComputedStyle(n).opacity);
    return o;
  };
  const bad = [];
  for (const el of document.querySelectorAll("body *")) {
    const own = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
    if (!own || !el.checkVisibility() || el.closest(":disabled, .sr-only")) continue;
    const bg = background(el);
    let fg = parse(getComputedStyle(el).color);
    fg = blend([fg[0], fg[1], fg[2], fg[3] * opacity(el)], bg);
    const [a, b] = [lum(fg), lum(bg)].sort((x, y) => y - x);
    const ratio = (a + 0.05) / (b + 0.05);
    if (ratio < minimum) {
      const text = el.textContent.trim().slice(0, 40);
      bad.push(`${el.tagName.toLowerCase()}.${el.className} "${text}" ${ratio.toFixed(2)}`);
    }
  }
  return bad;
}
"""


def _outline(page: Page) -> str:
    return page.evaluate(
        "() => { const s = getComputedStyle(document.activeElement);"
        " return s.outlineStyle + ' ' + s.outlineWidth; }"
    )


def test_skip_link_is_first_and_moves_focus_to_main(page: Page, app_url):
    page.goto(app_url + "/#/login")
    page.keyboard.press("Tab")
    skip = page.get_by_role("link", name="Skip to main content")
    expect(skip).to_be_focused()
    expect(skip).to_be_in_viewport()
    page.keyboard.press("Enter")
    expect(page.locator("main#main")).to_be_focused()
    assert page.url.endswith("#/login")  # the hash route is untouched


def test_signed_out_page_shows_no_nav_and_no_error(page: Page, app_url):
    page.goto(app_url + "/#/login")
    page.wait_for_load_state("networkidle")
    expect(page.get_by_role("navigation", name="Main")).to_be_hidden()
    expect(page.get_by_role("button", name="Sign out")).to_be_hidden()
    expect(page.locator("#toast")).to_have_text("")
    assert page.js_errors == []


def test_auth_tabs_work_with_arrow_keys(page: Page, app_url):
    page.goto(app_url + "/#/login")
    sign_in = page.get_by_role("tab", name="Sign in")
    create = page.get_by_role("tab", name="Create workspace")
    sign_in.focus()
    page.keyboard.press("ArrowRight")
    expect(create).to_be_focused()
    expect(create).to_have_attribute("aria-selected", "true")
    expect(page.get_by_role("tabpanel", name="Create workspace")).to_be_visible()
    expect(page.locator("#login-form")).to_be_hidden()
    # Only the selected tab is in the Tab order (roving tabindex).
    expect(sign_in).to_have_attribute("tabindex", "-1")
    page.keyboard.press("Home")
    expect(sign_in).to_be_focused()
    expect(page.get_by_role("tabpanel", name="Sign in")).to_be_visible()


def test_keyboard_focus_is_visible(page: Page, app_url):
    page.goto(app_url + "/#/login")
    page.get_by_role("tab", name="Sign in").focus()
    page.keyboard.press("Tab")  # into the username field, by keyboard
    expect(page.locator("#login-username")).to_be_focused()
    style, width = _outline(page).split()
    assert style == "solid" and float(width.removesuffix("px")) >= 2


def test_empty_sign_in_marks_fields_and_focuses_first(page: Page, app_url):
    page.goto(app_url + "/#/login")
    page.locator("#login-form").get_by_role("button", name="Sign in").click()
    expect(page.locator("#toast")).to_have_text("Username and password are required.")
    expect(page.locator("#login-username")).to_have_attribute("aria-invalid", "true")
    expect(page.locator("#login-password")).to_have_attribute("aria-invalid", "true")
    expect(page.locator("#login-username")).to_be_focused()
    page.keyboard.type("someone")
    expect(page.locator("#login-username")).not_to_have_attribute("aria-invalid", "true")


def test_enter_sends_and_answer_is_in_live_log(page: Page, app_url):
    _register(page, app_url)
    _upload(page, app_url)
    page.goto(app_url + "/#/chat")
    log = page.get_by_role("log", name="Chat messages")
    expect(log).to_have_attribute("aria-live", "polite")
    box = page.get_by_label("Your question")
    box.fill("How do I get a refund?")
    box.press("Shift+Enter")  # new line, not a send
    expect(log.locator(".message")).to_have_count(0)
    box.press("Enter")
    expect(log.locator(".message.assistant")).to_have_count(1)
    expect(log.locator(".message.user")).to_have_text("How do I get a refund?You")


def test_app_text_meets_wcag_aa_contrast(page: Page, app_url):
    page.goto(app_url + "/#/login")
    page.locator("#login-form").get_by_role("button", name="Sign in").click()  # error toast
    assert page.evaluate(CONTRAST_JS, 4.5) == []
    _register(page, app_url)
    _upload(page, app_url)
    page.goto(app_url + "/#/chat")
    page.get_by_label("Your question").fill("How many days do I have to return an item?")
    page.get_by_label("Your question").press("Enter")
    expect(page.locator(".message.assistant .citations")).to_have_count(1)
    page.get_by_label("Your question").fill("What is the weather on Mars?")
    page.get_by_label("Your question").press("Enter")
    expect(page.locator(".handoff-banner")).to_have_count(1)
    assert page.evaluate(CONTRAST_JS, 4.5) == []
    for route in ("admin", "analytics"):
        page.goto(f"{app_url}/#/{route}")
        page.wait_for_load_state("networkidle")
        assert page.evaluate(CONTRAST_JS, 4.5) == [], route


def test_widget_styles_itself_on_a_foreign_site(page: Page, app_url, site_url, site_dir):
    _register(page, app_url)
    _upload(page, app_url)
    key = _widget_key(page, site_url)
    name = _host_page(site_dir, app_url, key, "styled.html")
    page.goto(f"{site_url}/{name}")
    launcher = page.get_by_role("button", name="Open support chat")
    # The host page has no stylesheet of its own: widget.css was injected.
    expect(page.locator("link[data-copilot-widget-styles]")).to_have_count(1)
    expect(launcher).to_have_css("position", "fixed")
    expect(launcher).to_have_css("background-color", "rgb(31, 58, 95)")
    # ...and it does not restyle the host page.
    expect(page.locator("body")).to_have_css("margin", "8px")
    expect(page.locator("h1")).to_have_css("font-family", re.compile("Times New Roman"))

    launcher.focus()
    style, _ = _outline(page).split()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="Need help?")
    expect(dialog).to_be_visible()
    expect(launcher).to_have_attribute("aria-controls", dialog.get_attribute("id"))
    expect(launcher).to_have_attribute("aria-expanded", "true")
    expect(dialog.get_by_role("log")).to_have_attribute("aria-live", "polite")
    dialog.get_by_label("Your question").fill("How many days do I have to return an item?")
    dialog.get_by_label("Your question").press("Enter")
    expect(dialog.locator(".message.assistant")).to_have_count(1)
    status = dialog.locator(".copilot-widget-status")
    expect(status).to_have_attribute("role", "status")
    expect(status).to_have_text("")  # "Thinking…" is cleared once the answer lands
    assert page.evaluate(CONTRAST_JS, 4.5) == []
    assert style == "solid"
