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
    "job_bot/company_sources/companies/bytedance.py": "ByteDance global public careers supplier endpoint and anonymous headers",
    "tests/fixtures/company_sources/bytedance_jobs.json": "sanitized real ByteDance graduate, internship, business, senior and foreign postings",
    "job_bot/company_sources/companies/tiktok.py": "TikTok global public careers supplier endpoint and anonymous headers",
    "tests/fixtures/company_sources/tiktok_jobs.json": "sanitized real TikTok graduate, internship, business, senior and foreign postings",
    "job_bot/company_sources/supplier_api.py": "complete public supplier pagination, local U.S. eligibility and silent initial inventories",
    "tests/test_supplier_company_sources.py": "supplier pagination, eligibility, operator errors and silent-baseline publishing regressions",
    "docs/DISCOVERY_EFFICIENCY.md": "Verified efficient discovery routes, request savings and remaining coverage gaps",
    "job_bot/company_sources/discovery_scope.py": "Publication scope revisions and checkpoint keys prevent historical backfills",
    "tests/test_discovery_limits.py": "shared inventory-limit diagnostics through the rendered operator report",
    "docs/DISCOVERY_SCOPE_AUDIT.md": "Registry-wide broad discovery policy, changes and live verification limits",
    "job_bot/company_sources/workday_urls.py": "Employer-host and posting validation independent of public Workday board names",
    "job_bot/company_sources/discovery_limits.py": "Operator-visible incomplete inventory bounds without partial success",
    "tests/test_broad_discovery.py": "Broad-query, taxonomy-mismatch, Workday migration and inventory-limit regressions",
    "job_bot/company_sources/companies/whatnot.py": "Whatnot API collection with cached detail checks",
    "job_bot/company_sources/companies/vanguard.py": "Vanguard API collection with cached detail checks and verified newest-first overlap",
    "job_bot/company_sources/companies/universalmusic.py": "Universal Music Group API collection with cached detail checks and verified newest-first overlap",
    "job_bot/company_sources/companies/rippling.py": "Rippling API collection with cached detail checks",
    "job_bot/company_sources/companies/qualcomm.py": "paced Qualcomm API collection with cached detail checks and verified newest-first overlap",
    "job_bot/company_sources/companies/proctergamble.py": "Procter & Gamble API collection with cached detail checks and verified newest-first overlap",
    "job_bot/company_sources/companies/mastercard.py": "Mastercard API collection with cached detail checks and verified newest-first overlap",
    "job_bot/company_sources/companies/linkedin.py": "LinkedIn API collection with cached detail checks",
    "job_bot/company_sources/companies/humana.py": "Humana API collection with cached detail checks and verified newest-first overlap",
    "job_bot/company_sources/companies/deshaw.py": "D. E. Shaw & Co. API collection with cached detail checks",
    "job_bot/company_sources/companies/capitalone.py": "Capital One API collection with cached detail checks and verified newest-first overlap",
    "job_bot/company_sources/companies/baesystems.py": "BAE Systems API collection with cached detail checks and verified newest-first overlap",
    "job_bot/company_sources/companies/astrolab.py": "Astrolab API collection with cached detail checks",
    "job_bot/company_sources/workday_board.py": "Workday collection with pre-request detail fingerprints and existing validation",
    "job_bot/company_sources/oracle_board.py": "Oracle collection with pre-request detail fingerprints and existing validation",
    "tests/test_micron_http_recovery.py": "Micron real-client pacing, cooldown cancellation, retry metrics and operator-output regressions",
    'job_bot/company_sources/companies/ea.py': 'EA sitemap and Avature details with explicitly authorized unknown publication dates',
    'tests/test_ea_company_source.py': 'EA undated roles, field validation, checkpoint errors and synthetic graduate/date coverage',
    'tests/fixtures/company_sources/ea_details.json': 'Six sanitized EA undated U.S. technical, foreign and business detail records',
    'job_bot/company_sources/logo_assets/originals/ea.png': 'Reviewed official EA organization raster badge',
    'job_bot/company_sources/logo_assets/ea.png': 'EA badge centered on an opaque white tile',

    "scripts/post_x_digest.py": "X hiring, tech recap and reading bulletins with resumable link-first REST delivery",
    "tests/test_post_x_digest.py": "X compact cards, paired-link recovery, legacy edits, safe failures and isolation",
    "docs/X_CURATION.md": "Personal X hiring links, tech recaps, reading selection and Discord delivery workflow",
    'job_bot/company_sources/companies/chime.py': 'Chime verified public Greenhouse board',
    'tests/fixtures/company_sources/chime_jobs.json': 'Sanitized Chime public qualification and exclusion records',
    'job_bot/company_sources/logo_assets/originals/chime.png': 'Reviewed official Chime raster mark',
    'job_bot/company_sources/logo_assets/chime.png': 'Chime mark centered on a white tile',
    'job_bot/company_sources/companies/affirm.py': 'Affirm verified public Greenhouse board',
    'tests/fixtures/company_sources/affirm_jobs.json': 'Sanitized Affirm public qualification and exclusion records',
    'job_bot/company_sources/logo_assets/originals/affirm.jpg': 'Reviewed official Affirm raster mark',
    'job_bot/company_sources/logo_assets/affirm.png': 'Affirm mark centered on a white tile',
    'job_bot/company_sources/companies/mastercard.py': 'Mastercard verified public careers inventory',
    'tests/fixtures/company_sources/mastercard_jobs.json': 'Sanitized Mastercard public qualification and exclusion records',
    'tests/test_mastercard_company_source.py': 'Mastercard collection, eligibility and failure regression coverage',
    'job_bot/company_sources/logo_assets/originals/mastercard.png': 'Reviewed official Mastercard raster mark',
    'job_bot/company_sources/logo_assets/mastercard.png': 'Mastercard mark centered on a white tile',
    'job_bot/company_sources/companies/jpmorgan.py': 'JPMorganChase verified public careers inventory',
    'tests/fixtures/company_sources/jpmorgan_jobs.json': 'Sanitized JPMorganChase public qualification and exclusion records',
    'tests/test_jpmorgan_company_source.py': 'JPMorganChase collection, eligibility, Oracle outage recognition and operator alerts',
    'job_bot/company_sources/logo_assets/originals/jpmorgan.png': 'Reviewed official JPMorganChase raster mark',
    'job_bot/company_sources/logo_assets/jpmorgan.png': 'JPMorganChase mark centered on a white tile',
    'job_bot/company_sources/companies/citi.py': 'Citi verified public careers inventory',
    'tests/fixtures/company_sources/citi_jobs.json': 'Sanitized Citi public qualification and exclusion records',
    'job_bot/company_sources/logo_assets/originals/citi.png': 'Reviewed official Citi raster mark',
    'job_bot/company_sources/logo_assets/citi.png': 'Citi mark centered on a white tile',
    'job_bot/company_sources/companies/intel.py': 'Intel verified public careers inventory',
    'tests/fixtures/company_sources/intel_jobs.json': 'Sanitized Intel public qualification and exclusion records',
    'job_bot/company_sources/logo_assets/originals/intel.png': 'Reviewed official Intel raster mark',
    'job_bot/company_sources/logo_assets/intel.png': 'Intel mark centered on a white tile',
    'tests/fixtures/company_sources/qualcomm_jobs.json': 'Sanitized Qualcomm public qualification and exclusion records',
    'tests/test_qualcomm_company_source.py': 'Qualcomm collection, eligibility, request/retry pacing and operator refusal regressions',
    'job_bot/company_sources/logo_assets/originals/qualcomm.png': 'Reviewed official Qualcomm raster mark',
    'job_bot/company_sources/logo_assets/qualcomm.png': 'Qualcomm mark centered on a white tile',
    'job_bot/company_sources/companies/arm.py': 'Arm verified public careers inventory',
    'tests/fixtures/company_sources/arm_jobs.json': 'Sanitized Arm public qualification and exclusion records',
    'job_bot/company_sources/logo_assets/originals/arm.png': 'Reviewed official Arm raster mark',
    'job_bot/company_sources/logo_assets/arm.png': 'Arm mark centered on a white tile',
    'job_bot/company_sources/companies/chewy.py': 'Chewy verified public careers inventory',
    'tests/fixtures/company_sources/chewy_jobs.json': 'Sanitized Chewy public qualification and exclusion records',
    'job_bot/company_sources/logo_assets/originals/chewy.jpg': 'Reviewed official Chewy raster mark',
    'job_bot/company_sources/logo_assets/chewy.png': 'Chewy mark centered on a white tile',
    'job_bot/company_sources/companies/epicgames.py': 'Epic Games verified public Greenhouse board',
    'tests/fixtures/company_sources/epicgames_jobs.json': 'Sanitized Epic Games public qualification and exclusion records',
    'job_bot/company_sources/logo_assets/originals/epicgames.png': 'Reviewed official Epic Games raster mark',
    'job_bot/company_sources/logo_assets/epicgames.png': 'Epic Games mark centered on a white tile',
    'job_bot/company_sources/companies/airbnb.py': 'Airbnb verified public Greenhouse board',
    'tests/fixtures/company_sources/airbnb_jobs.json': 'Sanitized Airbnb public qualification and exclusion records',
    'job_bot/company_sources/logo_assets/originals/airbnb.png': 'Reviewed official Airbnb raster mark',
    'job_bot/company_sources/logo_assets/airbnb.png': 'Airbnb mark centered on a white tile',
    'job_bot/company_sources/companies/cloudflare.py': 'Cloudflare verified public Greenhouse board',
    'tests/fixtures/company_sources/cloudflare_jobs.json': 'Sanitized Cloudflare public qualification and exclusion records',
    'job_bot/company_sources/logo_assets/originals/cloudflare.jpg': 'Reviewed official Cloudflare raster mark',
    'job_bot/company_sources/logo_assets/cloudflare.png': 'Cloudflare mark centered on a white tile',
    'job_bot/company_sources/oracle_board.py': 'Verified Oracle public search, details, pagination and identity contracts',
    'job_bot/company_sources/companies/dell.py': 'Dell verified public careers inventory',
    'tests/fixtures/company_sources/dell_jobs.json': 'Sanitized Dell public qualification and exclusion records',
    'tests/test_dell_company_source.py': 'Dell collection, eligibility and failure regression coverage',
    'job_bot/company_sources/logo_assets/originals/dell.png': 'Reviewed official Dell raster mark',
    'job_bot/company_sources/logo_assets/dell.png': 'Dell mark centered on a white tile',
    'job_bot/company_sources/companies/fidelity.py': 'Fidelity Workday inventory with accepted four-page polling and persistent checkpoints',
    'tests/fixtures/company_sources/fidelity_jobs.json': 'Sanitized Fidelity Investments public qualification and exclusion records',
    'job_bot/company_sources/logo_assets/originals/fidelity.png': 'Reviewed official Fidelity Investments raster mark',
    'job_bot/company_sources/logo_assets/fidelity.png': 'Fidelity Investments mark centered on a white tile',
    'job_bot/company_sources/companies/vanguard.py': 'Vanguard verified public careers inventory',
    'tests/fixtures/company_sources/vanguard_jobs.json': 'Sanitized Vanguard public qualification and exclusion records',
    'job_bot/company_sources/logo_assets/originals/vanguard.png': 'Reviewed official Vanguard raster mark',
    'job_bot/company_sources/logo_assets/vanguard.png': 'Vanguard mark centered on a white tile',
    'job_bot/company_sources/companies/wellsfargo.py': 'Wells Fargo public Workday inventory with bounded search HTML recovery',
    'tests/fixtures/company_sources/wellsfargo_jobs.json': 'Sanitized Wells Fargo public qualification and exclusion records',
    'job_bot/company_sources/logo_assets/originals/wellsfargo.png': 'Reviewed official Wells Fargo raster mark',
    'job_bot/company_sources/logo_assets/wellsfargo.png': 'Wells Fargo mark centered on a white tile',
    "job_bot/company_sources/companies/zoox.py": "Zoox complete public Lever feed with local eligibility checks",
    'tests/fixtures/company_sources/zoox_jobs.json': 'Sanitized Zoox public qualification and exclusion records',
    'tests/test_zoox_company_source.py': 'Zoox collection, eligibility and failure regression coverage',
    'job_bot/company_sources/logo_assets/originals/zoox.png': 'Reviewed official Zoox raster mark',
    'job_bot/company_sources/logo_assets/zoox.png': 'Zoox mark centered on a white tile',
    'job_bot/company_sources/companies/redhat.py': 'Red Hat verified public careers inventory',
    'tests/fixtures/company_sources/redhat_jobs.json': 'Sanitized Red Hat public qualification and exclusion records',
    'job_bot/company_sources/logo_assets/originals/redhat.png': 'Reviewed official Red Hat raster mark',
    'job_bot/company_sources/logo_assets/redhat.png': 'Red Hat mark centered on a white tile',
    'job_bot/company_sources/companies/adyen.py': 'Adyen Greenhouse board with verified U.S. office aliases',
    'tests/fixtures/company_sources/adyen_jobs.json': 'Three sanitized Adyen experienced, foreign and business controls',
    'job_bot/company_sources/logo_assets/originals/adyen.jpg': 'Reviewed official Adyen social logo image',
    'job_bot/company_sources/logo_assets/adyen.png': 'Adyen logo on a centered white 256px tile',
    'job_bot/company_sources/companies/block.py': 'Block verified Greenhouse board and canonical HTTPS job URLs',
    'tests/fixtures/company_sources/block_jobs.json': 'Three sanitized Block experienced, foreign and business records',
    'job_bot/company_sources/logo_assets/originals/block.png': 'Reviewed official Block raster mark',
    'job_bot/company_sources/logo_assets/block.png': 'Block mark centered on a white 256px tile',
    'job_bot/company_sources/workday_board.py': 'Public Workday CXS collection with order-independent current-head rewind verification',
    'tests/test_added_source_detail_policy.py': 'New detail sources: isolated 403 skips and atomic 401/429/503 failures',
    'tests/test_added_workday_sources.py': 'Added Workday employer and boundary/operator regression coverage',
    'tests/test_wellsfargo_recovery.py': 'Wells Fargo search recovery, cancellation, cooldown and operator evidence regressions',
    'tests/test_workday_board_rewinds.py': 'Workday reordered/moving heads, duplicate continuation, atomic failure and operator regressions',
    "job_bot/company_sources/talentbrew_board.py": "Bounded TalentBrew discovery and depth-limited JSON-LD validation",
    "tests/test_added_talentbrew_sources.py": "TalentBrew collection, Citi whitespace, JSON depth limits and operator evidence",
    'job_bot/company_sources/greenhouse_board.py': 'Verified full-board Greenhouse collector with local eligibility and safe diagnostics',
    'job_bot/company_sources/companies/brex.py': 'Brex verified Greenhouse tenant and corporate job URL contract',
    'tests/test_added_greenhouse_sources.py': 'New Greenhouse registrations: real controls, synthetic tracks and operator evidence',
    'tests/fixtures/company_sources/brex_jobs.json': 'Three sanitized Brex experienced, foreign and business records',
    'job_bot/company_sources/logo_assets/originals/brex.png': 'Reviewed official Brex flag and wordmark',
    'job_bot/company_sources/logo_assets/brex.png': 'Brex wordmark centered on a white 256px tile',
    'job_bot/company_sources/companies/plaid.py': 'Plaid full Ashby feed with structured office and early-career validation',
    'tests/test_plaid_company_source.py': 'Plaid synthetic early-career coverage, real controls and operator-safe failures',
    'tests/fixtures/company_sources/plaid_jobs.json': 'Three sanitized Plaid experienced, foreign and business records',
    'job_bot/company_sources/logo_assets/originals/plaid.png': 'Reviewed official Plaid touch icon',
    'job_bot/company_sources/logo_assets/plaid.png': 'Plaid mark centered on a white 256px tile',
    'job_bot/company_sources/companies/astrolab.py': 'Astrolab Pinpoint full feed and candidate JobPosting date/country validation',
    'tests/test_astrolab_company_source.py': 'Astrolab records, eligibility, detail conflicts and safe operator failures',
    'tests/fixtures/company_sources/astrolab_jobs.json': 'Three sanitized public Astrolab internship and exclusion records',
    'tests/fixtures/company_sources/astrolab_detail.json': 'Astrolab internship JobPosting date, identity and country evidence',
    'job_bot/company_sources/logo_assets/originals/astrolab.png': 'Reviewed official Astrolab touch icon',
    'job_bot/company_sources/logo_assets/astrolab.png': 'Astrolab mark centered on a white 256px tile',
    'job_bot/company_sources/companies/mercury.py': 'Mercury full Greenhouse board with U.S. alternatives and role-specific early-career evidence',
    'tests/test_mercury_company_source.py': 'Mercury real graduate sample, synthetic internships, safe errors, record skips and HTTP cooldowns',
    'tests/fixtures/company_sources/mercury_jobs.json': 'Five sanitized Mercury public records: early-career frontend and experienced/business controls',
    'tests/fixtures/company_sources/mercury_detail.json': 'Mercury frontend detail for public identity, qualifications and original-date parity',
    'job_bot/company_sources/logo_assets/originals/mercury.png': 'Reviewed official Mercury mark from its Greenhouse application header',
    'job_bot/company_sources/logo_assets/mercury.png': 'Mercury mark centered on an opaque white 256px tile',

    'job_bot/company_sources/companies/rivian.py': 'Rivian bounded U.S. Jibe inventory with technical early-career gates including eligible application pools',
    'tests/test_rivian_company_source.py': 'Rivian real both-track fixtures, advisory totals, quiet skips, atomic failures and HTTP cooldowns',
    'tests/fixtures/company_sources/rivian_jobs.json': 'Sixteen sanitized Rivian public software/electrical/graduate and excluded-control records',
    'job_bot/company_sources/logo_assets/originals/rivian.png': 'Reviewed official Rivian homepage touch icon',
    'job_bot/company_sources/logo_assets/rivian.png': 'Rivian black compass mark centered on an opaque white 256px tile',

    'job_bot/company_sources/companies/proctergamble.py': 'P&G public Phenom pagination and local technical early-career qualification checks',
    'tests/test_proctergamble_company_source.py': 'P&G real both-track fixtures, quiet record skips, pagination, safe operator failures and cooldowns',
    'tests/fixtures/company_sources/proctergamble_jobs.json': 'Eleven sanitized P&G internship/graduate and excluded-control records',
    'job_bot/company_sources/logo_assets/originals/proctergamble.png': 'Reviewed official blue P&G circular logo from its careers site',
    'job_bot/company_sources/logo_assets/proctergamble.png': 'P&G circular mark centered on an opaque white 256px tile',
    'job_bot/company_sources/companies/linkedin.py': 'LinkedIn country-scoped SmartRecruiters pagination, public details and local technical early-career gates',
    'tests/test_linkedin_company_source.py': 'LinkedIn real internship, synthetic graduate controls, atomic operator failures and durable cooldowns',
    'tests/fixtures/company_sources/linkedin_jobs.json': 'Six sanitized LinkedIn public records covering an internship and experienced, business and foreign controls',
    'job_bot/company_sources/logo_assets/originals/linkedin.png': 'Reviewed LinkedIn blue wordmark from its public SmartRecruiters job header',
    'job_bot/company_sources/logo_assets/linkedin.png': 'LinkedIn blue wordmark centered on an opaque white 256px tile',

    'job_bot/company_sources/companies/salesforce.py': 'Salesforce worker-parsed summary/description feeds with local U.S. technical early-career gates',
    'tests/test_salesforce_company_source.py': 'Salesforce real tracks, feed reconciliation, worker cancellation, safe failures and HTTP cooldowns',
    'tests/fixtures/company_sources/salesforce_jobs.json': 'Eleven sanitized Salesforce records with real internships, graduates and rejection controls',
    'job_bot/company_sources/logo_assets/originals/salesforce.jpg': 'Reviewed official Salesforce newsroom cloud-logo JPEG',
    'job_bot/company_sources/logo_assets/salesforce.png': 'Salesforce cloud mark centered on an opaque white 256px tile',
    'job_bot/company_sources/companies/atlassian.py': 'Atlassian six-portal iCIMS sitemaps and validated early-career JobPosting details',
    'tests/test_atlassian_company_source.py': 'Atlassian sitemap/detail eligibility, malformed records, atomic batch errors and HTTP cooldowns',
    'tests/fixtures/company_sources/atlassian_jobs.json': 'Seven sanitized Atlassian gallery records covering both tracks and foreign, senior and marketing controls',
    'tests/fixtures/company_sources/atlassian_details.json': 'Five public Atlassian JobPosting role excerpts with original dates and no application metadata',
    'job_bot/company_sources/logo_assets/originals/atlassian.png': 'Reviewed Atlassian blue wordmark from the official careers consent panel',
    'job_bot/company_sources/logo_assets/atlassian.png': 'Atlassian blue mark and wordmark centered on an opaque white tile',
    'job_bot/company_sources/companies/vercel.py': 'Vercel full Greenhouse board with advertised U.S. locations and local technical early-career gates',
    'tests/test_vercel_company_source.py': 'Vercel real internships, synthetic graduates, safe failures, malformed records and HTTP cooldowns',
    'tests/fixtures/company_sources/vercel_jobs.json': 'Five sanitized Vercel records covering two real internships and experienced/foreign/business controls',
    'tests/fixtures/company_sources/vercel_detail.json': 'Vercel summer internship public detail for identity and original publication-date parity',
    'job_bot/company_sources/logo_assets/originals/vercel.png': 'Reviewed official Vercel raster touch icon',
    'job_bot/company_sources/logo_assets/vercel.png': 'Vercel triangle mark centered on an opaque white 256px tile',
    'job_bot/company_sources/companies/rippling.py': 'Rippling country-scoped ATS pagination and public detail hydration with local early-career gates',
    'tests/test_rippling_company_source.py': 'Rippling location-row merging, real internships, synthetic graduates, safe failures and HTTP cooldowns',
    'tests/fixtures/company_sources/rippling_jobs.json': 'Sanitized Rippling internship location rows plus experienced, foreign and business controls',
    'tests/fixtures/company_sources/rippling_details.json': 'Three public Rippling role excerpts with form metadata removed and unverified creation dates',
    'job_bot/company_sources/logo_assets/originals/rippling.png': 'Reviewed official Rippling corporate touch-icon raster',
    'job_bot/company_sources/logo_assets/rippling.png': 'Rippling mark centered on an opaque white 256px tile',
    'job_bot/company_sources/companies/whatnot.py': 'Whatnot anonymous Ashby GraphQL inventory and early-career JobPosting details',
    'tests/test_whatnot_company_source.py': 'Whatnot real tracks, malformed records, atomic operator errors and durable HTTP/cooldown checks',
    'tests/fixtures/company_sources/whatnot_board.json': 'Five sanitized Whatnot public board records with both tracks and exclusion controls',
    'tests/fixtures/company_sources/whatnot_details.json': 'Real Whatnot internship and graduate hydration/JSON-LD role excerpts and publication dates',
    'job_bot/company_sources/logo_assets/originals/whatnot.png': 'Reviewed official Whatnot raster wordmark',
    'job_bot/company_sources/logo_assets/whatnot.png': 'Whatnot mark and wordmark centered on an opaque white tile',
    "job_bot/company_sources/companies/zipline.py": "Zipline full Greenhouse inventory, U.S. technical early-career and robotics-duty gates",
    "tests/test_zipline_company_source.py": "Zipline eligibility, malformed-record isolation, operator errors, HTTP recovery and cooldowns",
    "tests/fixtures/company_sources/zipline_jobs.json": "eleven sanitized real Zipline software, hardware, robotics and excluded control records",
    "tests/fixtures/company_sources/zipline_detail.json": "sanitized Zipline software internship detail for list/detail identity and original-date parity",
    "job_bot/company_sources/companies/drw.py": "DRW complete Greenhouse board with local office, technical-duty and explicit early-career gates",
    "tests/test_drw_company_source.py": "DRW real tracks, synthetic hardware, malformed records, atomic operator errors and HTTP/cooldown checks",
    "tests/fixtures/company_sources/drw_jobs.json": "Eleven sanitized DRW public records covering real tracks, overseas and experienced controls",
    "tests/fixtures/company_sources/drw_detail.json": "Sanitized DRW software internship detail for list identity and original-date parity",
    "job_bot/company_sources/logo_assets/originals/drw.png": "Reviewed official DRW raster touch icon",
    "job_bot/company_sources/logo_assets/drw.png": "Centered DRW mark on an opaque white tile",
    'job_bot/company_sources/companies/ziprecruiter.py': 'ZipRecruiter full Greenhouse board with local U.S. technical early-career eligibility',
    'job_bot/company_sources/logo_assets/originals/ziprecruiter.png': 'Reviewed official ZipRecruiter careers touch-icon raster',
    'job_bot/company_sources/logo_assets/ziprecruiter.png': 'Centered ZipRecruiter office-chair mark on a white 256px tile',
    'tests/test_ziprecruiter_company_source.py': 'ZipRecruiter real tracks, local eligibility, atomic operator failures and HTTP/cooldown checks',
    'tests/fixtures/company_sources/ziprecruiter_jobs.json': 'Seven sanitized real ZipRecruiter jobs with both tracks and exclusion controls',
    'tests/fixtures/company_sources/ziprecruiter_detail.json': 'Sanitized ZipRecruiter graduate detail for original-date and listing parity',

    "job_bot/company_sources/companies/akunacapital.py": "Akuna Capital full Greenhouse board with structured student-stage and local technical/U.S. gates",
    "tests/test_akunacapital_company_source.py": "Akuna live tracks, metadata/qualification gates, safe failures and HTTP/cooldown regressions",
    "tests/fixtures/company_sources/akunacapital_jobs.json": "Eleven sanitized real Akuna internship, graduate, experienced, foreign and event controls",
    "tests/fixtures/company_sources/akunacapital_detail.json": "Sanitized Akuna C++ internship detail for listing identity and original-date parity",
    "job_bot/company_sources/logo_assets/originals/akunacapital.png": "Reviewed official Akuna Capital careers touch-icon PNG",
    "job_bot/company_sources/logo_assets/akunacapital.png": "Centered Akuna cyan and teal mark on an opaque white 256px tile",
    "job_bot/company_sources/companies/snowflake.py": "Snowflake complete Ashby board with local U.S. technical early-career gates",
    "tests/test_snowflake_company_source.py": "Snowflake real graduate, synthetic internships, quiet skips, operator errors and HTTP/cooldown regressions",
    "tests/fixtures/company_sources/snowflake_jobs.json": "Four sanitized Snowflake graduate, foreign internship, marketing and experienced public records",
    "job_bot/company_sources/logo_assets/originals/snowflake.png": "Reviewed official Snowflake corporate 180px PNG mark",
    "job_bot/company_sources/logo_assets/snowflake.png": "Centered Snowflake mark on an opaque white 256px tile",
    "job_bot/company_sources/companies/playstation.py": "PlayStation twelve-board Greenhouse inventory with local U.S. technical early-career gates",
    "tests/test_playstation_company_source.py": "PlayStation real internships, synthetic graduate/hardware, atomic failures and safe HTTP/cooldown checks",
    "tests/fixtures/company_sources/playstation_jobs.json": "Twenty sanitized PlayStation/studio jobs across twelve boards with real internship and exclusion evidence",
    "tests/fixtures/company_sources/playstation_detail.json": "Sanitized PlayStation backend internship detail with original date and list identity parity",
    "job_bot/company_sources/logo_assets/originals/playstation.png": "Reviewed official SIE and PlayStation raster wordmark",
    "job_bot/company_sources/logo_assets/playstation.png": "Centered SIE and PlayStation mark on an opaque white tile",
    'job_bot/company_sources/companies/baesystems.py': 'BAE Systems U.S. Phenom early-career search, HTML original dates and qualification gates',
    'tests/test_baesystems_company_source.py': 'BAE live tracks, malformed records, pagination, safe operator errors and HTTP/cooldown tests',
    'tests/test_baesystems_workflow.py': 'BAE two-pass SQLite and fake-Discord publishing, historical suppression and both tracks',
    'tests/fixtures/company_sources/baesystems_jobs.json': 'Sanitized BAE graduate software and software/electrical co-op details with original dates',
    'job_bot/company_sources/logo_assets/originals/baesystems.png': 'Reviewed BAE Systems red official careers wordmark',
    'job_bot/company_sources/logo_assets/baesystems.png': 'Centered BAE Systems wordmark on an opaque white tile',

    'job_bot/company_sources/companies/humana.py': 'Humana public Phenom pagination, local technical early-career gates and safe diagnostics',
    'tests/test_humana_company_source.py': 'Humana real internships, synthetic graduates, pagination, eligibility and operator/HTTP regressions',
    'tests/fixtures/company_sources/humana_jobs.json': 'Five sanitized real Humana records: two internships and three rejected controls',
    'job_bot/company_sources/logo_assets/originals/humana.png': 'Reviewed official green Humana H raster',
    'job_bot/company_sources/logo_assets/humana.png': 'Centered Humana H on an opaque white 256px tile',
    "job_bot/company_sources/companies/discord.py": "Discord three-board Greenhouse inventory, U.S. early-career gates and safe failures",
    "tests/test_discord_company_source.py": "Discord live exclusions, synthetic tracks, combined-board failures, HTTP recovery and cooldowns",
    "tests/fixtures/company_sources/discord_jobs.json": "Six sanitized live Discord records across three boards; all are ineligible controls",
    "job_bot/company_sources/logo_assets/originals/discord.png": "Reviewed official Discord Greenhouse blue raster mark",
    "job_bot/company_sources/logo_assets/discord.png": "Centered Discord mark on an opaque white 256px tile",
    "job_bot/company_sources/companies/reddit.py": "Reddit full Greenhouse board with local U.S. technical early-career gates and shared safe diagnostics",
    "tests/test_reddit_company_source.py": "Reddit real rejection controls, synthetic tracks, record skips, totals, operator errors and HTTP recovery",
    "tests/fixtures/company_sources/reddit_jobs.json": "Five sanitized Reddit experienced, foreign and unrelated records; no live eligible roles",
    "tests/fixtures/company_sources/reddit_detail.json": "Sanitized Reddit Analytics Engineer detail for list identity and original-date parity",
    "job_bot/company_sources/logo_assets/originals/reddit.png": "Reviewed official Reddit job-board raster logo",
    "job_bot/company_sources/logo_assets/reddit.png": "Centered Reddit orange logo on an opaque white 256px tile",
    "job_bot/company_sources/companies/att.py": "AT&T API collection with cached detail checks and verified newest-first overlap",
    "tests/test_att_company_source.py": "AT&T tracks, location IDs, pagination, bounded search HTML recovery, HTTP headers and operator regressions",
    "tests/fixtures/company_sources/att_jobs.json": "Eleven selected AT&T public records with role/qualification excerpts; not the full inventory",
    "job_bot/company_sources/logo_assets/originals/att.jpg": "Reviewed official AT&T blue globe and black wordmark JPEG",
    "job_bot/company_sources/logo_assets/att.png": "Centered AT&T globe and wordmark on an opaque white tile",
    'job_bot/company_sources/public_json.py': 'Bounded public requests, typed unexpected HTML responses, safe diagnostics and early-career helpers',
    "job_bot/company_sources/sitemap.py": "Bounded XML discovery with durable batches and retryable incomplete details",
    'tests/sitemap_helpers.py': 'Minimal namespaced sitemap fixture encoding',
    'tests/test_sitemap_discovery.py': 'Migrated source checkpoint parity, XML safety, membership changes and atomic operator failures',
    'job_bot/company_sources/companies/universalparks.py': 'Universal parks and Creative public JSON inventory with local technical early-career gates',
    "job_bot/company_sources/companies/nbcuniversal.py": "NBCUniversal direct SmartRecruiters inventory with incremental collection and cached details",
    'job_bot/company_sources/companies/universalmusic.py': 'Universal Music U.S. Workday inventory and candidate-detail eligibility checks',
    'tests/test_universal_company_sources.py': 'Universal fixtures, scopes, pagination, record skips, operator errors, HTTP recovery and two-pass publishing',
    'tests/fixtures/company_sources/universalparks_jobs.json': 'Selected sanitized Universal parks public job records; synthetic positives are created in tests',
    'job_bot/company_sources/logo_assets/originals/universalparks.png': 'Reviewed official Universal parks raster mark',
    'job_bot/company_sources/logo_assets/universalparks.png': 'Centered Universal parks mark on an opaque white 256px tile',
    'tests/fixtures/company_sources/nbcuniversal_jobs.json': 'Selected sanitized NBCUniversal public job records; synthetic positives are created in tests',
    'job_bot/company_sources/logo_assets/originals/nbcuniversal.png': 'Reviewed official NBCUniversal raster mark',
    'job_bot/company_sources/logo_assets/nbcuniversal.png': 'Centered NBCUniversal mark on an opaque white 256px tile',
    'tests/fixtures/company_sources/universalmusic_jobs.json': 'Selected sanitized Universal Music public job records; synthetic positives are created in tests',
    'job_bot/company_sources/logo_assets/originals/universalmusic.png': 'Reviewed official Universal Music raster mark',
    'job_bot/company_sources/logo_assets/universalmusic.png': 'Centered Universal Music mark on an opaque white 256px tile',
    "tests/test_disney_workflow.py": "Disney two-pass SQLite and fake-Discord tracks, historical suppression and direct/All Jobs copies",
    "job_bot/company_sources/companies/disney.py": "Disney API collection with cached detail checks and verified newest-first overlap",
    "tests/test_disney_company_source.py": "Disney real tracks, synthetic hardware, pagination, record skips, operator and HTTP regressions",
    "tests/fixtures/company_sources/disney_jobs.json": "Eleven selected Disney public records and qualification excerpts, not a complete inventory",
    "job_bot/company_sources/logo_assets/originals/disney.png": "Reviewed official Disney Careers black wordmark PNG",
    "job_bot/company_sources/logo_assets/disney.png": "Centered Disney Careers wordmark on an opaque white 256px tile",
    "job_bot/company_sources/companies/cursor.py": "Cursor Ashby inventory, official empty-board verification and local eligibility",
    "tests/test_cursor_company_source.py": "Cursor role filters, strict 404 confirmation, operator reports and HTTP recovery",
    "tests/fixtures/company_sources/cursor_jobs.json": "Four selected Cursor public graduate, foreign and non-early-career controls",
    "job_bot/company_sources/logo_assets/originals/cursor.png": "Reviewed official Cursor 192px raster mark",
    "job_bot/company_sources/logo_assets/cursor.png": "Centered Cursor mark on an opaque white 256px tile",
    "job_bot/company_sources/companies/verizon.py": "Verizon paced Workday collection with two detail workers and cached checks",
    "tests/test_verizon_company_source.py": "Verizon real internship/control fixtures, synthetic graduates, pagination and operator/HTTP regressions",
    "tests/test_workday_request_pacing.py": "registered Workday request/retry spacing, queued cooldowns and operator pacing evidence",
    "tests/test_reported_source_rate_limits.py": "reported source 429s through real HTTP, durable cooldowns and private-data-free operator reports",
    "tests/fixtures/company_sources/verizon_jobs.json": "eight selected sanitized Verizon role and qualification excerpts; not a complete inventory",
    "job_bot/company_sources/logo_assets/verizon.png": "centered official red Verizon wordmark on a white tile",
    "job_bot/company_sources/logo_assets/originals/verizon.png": "reviewed official Verizon Workday PNG wordmark",
    'job_bot/company_sources/companies/tmobile.py': 'Paced T-Mobile sitemap discovery with public summary dates and no Workday reads',
    'tests/test_tmobile_company_source.py': 'T-Mobile public date identity, no Workday dependency, pacing, checkpoint and operator recovery',
    "tests/fixtures/company_sources/tmobile_public_dates.json": "minimal public T-Mobile Date Posted and requisition markup, checked November 17",
    "tests/fixtures/company_sources/tmobile_jobs.json": "selected sanitized T-Mobile internships, HR and experienced control records",
    "job_bot/company_sources/logo_assets/tmobile.png": "centered official T-Mobile magenta T on an opaque white tile",
    "job_bot/company_sources/logo_assets/originals/tmobile.png": "reviewed official T-Mobile JobPosting PNG logo",
    "tests/test_public_json_source.py": "Shared public JSON/HTML classification, recovery, operator diagnostics, privacy and collection bounds",
    "job_bot/company_sources/companies/spotify.py": "Spotify full Lever board, local technical early-career gates and safe public-JSON diagnostics",
    "tests/test_spotify_company_source.py": "Spotify real exclusion controls, synthetic tracks, incomplete records, operator reports and cooldowns",
    "tests/fixtures/company_sources/spotify_jobs.json": "Four sanitized Spotify public sales, security, research and foreign engineering excerpts",
    "job_bot/company_sources/logo_assets/originals/spotify.png": "Reviewed official Spotify careers 512px PNG mark",
    "job_bot/company_sources/logo_assets/spotify.png": "Centered Spotify mark on an opaque white 256px tile",
    "job_bot/company_sources/companies/palantir.py": "Palantir complete Lever board, U.S. technical early-career gates and safe diagnostics",
    "tests/test_palantir_company_source.py": "Palantir live tracks, broad duties, record skips, duplicate conflicts, HTTP recovery and cooldowns",
    "tests/fixtures/company_sources/palantir_jobs.json": "Nine sanitized Palantir public posts with role and qualification excerpts",
    "job_bot/company_sources/logo_assets/originals/palantir.png": "Reviewed Wikimedia raster matching the official Palantir mark and wordmark",
    "job_bot/company_sources/logo_assets/palantir.png": "Centered Palantir mark and wordmark on an opaque white 256px tile",
    "job_bot/company_sources/companies/stripe.py": "Stripe full Greenhouse board, local U.S. technical early-career gates and safe diagnostics",
    "tests/test_stripe_company_source.py": "Stripe live tracks, individual skips, duplicate records, original dates, HTTP recovery and cooldowns",
    "tests/fixtures/company_sources/stripe_jobs.json": "Eleven sanitized Stripe posts: six eligible roles plus foreign, high-school and experienced controls",
    "tests/fixtures/company_sources/stripe_detail.json": "Sanitized Stripe SWE internship detail for list identity and original publication-date parity",
    "job_bot/company_sources/logo_assets/stripe.png": "Centered opaque white tile with the official purple Stripe mark",
    "job_bot/company_sources/logo_assets/originals/stripe.png": "Reviewed official Stripe careers raster touch icon",
    "job_bot/company_sources/companies/skydio.py": "Skydio complete Ashby board, local technical early-career gates and safe failures",
    "tests/test_skydio_company_source.py": "Skydio real tracks, record skips, advisory totals, operator reports, HTTP retries and cooldowns",
    "tests/fixtures/company_sources/skydio_jobs.json": "Seventeen selected Skydio public records with real duties and qualification excerpts",
    "job_bot/company_sources/logo_assets/originals/skydio.png": "Reviewed official Skydio white mark on black raster",
    "job_bot/company_sources/logo_assets/skydio.png": "Centered Skydio mark on an opaque white 256px tile",
    "job_bot/company_sources/companies/boeing.py": "Boeing sitemap discovery, paced JobPosting details and durable batches",
    "tests/test_boeing_company_source.py": "Boeing sitemap checkpoints, eligibility, pacing, operator reports and retry coverage",
    "tests/fixtures/company_sources/boeing_jobs.json": "Twelve selected Boeing public identities and qualification excerpts; not a complete inventory",
    "job_bot/company_sources/logo_assets/originals/boeing.png": "Reviewed official Boeing blue symbol and wordmark raster",
    "job_bot/company_sources/logo_assets/boeing.png": "Centered Boeing mark on an opaque white 256px tile",
    ".codex/agents/code-reviewer.toml": "independent correctness and regression review",
    ".codex/agents/security-reviewer.toml": "security, data integrity and operational safety review",
    ".codex/agents/scraper-reviewer.toml": "scraper coverage, checkpoints and registration review",
    "scripts/pr_review.py": "bounded patch preparation, three read-only review requests and validated findings",
    "tests/test_pr_review.py": "review coverage, input isolation, API failures and safe evidence rendering",
    "docs/AI_PR_REVIEW.md": "reviewer roles, coverage limits and interpretation of advisory findings",
    "scripts/pr_comment.py": "revision checks and bot-owned pull request comment updates",
    "tests/test_pr_comment.py": "comment ownership, pagination, superseded reviews and failure handling",
    ".github/workflows/ai-review.yml": "advisory pull request reviews and separate permissions for publication",
    "tests/test_ai_pr_workflow.py": "trusted revision, least privilege and missing-key reporting checks",
    ".github/pull_request_template.md": "required Why and What changed sections for concise PR descriptions",
    'job_bot/company_sources/companies/coleengineering.py': 'Cole Engineering iCIMS sitemap and undated eligible JobPosting details',
    "tests/test_coleengineering_company_source.py": "Cole real internship/controls, synthetic graduates, HTML pagination, errors and cooldowns",
    "tests/fixtures/company_sources/coleengineering_list.html": "Sanitized complete nine-job Cole iCIMS result markup; no scripts or sessions",
    "tests/fixtures/company_sources/coleengineering_details.json": "Sanitized Cole AI internship and two graduate-ineligible JobPosting controls",
    "job_bot/company_sources/logo_assets/coleengineering.png": "Centered official CESI triangle mark on a white 256px tile",
    "job_bot/company_sources/logo_assets/originals/coleengineering.png": "Reviewed official Cole Engineering careers logo raster",
    "job_bot/company_sources/companies/rtx.py": "RTX newest-first Phenom listing and detail checks with durable Workday application paths",
    "tests/test_rtx_company_source.py": "RTX sort, early stops, Phenom details, provider cooldowns, Workday URL deduplication and publishing",
    "tests/fixtures/company_sources/rtx_jobs.json": "Six sanitized RTX software/electrical/avionics public identities and role excerpts; not a full inventory",
    "tests/fixtures/company_sources/rtx_phenom_jobs.json": "Two sanitized live RTX Phenom search rows with Workday application paths and recency timestamps",
    "job_bot/company_sources/logo_assets/originals/rtx.png": "Reviewed official RTX Workday black wordmark raster",
    "job_bot/company_sources/logo_assets/rtx.png": "Centered RTX black wordmark on an opaque white 256px tile",
    "tests/test_walmart_company_source.py": "Walmart global discovery, local U.S. filtering, detail caching, boundaries and operator reports",
    "tests/test_optiver_company_source.py": "Optiver real tracks, broader duties, incomplete records, operator reports, HTTP recovery and cooldowns",
    "tests/test_publix_company_source.py": "Publix pagination, safe field-level conflicts, atomic ingestion and durable cooldowns",
    "job_bot/company_sources/companies/walmart.py": "Walmart paced global Workday discovery, two detail workers and cached checks",
    "job_bot/company_sources/logo_assets/originals/walmart.png": "Reviewed official Walmart Workday raster spark",
    "job_bot/company_sources/logo_assets/walmart.png": "Centered Walmart yellow spark on an opaque white 256px tile",
    "tests/fixtures/company_sources/walmart_jobs.json": "Selected Walmart live internships, graduate and rejected controls with sanitized qualification excerpts",
    "job_bot/company_sources/companies/optiver.py": "Optiver complete Greenhouse board with structured stages, advertised U.S. scope, original dates and safe errors",
    "job_bot/company_sources/logo_assets/optiver.png": "Centered Optiver orange mark on an opaque white 256px tile",
    "job_bot/company_sources/logo_assets/originals/optiver.png": "Reviewed official Optiver orange brand mark from careers favicon",
    "tests/fixtures/company_sources/optiver_detail.json": "Sanitized Optiver software internship detail matched to the board",
    "tests/fixtures/company_sources/optiver_jobs.json": "Sanitized Optiver 14 live U.S. early-career jobs and five rejection controls; sample envelope",
    "job_bot/company_sources/companies/publix.py": "Publix WordPress inventory, header validation, local eligibility and safe conflict-field diagnostics",
    "job_bot/company_sources/logo_assets/originals/publix.png": "Reviewed official Publix careers raster mark",
    "job_bot/company_sources/logo_assets/publix.png": "Centered Publix green P mark on a white tile",
    "tests/fixtures/company_sources/publix_jobs.json": "Sanitized Publix job headers and qualification excerpts; real rejected controls",
    "job_bot/company_sources/companies/amazon.py": "Amazon newest-first collection across bounded ID-exclusion windows and original-date details",
    "tests/test_amazon_search_windows.py": "Amazon offset-window recovery, complete tail coverage and operator-visible exclusion failures",
    "tests/test_amazon_company_source.py": "Amazon real tracks, pagination, incomplete records, safe operator failures and HTTP cooldown regressions",
    "tests/fixtures/company_sources/amazon_jobs.json": "twelve sanitized Amazon search records and nine public candidate date/details; synthetic envelopes live in tests",
    "job_bot/company_sources/logo_assets/amazon.png": "official Amazon wordmark centered on an opaque white tile",
    "job_bot/company_sources/logo_assets/originals/amazon.png": "reviewed official Amazon press-center raster wordmark",
    "job_bot/company_sources/companies/morganstanley.py": "Morgan Stanley API collection with cached detail checks",
    "tests/test_morganstanley_company_source.py": "real campus tracks, location corrections, quiet skips, safe errors and HTTP cooldown regressions",
    "tests/fixtures/company_sources/morganstanley_jobs.json": "sanitized 13-job campus sample and minimal public details; excludes session/form metadata",
    "job_bot/company_sources/logo_assets/morganstanley.png": "official Morgan Stanley black wordmark centered on a white tile",
    "job_bot/company_sources/logo_assets/originals/morganstanley.png": "reviewed corporate careers-header raster wordmark",
    "job_bot/company_sources/detail_policy.py": "quiet per-job HTTP 403 isolation, safe diagnostics and one-hour checkpoint deferral",
    "tests/test_company_blocked_details.py": "all-detail-adapter refusal/recovery, concurrent siblings, durable restart and quiet reporting regressions",
    "job_bot/company_sources/firefox_client.py": "bounded Firefox reply assembly, transfer diagnostics and shared HTTP handling",
    "tests/test_firefox_client.py": "Leidos parity, cooldowns, split replies and operator-visible transfer failures",
    "job_bot/company_sources/firefox_routes.py": "independent Workday and Rippling browser choices with source proxy precedence",
    "tests/test_firefox_routes.py": "shared browser scheduling, saved deadlines and Workday and Rippling inventory checks",
    "job_bot/company_sources/firefox_worker.py": "isolated Workday and Rippling reads with complete JSON writes across pipe limits",
    "tests/test_firefox_worker.py": "Workday searches, Rippling board checks, challenges, stream isolation and partial writes",
    "deploy/workday-firefox.Dockerfile": "pinned Firefox, Playwright and virtual display for Workday reads",
    "job_bot/company_sources/listing_concurrency.py": "bounded offset prefetch, ordered pages, short-page recovery and concurrent failure handling",
    "tests/test_listing_concurrency.py": "offset ordering, short pages, cancellation, mixed outages and cooldown priority",
    "job_bot/company_sources/concurrency.py": "bounded detail batches, cancellation and shared verification and rate-limit priority",
    "tests/test_company_detail_concurrency.py": "multi-adapter overlap, stable snapshots, cancellation, cooldown and operator-output regressions",
    "job_bot/company_sources/companies/northropgrumman.py": "Northrop Grumman API collection with paced requests, persistent detail checks and newest-first overlap",
    "tests/test_northropgrumman_company_source.py": "inactive northropgrumman XML contract and historical publishing regressions",
    "tests/fixtures/company_sources/northropgrumman_jobs.json": "Selected sanitized Northrop Grumman public listing/detail records; not a complete inventory",
    "tests/fixtures/company_sources/northropgrumman_scope.json": "Real Northrop duty/tenure excerpts covering manufacturing, physical security, GNC and graduate alternatives",
    "tests/fixtures/company_sources/northropgrumman_sitemap.xml": "Selected real Northrop job sitemap URLs; lastmod is not used as the publication date",
    "tests/test_company_batch_continuation.py": "Shared batch commits, continuation ordering and preserved progress on failure",
    "job_bot/company_sources/companies/meta.py": "Meta URL-only sitemap checkpoints with change-driven paced details and quiet invalid-record skips",
    "tests/test_meta_company_source.py": "Meta timestamp-churn isolation, checkpoint migration, safe URL-boundary alerts and both-track publishing",
    "tests/fixtures/company_sources/meta_jobs.json": "Restored sanitized public Meta JobPosting samples for both career tracks",
    "job_bot/company_sources/logo_assets/meta.png": "Restored blue Meta infinity mark on a white 256px tile",
    "job_bot/company_sources/logo_assets/originals/meta.png": "Reviewed official Meta logo raster retained from the earlier adapter",
    "job_bot/discord_reads.py": "bounded Discord read HTTP 503 retries and atomic iterator collection",
    "tests/test_discord_reads.py": "Discord read retry bounds, SDK ownership, partial iterator discard and cancellation",
    "tests/test_discord_notification_recovery.py": "notification 503 recovery, atomic preferences, opt-out races and grouped operator alerts",
    "job_bot/reaction_notifications.py": "reaction panels, bounded read recovery, grouped outage alerts and durable subscriber delivery",
    "job_bot/notification_mappings.json": "stable track/category slots, company letter assignments and explicitly removed company emojis",
    "tests/test_reaction_notifications.py": "reaction selections, durable ping recovery, batch deduplication, isolation and safe operator errors",
    "tests/test_immediate_notifications.py": "immediate card mentions during refresh, opt-out races, overflow recovery and content limits",
    "tests/test_notification_queue.py": "SQLite/Postgres subscriber intent persistence, batch claims, restart recovery and literal scope isolation",
    "alembic/versions/20261016_0015_reaction_notifications.py": "add the user notification preference table; mappings remain in packaged JSON",
    "job_bot/company_sources/companies/anduril.py": "Anduril complete Greenhouse inventory with request-local timeout, early-career gates, original dates and safe diagnostics",
    "tests/test_anduril_company_source.py": "Anduril eligibility, record skips, slow-body deadlines, bounded HTTP recovery and operator reports",
    "tests/fixtures/company_sources/anduril_jobs.json": "sanitized Anduril live software, electrical, design, research and analytics postings plus exclusion controls",
    "tests/fixtures/company_sources/anduril_detail.json": "sanitized Anduril software-intern detail independently matched to the list",
    "job_bot/company_sources/logo_assets/originals/anduril.png": "reviewed Anduril black company mark from its verified Greenhouse application page",
    "job_bot/company_sources/logo_assets/anduril.png": "centered Anduril company mark on a white 256px tile",
    'job_bot/company_sources/companies/deshaw.py': 'D. E. Shaw public Next.js careers data API and validated candidate details',
    "tests/test_deshaw_company_source.py": "D. E. Shaw live tracks, record rejection, safe failures, HTTP recovery and cooldown regressions",
    "tests/fixtures/company_sources/deshaw_jobs.json": "sanitized complete D. E. Shaw public regular/internship hydration and rendered IDs",
    "tests/fixtures/company_sources/deshaw_details.json": "nine live D. E. Shaw candidate details including untrusted generation timestamps",
    "job_bot/company_sources/logo_assets/deshaw.png": "centered white tile with the official blue and green D. E. Shaw wordmark",
    "job_bot/company_sources/logo_assets/originals/deshaw.jpg": "reviewed D. E. Shaw official organization-metadata logo",
    "job_bot/company_sources/companies/janestreet.py": "Jane Street complete JSON feeds, quiet unmatched-job rejection, local eligibility and safe diagnostics",
    "tests/test_janestreet_company_source.py": "Jane Street live tracks, unknown/unmatched-job skips, next-poll correction, HTTP recovery and operator regressions",
    "tests/fixtures/company_sources/janestreet_jobs.json": "sanitized complete Jane Street job feed with live internships, graduates and exclusion controls",
    "tests/fixtures/company_sources/janestreet_directories.json": "complete Jane Street published position IDs for feed and website parity",
    "tests/fixtures/company_sources/janestreet_details.json": "visible SWE internship, graduate and FPGA graduate details for list and application parity",
    "job_bot/company_sources/logo_assets/janestreet.png": "centered white tile with official Jane Street concentric mark and wordmark",
    "job_bot/company_sources/logo_assets/originals/janestreet.png": "reviewed Jane Street official raster brand image from careers metadata",
    "job_bot/company_sources/companies/docusign.py": "Docusign bounded empty-page collection, ID deduplication, local early-career gates and original dates",
    "tests/test_docusign_company_source.py": "Docusign eligibility, advisory totals, ID deduplication, pagination bounds, operator reports and durable cooldowns",
    "tests/fixtures/company_sources/docusign_jobs.json": "sanitized complete Docusign U.S. inventory and foreign control verified against official listings",
    "job_bot/company_sources/logo_assets/docusign.png": "centered white tile with Docusign's official red and purple mark",
    "job_bot/company_sources/logo_assets/originals/docusign.png": "reviewed Docusign corporate Apple touch icon",
    "job_bot/company_sources/records.py": "quiet single-job validation guards, nullable Greenhouse internal IDs and raw-row pagination bookkeeping",
    "tests/test_company_advisory_totals.py": "Advisory totals across adapters, Workday rewind verification and actual-row limit diagnostics",
    "tests/test_company_record_skips.py": "all-company missing-field and detail rejection, pagination, next-poll correction and quiet runner/reporting regressions",
    "tests/test_company_unknown_jobs.py": "all-company unusable job records, nested metadata and malformed detail jobs preserving valid observations",
    "job_bot/company_sources/companies/blueorigin.py": "paced Blue Origin API collection, deferred 429s and cached detail checks",
    "tests/test_blueorigin_company_source.py": "Blue Origin tracks, pagination/identity reports, HTML recovery and exhaustion, local scope and cooldown tests",
    "tests/fixtures/company_sources/blueorigin_jobs.json": "sanitized Blue Origin query inventories and public details for both tracks and rejection controls",
    "job_bot/company_sources/logo_assets/blueorigin.png": "centered Blue Origin feather mark on an opaque white tile",
    "job_bot/company_sources/logo_assets/originals/blueorigin.png": "reviewed official Workday Blue Origin feather logo",

    "job_bot/company_sources/companies/twilio.py": "Twilio API collection with cached detail checks and verified newest-first overlap",
    "tests/test_twilio_company_source.py": "Twilio live exclusions, synthetic eligible tracks, strict pagination, operator output and cooldowns",
    "tests/fixtures/company_sources/twilio_jobs.json": "sanitized Twilio U.S. inventory and technical candidate details; no live eligible roles",
    "job_bot/company_sources/logo_assets/twilio.png": "centered white tile with Twilio official red four-dot mark",
    "job_bot/company_sources/logo_assets/originals/twilio.png": "reviewed Twilio corporate Apple touch icon from the official careers page",

    "scripts/benchmark_feed_ingestion.py": "isolated SQLite ingestion benchmark comparing identical normal and batched workloads",
    "tests/test_feed_ingest_fastpath.py": "unchanged-batch identity, delivery, restart, rollback, ordering and database-call regressions",
    "job_bot/company_logo_cards.py": "DS-1 logo attachments, content-versioned filenames and Discord thumbnail verification",
    "job_bot/source_codes.py": "stable DS-1 direct, DS-2+ GitHub and DSJ-17 Jobright footer attribution",
    "scripts/build_company_logo_tiles.py": "offline generation of centered opaque white logo tiles from reviewed originals",
    "tests/test_company_logo_tiles.py": "logo tile contrast, centering, padding, upload and hidden-attachment regression tests",
    "job_bot/company_sources/logos.py": "verified direct-source company logos and provenance-aware employer matching",
    "scripts/repair_direct_logos.py": "audited Discord thumbnail repair across configured channels and primary All Jobs threads; dry-run by default",
    "scripts/repair_source_footers.py": "audited historical job footer migration with ownership, cutoff and edit verification",
    "tests/test_repair_source_footers.py": "footer-only migration, ownership, idempotence, archive restoration and edit verification",
    "tests/test_repair_direct_logos.py": "historical logo repair scope, preservation, idempotence and verification tests",
    "scripts/smoke_company_logos.py": "read-only bounded HTTP and image-signature checks for the company logo catalog",
    "tests/test_company_logos.py": "mandatory registry/logo coverage and both-track persistence and thumbnail-copy regression tests",
    "docs/COMPANY_LOGOS.md": "verified company-logo URLs, provenance, maintenance and onboarding contract",
    "job_bot/company_sources/companies/micron.py": "Micron paced search and detail batches, verified newest-first overlap and shared refusal handling",
    "tests/test_micron_company_source.py": "Micron advisory totals, senior exclusions, record recovery, concurrency and safe errors",
    "scripts/stress_micron_source.py": "paced Micron Latest/Distance ID comparisons, bounded verification concurrency and request budgets",
    "tests/test_stress_micron_source.py": "offline checks for Micron live ID-set verification, pacing, request budgets and response cleanup",
    "tests/test_company_newest_order.py": "cross-provider newest-first pagination and unchanged job-content coverage under 800-to-799 total drift",
    "tests/fixtures/company_sources/micron_jobs.json": "sanitized Micron public search/detail samples including graduates omitted by seniority filters",
    "job_bot/company_sources/logo_assets/micron.png": "centered white tile with Micron official black m mark",
    "job_bot/company_sources/logo_assets/originals/micron.png": "reviewed Micron corporate raster mark from its university careers page",
    "job_bot/company_sources/companies/uber.py": "Uber API collection with cached detail checks and verified newest-first overlap",
    "tests/test_uber_company_source.py": "Uber U.S.-only API requests, local title-only eligibility, real internship, pagination and safe failure regressions",
    "tests/fixtures/company_sources/uber_jobs.json": "sanitized Uber graduate, experienced, foreign and unrelated sample records",
    "job_bot/company_sources/logo_assets/uber.png": "centered white tile with official black-backed Uber wordmark",
    "job_bot/company_sources/logo_assets/originals/uber.png": "reviewed Uber wordmark linked by the official Oracle careers tenant",
    "job_bot/company_sources/companies/amd.py": "AMD Jibe/iCIMS student and graduate pagination, eligibility, original dates and structured HTTP evidence",
    "tests/test_amd_company_source.py": "AMD eligibility, complete pagination, privacy and isolated gateway alert tests",
    "tests/fixtures/company_sources/amd_jobs.json": "sanitized real AMD student and graduate records with foreign and ineligible controls",
    "job_bot/company_sources/logo_assets/amd.png": "centered opaque white AMD company logo tile",
    "job_bot/company_sources/logo_assets/originals/amd.jpg": "reviewed official AMD black portal wordmark",
    "job_bot/company_sources/companies/cisco.py": "Cisco API collection with cached detail checks and verified newest-first overlap",
    "tests/test_company_future_opportunities.py": "shared and company future-opportunity acceptance with Greenhouse identity guards",
    "tests/test_cisco_company_source.py": "Cisco real future-opportunity co-op/graduate fixtures, eligibility and transport regressions",
    "tests/fixtures/company_sources/cisco_2029701.json": "sanitized Cisco embedded co-op with actual future-opportunity disclaimer and student qualifications",
    "tests/fixtures/company_sources/cisco_jobs.json": "sanitized complete Cisco U.S. early-career search and minimal public candidate detail evidence",
    "job_bot/company_sources/logo_assets/cisco.png": "centered official Cisco cyan mark on an opaque white tile",
    "job_bot/company_sources/logo_assets/originals/cisco.png": "reviewed official Cisco careers PNG logo",
    "job_bot/company_sources/companies/visa.py": "Visa public-board discovery with board-independent canonical URLs and local eligibility",
    "tests/test_visa_company_source.py": "Visa live graduate fixtures, synthetic internships, pagination, record skips, HTTP recovery and operator regressions",
    "tests/fixtures/company_sources/visa_jobs.json": "sanitized complete Visa U.S. boards and public candidate details checked against website identities",
    "job_bot/company_sources/logo_assets/visa.png": "centered opaque white tile with official blue Visa wordmark",
    "job_bot/company_sources/logo_assets/originals/visa.png": "reviewed official Visa careers navigation PNG logo",
    "job_bot/company_sources/companies/datadog.py": "Datadog full Greenhouse board with local technical career gates, original dates and safe failures",
    "tests/test_datadog_company_source.py": "Datadog real internship controls, synthetic graduates/hardware, identity, privacy and HTTP regressions",
    "tests/fixtures/company_sources/datadog_jobs.json": "nine sanitized Datadog real-format jobs; selected inventory sample",
    "tests/fixtures/company_sources/datadog_detail.json": "sanitized Datadog SWE internship detail for publication date and list parity",
    "job_bot/company_sources/logo_assets/datadog.png": "centered Datadog purple dog mark on an opaque white tile",
    "job_bot/company_sources/logo_assets/originals/datadog.png": "reviewed official Datadog careers header PNG mark",
    "job_bot/company_sources/companies/coinbase.py": "Coinbase complete Greenhouse inventory, local technical early-career gates and safe operator diagnostics",
    "tests/test_coinbase_company_source.py": "Coinbase live internships, synthetic graduates, record skips, privacy, HTTP and cooldown regressions",
    "tests/fixtures/company_sources/coinbase_jobs.json": "sanitized complete Coinbase board with verified website ID parity and real internship controls",
    "tests/fixtures/company_sources/coinbase_detail.json": "sanitized Coinbase SWE internship detail for original-date and list parity",
    "job_bot/company_sources/logo_assets/coinbase.png": "centered opaque white tile with official Coinbase blue C",
    "job_bot/company_sources/logo_assets/originals/coinbase.png": "reviewed official Coinbase Apple touch icon",
    "job_bot/company_sources/companies/voloridge.py": "Voloridge complete Greenhouse inventory, local internship/graduate gates and safe failure diagnostics",
    "tests/test_voloridge_company_source.py": "Voloridge live tracks, fellowship evidence, schema/privacy, HTTP recovery and operator regressions",
    "tests/fixtures/company_sources/voloridge_jobs.json": "sanitized complete Voloridge board with real internships, graduates and rejected controls",
    "tests/fixtures/company_sources/voloridge_detail.json": "sanitized Voloridge graduate detail for list identity and original-date parity",
    "job_bot/company_sources/logo_assets/voloridge.png": "centered opaque white tile with official Voloridge logo",
    "job_bot/company_sources/logo_assets/originals/voloridge.jpg": "reviewed official Voloridge Investment Management JPEG logo",
    "job_bot/company_sources/companies/ebay.py": "eBay API collection with cached detail checks and verified newest-first overlap",
    "job_bot/company_sources/certificates/sectigo_public_server_authentication_ca_dv_r36.pem": "Public Sectigo DV R36 intermediate for RippleMatch; full trusted-root chain still required",
    "tests/test_ebay_company_source.py": "eBay live tracks, synthetic hardware, schema/pagination failures, privacy and cooldown regressions",
    "tests/fixtures/company_sources/ebay_jobs.json": "sanitized eBay U.S. Phenom board and distinct RippleMatch student jobs with real both-track details",
    "job_bot/company_sources/logo_assets/ebay.png": "centered official eBay wordmark on an opaque white tile",
    "job_bot/company_sources/logo_assets/originals/ebay.png": "reviewed official eBay press-room PNG wordmark",
    "job_bot/company_sources/companies/axiomspace.py": "paced Axiom Space API collection, deferred 429s and cached newest-first checks",
    "tests/test_axiomspace_company_source.py": "Axiom Space live internships, synthetic graduate/hardware cases, pagination, operator failures and cooldowns",
    "tests/fixtures/company_sources/axiomspace_jobs.json": "sanitized Axiom Space complete search and candidate detail records with visible descriptions only",
    "job_bot/company_sources/logo_assets/axiomspace.png": "centered white tile with official Axiom Space wordmark on black",
    "job_bot/company_sources/logo_assets/originals/axiomspace.png": "reviewed 85px Axiom Space Workday header logo",
    "job_bot/company_sources/companies/boozallen.py": "Booz Allen Hamilton API collection with cached detail checks",
    "tests/test_boozallen_company_source.py": "Booz Allen live SWE/FPGA interns and SWE/AI graduates, eligibility, pagination and operator regressions",
    "tests/fixtures/company_sources/boozallen_jobs.json": "selected sanitized Booz Allen internships, graduates and junior control; not the complete inventory",
    "job_bot/company_sources/logo_assets/boozallen.png": "centered Booz Allen cyan and black mark on an opaque white tile",
    "job_bot/company_sources/logo_assets/originals/boozallen.png": "reviewed official Booz Allen Workday PNG mark",
    "job_bot/company_sources/companies/f5.py": "F5 API collection with cached detail checks and verified newest-first overlap",
    "tests/test_f5_company_source.py": "F5 live internships, synthetic graduates/hardware, pagination, retries and operator diagnostics",
    "tests/fixtures/company_sources/f5_jobs.json": "selected sanitized F5 live internships and rejected controls; not the complete inventory",
    "job_bot/company_sources/logo_assets/f5.png": "centered opaque white tile with official red F5 mark",
    "job_bot/company_sources/logo_assets/originals/f5.png": "reviewed 85px F5 Workday header PNG logo",
    "job_bot/company_sources/companies/xai.py": "xAI SpaceXSI program checks across both shared Greenhouse boards and early-career filters",
    "tests/test_xai_company_source.py": "xAI shared-board coverage, SpaceX deduplication, eligibility and operator evidence",
    "tests/fixtures/company_sources/xai_jobs.json": "sanitized complete xAI / SpaceXSI board with real internship and graduate jobs",
    "tests/fixtures/company_sources/xai_details.json": "sanitized xAI internship and two graduate details for original-date and identity parity",
    "job_bot/company_sources/logo_assets/xai.png": "centered opaque white tile with the official xAI / SpaceXSI brand symbol",
    "job_bot/company_sources/logo_assets/originals/xai.png": "reviewed black brand symbol from the official xAI careers site's icon link",
    "job_bot/company_sources/companies/spacex.py": "SpaceX complete Greenhouse board, local technical early-career gates, explicit U.S. locations and safe failures",
    "tests/test_spacex_company_source.py": "SpaceX live tracks, duty/location/qualification gates, full inventory failures, operator reports and cooldowns",
    "tests/fixtures/company_sources/spacex_jobs.json": "sanitized live SpaceX software, silicon, electrical, GNC and robotics jobs with rejected controls",
    "tests/fixtures/company_sources/spacex_detail.json": "sanitized SpaceX software internship detail for list/detail identity and original-date parity",
    "job_bot/company_sources/logo_assets/spacex.png": "centered opaque white tile with the SpaceX black wordmark",
    "job_bot/company_sources/logo_assets/originals/spacex.png": "reviewed SpaceX wordmark from its official Greenhouse application page",
    "job_bot/company_sources/companies/shopify.py": "Shopify public .data inventory and detail validation with local eligibility",
    "tests/test_shopify_company_source.py": "Shopify data routes, career-stage caching, incomplete-detail retry and safe reporting",
    "tests/fixtures/company_sources/shopify_jobs.json": "sanitized Shopify inventory and detail controls; no recruiting or application metadata",
    "job_bot/company_sources/logo_assets/shopify.png": "centered Shopify green bag mark on a white tile",
    "job_bot/company_sources/logo_assets/originals/shopify.png": "reviewed Shopify official careers raster touch icon",
    "job_bot/company_sources/companies/riot.py": "Riot Greenhouse board with bounded body-transfer recovery, local eligibility and safe diagnostics",
    "tests/test_riot_company_source.py": "Riot live internship and synthetic graduate eligibility, full inventories, operator errors and cooldowns",
    "tests/fixtures/company_sources/riot_jobs.json": "sanitized Riot live internship, experienced, foreign and unrelated control posts",
    "tests/fixtures/company_sources/riot_detail.json": "sanitized Riot internship detail for list/detail parity and original date verification",
    "job_bot/company_sources/logo_assets/riot.png": "centered white tile with Riot Games fist mark",
    "job_bot/company_sources/logo_assets/originals/riot.png": "reviewed Riot Games official Apple touch icon",
    "job_bot/company_sources/companies/doordash.py": "DoorDash USA Greenhouse inventory with safe metadata names, local eligibility and diagnostics",
    "tests/test_doordash_company_source.py": "DoorDash live early-career fixtures, scope, complete snapshots, operator diagnostics and cooldowns",
    "tests/fixtures/company_sources/doordash_jobs.json": "sanitized DoorDash USA posts with both live tracks and experienced/unrelated controls",
    "tests/fixtures/company_sources/doordash_canada_detail.json": "sanitized officially linked Canadian internship rejection control",
    "job_bot/company_sources/logo_assets/doordash.png": "centered white tile with DoorDash orange company mark",
    "job_bot/company_sources/logo_assets/originals/doordash.png": "reviewed DoorDash raster mark from its confirmed Greenhouse application page",
    "job_bot/company_sources/companies/google.py": "Google public RPC with bounded empty-page pagination, ID deduplication, eligibility and safe diagnostics",
    "tests/test_google_company_source.py": "Google advisory totals, empty-page termination, ID deduplication, boundaries, operator reports and cooldowns",
    "tests/fixtures/company_sources/google_jobs.json": "sanitized Google RPC rows with software, silicon, research, entry-level and rejection controls",
    "job_bot/company_sources/logo_assets/google.png": "centered white tile with the verified Google wordmark",
    "job_bot/company_sources/logo_assets/originals/google.png": "reviewed Google homepage raster wordmark",
    "job_bot/company_sources/companies/dropbox.py": "Dropbox complete public Greenhouse board, local eligibility, and safe actionable diagnostics",
    "tests/test_dropbox_company_source.py": "Dropbox real-format rejected inventory, synthetic eligible tracks, and operator error coverage",
    "tests/fixtures/company_sources/dropbox_jobs.json": "sanitized Dropbox public board sample; all live sample roles are ineligible",
    "job_bot/company_sources/companies/waymo.py": "Waymo Greenhouse board with safe metadata-name selection and local career/date checks",
    "tests/test_waymo_company_source.py": "Waymo real-format inventory, eligibility, application identity, metadata privacy, and failure contracts",
    "tests/fixtures/company_sources/waymo_jobs.json": "sanitized Waymo public Greenhouse jobs and eligibility metadata",
    "job_bot/company_sources/companies/leidos.py": "Leidos Workday offset prefetch, stall detection, cached details and verification handling",
    "tests/test_leidos_company_source.py": "Leidos serial and concurrent inventory parity, null rows, stalls and operator diagnostics",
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
    "docs/DIRECT_SOURCE_ORDERING.md": "all registered company collection paths, verified newest-first controls and ordering limitations",
    "docs/CUSTOM_CAREERS_SITEMAP_AUDIT.md": "historical custom careers discovery costs and superseding API-first decisions",
    "tests/test_company_cache_lifetime.py": "existing checkpoints survive Sunday, DST, weekly and yearly boundaries without backfill",
    "job_bot/company_sources/detail_cache.py": "durable completed-detail fingerprints, failure-safe skips and change-driven rechecks",
    "job_bot/company_sources/pcs_api.py": "paced newest-first PCS search inventory, shared caches and pacing diagnostics",
    "tests/test_company_detail_cache.py": "registered API detail reuse, incomplete recovery, durable failure/restart and refresh checks",
    "tests/test_pcs_api_company_sources.py": "registered PCS ordering, eligibility, advisory totals, per-company pacing and refusal diagnostics",
    "tests/test_http_refusal_evidence.py": "safe HTTP refusal headers, explicit WAF signals, both clients and rendered PCS alerts",
    "job_bot/company_sources/incremental.py": "committed listing fingerprints and four unchanged-page hourly boundaries without scheduled rescans",
    "tests/test_incremental_company_inventory.py": "registered incremental paths, durable cache failure safety, per-query overlap and daily backdated-job recovery",
    "docs/SOURCE_CODES.md": "Discord footer codes mapped to feeds",
    "docs/STRUCTURE.md": "generated file map; descriptions come from this script",
    "scripts/generate_docs.py": "refreshes the file map and flags docs to review; never changes Git staging",
    ".githooks/post-commit": "refreshes docs after commits without amending them",
    # job_bot/ core
    "job_bot/alert_details.py": "bounded operator evidence, secret redaction, measured operations and reviewed runtime recovery policies",
    "tests/test_operator_alert_contract.py": "audits all owned error events and verifies rendered timing, recovery, privacy and HTTP evidence",
    "job_bot/mvp_runtime.py": "Discord client, poll loops, persistent card actions and reaction callbacks; member/message tracking disabled",
    "job_bot/config.py": "loads AppConfig with explicit, isolated Discord destinations and notification settings",
    "job_bot/environment.py": "selects production/development destinations and prevents database fallback",
    "job_bot/error_alerts.py": "captures runtime errors, defers Gateway reconnect pings until unresolved, and retries queued Discord alerts",
    "job_bot/models.py": "shared data models (AppConfig, JobPosting)",
    "job_bot/github_feeds.py": "feed definitions, bounded worker parsing/hashing, README application columns and per-snapshot posting dates",
    "job_bot/feed_pipeline.py": "completion-order feed ingestion, silent baselines, publication signals and per-source diagnostics",
    "job_bot/feed_health.py": "feed recovery announcements and operator pings for every failed attempt",
    "job_bot/feed_publisher.py": "TrackChannelPublisher for scoped and full outbox passes, primary receipts, Daily Brief windows and copies",
    "job_bot/job_card_actions.py": "Persistent single/bulk link buttons with private exact-URL responses and safe failure diagnostics",
    "tests/test_job_card_actions.py": "Single/bulk link privacy, history ordering, URL fidelity, restart dispatch and operator diagnostics",
    "tests/test_direct_categories.py": "direct category and All Jobs migration, warning locality, retry recovery, and worker lifecycle",
    "job_bot/direct_scraper_mirror.py": "scoped direct category and All Jobs copies, durable receipts and legacy card recovery",
    "job_bot/workday_link_mirror.py": "personal Workday URL copies from one selected consolidated track/thread with safe failure reporting",
    "tests/test_workday_link_mirror.py": "Workday host and track/thread selection, delivery isolation and operator-facing failure coverage",
    "job_bot/jobright_links.py": "resolves paced Jobright API links, quietly retains missing-link fallbacks, and verifies/renews sessions",
    "job_bot/log_threads.py": "permanent Core feeds, Direct scrapers and errors threads, isolated silent error copies, and Jobright notifications",
    "job_bot/database.py": "four-table persistence, matching, delivery receipts, notification preferences and optional page deadlines",
    "job_bot/utils/async_work.py": "context-preserving synchronous workers drained before cancellation releases caller locks",
    "tests/test_feed_cpu_work.py": "parser/matcher responsiveness, cancellation-safe transactions, date refresh and identity-first matching",
    "scripts/benchmark_feed_cpu.py": "synthetic parser/matcher CPU benchmark using temporary SQLite without network or credentials",
    "job_bot/core_schema_migration.py": "frozen SQLite/Postgres conversion to three core tables and operational-state rollback",
    "tests/test_core_tables.py": "core-schema conversion, delivery recovery, URL history, and checkpoint preservation",
    "job_bot/branding.py": "ATS logo discovery, Workday page cooldowns, optional verification fallback and website icons",
    "job_bot/employer_metadata.py": "conflict-only employer verification with bounded public fetches, Workday deferral and persistent cache",
    "job_bot/posting_warnings.py": "similarity and matching-link conflict reasons with destination-local links for copied job cards",
    "tests/test_employer_metadata.py": "structured employer evidence, conflict resolution, cache behavior, and public-fetch boundaries",
    "tests/test_posting_warnings.py": "metadata-conflict warnings, local message links, deleted targets, and unavailable history",
    "job_bot/scrape_diagnostics.py": "per-source outcomes and outage labels, failure runtime, new-job titles, safe diagnostics and scrape context",
    "job_bot/scrape_status.py": "paginated reports, outages grouped by provider, HTML warnings, diagnostic attachments and alert delivery",
    # company sources
    "job_bot/company_sources/base.py": "CompanySource protocol and results with optional post-ingestion checkpoints",
    "job_bot/company_sources/registry.py": "COMPANY_SOURCE_REGISTRY mapping",
    "job_bot/company_sources/coverage.py": "Registry-derived company coverage and Jobright/GitHub exclusion policy",
    "job_bot/company_sources/cooldowns.py": "saved rate-limit and verification deadlines shared with optional Workday page readers",
    "tests/test_branding.py": "ATS logo extraction, fallback and host-specific Workday challenge cooldowns",
    "tests/test_error_alerts.py": "Discord operator routing, failure capture and optional-logo delivery regressions",
    "tests/test_workday_page_cooldowns.py": "Workday API and optional page isolation, cross-reader waits, restart, expiry and recovery",
    "job_bot/company_sources/runner.py": "company collection, completed-source delivery signals, cache commits, cooldowns and outage decisions",
    "job_bot/poll_publisher.py": "coalesces newly queued jobs during collection and awaits the final outbox check",
    "tests/test_poll_publisher.py": "company and core delivery timing, duplicate receipts, failed checkpoints and cancellation",
    "job_bot/company_sources/icims_availability.py": "same-poll iCIMS gateway and DNS outage checks with Jibe search evidence",
    "job_bot/company_sources/pacing.py": "source-wide request-start spacing and cancellation-safe cooldown checks",
    "tests/test_source_pacing.py": "concurrent request spacing and cancelled/deferred waiter regressions",
    "job_bot/company_sources/companies/ibm.py": "IBM country-only API with verified 100-row date-ordered pages",
    "job_bot/company_sources/companies/microsoft.py": "Microsoft API collection with cached detail checks and verified newest-first overlap",
    "tests/fixtures/company_sources/microsoft_detail.json": "Sanitized real Tulsa PCS detail preserving requisition identity, original date and public application state",
    "tests/test_microsoft_company_source.py": "inactive microsoft XML contract and historical publishing regressions",
    "job_bot/company_sources/companies/pinterest.py": "Pinterest Greenhouse inventory with strict U.S. technical intern/new-grad filtering and original publication dates",
    "tests/test_pinterest_company_source.py": "Pinterest validation, eligibility, SQLite dedupe, and operator timeout evidence without partial ingestion",
    "tests/fixtures/company_sources/pinterest_jobs.json": "sanitized Pinterest university jobs including U.S. and foreign alternatives",
    "scripts/smoke_pinterest_source.py": "live Pinterest adapter verification without credentials, database writes, or Discord",
    "job_bot/company_sources/companies/nvidia.py": "NVIDIA bounded U.S. discovery, calendar-date preservation, and ordering diagnostics",
    "tests/test_nvidia_company_source.py": "NVIDIA eligibility, age-independent pagination, ordering alerts and advertised-date publishing",
    "tests/test_direct_discovery_policy.py": "direct publication baselines, scope changes, checkpoint resets, discovery retries and safe operator failures",
    "tests/fixtures/company_sources/nvidia_page_1.json": "NVIDIA-format jobs with synthetic eligibility and malformed-record cases",
    "tests/fixtures/company_sources/nvidia_page_2.json": "NVIDIA-format pagination boundary fixture",
    "tests/fixtures/company_sources/nvidia_empty.json": "valid empty NVIDIA search response",
    "scripts/smoke_nvidia_source.py": "live NVIDIA adapter verification without database writes or Discord",
    "job_bot/company_sources/companies/ramp.py": "Ramp public Ashby adapter with U.S., technical-role, and explicit intern/new-grad eligibility checks",
    "tests/test_ramp_company_source.py": "Ramp fixtures, eligibility boundaries, date handling, and two-pass SQLite workflow",
    "tests/fixtures/company_sources/ramp_jobs.json": "sanitized Ramp public internship inventory",
    "scripts/smoke_ramp_source.py": "live Ramp adapter verification without credentials, database writes, or Discord",
    "job_bot/company_sources/companies/netflix.py": "Netflix API collection with cached detail checks and verified newest-first overlap",
    "tests/test_netflix_company_source.py": "Netflix fuzzy search, detail dates, pagination, eligibility, and two-pass SQLite workflow",
    "tests/fixtures/company_sources/netflix_intern.json": "sanitized Netflix technical internship search response",
    "tests/fixtures/company_sources/netflix_new_grad.json": "sanitized Netflix fuzzy new-grad search with experienced false positives",
    "tests/fixtures/company_sources/netflix_details.json": "sanitized Netflix internship details with authoritative posting dates",
    "scripts/smoke_netflix_source.py": "live Netflix adapter verification without credentials, database writes, or Discord",
    "job_bot/company_sources/companies/hrt.py": "HRT public Greenhouse inventory with structured early-career tags, technical role checks, and U.S. locations",
    "tests/test_hrt_company_source.py": "HRT metadata, technical programs, date and location validation, and two-pass SQLite workflow",
    "tests/fixtures/company_sources/hrt_jobs.json": "sanitized HRT early-career jobs and experienced rejection examples",
    "scripts/smoke_hrt_source.py": "live HRT adapter verification without credentials, database writes, or Discord",
    "job_bot/company_sources/companies/lockheed.py": "Lockheed broad U.S. Eightfold inventory, matching page overlap and safe pagination failures",
    "tests/test_lockheed_company_source.py": "Lockheed eligibility, duplicate-only pages, atomic operator failures and two-pass SQLite workflow",
    "tests/fixtures/company_sources/lockheed_page_1.json": "sanitized Lockheed college/intern filtered search page",
    "tests/fixtures/company_sources/lockheed_intern.json": "sanitized Lockheed internship-only search page",
    "scripts/smoke_lockheed_source.py": "live Lockheed Martin adapter verification without credentials, database writes, or Discord",
    "job_bot/company_sources/eligibility.py": "Shared technical and chip-design titles, tracks, and required-experience checks for company adapters",
    "job_bot/company_sources/companies/adobe.py": "Adobe API collection with cached detail checks and verified newest-first overlap",
    'job_bot/company_sources/companies/capitalone.py': 'Capital One job-card pagination excluding navigation controls, with original-date details',
    "job_bot/company_sources/companies/notion.py": "Notion Ashby board with safe employment-type and URL gates for U.S. technical tracks",
    "tests/test_capitalone_api.py": "Capital One card/navigation separation, pagination limits and safe operator regressions",
    "tests/test_added_company_sources.py": "Capital One/Notion contracts and Adobe concurrency, cancellation, cooldown, privacy, and eligibility regressions",
    "tests/fixtures/company_sources/adobe_search.json": "sanitized Adobe U.S. university search response and exact facets",
    "tests/fixtures/company_sources/adobe_details.json": "Adobe public qualifications, career metadata, locations, and original dates",
    "tests/fixtures/company_sources/capitalone_intern.json": "minimal Capital One U.S. internship result HTML and applied facets",
    "tests/fixtures/company_sources/capitalone_campus.json": "minimal Capital One U.S. campus result HTML with overlapping candidates",
    "tests/fixtures/company_sources/capitalone_detail.html": "Capital One internship JobPosting JSON-LD and original date",
    "tests/fixtures/company_sources/notion_jobs.json": "Notion internship, graduate, and explicitly ineligible Early Career public rows",
    "job_bot/company_sources/companies/apple.py": "Apple session-aware API collection with bounded HTTP recovery and cached discovery",
    "tests/test_apple_company_source.py": "Apple session recovery, unavailable-detail isolation, safe diagnostics and eligibility validation",
    "tests/test_apple_http_recovery.py": "Apple HTTP/body retries, session continuity, atomic failures and durable refusal diagnostics",
    "tests/fixtures/company_sources/apple_jobs.json": "sanitized Apple technical early-career search rows and rejection examples",
    "tests/fixtures/company_sources/apple_details.json": "allowlisted Apple internship and early-career qualifications, locations, and source dates",
    "job_bot/company_sources/companies/abbott.py": "Abbott API collection with cached detail checks and verified newest-first overlap",
    "job_bot/company_sources/companies/robinhood.py": "Greenhouse early-talent metadata, technical titles, U.S. locations, and original dates",
    'job_bot/company_sources/companies/epic.py': 'Epic public ID API, durable batches and canonical Avature details',
    "scripts/smoke_company_source.py": "read-only live verification for any registered company adapter without database or Discord",
    "tests/test_abbott_company_source.py": "Abbott pagination/transport operator evidence, public visibility, eligibility and no-partial-ingestion regressions",
    "tests/test_robinhood_company_source.py": "Robinhood metadata, inventory validation, technical tracks, dates, and U.S. alternatives",
    "tests/test_epic_company_source.py": "Epic unmatched-job rejection, quiet valid-job ingestion, U.S. requirements and missing dates",
    "tests/test_new_company_source_workflow.py": "fixture-backed company adapters through two-pass persistence, date suppression, both tracks and direct copies",
    "tests/fixtures/company_sources/abbott_search.json": "sanitized Abbott search candidates with string locations",
    "tests/fixtures/company_sources/abbott_detail.json": "sanitized Abbott IT internship details with structured locations",
    "tests/fixtures/company_sources/robinhood_jobs.json": "sanitized Robinhood early-talent jobs and rejection examples",
    "tests/fixtures/company_sources/epic_ids.json": "sanitized Epic active search IDs",
    "tests/fixtures/company_sources/epic_jobs.html": "sanitized Epic Next.js position metadata with active and unpublished examples",
    "tests/fixtures/company_sources/epic_intern.html": "sanitized Epic software internship requirements and application link",
    "tests/fixtures/company_sources/epic_ux.html": "sanitized Epic UX internship requirements and application link",
    # utils
    "job_bot/utils/feed_normalization.py": "application URL validation without rewriting, advisory host matching, location validation, text cleaning",
    "job_bot/utils/http.py": "HTTP clients with target DNS evidence, anonymous sessions, Workday TLS, outage and challenge detection and paced retries",
    "tests/test_workday_tls.py": "Workday TLS scope, certificate verification, pagination/detail retries and preserved challenge backoff",
    "job_bot/utils/proxy_routing.py": "independent company proxy selection, bounded failover, and rate-limit cooldowns",
    "job_bot/utils/html.py": "HTML tag stripping",
    "job_bot/utils/normalization.py": "preserved application URLs, comparison keys, job-field normalization, bounded caches and season detection",
    "job_bot/utils/posting_identity.py": "scoped-ID cache, compatible city/state comparisons and state enrichment for dedupe and warnings",
    "tests/test_posting_identity.py": "posting-ID parsing, company acronyms, missing/conflicting states, and warning evidence",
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
    "tests/conftest.py": "shared credentials/proxy/pacing isolation and Morgan Stanley capture-date clock",
    "tests/test_proxy_routing.py": "source routing isolation, sticky failover, rate limits, and multi-source poll coverage",
    "tests/test_greenhouse_body_recovery.py": "DoorDash/Robinhood incomplete-body retries, exhaustion diagnostics, no partial ingestion and cleanup",
    "tests/test_icims_availability.py": "iCIMS DNS and gateway correlation, independent failures, recovery and Discord mentions",
    "tests/test_workday_availability.py": "verified Workday outages, quiet operator reports, mixed failures, saved progress, privacy and recovery",
    "tests/test_temporary_html_warnings.py": "HTML warnings and escalation across restarts, recovery, source isolation, checkpoints and private-state failures",
    "tests/test_workday_http_availability.py": "Workday outage evidence, privacy, status handling, redirect guards and cancellation",
    "tests/test_workday_access_challenges.py": "Cloudflare challenge evidence, concurrent failures, intervening HTML, restart and recovery checks",
    "tests/test_company_http_recovery.py": "Real-client retry budgets including HTTP 520, stalled bodies, operator reports, cleanup and cooldowns",
    "tests/test_company_source_retries.py": "deferred alerts, structured Leidos cooldown restoration, persistent backoff and recovery budgets",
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
        (".codex", "Local Codex workflow configuration and specialist roles."),
        ("deploy", "Production deployment on a single Ubuntu VPS."),
        ("alembic", "Postgres schema migrations."),
        ("data", "Company CSV used for daily-digest priority flair; not an ATS crawl list."),
        ("docs", "Maintained project guides; only STRUCTURE.md is generated."),
        (".github", "CI/deployment workflows, issue templates, and the required PR description template."),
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
