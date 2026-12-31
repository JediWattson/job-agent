"""Local profile import. Contact details stay separate from the model input."""
import json
import os
from pathlib import Path
import re
import subprocess

import inference
import resume_facts

RESUME_DIR = "resume-files"
MAX_UPLOAD = 8_000_000
ALLOWED_RESUME_SUFFIXES = frozenset({".pdf", ".docx", ".txt"})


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
    fields = {key: str(profile.get(key, "")).strip() for key in ("first_name", "last_name", "email", "phone", "city", "country")}
    if not fields["country"]:
        facts = profile.get("resume_facts") or {}
        if isinstance(facts, dict):
            fields["country"] = str(facts.get("country", "")).strip()
    fields["full_name"] = " ".join([fields["first_name"], fields["last_name"]]).strip()
    return {k: v for k, v in fields.items() if v}


def experience(data):
    path = data / "resume.txt"
    return inference.bullets(path.read_text()) if path.exists() else []


def _safe_resume_name(filename):
    base = Path(str(filename or "")).name
    suffix = Path(base).suffix.lower()
    if suffix not in ALLOWED_RESUME_SUFFIXES:
        raise ValueError("Choose a PDF, DOCX, or TXT résumé file to keep for form uploads.")
    stem = re.sub(r"[^A-Za-z0-9 ._()-]+", "", Path(base).stem).strip(" .")
    stem = re.sub(r"\s+", " ", stem)[:100] or "resume"
    return stem + suffix


def resume_file(data):
    folder = Path(data) / RESUME_DIR
    if not folder.is_dir():
        return None
    for entry in sorted(folder.iterdir()):
        if entry.is_file() and not entry.name.startswith(".") and entry.suffix.lower() in ALLOWED_RESUME_SUFFIXES:
            return entry
    return None


def resume_file_info(data):
    path = resume_file(data)
    if path is None:
        return None
    return {"name": path.name, "size": path.stat().st_size}


def save_resume_file(data, filename, raw):
    if not raw:
        raise ValueError("The selected résumé file is empty.")
    if len(raw) > MAX_UPLOAD:
        raise ValueError("Choose a résumé under 8 MB.")
    name = _safe_resume_name(filename)
    folder = Path(data) / RESUME_DIR
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    target = (folder / name).resolve()
    if target.parent != folder.resolve():
        raise ValueError("Invalid résumé filename")
    temp = folder / ".upload.new"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(raw)
    for existing in list(folder.iterdir()):
        if existing != temp and existing.is_file():
            existing.unlink(missing_ok=True)
    temp.replace(target)
    os.chmod(target, 0o600)
    return {"name": target.name, "size": len(raw)}


def remove_resume_file(data):
    folder = Path(data) / RESUME_DIR
    if not folder.is_dir():
        return False
    removed = False
    for existing in list(folder.iterdir()):
        if existing.is_file():
            existing.unlink(missing_ok=True)
            removed = True
    return removed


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
