"""Conservative early-career role checks shared by company adapters."""
from __future__ import annotations

import re

from bs4 import BeautifulSoup

from job_bot.utils.feed_normalization import clean_feed_text


TECHNICAL = re.compile(
    r"\b(?:software|developer|firmware|embedded|swe|sre|devops|devsecops|sdet|"
    r"front ?end|back ?end|full ?stack|programmer|test automation|applied scientist|"
    r"site reliability|(?:platform|cloud|network|systems?) engineer\w*|"
    r"data (?:scien\w*|engineer\w*|analy\w*)|analytics|business intelligence|"
    r"machine learning|artificial intelligence|computer vision|\bai\b|\bml\b|"
    r"product (?:manager|management|design\w*)|technical (?:program|project) (?:manager|management)|"
    r"it|information technology|cyber ?security|information security|offensive security|"
    r"security (?:engineer\w*|analyst|risk management)|systems? administrat\w*|technical support|"
    r"quant(?:itative)? (?:research\w*|trad\w*|develop\w*)|"
    r"(?:business|business systems|financial|product|risk) analyst|"
    r"hardware|electrical|electronics|fpga|asic|rtl|vlsi|silicon|semiconductor|"
    r"chip design|logic design|design verification|robotics|"
    r"ux|ui|user experience|user interface|interaction design)\b", re.I,
)
EXCLUDED = re.compile(
    r"\b(?:senior|sr|staff|principal|lead|director|head|vice president|vp|"
    r"recruit\w*|marketing|partnerships?|accounting|sales|human resources|"
    r"talent acquisition|customer success|business development|physical security|"
    r"facilities|building maintenance|high school|talent community|talent pool)\b", re.I,
)
INTERN = re.compile(r"\b(?:intern(?:ship)?s?|co ?op|coop)\b", re.I)
GRAD = re.compile(r"\b(?:(?:new(?: college)?|recent|university|college) grad(?:uate)?s?|entry level|early career)\b", re.I)


def words(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", " ", clean_feed_text(value).casefold()).strip()


def career_track(title: str) -> str | None:
    text = words(title)
    if EXCLUDED.search(text):
        return None
    if re.search(r"\b(?:manager|management)\b", text) and not re.search(
        r"\b(?:product|technical (?:program|project)|security risk) (?:manager|management)\b", text,
    ):
        return None
    intern, grad = bool(INTERN.search(text)), bool(GRAD.search(text))
    if intern and grad:
        return None  # Ambiguous posting spanning two tracks.
    return "internship" if intern else "new_grad" if grad else None


def technical_title(title: str) -> bool:
    text = words(title)
    return not EXCLUDED.search(text) and bool(TECHNICAL.search(text))


def requires_experience(description: str) -> bool:
    """Reject explicit required professional experience, not company boilerplate."""
    text = BeautifulSoup(description, "html.parser").get_text("\n") if "<" in description else description
    for sentence in re.split(r"[.!?;\n]", text):
        if re.search(r"\b(?:preferred|desired|nice to have|not required)\b", sentence, re.I):
            continue
        if re.search(
            r"\b(?:[2-9]|[1-9]\d+)\s*(?:\+|[-–]\s*\d+)?\s+years?\s+(?:of\s+)?"
            r"(?:professional|industry|full[- ]time|work)\s+experience\b", sentence, re.I,
        ):
            return True
    return False


def incompatible_requirements(description: str) -> bool:
    """Check explicit exclusions and required experience in new company adapters."""
    text = BeautifulSoup(description, "html.parser").get_text("\n")
    if re.search(r"\bnot (?:a |an )?(?:new[ -]grad(?:uate)?|internship)\b|\btalent (?:pool|community)\b", text, re.I):
        return True
    # Requirements following a Preferred Qualifications heading are optional.
    required = re.split(r"preferred qualifications", text, flags=re.I)[0]
    for line in re.split(r"[\n;]", required):
        line = re.sub(r"(\d)\s*[-–]\s*(\d)", r"\1-\2", line)
        if re.search(r"\b(?:preferred|desired|nice to have|not required)\b", line, re.I):
            continue
        # A graduate degree can be an explicit alternative to industry tenure.
        if re.search(r"\bdegree\b.{0,100}\bor\s+(?:[2-9]|[1-9][0-9]+)\s*\+?\s+years?\s+of\s+(?:industry|professional)\s+experience\b", line, re.I):
            continue
        if re.search(r"(?<![\w–-])(?:[2-9]|[1-9][0-9]+)\s*(?:\+|[-–]\s*\d+)?\s+years?\s+(?:of\s+)?(?:[\w/-]+\s+){0,6}experience\b", line, re.I):
            return True
    return False
