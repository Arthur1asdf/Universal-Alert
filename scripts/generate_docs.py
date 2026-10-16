"""Refresh the file map and flag documentation that needs human review.

Default: inspect staged, unstaged, and untracked session changes. The post-commit
hook passes --last-commit. This script never stages, commits, or amends files.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DOCS_DIR = PROJECT_ROOT / "docs"

# Directories to skip entirely
SKIP_DIRS = {
    ".git", ".venv", "__pycache__", ".pytest_cache", "node_modules",
    ".mypy_cache", ".ruff_cache", ".pycache",
}

# Files/patterns to skip
SKIP_FILES = {
    ".DS_Store", "Thumbs.db", "package-lock.json",
}

# Top-level files to document (in order)
ROOT_FILES = [
    ("bot.py", "entry point, calls mvp_runtime.main()"),
    ("pyproject.toml", "Python package metadata"),
    ("requirements.txt", "Python dependencies"),
    ("Makefile", "dev shortcuts"),
    ("docker-compose.yml", "local Postgres for development"),
    ("alembic.ini", "database migration config"),
    (".env.example", "environment variable template"),
    ("README.md", "project overview, setup, configuration"),
    ("AGENTS.md", "AI agent instructions (Codex, Cursor, Claude Code, etc.)"),
]

# Known file descriptions -- add entries here when you add new files
KNOWN_DESCRIPTIONS: dict[str, str] = {
    "job_bot/company_sources/companies/blueorigin.py": "Blue Origin bounded Workday queries, validated details, local eligibility and safe operator evidence",
    "tests/test_blueorigin_company_source.py": "Blue Origin live tracks, pagination/identity failure reports, local scope and durable cooldown tests",
    "tests/fixtures/company_sources/blueorigin_jobs.json": "sanitized Blue Origin query inventories and public details for both tracks and rejection controls",
    "job_bot/company_sources/logo_assets/blueorigin.png": "centered Blue Origin feather mark on an opaque white tile",
    "job_bot/company_sources/logo_assets/originals/blueorigin.png": "reviewed official Workday Blue Origin feather logo",

    "job_bot/company_sources/companies/meta.py": "Meta sitemap deltas, durable seen IDs, one-time detail skips, eligibility and safe diagnostics",
    "tests/test_meta_company_source.py": "Meta eligibility, checkpoint restart/failure safety, delta requests, operator reports and durable cooldowns",
    "tests/fixtures/company_sources/meta_jobs.json": "sanitized Meta public JobPosting records for both tracks and foreign/experienced/unrelated controls",
    "job_bot/company_sources/logo_assets/meta.png": "centered white tile with Meta official blue infinity mark",
    "job_bot/company_sources/logo_assets/originals/meta.png": "reviewed Meta JobPosting employer logo decoded from official WebP",
    "job_bot/company_sources/companies/twilio.py": "Twilio complete U.S. PCS inventory, local early-career gates, detail dates and safe diagnostics",
    "tests/test_twilio_company_source.py": "Twilio live exclusions, synthetic eligible tracks, strict pagination, operator output and cooldowns",
    "tests/fixtures/company_sources/twilio_jobs.json": "sanitized Twilio U.S. inventory and technical candidate details; no live eligible roles",
    "job_bot/company_sources/logo_assets/twilio.png": "centered white tile with Twilio official red four-dot mark",
    "job_bot/company_sources/logo_assets/originals/twilio.png": "reviewed Twilio corporate Apple touch icon from the official careers page",

    "scripts/benchmark_feed_ingestion.py": "isolated SQLite ingestion benchmark comparing identical normal and batched workloads",
    "tests/test_feed_ingest_fastpath.py": "unchanged-batch identity, delivery, restart, rollback, ordering and database-call regressions",
    "job_bot/company_logo_cards.py": "bundled white logo attachments, content-versioned filenames and Discord thumbnail verification",
    "scripts/build_company_logo_tiles.py": "offline generation of centered opaque white logo tiles from reviewed originals",
    "tests/test_company_logo_tiles.py": "logo tile contrast, centering, padding, upload and hidden-attachment regression tests",
    "job_bot/company_sources/logos.py": "verified direct-source company logos and provenance-aware employer matching",
    "scripts/repair_direct_logos.py": "explicit audited Discord thumbnail repair for existing direct-source cards; dry-run by default",
    "tests/test_repair_direct_logos.py": "historical logo repair scope, preservation, idempotence and verification tests",
    "scripts/smoke_company_logos.py": "read-only bounded HTTP and image-signature checks for the company logo catalog",
    "tests/test_company_logos.py": "mandatory registry/logo coverage and both-track persistence and thumbnail-copy regression tests",
    "docs/COMPANY_LOGOS.md": "verified company-logo URLs, provenance, maintenance and onboarding contract",
    "job_bot/company_sources/companies/micron.py": "Micron U.S. Eightfold coverage, shifted-offset repair, ten-request batches, eligibility and safe diagnostics",
    "tests/test_micron_company_source.py": "Micron coverage/repair stress, ordered concurrency through ten requests, cleanup and safe operator errors",
    "scripts/stress_micron_source.py": "paced Micron checks up to ten concurrent searches, full cross-sort ID comparison and request budgets",
    "tests/test_stress_micron_source.py": "offline checks for Micron live ID-set verification, pacing, request budgets and response cleanup",
    "tests/fixtures/company_sources/micron_jobs.json": "sanitized Micron public search/detail samples including graduates omitted by seniority filters",
    "job_bot/company_sources/logo_assets/micron.png": "centered white tile with Micron official black m mark",
    "job_bot/company_sources/logo_assets/originals/micron.png": "reviewed Micron corporate raster mark from its university careers page",
    "job_bot/company_sources/companies/uber.py": "Uber Oracle U.S. pagination, candidate qualification checks, original dates and safe diagnostics",
    "tests/test_uber_company_source.py": "Uber live-format graduates, synthetic internships, pagination, operator privacy and cooldown tests",
    "tests/fixtures/company_sources/uber_jobs.json": "sanitized Uber graduate, experienced, foreign and unrelated sample records",
    "job_bot/company_sources/logo_assets/uber.png": "centered white tile with official black-backed Uber wordmark",
    "job_bot/company_sources/logo_assets/originals/uber.png": "reviewed Uber wordmark linked by the official Oracle careers tenant",
    "job_bot/company_sources/companies/amd.py": "AMD Jibe/iCIMS student and graduate pagination, local eligibility, original dates and safe diagnostics",
    "tests/test_amd_company_source.py": "AMD real-record eligibility, complete pagination, privacy and operator failure regressions",
    "tests/fixtures/company_sources/amd_jobs.json": "sanitized real AMD student and graduate records with foreign and ineligible controls",
    "job_bot/company_sources/logo_assets/amd.png": "centered opaque white AMD company logo tile",
    "job_bot/company_sources/logo_assets/originals/amd.jpg": "reviewed official AMD black portal wordmark",
    "job_bot/company_sources/companies/ebay.py": "eBay Phenom and RippleMatch inventories, public details, local eligibility and safe diagnostics",
    "tests/test_ebay_company_source.py": "eBay live tracks, synthetic hardware, schema/pagination failures, privacy and cooldown regressions",
    "tests/fixtures/company_sources/ebay_jobs.json": "sanitized eBay U.S. Phenom board and distinct RippleMatch student jobs with real both-track details",
    "job_bot/company_sources/logo_assets/ebay.png": "centered official eBay wordmark on an opaque white tile",
    "job_bot/company_sources/logo_assets/originals/ebay.png": "reviewed official eBay press-room PNG wordmark",
    "job_bot/company_sources/companies/axiomspace.py": "Axiom Space complete Workday inventory, technical early-career details and safe diagnostics",
    "tests/test_axiomspace_company_source.py": "Axiom Space live internships, synthetic graduate/hardware cases, pagination, operator failures and cooldowns",
    "tests/fixtures/company_sources/axiomspace_jobs.json": "sanitized Axiom Space complete search and candidate detail records with visible descriptions only",
    "job_bot/company_sources/logo_assets/axiomspace.png": "centered white tile with official Axiom Space wordmark on black",
    "job_bot/company_sources/logo_assets/originals/axiomspace.png": "reviewed 85px Axiom Space Workday header logo",
    "job_bot/company_sources/companies/riot.py": "Riot Games complete Greenhouse board, local technical early-career eligibility and safe diagnostics",
    "tests/test_riot_company_source.py": "Riot live internship and synthetic graduate eligibility, full inventories, operator errors and cooldowns",
    "tests/fixtures/company_sources/riot_jobs.json": "sanitized Riot live internship, experienced, foreign and unrelated control posts",
    "tests/fixtures/company_sources/riot_detail.json": "sanitized Riot internship detail for list/detail parity and original date verification",
    "job_bot/company_sources/logo_assets/riot.png": "centered white tile with Riot Games fist mark",
    "job_bot/company_sources/logo_assets/originals/riot.png": "reviewed Riot Games official Apple touch icon",
    "job_bot/company_sources/companies/doordash.py": "DoorDash complete USA Greenhouse board, local eligibility, experience ceilings and safe diagnostics",
    "tests/test_doordash_company_source.py": "DoorDash live early-career fixtures, scope, complete snapshots, operator diagnostics and cooldowns",
    "tests/fixtures/company_sources/doordash_jobs.json": "sanitized DoorDash USA posts with both live tracks and experienced/unrelated controls",
    "tests/fixtures/company_sources/doordash_canada_detail.json": "sanitized officially linked Canadian internship rejection control",
    "job_bot/company_sources/logo_assets/doordash.png": "centered white tile with DoorDash orange company mark",
    "job_bot/company_sources/logo_assets/originals/doordash.png": "reviewed DoorDash raster mark from its confirmed Greenhouse application page",
    "job_bot/company_sources/companies/google.py": "Google public RPC with bounded inventory recovery, boundary verification, eligibility and safe diagnostics",
    "tests/test_google_company_source.py": "Google eligibility, inventory restarts, verified boundaries, safe operator attachments and cooldowns",
    "tests/fixtures/company_sources/google_jobs.json": "sanitized Google RPC rows with software, silicon, research, entry-level and rejection controls",
    "job_bot/company_sources/logo_assets/google.png": "centered white tile with the verified Google wordmark",
    "job_bot/company_sources/logo_assets/originals/google.png": "reviewed Google homepage raster wordmark",
    "job_bot/company_sources/companies/dropbox.py": "Dropbox complete public Greenhouse board, local eligibility, and safe actionable diagnostics",
    "tests/test_dropbox_company_source.py": "Dropbox real-format rejected inventory, synthetic eligible tracks, and operator error coverage",
    "tests/fixtures/company_sources/dropbox_jobs.json": "sanitized Dropbox public board sample; all live sample roles are ineligible",
    "job_bot/company_sources/companies/waymo.py": "Waymo complete public Greenhouse board with local technical early-career and original-date checks",
    "tests/test_waymo_company_source.py": "Waymo real-format inventory, eligibility, application identity, metadata privacy, and failure contracts",
    "tests/fixtures/company_sources/waymo_jobs.json": "sanitized Waymo public Greenhouse jobs and eligibility metadata",
    "job_bot/company_sources/companies/leidos.py": "Leidos Workday search with null-row exclusions, safe HTTP diagnostics, early-career eligibility, and original dates",
    "tests/test_leidos_company_source.py": "Leidos null-row exclusions, raw-row pagination, scope checks, and safe search/detail failures",
    "tests/fixtures/company_sources/leidos_jobs.json": "sanitized Leidos public Workday search rows and candidate details",
    "skills/add-direct-scraper/SKILL.md": "Codex company-name discovery, public API verification, adapter integration, and validation workflow",
    "skills/add-direct-scraper/agents/openai.yaml": "skill display metadata and company-name invocation prompt",
    "docs/ARCHITECTURE.md": "runtime behavior, persistence, and recovery",
    "docs/SOURCES.md": "active feed inventory, parsing rules, and provider behavior",
    "docs/CONTRIBUTING.md": "development workflow, verification, and session documentation rules",
    "docs/ALERTS.md": "mandatory evidence, metrics, privacy and recovery requirements for every operator ping",
    "docs/COMPANY_SOURCE_GUIDE.md": "adding first-party company adapters",
    "docs/JOB_API_DISCOVERY.md": "official-site/API investigation, filter evidence, field mapping, and research handoff",
    "docs/DIRECT_SCRAPER_CURLS.md": "Postman-ready direct company requests, filter boundaries, and future career-level changes",
    "docs/SOURCE_CODES.md": "Discord footer codes mapped to feeds",
    "docs/STRUCTURE.md": "generated file map; descriptions come from this script",
    "scripts/generate_docs.py": "refreshes the file map and flags docs to review; never changes Git staging",
    ".githooks/post-commit": "refreshes docs after commits without amending them",
    # job_bot/ core
    "job_bot/alert_details.py": "bounded operator evidence, secret redaction, measured operations and reviewed runtime recovery policies",
    "tests/test_operator_alert_contract.py": "audits all owned error events and verifies rendered timing, recovery, privacy and HTTP evidence",
    "job_bot/mvp_runtime.py": "Discord client, poll loops, startup; leaves application commands untouched",
    "job_bot/config.py": "loads environment variables into AppConfig",
    "job_bot/environment.py": "selects production/development destinations and prevents database fallback",
    "job_bot/error_alerts.py": "captures runtime errors, defers Gateway reconnect pings until unresolved, and retries queued Discord alerts",
    "job_bot/models.py": "shared data models (AppConfig, JobPosting)",
    "job_bot/github_feeds.py": "feed definitions and polling intervals, JobObservation, GitHubFeedFetcher, README application-column and absolute/relative posting-date parsing",
    "job_bot/feed_pipeline.py": "bounded unchanged-observation ingestion, ordered fallback, poll stage metrics and degraded source errors",
    "job_bot/feed_health.py": "feed recovery announcements and operator pings for every failed attempt",
    "job_bot/feed_publisher.py": "TrackChannelPublisher: date eligibility, embeds, similar-post warnings, outbox, digests, and direct copies",
    "tests/test_direct_categories.py": "direct category and All Jobs migration, warning locality, retry recovery, and worker lifecycle",
    "job_bot/direct_scraper_mirror.py": "direct-source category and All Jobs copies with durable recovery and safe legacy-card migration",
    "job_bot/jobright_links.py": "resolves paced Jobright API links and verifies/renews account sessions",
    "job_bot/log_threads.py": "permanent Core feeds and Direct scrapers threads, source-routed alerts, and Jobright notifications",
    "job_bot/database.py": "three-table persistence, posting dedupe, transactional unchanged-observation batches and delivery receipts",
    "job_bot/core_schema_migration.py": "frozen SQLite/Postgres conversion to three core tables and operational-state rollback",
    "tests/test_core_tables.py": "core-schema conversion, delivery recovery, URL history, and checkpoint preservation",
    "job_bot/branding.py": "automatic ATS logo discovery and website-icon fallback; no database",
    "job_bot/employer_metadata.py": "conflict-only job-page employer verification with bounded public fetches and persistent cache",
    "job_bot/posting_warnings.py": "short similarity reasons and destination-local links for copied job cards",
    "tests/test_employer_metadata.py": "structured employer evidence, conflict resolution, cache behavior, and public-fetch boundaries",
    "tests/test_posting_warnings.py": "warning reasons, local message links, deleted targets, and unavailable history",
    "job_bot/scrape_diagnostics.py": "per-source outcomes, failure runtime, new-job titles, safe failure details, and scrape context manager",
    "job_bot/scrape_status.py": "poll summaries with company phase timings, new-job titles, complete attachments, and failure pings",
    # company sources
    "job_bot/company_sources/base.py": "CompanySource protocol and results with optional post-ingestion checkpoints",
    "job_bot/company_sources/registry.py": "COMPANY_SOURCE_REGISTRY mapping",
    "job_bot/company_sources/runner.py": "bounded company collection, metrics, ingestion, durable source checkpoints, proxy routes and cooldowns",
    "job_bot/company_sources/companies/ibm.py": "IBM careers API adapter",
    "job_bot/company_sources/companies/microsoft.py": "Microsoft careers API adapter",
    "job_bot/company_sources/companies/pinterest.py": "Pinterest Greenhouse inventory with strict U.S. technical intern/new-grad filtering and original publication dates",
    "tests/test_pinterest_company_source.py": "Pinterest validation, eligibility, SQLite dedupe, and operator timeout evidence without partial ingestion",
    "tests/fixtures/company_sources/pinterest_jobs.json": "sanitized Pinterest university jobs including U.S. and foreign alternatives",
    "scripts/smoke_pinterest_source.py": "live Pinterest adapter verification without credentials, database writes, or Discord",
    "job_bot/company_sources/companies/nvidia.py": "NVIDIA bounded U.S. early-career discovery and offending-pair ordering diagnostics",
    "tests/test_nvidia_company_source.py": "NVIDIA eligibility, pagination, ordering alerts, date boundaries, and SQLite workflow",
    "tests/fixtures/company_sources/nvidia_page_1.json": "NVIDIA-format jobs with synthetic eligibility and malformed-record cases",
    "tests/fixtures/company_sources/nvidia_page_2.json": "NVIDIA-format pagination boundary fixture",
    "tests/fixtures/company_sources/nvidia_empty.json": "valid empty NVIDIA search response",
    "scripts/smoke_nvidia_source.py": "live NVIDIA adapter verification without database writes or Discord",
    "job_bot/company_sources/companies/ramp.py": "Ramp public Ashby adapter with U.S., technical-role, and explicit intern/new-grad eligibility checks",
    "tests/test_ramp_company_source.py": "Ramp fixtures, eligibility boundaries, date handling, and two-pass SQLite workflow",
    "tests/fixtures/company_sources/ramp_jobs.json": "sanitized Ramp public internship inventory",
    "scripts/smoke_ramp_source.py": "live Ramp adapter verification without credentials, database writes, or Discord",
    "job_bot/company_sources/companies/netflix.py": "Netflix public searches and details with strict U.S. technical early-career eligibility and posting dates",
    "tests/test_netflix_company_source.py": "Netflix fuzzy search, detail dates, pagination, eligibility, and two-pass SQLite workflow",
    "tests/fixtures/company_sources/netflix_intern.json": "sanitized Netflix technical internship search response",
    "tests/fixtures/company_sources/netflix_new_grad.json": "sanitized Netflix fuzzy new-grad search with experienced false positives",
    "tests/fixtures/company_sources/netflix_details.json": "sanitized Netflix internship details with authoritative posting dates",
    "scripts/smoke_netflix_source.py": "live Netflix adapter verification without credentials, database writes, or Discord",
    "job_bot/company_sources/companies/hrt.py": "HRT public Greenhouse inventory with structured early-career tags, technical role checks, and U.S. locations",
    "tests/test_hrt_company_source.py": "HRT metadata, technical programs, date and location validation, and two-pass SQLite workflow",
    "tests/fixtures/company_sources/hrt_jobs.json": "sanitized HRT early-career jobs and experienced rejection examples",
    "scripts/smoke_hrt_source.py": "live HRT adapter verification without credentials, database writes, or Discord",
    "job_bot/company_sources/companies/lockheed.py": "Lockheed Martin Eightfold experience filters with U.S. technical early-career validation and bounded pagination",
    "tests/test_lockheed_company_source.py": "Lockheed filters, seniority and country checks, pagination failures, dates, and two-pass SQLite workflow",
    "tests/fixtures/company_sources/lockheed_page_1.json": "sanitized Lockheed college/intern filtered search page",
    "tests/fixtures/company_sources/lockheed_intern.json": "sanitized Lockheed internship-only search page",
    "scripts/smoke_lockheed_source.py": "live Lockheed Martin adapter verification without credentials, database writes, or Discord",
    "job_bot/company_sources/eligibility.py": "Shared technical and chip-design titles, tracks, and required-experience checks for company adapters",
    "job_bot/company_sources/companies/adobe.py": "Adobe Phenom university inventory, bounded detail concurrency, eligibility, and safe detail diagnostics",
    "job_bot/company_sources/companies/capitalone.py": "Capital One TalentBrew filtered HTML fragments and original-date JobPosting details",
    "job_bot/company_sources/companies/notion.py": "Notion Ashby board with U.S. technical tracks and explicit not-new-grad exclusions",
    "tests/test_added_company_sources.py": "Capital One/Notion contracts and Adobe concurrency, cancellation, cooldown, privacy, and eligibility regressions",
    "tests/fixtures/company_sources/adobe_search.json": "sanitized Adobe U.S. university search response and exact facets",
    "tests/fixtures/company_sources/adobe_details.json": "Adobe public qualifications, career metadata, locations, and original dates",
    "tests/fixtures/company_sources/capitalone_intern.json": "minimal Capital One U.S. internship result HTML and applied facets",
    "tests/fixtures/company_sources/capitalone_campus.json": "minimal Capital One U.S. campus result HTML with overlapping candidates",
    "tests/fixtures/company_sources/capitalone_detail.html": "Capital One internship JobPosting JSON-LD and original date",
    "tests/fixtures/company_sources/notion_jobs.json": "Notion internship, graduate, and explicitly ineligible Early Career public rows",
    "job_bot/company_sources/companies/apple.py": "Apple token-initialized JSON searches, bounded inventory recovery, HTML zero confirmation, and qualified details",
    "tests/test_apple_company_source.py": "Apple rotating sessions across restarts, false-empty confirmation, safe diagnostics, and eligibility validation",
    "tests/fixtures/company_sources/apple_jobs.json": "sanitized Apple technical early-career search rows and rejection examples",
    "tests/fixtures/company_sources/apple_details.json": "allowlisted Apple internship and early-career qualifications, locations, and source dates",
    "job_bot/company_sources/companies/abbott.py": "Abbott Phenom U.S. pagination, public visibility validation and safe request/ID diagnostics",
    "job_bot/company_sources/companies/robinhood.py": "Greenhouse early-talent metadata, technical titles, U.S. locations, and original dates",
    "job_bot/company_sources/companies/epic.py": "Epic Systems inventory joins, mismatch/cache diagnostics, and U.S. Avature candidate details",
    "scripts/smoke_company_source.py": "read-only live verification for any registered company adapter without database or Discord",
    "tests/test_abbott_company_source.py": "Abbott pagination/transport operator evidence, public visibility, eligibility and no-partial-ingestion regressions",
    "tests/test_robinhood_company_source.py": "Robinhood metadata, inventory validation, technical tracks, dates, and U.S. alternatives",
    "tests/test_epic_company_source.py": "Epic hydration, inventory-mismatch alerts, U.S. requirements, and missing dates",
    "tests/test_new_company_source_workflow.py": "fixture-backed company adapters through two-pass persistence, date suppression, both tracks and direct copies",
    "tests/fixtures/company_sources/abbott_search.json": "sanitized Abbott search candidates with string locations",
    "tests/fixtures/company_sources/abbott_detail.json": "sanitized Abbott IT internship details with structured locations",
    "tests/fixtures/company_sources/robinhood_jobs.json": "sanitized Robinhood early-talent jobs and rejection examples",
    "tests/fixtures/company_sources/epic_ids.json": "sanitized Epic active search IDs",
    "tests/fixtures/company_sources/epic_jobs.html": "sanitized Epic Next.js position metadata with active and unpublished examples",
    "tests/fixtures/company_sources/epic_intern.html": "sanitized Epic software internship requirements and application link",
    "tests/fixtures/company_sources/epic_ux.html": "sanitized Epic UX internship requirements and application link",
    # utils
    "job_bot/utils/feed_normalization.py": "application URL sanitization and advisory host matching, location validation, text cleaning",
    "job_bot/utils/http.py": "HTTP clients with safe response/timeout evidence, instrumented body reads, counters, proxy support and cooldowns",
    "job_bot/utils/proxy_routing.py": "independent company proxy selection, bounded failover, and rate-limit cooldowns",
    "job_bot/utils/html.py": "HTML tag stripping",
    "job_bot/utils/normalization.py": "URL and job-field normalization, verified company acronyms, season/term detection",
    "job_bot/utils/posting_identity.py": "scoped posting IDs and available-field comparisons for dedupe and similarity warnings",
    "tests/test_posting_identity.py": "posting-ID parsing, verified company acronyms, conflicting metadata, and warning evidence",
    "job_bot/utils/posting_dates.py": "shared date parsing; only known dates before today are ineligible",
    "job_bot/utils/notify.py": "Discord webhook notifications and configured operator mention allowlist",
    "job_bot/track_classification.py": "internship/new-grad classification from title and employment type",
    # consolidated
    "consolidated/categories.py": "9 role categories (SWE, DATA/AI, PM, etc.)",
    "consolidated/mirror.py": "permanent category cards in Discord threads, routes jobs to threads",
    "scripts/smoke_dev_delivery.py": "live dev-channel delivery, category mirrors, URL dedupe, and crash recovery verification",
    "deploy/render_units.py": "shared systemd template rendering for bootstrap, updates, and validation",
    "deploy/bootstrap-single-vps.sh": "installs production prerequisites and units; activation remains explicit",
    "deploy/job-bot-auto-update.sh": "stops the bot before updates and verifies current-invocation polling",
    "tests/test_deploy.py": "deployment order, failure handling, readiness, and unit rendering",
    # tests
    "tests/conftest.py": "shared fixtures; isolates Jobright credentials/webhooks and company proxy settings from the local environment",
    "tests/test_proxy_routing.py": "source routing isolation, sticky failover, rate limits, and multi-source poll coverage",
    "tests/test_company_source_retries.py": "deferred retry alerts, cooldown restoration across restarts, and recovery budgets",
}

# Files that indicate ARCHITECTURE.md may need updating
ARCHITECTURE_TRIGGERS = {
    "job_bot/mvp_runtime.py", "job_bot/feed_pipeline.py",
    "job_bot/feed_publisher.py", "job_bot/database.py",
    "job_bot/config.py",
    "job_bot/models.py", "consolidated/mirror.py",
}

# Files that indicate SOURCES.md may need updating
SOURCES_TRIGGERS = {
    "job_bot/github_feeds.py",
    "job_bot/jobright_links.py", "job_bot/feed_health.py",
    "job_bot/company_sources/registry.py",
    "job_bot/company_sources/runner.py",
}


def _list_dir(base: Path, rel: str = "") -> list[str]:
    """List files under a directory, returning relative paths."""
    files = []
    try:
        entries = sorted(base.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
    except OSError:
        return files
    for entry in entries:
        if entry.name in SKIP_DIRS or entry.name in SKIP_FILES:
            continue
        if entry.name.startswith(".") and entry.name not in {".env.example", ".gitignore"}:
            continue
        rel_path = f"{rel}/{entry.name}" if rel else entry.name
        if entry.is_dir():
            files.extend(_list_dir(entry, rel_path))
        else:
            files.append(rel_path)
    return files


def _group_by_directory(paths: list[str]) -> dict[str, list[str]]:
    """Group file paths by their parent directory."""
    groups: dict[str, list[str]] = {}
    for path in paths:
        parent = str(Path(path).parent).replace("\\", "/")
        if parent == ".":
            parent = ""
        groups.setdefault(parent, []).append(path)
    return groups


def _file_description(filepath: str) -> str:
    if filepath.startswith("job_bot/company_sources/logo_assets/"):
        return "reviewed source artwork; provenance in COMPANY_LOGOS.md" if "/originals/" in filepath else "bundled 256px centered logo on opaque white"
    return KNOWN_DESCRIPTIONS.get(filepath, "")


def generate_structure() -> str:
    """Generate STRUCTURE.md content from the live file tree."""
    lines = ["# Project Structure", "", "_Auto-generated by `scripts/generate_docs.py`. Do not edit manually._", ""]

    # Root files
    lines.append("## Root")
    lines.append("")
    root_documented = set()
    for filename, description in ROOT_FILES:
        if (PROJECT_ROOT / filename).exists():
            lines.append(f"- `{filename}` -- {description}")
            root_documented.add(filename)
    # Catch any new root files
    for entry in sorted(PROJECT_ROOT.iterdir(), key=lambda e: e.name.lower()):
        if entry.is_file() and entry.name not in root_documented and not entry.name.startswith("."):
            if entry.suffix in {".py", ".md", ".toml", ".yml", ".yaml", ".txt", ".cfg", ".ini"}:
                desc = KNOWN_DESCRIPTIONS.get(entry.name, "")
                suffix = f" -- {desc}" if desc else ""
                lines.append(f"- `{entry.name}`{suffix}")
    lines.append("")

    # Documented directories
    doc_dirs = [
        ("job_bot", "Core application code."),
        ("consolidated", "Optional category mirror system for routing jobs into themed threads."),
        ("tests", "Test suite. Fixtures in `tests/fixtures/`."),
        ("scripts", "Utility and smoke-test scripts."),
        ("skills", "Maintained Codex workflows; install or link into a local Codex skills directory."),
        ("deploy", "Production deployment on a single Ubuntu VPS."),
        ("alembic", "Postgres schema migrations."),
        ("data", "Company CSV used for daily-digest priority flair; not an ATS crawl list."),
        ("docs", "Maintained project guides; only STRUCTURE.md is generated."),
        (".github", "CI/deployment workflows and issue templates."),
        (".githooks", "Local documentation maintenance hook."),
    ]

    for dir_name, dir_desc in doc_dirs:
        dir_path = PROJECT_ROOT / dir_name
        if not dir_path.is_dir():
            continue

        lines.append(f"## {dir_name}/")
        lines.append("")
        lines.append(dir_desc)
        lines.append("")

        all_files = _list_dir(dir_path, dir_name)
        groups = _group_by_directory(all_files)

        # Files directly in this directory
        direct_files = groups.get(dir_name, [])
        for filepath in direct_files:
            filename = Path(filepath).name
            if filename == "__init__.py":
                continue
            desc = _file_description(filepath)
            suffix = f" -- {desc}" if desc else ""
            lines.append(f"- `{filename}`{suffix}")

        # Subdirectories -- collect immediate child dirs, then show all files under them
        immediate_subdirs = sorted({
            dir_name + "/" + key.replace(dir_name + "/", "").split("/")[0]
            for key in groups
            if key != dir_name and key.startswith(dir_name + "/")
        })
        for subdir in immediate_subdirs:
            lines.append("")
            lines.append(f"### {subdir}/")
            lines.append("")

            # All files under this subdir (including nested)
            sub_files = []
            for key in sorted(groups):
                if key == subdir or key.startswith(subdir + "/"):
                    sub_files.extend(groups[key])

            for filepath in sub_files:
                filename = str(Path(filepath).relative_to(subdir))
                if Path(filepath).name == "__init__.py":
                    continue
                desc = _file_description(filepath)
                suffix = f" -- {desc}" if desc else ""
                lines.append(f"- `{filename}`{suffix}")

        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def changed_files(*, last_commit: bool = False) -> set[str]:
    """Include uncommitted/new files by default, or inspect the latest commit."""
    commands = (
        [["git", "show", "--pretty=format:", "--name-only", "HEAD"]]
        if last_commit else [
            ["git", "diff", "--name-only", "HEAD"],
            ["git", "ls-files", "--others", "--exclude-standard"],
        ]
    )
    changed = set()
    for command in commands:
        result = subprocess.run(command, capture_output=True, text=True, cwd=PROJECT_ROOT)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "Cannot inspect Git changes")
        changed.update(filter(None, result.stdout.splitlines()))
    return changed


def check_staleness(*, last_commit: bool = False) -> list[str]:
    """List guides to review; changed prose cannot be validated automatically."""
    changed = changed_files(last_commit=last_commit)
    architecture = changed & ARCHITECTURE_TRIGGERS
    sources = changed & SOURCES_TRIGGERS
    sources.update(path for path in changed if path.startswith("job_bot/company_sources/") and path.endswith(".py"))
    warnings = []
    for document, triggers in (("ARCHITECTURE.md", architecture), ("SOURCES.md", sources)):
        if triggers:
            warnings.append(f"Review docs/{document} for: {', '.join(sorted(triggers))}")
    return warnings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--last-commit", action="store_true", help="Inspect the latest commit instead of session changes")
    parser.add_argument("--check", action="store_true", help="Fail if STRUCTURE.md needs regeneration; do not write files")
    args = parser.parse_args(argv)
    structure_path = DOCS_DIR / "STRUCTURE.md"
    new_content = generate_structure()
    old_content = structure_path.read_text(encoding="utf-8") if structure_path.exists() else ""
    stale = new_content != old_content
    if stale and args.check:
        print("docs/STRUCTURE.md is stale; run make docs")
    elif stale:
        DOCS_DIR.mkdir(exist_ok=True)
        structure_path.write_text(new_content, encoding="utf-8")
        print("Updated docs/STRUCTURE.md")
    else:
        print("docs/STRUCTURE.md is up to date")
    for warning in check_staleness(last_commit=args.last_commit):
        print(warning)
    return int(args.check and stale)


if __name__ == "__main__":
    sys.exit(main())
