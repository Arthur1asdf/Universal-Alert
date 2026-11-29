# Job footer source codes

Individual Discord job posts append compact source codes after the existing delivery ID:

```text
Job Bot • jobbot:53c4d9de85fa970a12b6 • DSJ-17
```

The footer uses these codes without spelling out the feed names. This document is
the developer lookup.
The implementation lives in [`job_bot/source_codes.py`](../job_bot/source_codes.py).

## Mappings

Direct scrapers reserve `DS-1`; GitHub feeds use `DS-2` and above in the original
feed-list order. Jobright uses `DSJ-17` for both tracks. Codes identify a logical
feed and stay the same when its repository moves to a new recruiting year.

| Code | Internal source ID | Feed | Current repository / surface |
|---|---|---|---|
| `DS-2` | `simplify_internships` | Simplify summer internships | `SimplifyJobs/Summer2027-Internships` · `dev/README.md` |
| `DS-3` | `simplify_new_grad` | Simplify new grad | `SimplifyJobs/New-Grad-Positions` · `dev/README.md` |
| `DS-4` | `simplify_offseason_internships` | Simplify off-season internships | `SimplifyJobs/Summer2027-Internships` · `dev/README-Off-Season.md` |
| `DS-5` | `speedy_internships` | SpeedyApply internships | `speedyapply/2027-SWE-College-Jobs` · `main/README.md` |
| `DS-6` | `speedy_new_grad` | SpeedyApply new grad | `speedyapply/2027-SWE-College-Jobs` · `main/NEW_GRAD_USA.md` |
| `DS-7` | `sndsh_internships` | sndsh404 summer internships | `sndsh404/summer-2027-internships` · `main/README.md` |
| `DS-8` | `intern_engine` | Internship Engine JSON | `zshah101/Automated-List-Of-Summer-2027-and-Fall-2026-Tech-Internships` · `main/docs/api/jobs.json` |
| `DS-9` | `intern_engine_readme` | Internship Engine README | `zshah101/Automated-List-Of-Summer-2027-and-Fall-2026-Tech-Internships` · `main/README.md` |
| `DS-10` | `applyguy_internships` | ApplyGuy internships | `ApplyGuy/2027-Internships` · `main/data/internships.json` |
| `DS-11` | `applyguy_new_grad` | ApplyGuy new grad | `ApplyGuy/2027-New-Grad-Jobs` · `main/data/new-grad-jobs.json` |
| `DSJ-17` | `jobright_internships`, `jobright_new_grad` | Jobright, both tracks | Anonymous visitor API, including the SSR listing fallback |
| `DS-1` | `direct_*`, `company_api_*` | Direct employer scrapers, both tracks | All [registered company sources](SOURCES.md#company-api-sources) and historical direct ATS observations |

`DS-1` groups all direct scrapers. Historical ATS source IDs use
`direct_<provider>_<board hash>` for Greenhouse, Lever, Ashby, SmartRecruiters,
Workday, Oracle, Optiver, ByteDance, Rippling, and Amazon. First-party company
adapters use `company_api_<company>`; the registry and source inventory define current coverage.

## Posting behavior

- Codes come from the canonical job's saved ingestion source IDs. An employer
  application URL resolved for a Jobright listing still receives `DSJ-17`.
- When multiple sources have found the same job before delivery, the footer lists
  every distinct code, sorted by prefix and then number. For example:
  `Job Bot • jobbot:53c4d9de85fa970a12b6 • DS-1, DS-3, DS-11, DSJ-17`.
- Multiple observations sharing a code produce only one copy of that code.
- Unknown source IDs are omitted without displaying their internal names. If none
  have a mapping, the footer retains the original `Job Bot • jobbot:<id>` format.
- The delivery ID stays unchanged, so retry reconciliation works with both old
  and new footers. Category-thread copies preserve the same footer.
- Direct-scraper channel copies also preserve the original footer. Eligibility uses saved `direct_*`/`company_api_*` attribution, including later direct discovery of an already-published job; it never infers a direct source from an employer application URL.
- The renamed mapping replaces legacy `GH-1`–`GH-10` with `DS-2`–`DS-11` and `JB-13` with `DSJ-17`. Historical footers remain readable for delivery recovery and direct-only filtering.
- Outside explicit direct destinations, bundled direct-logo uploads and logo repair require exact `DS-1` attribution. Direct-only legacy card recovery and warning history reject mixed aggregator codes, including `DSJ-17`; the shared `DS-` prefix alone never proves direct discovery.
- Normal publishing applies the mapping to newly sent individual job posts;
  daily digest footers retain their existing format.

## Historical card migration

- `scripts/repair_source_footers.py` is an explicit Discord REST utility, separate from the bot runtime. It scans only the selected environment's configured primary, consolidated and direct job channels, including active and archived threads; no database or gateway session is opened.
- Dry-run is the default. Select `--environment`, provide a new `--audit` path, then reuse the reported `--before` cutoff with `--apply`. Private JSONL audits retain original embeds and per-message verification receipts. Only authenticated-bot job cards with recognized delivery markers are editable; other authors are counted separately. Unknown legacy codes stop the scan rather than guessing.
- Each edit rereads the current message, changes only recognized legacy source tokens in embed footers, disables mentions and preserves message content, attachments and delivery IDs. Verification compares all authored embed fields, including image URLs, and content/attachment IDs; Discord-regenerated media dimensions and preview metadata are excluded. A mismatch triggers a fresh read before stopping, with private diagnostic evidence. A final dry run checks for remaining legacy labels. Six channel workers share the SDK's rate-limit handling. Temporarily reopened archived threads are restored, including on failure; earlier edits and audit evidence survive a stopped run. Reruns skip already-updated cards.

## Adding a feed

Assign each new GitHub list the next unused `DS-<number>` greater than 1 in `SOURCE_CODES` and add
its row here. Never renumber or reuse an existing code. Direct scrapers following
the `direct_` or `company_api_` source-ID conventions automatically use `DS-1`.
Add an explicit mapping and document it here for any new source family.

Atlassian (`company_api_atlassian`) uses the existing `DS-1` direct-source code. Its six-portal iCIMS sitemap collection does not introduce a new footer-code family.

- **Procter & Gamble (P&G)**: registry key `proctergamble`, source ID `company_api_proctergamble`, label `P&G Careers`; references `proctergamble/<Workday requisition ID>`. Both tracks use the shared company-source pipeline and existing `DS-1` footer code. [Scope](SOURCES.md#procter--gamble-pg).

The October 27 additions (`astrolab`, `plaid`, `brex`, `block`, `adyen`, `chime`, `affirm`, `mastercard`, `jpmorgan`, `citi`, `intel`, `qualcomm`, `arm`, `chewy`, `epicgames`, `airbnb`, `cloudflare`, `dell`, `fidelity`, `vanguard`, `wellsfargo`, `zoox`, `redhat`) all use `company_api_<key>` and the existing `DS-1` code; no footer code is added or renumbered.

EA (`ea` / `company_api_ea`) uses the existing `DS-1` direct-source code, including undated observations; no new footer code is assigned.

TikTok (`tiktok` / `company_api_tiktok`) and ByteDance (`bytedance` / `company_api_bytedance`) use the existing `DS-1` footer code. Their initial inventories are silent; later undated discoveries retain No time warnings.
