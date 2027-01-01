"""Read public job listings. No candidate or search data goes into a request."""
import html
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

import requests

def plain(value):
    value = html.unescape(value)
    value = re.sub(r"(?i)</(?:li|p|div|h[1-6])>|<br\s*/?>", "\n", value)
    return re.sub(r"\s*\n\s*", "\n", html.unescape(re.sub(r"<[^>]+>", "", value))).strip()


def annual(text):
    """Identify likely US salary ranges, ignoring small amounts and equity."""
    amount = r"\$\s*([\d,]+(?:\.\d+)?\s*[kK]?)"
    match = re.search(amount + r"\s*(?:-|–|—|to)\s*" + amount, text)
    if not match:
        return "", 0
    low, high = [int(float(n.strip().strip('kK').replace(',', '')) *
                     (1000 if n.strip().lower().endswith("k") else 1)) for n in match.groups()]
    if 20000 <= low <= high <= 2000000:
        return f"${low:,} – ${high:,}", high
    return "", 0


def fetch(source, board):
    ashby = source == "ashby"
    url = (f"https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true"
           if ashby else f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true")
    r = requests.get(url, timeout=(6, 18))
    r.raise_for_status()
    items = []
    for j in r.json()["jobs"]:
        if not j.get("isListed", True):
            continue
        if ashby:
            location = " · ".join(dict.fromkeys([j.get("location") or ""] +
                [loc.get("location") or "" for loc in j.get("secondaryLocations", [])]))
            if (j.get("workplaceType") == "Remote" or (not j.get("workplaceType") and j.get("isRemote"))) and "remote" not in location.lower():
                location += " · Remote"
            desc = j.get("descriptionPlain") or ""
            link = j["applyUrl"]
            comp = j.get("compensation") or {}
            pay = comp.get("compensationTierSummary") or ""
            ceiling = max([c["maxValue"] for tier in comp.get("compensationTiers", [])
                for c in tier.get("components", []) if c.get("currencyCode") == "USD"
                and c.get("compensationType") == "Salary" and c.get("interval") == "1 YEAR"
                and c.get("maxValue")] or [0])
        else:
            location = j["location"]["name"]
            desc = plain(j.get("content", ""))
            link = j["absolute_url"]
            pay, ceiling = annual(desc)
        if urlparse(link).scheme != "https" or not urlparse(link).hostname:
            continue
        items.append(dict(id=f"{source}/{board}/{j['id']}", source=f"{source}/{board}",
            company=j.get("company_name") or board.title(), title=j["title"], location=location,
            url=link, description=desc[:40000], pay=pay, ceiling=ceiling,
            date=(j.get("publishedAt") or j.get("first_published") or "")[:10]))
    return items


def refresh(old, sources):
    by_source = {}
    errors = []
    with ThreadPoolExecutor(5) as pool:
        pending = {pool.submit(fetch, src, name): f"{src}/{name}"
                   for src, names in sources.items() for name in names}
        for future in as_completed(pending):
            key = pending[future]
            try:
                by_source[key] = future.result()
            except Exception as exc:
                errors.append(f"{key} ({type(exc).__name__})")
                by_source[key] = [dict(j, stale=True) for j in old if j["source"] == key]
    return [job for jobs in by_source.values() for job in jobs], sorted(errors)


US_REGION_ALIASES = frozenset({"us", "usa", "u.s.", "u.s.a.", "united states", "united states of america"})
US_STATE_CODE_RE = re.compile(
    r"(?:,\s*|\s[-/|]\s*|\()(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)(?=$|[\s,;|)/·-])"
)
US_PLACE_RE = re.compile(
    r"(?<!\w)(?:"
    r"u\.s\.a?\.?|united\s+states|us-remote|remote-us|remote\s*\(\s*us\s*\)|"
    r"alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|hawaii|"
    r"idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|"
    r"minnesota|mississippi|missouri|montana|nebraska|nevada|new\s+hampshire|new\s+jersey|"
    r"new\s+mexico|new\s+york|north\s+carolina|north\s+dakota|ohio|oklahoma|oregon|pennsylvania|"
    r"rhode\s+island|south\s+carolina|south\s+dakota|tennessee|texas|utah|vermont|virginia|"
    r"washington|west\s+virginia|wisconsin|wyoming|district\s+of\s+columbia|"
    r"san\s+francisco|bay\s+area|silicon\s+valley|nyc|manhattan|brooklyn|seattle|bellevue|"
    r"austin|boston|chicago|los\s+angeles|denver|boulder|miami|atlanta|dallas|houston|phoenix|"
    r"philadelphia|san\s+diego|san\s+jose|palo\s+alto|mountain\s+view|menlo\s+park|sunnyvale|"
    r"salt\s+lake\s+city|minneapolis|raleigh|durham|charlotte|nashville|pittsburgh|detroit|portland"
    r")(?!\w)",
    re.I,
)


def terms(value):
    return [s.strip().lower() for s in value.split(",") if s.strip()]


def contains(text, term):
    return bool(re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text, re.I))


def matches_region(location, region):
    if contains(location, region):
        return True
    if region in US_REGION_ALIASES:
        if US_PLACE_RE.search(location):
            return True
        if US_STATE_CODE_RE.search(location):
            # Guard against "Toronto, CA" / "Montreal, CA" style country-code Canada listings.
            if not re.search(r"\b(?:canada|toronto|vancouver|montreal|ottawa|calgary|waterloo)\b", location, re.I):
                return True
    return False


def rank(job, profile):
    title = job["title"].lower()
    if any(x in title for x in terms(profile["exclude"])):
        return
    roles = terms(profile["roles"])
    if roles and not any(x in title for x in roles):
        return
    raw_location = job["location"]
    location = raw_location.lower()
    regions = terms(profile["regions"])
    if regions and not any(matches_region(raw_location, r) for r in regions):
        return
    if profile["remote"] and "remote" not in location:
        return
    pay_review = bool(profile["floor"] and job["ceiling"] < profile["floor"])
    text = title + " " + job["description"].lower()
    hits = [s for s in terms(profile["skills"]) if contains(text, s)]
    score = len(hits) + 2 * sum(contains(title, s) for s in hits)
    return dict(job, hits=hits, score=score, pay_review=pay_review)
