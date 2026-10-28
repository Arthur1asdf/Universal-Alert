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
| `DS-1` | `direct_*`, `company_api_*` | Direct employer scrapers, both tracks | Registered Abbott, Adobe, Akuna Capital, AMD, Amazon, Anduril Industries, Apple, AT&T, Atlassian, Axiom Space, BAE Systems, Blue Origin, Boeing, Booz Allen Hamilton, Capital One, Cisco, Coinbase, Cole Engineering Services, Cursor, D. E. Shaw & Co., Datadog, Discord, Disney, Docusign, DoorDash, Dropbox, DRW, eBay, Epic Systems, F5, Google, HRT, Humana, IBM, Jane Street, Leidos, LinkedIn, Lockheed Martin, Mercury, Meta, Micron, Microsoft, Morgan Stanley, NBCUniversal, Netflix, Northrop Grumman, Notion, NVIDIA, Optiver, Palantir, Pinterest, PlayStation, Procter & Gamble, Publix, Ramp, Reddit, Rippling, Riot Games, Rivian, Robinhood, RTX, Salesforce, Shopify, Skydio, Snowflake, SpaceX, Spotify, Stripe, T-Mobile, xAI / SpaceXSI, Twilio, Uber, Universal Destinations & Experiences, Universal Music Group, Vercel, Verizon, Visa, Voloridge, Walmart, Waymo, Whatnot, Zipline, and ZipRecruiter company APIs; historical direct ATS observations |

`DS-1` groups all direct scrapers. Historical ATS source IDs use
`direct_<provider>_<board hash>` for Greenhouse, Lever, Ashby, SmartRecruiters,
Workday, Oracle, Optiver, ByteDance, Rippling, and Amazon. First-party company
adapters use `company_api_<company>`; Abbott, Adobe, Akuna Capital, AMD, Amazon, Anduril Industries, Apple, AT&T, Atlassian, Axiom Space, BAE Systems, Blue Origin, Boeing, Booz Allen Hamilton, Capital One, Cisco, Coinbase, Cole Engineering Services, Cursor, D. E. Shaw & Co., Datadog, Discord, Disney, Docusign, DoorDash, Dropbox, DRW, eBay, Epic Systems, F5, Google, HRT, Humana, IBM, Jane Street, Leidos, LinkedIn, Lockheed Martin, Mercury, Meta, Micron, Microsoft, Morgan Stanley, NBCUniversal, Netflix, Northrop Grumman, Notion, NVIDIA, Optiver, Palantir, Pinterest, PlayStation, Procter & Gamble, Publix, Ramp, Reddit, Rippling, Riot Games, Rivian, Robinhood, RTX, Salesforce, Shopify, Skydio, Snowflake, SpaceX, Spotify, Stripe, T-Mobile, xAI / SpaceXSI, Twilio, Uber, Universal Destinations & Experiences, Universal Music Group, Vercel, Verizon, Visa, Voloridge, Walmart, Waymo, Whatnot, Zipline, and ZipRecruiter are registered.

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

## Adding a feed

Assign each new GitHub list the next unused `DS-<number>` greater than 1 in `SOURCE_CODES` and add
its row here. Never renumber or reuse an existing code. Direct scrapers following
the `direct_` or `company_api_` source-ID conventions automatically use `DS-1`.
Add an explicit mapping and document it here for any new source family.

Atlassian (`company_api_atlassian`) uses the existing `DS-1` direct-source code. Its six-portal iCIMS sitemap collection does not introduce a new footer-code family.

- **Procter & Gamble (P&G)**: registry key `proctergamble`, source ID `company_api_proctergamble`, label `P&G Careers`; references `proctergamble/<Workday requisition ID>`. Both tracks use the shared company-source pipeline and existing `DS-1` footer code. [Scope](SOURCES.md#procter--gamble-pg).

- `astrolab` / `company_api_astrolab` uses `DS-1` for both hiring tracks.

- `plaid` / `company_api_plaid` uses `DS-1` for both hiring tracks.

- `brex` / `company_api_brex` uses `DS-1` for both hiring tracks.

- `block` / `company_api_block` uses `DS-1` for both hiring tracks.

- `adyen` / `company_api_adyen` uses `DS-1` for both hiring tracks.

- `chime` / `company_api_chime` uses `DS-1` for both hiring tracks.

- `affirm` / `company_api_affirm` uses `DS-1` for both hiring tracks.

- `mastercard` / `company_api_mastercard` uses `DS-1` for both hiring tracks.

- `jpmorgan` / `company_api_jpmorgan` uses `DS-1` for both hiring tracks.

- `citi` / `company_api_citi` uses `DS-1` for both hiring tracks.

- `intel` / `company_api_intel` uses `DS-1` for both hiring tracks.

- `qualcomm` / `company_api_qualcomm` uses `DS-1` for both hiring tracks.

- `arm` / `company_api_arm` uses `DS-1` for both hiring tracks.

- `chewy` / `company_api_chewy` uses `DS-1` for both hiring tracks.

- `epicgames` / `company_api_epicgames` uses `DS-1` for both hiring tracks.

- `airbnb` / `company_api_airbnb` uses `DS-1` for both hiring tracks.

- `cloudflare` / `company_api_cloudflare` uses `DS-1` for both hiring tracks.

- `dell` / `company_api_dell` uses `DS-1` for both hiring tracks.

- `fidelity` / `company_api_fidelity` uses `DS-1` for both hiring tracks.

- `vanguard` / `company_api_vanguard` uses `DS-1` for both hiring tracks.

- `wellsfargo` / `company_api_wellsfargo` uses `DS-1` for both hiring tracks.

- `zoox` / `company_api_zoox` uses `DS-1` for both hiring tracks.

- `redhat` / `company_api_redhat` uses `DS-1` for both hiring tracks.

- `ea` / `company_api_ea` uses `DS-1` for both hiring tracks.
