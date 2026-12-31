"""Offline Chrome check with a fictional identity. All requests are intercepted."""
from playwright.sync_api import sync_playwright

from questions import ashby_fields
from browser import fill, plan, text_plan, fill_answers

ADDRESS = "https://job-boards.greenhouse.io/example/jobs/123"
HTML = """<form onsubmit="window.sent=true;return false">
<label>First Name *<input id="first"></label>
<label>Last Name<input value="existing" id="last"></label>
<label>Email<input type=email id="email"></label>
<label>Phone<input style="display:none"></label>
<label>Full name<input type=file></label>
<label>Work authorization<input id="auth"></label>
<label>LinkedIn Profile*<input type="url" id="link"></label>
<button>Submit</button></form>"""


def main():
    values = dict(first_name="Demo",last_name="Person",full_name="Demo Person",
                  email="demo@example.org",phone="5551234567")
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel="chrome", headless=True)
        page = chrome.new_page(service_workers="block")
        page.route("**/*", lambda route: route.fulfill(body=HTML, content_type="text/html")
                   if route.request.url == ADDRESS else route.abort())
        page.goto(ADDRESS)
        keys = plan(page, values)
        assert set(keys) == {"first_name","email"}
        assert not fill(page, "greenhouse/example/123", values, [])
        assert len(fill(page, "greenhouse/example/123", values, keys)) == 2
        assert page.locator("#first").input_value() == "Demo"
        assert page.locator("#email").input_value() == values["email"]
        assert page.locator("#last").input_value() == "existing"
        assert not page.locator("#auth").input_value()
        groups = [dict(answer="https://example.org/demo",
                       forms=[dict(label=label,kind="text")])
                  for label in ("LinkedIn Profile", "Work authorization", "Not here")]
        approved = text_plan(page, groups)
        assert set(approved) == {"LinkedIn Profile"}
        assert not fill_answers(page, "greenhouse/example/123", groups, {})
        assert not page.locator("#link").input_value()
        assert fill_answers(page, "greenhouse/example/123", groups, approved) == ["LinkedIn Profile"]
        assert page.locator("#link").input_value() == "https://example.org/demo"
        assert not page.locator("#auth").input_value()
        assert not page.evaluate("window.sent")
        page.set_content("""
          <div><label for="project">Tell us more</label>
          <div class="ashby-application-form-question-description"><p>What did you lead?</p>
          <p>Describe the impact.</p></div><textarea required id="project"></textarea></div>
          <div><label for="second">Details</label><span id="hint">A separate question</span>
          <input id="second" aria-describedby="hint"></div>""")
        project, second = ashby_fields(page)
        assert project["label"] == "Tell us more" and project["required"]
        assert " ".join(project["description"].split()) == "What did you lead? Describe the impact."
        assert second["description"] == "A separate question"
        chrome.close()
        print("Chrome offline form check passed")


if __name__ == "__main__":
    main()
