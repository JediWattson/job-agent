"""Fill reviewed contact details and matching text answers on a verified, user-selected application."""
import re
from urllib.parse import urlsplit

LABELS = {
    "first_name": r"first name|given name",
    "last_name": r"last name|family name|surname",
    "full_name": r"full name|name",
    "phone": r"phone|phone number|mobile phone|mobile number",
    "email": r"email|e-mail|email address",
}


def verified(url, job_id):
    source, board, key = job_id.split("/")
    u = urlsplit(url)
    if u.scheme != "https" or not re.fullmatch(r"[a-zA-Z0-9_-]+", board):
        return False
    if source == "greenhouse" and key.isdigit():
        return (u.netloc in ("job-boards.greenhouse.io", "boards.greenhouse.io")
                and u.path.rstrip("/") == f"/{board}/jobs/{key}")
    if source == "ashby" and re.fullmatch(r"[0-9a-f-]{36}", key):
        return (u.netloc == "jobs.ashbyhq.com"
                and u.path.rstrip("/").lower() == f"/{board.lower()}/{key}/application")
    return False


def plan(page, values):
    """Ambiguous, prefilled, hidden and non-contact inputs stay untouched."""
    fields = {}
    for key, pattern in LABELS.items():
        if key not in values:
            continue
        label = re.compile(r"^\s*(?:" + pattern + r")\s*\*?\s*$", re.I)
        control = page.get_by_role("textbox", name=label)
        if control.count() != 1 or not control.is_visible() or not control.is_editable():
            continue
        if not control.evaluate("e => e.tagName === 'INPUT' && ['text','tel','email'].includes(e.type)"):
            continue
        if not control.input_value():
            fields[key] = control
    return fields


def fill(page, job_id, values, approved):
    filled = []
    for key, field in plan(page, values).items():
        if key not in approved:
            continue
        if not verified(page.url, job_id):
            raise ValueError("Application address changed. Stopped filling.")
        if not field.input_value():
            field.fill(values[key], timeout=3000)
            filled.append(key)
    return filled


def text_plan(page, groups):
    """Only use exact, unique text controls on a previously scanned listing."""
    fields = {}
    for group in groups:
        q = group["forms"][0]
        if not group["answer"] or q["kind"] != "text":
            continue
        label = q["label"]
        if re.search(r"authoriz|sponsor|citizen|visa|eligib|certify|confirm|consent|attest|legal name", label, re.I):
            continue
        control = page.get_by_role("textbox", name=re.compile(
            r"^\s*" + re.escape(label) + r"\s*\*?\s*$", re.I))
        if control.count() != 1 or not control.is_visible() or not control.is_editable():
            continue
        if not control.evaluate("""e => e.tagName === 'TEXTAREA' ||
                (e.tagName === 'INPUT' && ['text','url'].includes(e.type))"""):
            continue
        if not control.input_value():
            fields[label] = (control, group["answer"])
    return fields


def fill_answers(page, job_id, groups, approved):
    completed = []
    for key, (field, value) in text_plan(page, groups).items():
        if key not in approved or approved[key][1] != value:
            continue
        if not verified(page.url, job_id):
            raise ValueError("Application address changed. Stopped filling.")
        if not field.input_value():
            field.fill(value, timeout=3000)
            completed.append(key)
    return completed


def review(job, values, path):
    from playwright.sync_api import sync_playwright

    if not verified(job["url"], job["id"]):
        raise ValueError("Only direct Greenhouse and Ashby forms are supported. Use the listing link manually.")
    from questions import Bank
    groups = [g for g in Bank(path).groups({job["id"]}) if g["answer"]]
    if not values and not groups:
        raise ValueError("Run job-agent start to set up a profile or answer application questions.")
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel="chrome", headless=False)
        try:
            page = chrome.new_page(accept_downloads=False)
            page.goto(job["url"], wait_until="domcontentloaded", timeout=45000)
            input("Open the application section in Chrome, then return here and press Enter to preview. ")
            if not verified(page.url, job["id"]):
                raise ValueError("Application URL changed. No data entered.")
            fields = plan(page, values)
            answers = text_plan(page, groups)
            for group in groups:
                label = group["forms"][0]["label"]
                if label not in answers:
                    print("Manual review", repr(label), repr(group["answer"]))
            if fields or answers:
                print(job["company"], job["title"], page.url)
                for key in fields:
                    print(key, values[key])
                for label, (_, answer) in answers.items():
                    print(repr(label), repr(answer))
                print("The site may receive these values immediately. No files or declarations are filled.")
                if input("Type FILL to enter only these values, or Enter to skip. ") == "FILL":
                    completed = fill(page, job["id"], values, fields)
                    completed += fill_answers(page, job["id"], groups, answers)
                    print("Filled", ", ".join(completed) or "nothing")
            else:
                print("No supported empty fields recognized.")
            input("Review and finish manually in Chrome. Press Enter here to close the browser. ")
        finally:
            chrome.close()
