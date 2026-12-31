"""Offline Chrome check with a fictional identity. All requests are intercepted."""
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import sync_playwright

from questions import ashby_fields
from browser import (
    CHROME_PROFILE_DIR, FillSession, deterministic_audit, fill, fill_answers,
    fill_choices, inspect_form, plan, set_field_value, text_plan,
)

ADDRESS = "https://job-boards.greenhouse.io/example/jobs/123"
HTML = """<form onsubmit="window.sent=true;return false">
<label>First Name *<input id="first"></label>
<label>Last Name<input value="existing" id="last"></label>
<label>Email<input type=email id="email"></label>
<label>Phone<input style="display:none"></label>
<label>Full name<input type=file></label>
<div class="field"><label for="resume">Resume/CV *</label><input id="resume" type="file" style="display:none"></div>
<div class="field"><label for="cover">Cover Letter</label><input id="cover" type="file"></div>
<div class="ashby-application-form-field-entry"><label class="ashby-application-form-question-title">Location</label>
<input id="loc" role="combobox" value="" oninput="document.getElementById('loc-list').hidden=false">
<div id="loc-list" role="listbox" hidden><div role="option" onclick="document.getElementById('loc').value='United States';this.parentElement.hidden=true">United States</div></div></div>
<fieldset class="ashby-application-form-input-radio-group"><label class="ashby-application-form-question-title">How did you hear about us?&nbsp;</label>
<div><input type="radio" id="src0" name="src"><label for="src0">News article</label></div>
<div><input type="radio" id="src1" name="src"><label for="src1">Job board</label></div></fieldset>
<fieldset class="ashby-application-form-input-radio-group"><label class="ashby-application-form-question-title">Work authorization</label>
<div><input type="radio" id="wa0" name="wa"><label for="wa0">Yes</label></div>
<div><input type="radio" id="wa1" name="wa"><label for="wa1">No</label></div></fieldset>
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
        assert not page.locator("#wa0").is_checked()
        groups = [dict(answer="https://example.org/demo",
                       forms=[dict(label=label,kind="text")])
                  for label in ("LinkedIn Profile", "Work authorization", "Not here")]
        approved = text_plan(page, groups)
        assert set(approved) == {"LinkedIn Profile"}
        assert not fill_answers(page, "greenhouse/example/123", groups, {})
        assert not page.locator("#link").input_value()
        assert fill_answers(page, "greenhouse/example/123", groups, approved) == ["LinkedIn Profile"]
        assert page.locator("#link").input_value() == "https://example.org/demo"
        assert not page.locator("#wa0").is_checked()
        assert not page.evaluate("window.sent")
        page.set_content("""
          <div><label for="project">Tell us more</label>
          <div class="ashby-application-form-question-description"><p>What did you lead?</p>
          <p>Describe the impact.</p></div><textarea required id="project"></textarea></div>
          <div><label for="second">Details</label><span id="hint">A separate question</span>
          <input id="second" aria-describedby="hint"></div>
          <fieldset class="ashby-application-form-input-radio-group">
          <label class="_required_">How did you hear about us?&nbsp;</label>
          <div><input type="radio" id="r0" name="r"><label for="r0">I'm a user</label></div>
          <div><input type="radio" id="r1" name="r"><label for="r1">Job board</label></div></fieldset>""")
        project, second, heard = ashby_fields(page)
        assert project["label"] == "Tell us more" and project["required"]
        assert " ".join(project["description"].split()) == "What did you lead? Describe the impact."
        assert second["description"] == "A separate question"
        assert heard["required"] and heard["options"] == ["I'm a user", "Job board"]
        chrome.close()

    with TemporaryDirectory() as tmp:
        profile_dir = Path(tmp) / CHROME_PROFILE_DIR
        resume_pdf = Path(tmp) / "Demo_Resume.pdf"
        resume_pdf.write_bytes(b"%PDF-1.4 demo")
        session = FillSession(headless=True, profile_dir=profile_dir)
        job = dict(id="greenhouse/example/123", company="Example", title="Engineer", url=ADDRESS)
        groups = [
            dict(answer="https://example.org/demo", forms=[dict(label="LinkedIn Profile", kind="text")]),
            dict(answer="United States", forms=[dict(label="Location", kind="text")]),
            dict(answer="Job board", forms=[dict(label="How did you hear about us?", kind="choice")]),
            dict(answer="Yes", forms=[dict(label="Work authorization", kind="choice")]),
            dict(answer=["Python", "SQL"], forms=[dict(label="Languages", kind="multi")]),
        ]
        route = lambda r: r.fulfill(body=HTML, content_type="text/html") if r.request.url == ADDRESS else r.abort()
        try:
            opened = session.open(job, values, groups, resume_path=resume_pdf, route=route)
            assert opened["active"] and opened["verified"] and opened["persistent"] and opened["preview"] is None
            before_audit, _ = session.audit(use_model=False)
            assert before_audit["summary"]["required_missing"] == 3
            assert {i["field"] for i in before_audit["issues"]} == {"First Name", "Resume/CV", "LinkedIn Profile"}
            by_field = {i["field"]: i for i in before_audit["issues"]}
            assert by_field["First Name"]["contact_key"] == "first_name" and by_field["First Name"]["saveable"]
            assert by_field["LinkedIn Profile"]["kind"] == "url" and by_field["LinkedIn Profile"]["saveable"]
            assert by_field["Resume/CV"]["kind"] == "file" and not by_field["Resume/CV"]["saveable"]
            previewed = session.preview(values, groups, resume_path=resume_pdf)["preview"]
            assert {c["key"] for c in previewed["contacts"]} == {"first_name", "email"}
            assert {a["label"] for a in previewed["answers"]} == {
                "LinkedIn Profile", "Location", "How did you hear about us?", "Work authorization"
            }
            assert any(a["label"] == "Work authorization" and a["sensitive"] for a in previewed["answers"])
            assert previewed["resume"] == {"label": "Resume/CV", "filename": "Demo_Resume.pdf"}
            assert {m["label"]: m["reason"] for m in previewed["manual"]} == {
                "Languages": "Choice field",
            }
            try:
                session.apply("wrong-token")
                raise AssertionError("Expected invalid token to fail")
            except ValueError:
                pass
            filled, after = session.apply(
                previewed["token"], contacts=["first_name"],
                answers=["LinkedIn Profile", "Location", "How did you hear about us?"],
                actions=[], resume=True,
            )
            assert filled == ["First name", "LinkedIn Profile", "Location", "How did you hear about us?", "Resume/CV (Demo_Resume.pdf)"]
            assert after["preview"] is None and after["filled"] == filled
            after_audit, after_status = session.audit(use_model=False)
            assert after_audit["summary"]["required_missing"] == 0 and after_audit["issues"] == []
            assert after_status["verification"] == after_audit
            try:
                session.apply(previewed["token"])
                raise AssertionError("Expected spent token to fail")
            except ValueError:
                pass
            second_preview = session.preview(values, groups, resume_path=resume_pdf)["preview"]
            assert [c["key"] for c in second_preview["contacts"]] == ["email"]
            assert [a["label"] for a in second_preview["answers"]] == ["Work authorization"]
            assert second_preview["resume"] is None
            resolved_email, _ = session.resolve_field("Email", "email", "fixed@example.invalid", contact_key="email")
            assert resolved_email == "Email"
            resolved_li, _ = session.resolve_field("LinkedIn Profile", "text", "https://linkedin.com/in/updated")
            assert resolved_li == "LinkedIn Profile"
            resolved_audit, _ = session.audit(use_model=False)
            assert resolved_audit["issues"] == []
            assert session._run(lambda: session._page.locator("#email").input_value()) == "fixed@example.invalid"
            assert session._run(lambda: session._page.locator("#link").input_value()) == "https://linkedin.com/in/updated"
            assert session.close() == {"active": False, "persistent": True}
            assert profile_dir.is_dir()
            reopened = session.open(job, values, groups, resume_path=resume_pdf, route=route)
            assert reopened["active"] and reopened["verified"]
            assert session.reset_profile() == {"active": False, "persistent": True}
            assert not profile_dir.exists()
        finally:
            session.close()
        gh_html = """<form>
          <fieldset class="phone-input"><legend>Phone</legend>
            <div class="select"><label for="country">Country*</label>
              <div class="select__value-container"><div class="select__single-value">United States +1</div>
                <input id="country" role="combobox" value=""></div></div>
            <label for="phone">Phone*</label><input id="phone" type="tel" required value="555-0100">
          </fieldset>
          <div class="file-upload" aria-required="true">
            <div id="upload-label-resume" class="upload-label">Resume/CV*</div>
            <label for="resume">Attach</label><input id="resume" type="file">
            <div class="file-upload__filename">Demo_Resume.pdf</div>
          </div>
          <div class="select"><label for="loc">Location (City)*</label>
            <input id="loc" role="combobox" aria-required="true" value=""></div>
          <div class="checkbox"><input id="consent" type="checkbox" required>
            <label for="consent">I consent to privacy processing</label></div>
          <div class="field"><label for="pitch">Short pitch</label>
            <textarea id="pitch" maxlength="20">12345678901234567890</textarea></div>
        </form>"""
        with sync_playwright() as pw:
            br = pw.chromium.launch(channel="chrome", headless=True)
            try:
                pg = br.new_page()
                pg.set_content(gh_html)
                gh_fields = inspect_form(pg)
                gh_summary, gh_issues = deterministic_audit(
                    gh_fields, expected_values={"Short pitch": "12345678901234567890extra"}
                )
                assert [f["label"] for f in gh_fields] == [
                    "Resume/CV", "Short pitch", "Country", "Phone", "Location (City)", "I consent to privacy processing"
                ]
                pitch_field = next(f for f in gh_fields if f["label"] == "Short pitch")
                assert pitch_field["max_length"] == 20
                assert gh_summary == {"total": 6, "filled": 4, "required_missing": 2, "optional_empty": 0}
                assert {i["field"] for i in gh_issues} == {"Location (City)", "I consent to privacy processing", "Short pitch"}
                yesno_html = """<div class="ashby-application-form-field-entry">
                  <label class="_required_f7cvd_91 ashby-application-form-question-title">Are you based in a US or equivalent timezone?</label>
                  <div role="group" class="ashby-application-form-input-yesno">
                    <button type="button" class="ashby-application-form-input-yesno-option" aria-pressed="false" data-option="yes">Yes</button>
                    <button type="button" class="ashby-application-form-input-yesno-option" aria-pressed="false" data-option="no">No</button>
                    <input type="checkbox" tabindex="-1">
                  </div>
                </div>
                <script>
                  document.querySelectorAll('.ashby-application-form-input-yesno-option').forEach(b => {
                    b.onclick = () => {
                      b.parentElement.querySelectorAll('button').forEach(x => x.setAttribute('aria-pressed', 'false'));
                      b.setAttribute('aria-pressed', 'true');
                    };
                  });
                </script>"""
                pg2 = br.new_page()
                pg2.route("https://jobs.ashbyhq.com/demo/00000000-0000-4000-8000-000000000001/application",
                          lambda r: r.fulfill(status=200, content_type="text/html", body=yesno_html))
                pg2.goto("https://jobs.ashbyhq.com/demo/00000000-0000-4000-8000-000000000001/application")
                yn_before = inspect_form(pg2)
                assert len(yn_before) == 1 and yn_before[0]["required"] and not yn_before[0]["filled"]
                assert yn_before[0]["options"] == ["Yes", "No"]
                yn_groups = [{"id": 9, "answer": "Yes", "forms": [{"label": "Are you based in a US or equivalent timezone?", "kind": "choice"}]}]
                yn_filled = fill_choices(pg2, "ashby/demo/00000000-0000-4000-8000-000000000001", yn_groups,
                                         {"Are you based in a US or equivalent timezone?": "Yes"})
                assert yn_filled == ["Are you based in a US or equivalent timezone?"]
                yn_after = inspect_form(pg2)
                assert yn_after[0]["filled"] and yn_after[0]["value"] == "Yes"
                set_field_value(pg2, "ashby/demo/00000000-0000-4000-8000-000000000001",
                                "Are you based in a US or equivalent timezone?", "radio", "No")
                assert inspect_form(pg2)[0]["value"] == "No"
            finally:
                br.close()
    print("Chrome offline form check passed")


if __name__ == "__main__":
    main()
