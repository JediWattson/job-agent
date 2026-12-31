"""Local profile import. Contact details stay separate from the model input."""
import json
from pathlib import Path
import re
import subprocess

import inference
import resume_facts


def extract(text):
    lines = [s.strip() for s in text.splitlines() if s.strip()]
    name = lines[0].split() if lines else []
    email = re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", text)
    phone = re.search(r"(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}", text)
    experience = inference.bullets(text)
    if not experience:
        raise ValueError("No usable experience bullets in the PDF")
    profile = {"first_name": name[0] if len(name) == 2 else "",
               "last_name": name[-1] if len(name) == 2 else "",
               "email": email[0] if email else "", "phone": phone[0] if phone else "",
               "resume_facts": resume_facts.extract(text),
               "work_authorization": None, "needs_sponsorship": None}
    return profile, experience


def import_pdf(data, source):
    profile_path, resume = data / "profile.json", data / "resume.txt"
    if profile_path.exists() or resume.exists():
        raise ValueError("Existing profile or résumé. Edit the files in .local to avoid overwriting them.")
    text = subprocess.check_output(["pdftotext", "-layout", str(Path(source).resolve()), "-"], text=True)
    profile, bullets = extract(text)
    profile_path.write_text(json.dumps(profile, indent=2) + "\n")
    resume.write_text("".join("- " + line + "\n" for line in bullets))


def contact(data):
    path = data / "profile.json"
    profile = json.loads(path.read_text()) if path.exists() else {}
    fields = {key: profile.get(key, "").strip() for key in ("first_name","last_name","email","phone")}
    fields["full_name"] = " ".join([fields["first_name"], fields["last_name"]]).strip()
    return {k: v for k, v in fields.items() if v}


def experience(data):
    path = data / "resume.txt"
    return inference.bullets(path.read_text()) if path.exists() else []


def parse_upload(filename, raw):
    """Convert local files to editable text, never execute embedded content."""
    from io import BytesIO
    from zipfile import ZipFile, BadZipFile
    from xml.etree import ElementTree as ET
    suffix = Path(filename).suffix.lower()
    try:
        if suffix == ".pdf":
            text = subprocess.run(["pdftotext", "-layout", "-", "-"], input=raw,
                                  capture_output=True, check=True, timeout=12).stdout.decode()
        elif suffix == ".docx":
            with ZipFile(BytesIO(raw)) as archive:
                if archive.getinfo("word/document.xml").file_size > 5_000_000:
                    raise ValueError("Word document too large")
                doc = ET.fromstring(archive.read("word/document.xml"))
                text = "\n".join("".join(t.text or "" for t in p.iterfind(".//{*}t"))
                                 for p in doc.iterfind(".//{*}p"))
        elif suffix in {".txt", ".md"}:
            text = raw.decode("utf-8-sig")
        else:
            raise ValueError("Choose a PDF, DOCX or plain text résumé")
    except (OSError, subprocess.SubprocessError, UnicodeError, BadZipFile, KeyError, ET.ParseError) as exc:
        raise ValueError("Could not read this résumé. Try a text file or paste the experience.") from exc
    if not text.strip():
        raise ValueError("No readable text. Paste the experience instead.")
    profile, lines = extract(text)
    return {"profile":profile, "resume":"\n".join("- " + s for s in lines)}
