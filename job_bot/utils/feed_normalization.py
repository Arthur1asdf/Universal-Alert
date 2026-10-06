from __future__ import annotations

import html
import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit


# This policy is independently adapted from the deterministic URL and location
# rules used by GodlyDonuts/keryx. It deliberately sanitizes links without
# fetching arbitrary application destinations.
_US_STATE_CODES = (
    "AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|"
    "MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC"
)
_US_STATE_NAMES = (
    "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|"
    "Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|"
    "Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|"
    "New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|"
    "Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|"
    "Vermont|Virginia|Washington|West Virginia|Wisconsin|Wyoming|District of Columbia"
)
_EXPLICIT_US = re.compile(
    rf"(?:\bUnited States\b|\bUSA\b|\bU\.S\.\b|\bUS\b|"
    rf"\bNYC\b|\bSF\b|\b(?:{_US_STATE_NAMES})\b)",
    re.IGNORECASE,
)
# Keep state abbreviations case-sensitive: case-insensitive `IN` and `OR` would turn
# ordinary prose such as "remote in Canada" into false U.S. evidence.
_US_STATE_CODE = re.compile(rf"(?:,\s*|\b)(?:{_US_STATE_CODES})\b")
_FOREIGN = re.compile(
    r"\b(?:Canada|Canadian|Toronto|Vancouver|Montreal|Calgary|Ottawa|Edmonton|Kitchener|"
    r"United Kingdom|UK|London|India|Germany|France|Ireland|Poland|Singapore|Australia|"
    r"Netherlands|Spain|Sweden|(?<!New\s)Mexico|Brazil|China|Japan|Taiwan|Israel|Italy|"
    r"Vietnam|Philippines|Pakistan|Bangladesh|Indonesia|Malaysia|Thailand|South Korea|"
    r"New Zealand|Portugal|Romania|Ukraine|Russia|Austria|Belgium|Denmark|Finland|Norway|"
    r"Switzerland|Czechia|Czech Republic|Hungary|Greece|Turkey|United Arab Emirates|UAE|"
    r"South Africa|Argentina|Chile|Colombia|Peru)\b",
    re.IGNORECASE,
)
_CANADIAN_PROVINCE = re.compile(r"(?:,\s*|\b)(?:AB|BC|MB|NB|NL|NS|NT|NU|ON|PE|QC|SK|YT)\b")
_FOREIGN_URL = re.compile(
    r"(?:[-_/](?:canada|india|united-kingdom|uk|germany|france|singapore|australia)(?:[-_/]|$)|"
    r"(?:CAD|CAN)[-_]Remote)",
    re.IGNORECASE,
)
_GENERIC_TRUSTED_LOCATION = re.compile(
    r"^(?:remote|hybrid|virtual|multiple locations?|various locations?|not specified|nationwide)$",
    re.IGNORECASE,
)

# Some aggregators occasionally attach a U.S. state abbreviation to a foreign
# city. A location like ``Dresden, TN`` therefore looks valid in isolation even
# when the role title says ``... - Germany``. Recognize only explicit title-like
# location suffixes; a U.S.-based role that merely supports an APAC product must
# remain eligible.
_FOREIGN_ROLE_COUNTRIES = (
    r"Argentina|Australia|Austria|Bangladesh|Belarus|Belgium|Bolivia|Brazil|Bulgaria|"
    r"Cambodia|Cameroon|Canada|Chile|China|Colombia|Costa Rica|Croatia|Cyprus|"
    r"Czechia|Czech Republic|Denmark|Ecuador|Egypt|Estonia|Ethiopia|Finland|France|"
    r"Germany|Ghana|Greece|Hong Kong|Hungary|Iceland|India|Indonesia|Iran|Iraq|Ireland|"
    r"Israel|Italy|Japan|Kazakhstan|Kenya|Kuwait|Latvia|Lebanon|Lithuania|Luxembourg|"
    r"Malaysia|Malta|Mexico|Moldova|Monaco|Mongolia|Montenegro|Morocco|Myanmar|Nepal|"
    r"Netherlands|New Zealand|Nigeria|North Korea|North Macedonia|Norway|Oman|Pakistan|"
    r"Panama|Paraguay|Peru|Philippines|Poland|Portugal|Qatar|Romania|Russia|Saudi Arabia|"
    r"Serbia|Singapore|Slovakia|Slovenia|South Africa|South Korea|Spain|Sri Lanka|"
    r"Sweden|Switzerland|Taiwan|Thailand|Tunisia|Turkey|Ukraine|United Arab Emirates|"
    r"UAE|United Kingdom|UK|Uruguay|Venezuela|Vietnam"
)
_FOREIGN_ROLE_LOCATION = re.compile(
    rf"(?:^|[-–—,:]|\(|\[|\b(?:in|based\s+in|located\s+in|location\s*[:=-])\s+)"
    rf"\s*(?:{_FOREIGN_ROLE_COUNTRIES})"
    rf"(?:\s*\)|\s*\]|\s*[-–—,/]+\s*(?:remote|hybrid|onsite|on-site))?\s*$",
    re.IGNORECASE,
)

_IDENTITY_QUERY_KEYS = frozenset(
    {
        "gh_jid",
        "id",
        "jid",
        "job",
        "job_id",
        "job_posting_id",
        "jobid",
        "jobpostingid",
        "opportunityid",
        "pid",
        "position",
        "position_id",
        "positionid",
        "posting_id",
        "req",
        "req_id",
        "reqid",
        "requisition_id",
        "requisitionid",
    }
)
_HOST_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_QUERY_VALUE = re.compile(r"^[A-Za-z0-9._~-]{1,200}$")
_PERCENT_ESCAPE = re.compile(r"%[0-9A-Fa-f]{2}")
_DANGEROUS_ESCAPE = re.compile(r"%(?:0[0-9A-Fa-f]|1[0-9A-Fa-f]|2[35fF]|3[fF]|40|5[cC]|7[fF])")
_BLOCKED_SUFFIXES = (
    ".example",
    ".corp",
    ".home",
    ".home.arpa",
    ".internal",
    ".invalid",
    ".intranet",
    ".lan",
    ".local",
    ".localhost",
    ".onion",
    ".private",
    ".test",
)
# These public destinations remain usable; publishers add a caution beside them.
_CAUTION_HOSTS = frozenset({
    "docs.google.com", "forms.gle", "drive.google.com", "dropbox.com",
    "typeform.com", "jotform.com", "bit.ly", "buff.ly", "cutt.ly", "goo.gl",
    "is.gd", "lnkd.in", "linktr.ee", "t.co", "ow.ly", "rb.gy",
    "rebrand.ly", "shorturl.at", "tinyurl.com",
})
_DOWNLOAD_SUFFIXES = (
    ".app",
    ".dmg",
    ".docm",
    ".exe",
    ".iso",
    ".jar",
    ".msi",
    ".pkg",
    ".scr",
    ".xlsm",
    ".zip",
)
_AGGREGATOR_APPLICATION_HOSTS = frozenset(
    {
        "jobright.ai",
        "www.jobright.ai",
        "simplify.jobs",
        "www.simplify.jobs",
        "speedyapply.com",
        "www.speedyapply.com",
    }
)
@dataclass(frozen=True)
class SafeUrl:
    url: str
    host: str
    reason: str | None = None


def needs_application_link_warning(url: str) -> bool:
    """Flag form, file-sharing, and shortener hosts without rejecting their URLs."""
    try:
        host = (urlsplit(url).hostname or "").casefold().rstrip(".")
    except ValueError:
        return False
    return any(host == domain or host.endswith(f".{domain}") for domain in _CAUTION_HOSTS)


def clean_feed_text(value: object) -> str:
    text = html.unescape(str(value or ""))
    text = re.sub(r"!\[[^]]*]\([^)]*\)", "", text)
    text = re.sub(r"\[([^]]+)]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(text.replace("|", "/").split()).strip(" .")


def sanitize_application_url(value: str) -> SafeUrl:
    raw = value.strip()
    if not raw or len(raw) > 4_096:
        return SafeUrl("", "", "empty-or-oversized")
    if any(ord(character) < 32 or ord(character) == 127 for character in raw):
        return SafeUrl("", "", "control-character")
    if "\\" in raw:
        return SafeUrl("", "", "backslash")
    try:
        parsed = urlsplit(raw)
        host_value = parsed.hostname
        port = parsed.port
    except ValueError:
        return SafeUrl("", "", "invalid-authority")
    if parsed.scheme.casefold() not in {"http", "https"} or not host_value:
        return SafeUrl("", "", "invalid-scheme-or-host")
    if parsed.username is not None or parsed.password is not None:
        return SafeUrl("", "", "embedded-credentials")
    if port not in {None, 443}:
        return SafeUrl("", "", "nonstandard-port")
    try:
        host = host_value.encode("ascii", "strict").decode("ascii").casefold()
    except UnicodeError:
        return SafeUrl("", "", "non-ascii-host")
    if len(host) > 253 or host.endswith(".") or "." not in host:
        return SafeUrl("", host, "invalid-hostname")
    if any(not _HOST_LABEL.fullmatch(label) or label.startswith("xn--") for label in host.split(".")):
        return SafeUrl("", host, "invalid-hostname")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return SafeUrl("", host, "ip-literal")
    if any(host.endswith(suffix) for suffix in _BLOCKED_SUFFIXES):
        return SafeUrl("", host, "blocked-host")

    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    escapes = "".join(_PERCENT_ESCAPE.findall(path))
    if path.count("%") != len(escapes) // 3:
        return SafeUrl("", host, "invalid-percent-escape")
    if _DANGEROUS_ESCAPE.search(path):
        return SafeUrl("", host, "encoded-delimiter-or-control")
    segments = [segment.casefold() for segment in path.split("/")]
    if any(segment in {".", "..", "%2e", "%2e%2e", ".%2e", "%2e."} for segment in segments):
        return SafeUrl("", host, "dot-segment")
    path = quote(path, safe="/%!$&*+,-._~;=:@").rstrip("/")
    if path.casefold().endswith("/apply"):
        path = path[:-6]
    if path.casefold().endswith(_DOWNLOAD_SUFFIXES):
        return SafeUrl("", host, "download-link")

    try:
        parsed_query = parse_qsl(parsed.query, max_num_fields=64)
    except ValueError:
        return SafeUrl("", host, "oversized-query")
    # HubSpot employer buttons use signed, opaque redirect URLs. Removing their
    # query destroys the destination; preserve the signed query as supplied.
    if path in {"/cs/c", "/ctas/v2/public/cs/c"}:
        hubspot_query = dict(parsed_query)
        if not (
            re.fullmatch(r"[a-zA-Z0-9_-]+", hubspot_query.get("cta_guid", ""))
            and re.fullmatch(r"[0-9]+", hubspot_query.get("portal_id", ""))
            and hubspot_query.get("redirect_url")
        ):
            return SafeUrl("", host, "missing-application-redirect")
        signed_path = path + "/" if parsed.path.endswith("/") else path
        signed_url = urlunsplit(("https", host, signed_path, parsed.query, ""))
        if len(signed_url) > 2_048:
            return SafeUrl("", host, "oversized-sanitized-url")
        return SafeUrl(signed_url, host)
    identity: dict[str, str] = {}
    greenhouse_embed = (
        host in {"boards.greenhouse.io", "job-boards.greenhouse.io"}
        and path == "/embed/job_app"
    )
    ultipro_detail = (
        (host == "ultipro.com" or host.endswith(".ultipro.com"))
        and path.casefold().endswith("/opportunitydetail")
    )
    for key, item in parsed_query:
        normalized_key = key.casefold()
        identity_key = normalized_key in _IDENTITY_QUERY_KEYS or (
            greenhouse_embed and normalized_key in {"for", "token"}
        )
        if identity_key and _QUERY_VALUE.fullmatch(item):
            identity.setdefault(normalized_key, item)
    if greenhouse_embed and not (
        ("for" not in identity or re.fullmatch(r"[a-zA-Z0-9_-]+", identity["for"]))
        and re.fullmatch(r"[0-9]+", identity.get("token", ""))
    ):
        return SafeUrl("", host, "missing-greenhouse-job-identity")
    if ultipro_detail:
        opportunity_id = identity.pop("opportunityid", "")
        if not opportunity_id:
            return SafeUrl("", host, "missing-ultipro-job-identity")
        identity["opportunityId"] = opportunity_id
    if (host.endswith(".eightfold.ai") and path == "/careers"
            and not identity.get("pid")):
        return SafeUrl("", host, "missing-eightfold-job-identity")
    query = urlencode(sorted(identity.items()))
    sanitized = urlunsplit(("https", host, path or "/", query, ""))
    if len(sanitized) > 2_048:
        return SafeUrl("", host, "oversized-sanitized-url")
    return SafeUrl(normalize_ibm_application_url(sanitized), host)


def normalize_ibm_application_url(url: str) -> str:
    """Use IBM's case-sensitive jobId parameter for clickable job links.

    The general sanitizer lowercases identity keys for comparison, but IBM sends
    lowercase jobid to its Error page. Also repair previously stored links when
    choosing a canonical URL or rendering a queued Discord delivery.
    """
    try:
        parsed = urlsplit(url)
        if (
            parsed.hostname != "careers.ibm.com"
            or parsed.scheme not in {"http", "https"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in {None, 443}
        ):
            return url
        match = re.fullmatch(
            r"/(?:(?P<locale>[a-z]{2}_[a-z]{2})/)?careers/JobDetail/?",
            parsed.path,
            re.IGNORECASE,
        )
        if match is None:
            return url
        params = parse_qsl(parsed.query, max_num_fields=64)
    except ValueError:
        return url
    for key, value in params:
        if key.casefold() == "jobid" and _QUERY_VALUE.fullmatch(value):
            locale = match["locale"] or "en_US"
            locale = f"{locale[:2].lower()}_{locale[3:].upper()}"
            return urlunsplit((
                "https", "careers.ibm.com", f"/{locale}/careers/JobDetail",
                urlencode({"jobId": value}), "",
            ))
    return url


def is_us_location(location: str, *, trusted_us: bool, context: str = "") -> bool:
    explicit_us = bool(_EXPLICIT_US.search(location))
    state_code = bool(_US_STATE_CODE.search(location))
    foreign = bool(_FOREIGN.search(location) or _CANADIAN_PROVINCE.search(location))
    if foreign:
        return False
    # A country-scoped application path is contradictory evidence even if an
    # aggregator supplied a U.S.-looking state code.
    if _FOREIGN_URL.search(context):
        return False
    if explicit_us or state_code:
        return True
    if _FOREIGN.search(context):
        return False
    # A feed's U.S. scope may disambiguate only genuinely generic labels. It must
    # never turn an unknown city/country such as "Asti, Italy" into a U.S. role.
    return trusted_us and bool(_GENERIC_TRUSTED_LOCATION.fullmatch(location.strip()))


def has_explicit_foreign_role_location(title: str) -> bool:
    """Return whether a role title explicitly ends with a foreign location."""
    return bool(_FOREIGN_ROLE_LOCATION.search(clean_feed_text(title)))


def is_aggregator_application_url(url: str) -> bool:
    """Return whether a safe application URL belongs to an aggregator wrapper."""
    decision = sanitize_application_url(url)
    return bool(decision.url and decision.host.casefold() in _AGGREGATOR_APPLICATION_HOSTS)
