"""Keep just the résumé facts used to answer unambiguous application fields."""
import calendar
import re
from datetime import date


def extract(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    header = " | ".join(lines[:4])
    facts = {}
    location = re.search(r"(?:^|\|)\s*([A-Za-z .'-]+(?:,\s*[A-Za-z .'-]+)?),\s*"
                         r"(?:United States(?: of America)?|U\.?S\.?A?\.?)\s*(?=\||$)", header, re.I)
    if location:
        facts["country"] = "United States"
        facts["location"] = location[0].strip(" |")
    zone = re.search(r"\b(?:Eastern|Central|Mountain|Pacific) (?:Standard |Daylight )?Time\b", header, re.I)
    if zone:
        facts["timezone"] = zone[0]

    for key, pattern in {
        "linkedin": r"linkedin\.com/in/[\w-]+",
        "github": r"github\.com/[\w-]+",
        "x": r"(?:twitter|x)\.com/[\w]+",
    }.items():
        match = re.search(r"(?<![\w.-])(?:https?://)?(?:www\.)?(" + pattern +
                          r")/?(?=$|[\s|,)])", text, re.I)
        if match:
            facts[key] = "https://" + match[1]

    # Match dated employer headings. Use the actual end date, never the first
    # company mentioned in a bullet, client list, education or project section.
    positions = []
    inside = False
    for line in lines:
        if re.fullmatch(r"(?:(?:professional|work|employment|relevant) )?(?:experience|history)", line, re.I):
            inside = True
            continue
        if not inside:
            continue
        if re.search(r"^(?:education|.*projects|.*skills|certifications)$", line, re.I):
            break
        heading = re.fullmatch(
            r"([^|•]{2,90}?)\s+[—–-]\s+([^|]+?)\s*\|\s*"
            r"[A-Za-z]{3,9}\s+\d{4}\s*[—–-]\s*(present|current|[A-Za-z]{3,9}\s+\d{4})",
            line, re.I)
        if not heading:
            continue
        company, title, end = heading.groups()
        active = end.lower() in {"present", "current"}
        if active:
            period = (9999, 12)
        else:
            months = list(calendar.month_abbr)
            if end[:3].title() not in months:
                continue
            period = int(end[-4:]), months.index(end[:3].title())
            if period > (date.today().year, date.today().month):
                continue
        positions.append((period, company.strip(), title.strip(), active, line))
    if positions:
        positions.sort(reverse=True)
        if len(positions) == 1 or positions[0][0] != positions[1][0]:
            _, employer, title, active, line = positions[0]
            facts.update(latest=employer, latest_title=title, employment=line)
            if active:
                facts.update(current=employer, current_title=title)
    summary = re.search(r"(?im)^professional summary\s*\n(.+?)(?:\n\s*\n|\Z)", text, re.S)
    if summary:
        facts["summary"] = " ".join(summary[1].split())[:600]
    return facts


def answer(q, profile):
    """Only return answers supported by a specific field, never legal status."""
    text = q["label"].strip(" *?:.").casefold()
    facts = profile.get("resume_facts", {})
    if q["kind"] == "multi":
        return None
    country = facts.get("country")
    if q.get("alias") == "preferred name":
        # Display the default as such, rather than claiming the résumé states a preference.
        return profile.get("first_name"), "First name on résumé · editable default"
    if q.get("alias") == "current or latest employer":
        return facts.get("latest"), facts.get("employment")
    if q.get("alias") == "current employer" or re.fullmatch(
            r"(?:your )?current (company|employer)(?: \(if applicable\))?", text):
        return facts.get("current"), facts.get("employment")
    if text in {"current title", "current job title", "current position"}:
        return facts.get("current_title"), facts.get("employment")
    if q.get("alias") == "country of residence" or text in {
            "country", "country of residence", "what country are you based in",
            "in which country are you based", "what country do you live in"}:
        return country, facts.get("location")
    if text in {"what country and time zone are you based in", "country and time zone"}:
        if country and facts.get("timezone"):
            return country + ", " + facts["timezone"], "Location and time zone on résumé"
    if text in {"are you based in a us or equivalent timezone", "are you based in a us time zone"}:
        if country == "United States":
            return "Yes", facts["location"]
    if q.get("alias") in {"github", "linkedin", "github username", "x"}:
        key = q["alias"]
        value = facts.get(key.split()[0])
        if key == "github username" and value:
            value = value.rsplit("/", 1)[-1]
        return value, "Profile URL on résumé"
    return None


def apply(group, profile):
    if group["answer"] is not None or group.get("suppressed"):
        return
    facts = profile.get("resume_facts", {})
    for q in group["forms"]:
        match = answer(q, profile)
        if match and match[0] and (not q["options"] or match[0] in q["options"]):
            group.update(answer=match[0], evidence=match[1])
            return
    q = group["forms"][0]
    text = q["label"].casefold()
    if "country and time zone" in text and facts.get("country"):
        group.update(prefix=facts["country"] + ", ", hint="Your country is known. Add your time zone.")
    elif text.startswith("current company") and facts.get("latest") and not facts.get("current"):
        group["hint"] = "Last listed position ended. " + facts["employment"]
    elif text.startswith("anything else you'd like to share") and facts.get("summary"):
        group["suggestion"] = facts["summary"]
