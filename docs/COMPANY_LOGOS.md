# Direct-scraper company logos

The maintained catalog is [company_sources/logos.py](../job_bot/company_sources/logos.py).
Logo selection and verification happen when building a scraper. Store the verified provenance URL in this code catalog and bundle the artwork in `job_bot/company_sources/logo_assets/`; ingestion also persists the source URL in the database. Cards use prebuilt white tile attachments. Direct-source collection and posting never scrape for logos.

Every currently registered company has a verified raster logo. The original 19 were checked on 2026-10-08; Uber, Micron and DoorDash were added on 2026-10-15.
Each selected URL returned HTTP 200 without credentials; its decoded image format,
dimensions and visual employer identity were checked. Remote hosts can change or
remove assets, so the check date is evidence, not an uptime guarantee.

## Catalog

| Company | Source ID | Image | Provenance | Verified image |
| --- | --- | --- | --- | --- |
| LinkedIn | `company_api_linkedin` | [Official PNG](https://c.smartrecruiters.com/sr-company-logo-prod-aws-dc5/5f2d95e63ff055086a07acbf/huge?r=s3-eu-central-1&_1732655220055) | [Public employer job header](https://jobs.smartrecruiters.com/LinkedIn3/744000156616169) | PNG, 364 × 128, 1,691 bytes; blue LinkedIn wordmark, original and centered opaque white 256px tile visually checked 2026-10-23 |
| Rivian | `company_api_rivian` | [Logo](https://rivian.com/apple-touch-icon.png) | [Official homepage touch-icon link](https://rivian.com/) | PNG, 180 × 180, 2,664 bytes; black compass mark centered on white 256px tile, visually verified 2026-10-23 |
| Salesforce | `company_api_salesforce` | [Official JPG](https://www.salesforce.com/news/wp-content/uploads/sites/3/2021/05/Salesforce-logo.jpg) | [Newsroom download](https://www.salesforce.com/news/salesforce-logo/) | JPEG, 4000 × 2250, 201,249 bytes; checked 2026-10-23; blue cloud/white wordmark, original and centered opaque 256px tile visually verified |
| Vercel | `company_api_vercel` | [Official touch icon](https://assets.vercel.com/image/upload/q_auto/front/favicon/vercel/apple-touch-icon-180x180.png) | [Careers icon link](https://vercel.com/careers) | PNG, 180 × 180, 534 bytes; white triangle on black square, original and centered white 256px tile visually checked 2026-10-23 |
| Whatnot | `company_api_whatnot` | [Official wordmark PNG](https://app.ashbyhq.com/api/images/org-theme-wordmark/9a8c595d-30c8-4deb-9e8e-a74df5bfbfc7/1b7398a2-451d-4c7a-a4c8-25566e22fe10/a49adc5f-bb30-4cf8-81db-178178f1ae15.png) | [Official Ashby theme](https://jobs.ashbyhq.com/whatnot) | PNG, 1627 × 315, 25,589 bytes; yellow/black mark and wordmark on centered white 256px tile, visually checked 2026-10-23; square-logo URL returned SVG and was not used |
| Rippling | `company_api_rippling` | [Official touch icon](https://www.rippling.com/favicons/apple-touch-icon.png) | [Careers icon link](https://www.rippling.com/careers/open-roles) | PNG, 180 × 180; white Rippling mark on berry, original and centered white 256px tile visually checked 2026-10-23 |
| Snowflake | `company_api_snowflake` | [Official touch icon](https://www.snowflake.com/etc.clientlibs/snowflake-site/clientlibs/clientlib-react/resources/apple-touch-icon.png?v=3) | [Corporate icon link](https://www.snowflake.com/en/) | PNG, 180 × 180; blue Snowflake mark, original and centered white 256px tile visually checked 2026-10-23 |
| Akuna Capital | `company_api_akunacapital` | [Official touch icon](https://akunacapital.com/wp-content/themes/akuna/apple-touch-icon.png) | [Careers icon link](https://akunacapital.com/careers/) | PNG, 180 × 180, 3,616 bytes; cyan mark on dark teal, centered white 256px tile; original/tile visually checked 2026-10-23 |
| Spotify | `company_api_spotify` | [Official careers PNG](https://www.lifeatspotify.com/icons/icon-512x512.png) | [Careers touch-icon link](https://www.lifeatspotify.com/jobs) | PNG, 512 × 512, 8,885 bytes; dark Spotify mark on centered opaque white 256px tile; checked 2026-10-23 |
| DRW | `company_api_drw` | [Logo](https://www.drw.com/img/favicon/apple-touch-icon.png?v=3) | [Official careers touch-icon link](https://www.drw.com/work-at-drw/listings) | PNG, 180 × 180; checked 2026-10-23; white DRW wordmark in dark circle, visually checked original and centered 256px white tile |
| PlayStation | `company_api_playstation` | [Logo](https://s4-recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/400/015/800/original/Screenshot_2026-04-16_at_10.37.35%E2%80%AFAM.png?1777987163) | [Official Greenhouse board](https://job-boards.greenhouse.io/sonyinteractiveentertainmentglobal) | PNG, 1028 × 186, 45,588 bytes; SIE/PlayStation mark, original and centered white tile visually checked 2026-10-23 |
| Reddit | `company_api_reddit` | [Official PNG](https://recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/000/004/762/original/200x75.png?1705381755) | [Official job application header](https://job-boards.greenhouse.io/reddit/jobs/8282760) | PNG, 200 × 75, 5,544 bytes; orange Snoo/wordmark centered on white 256px tile; visually checked 2026-10-23 |
| AT&T | `company_api_att` | [Official JPEG](https://tbcdn.talentbrew.com/company/117/FULL_v2_0/img/logo/ATT-Schema-logo20.jpg) | [JobPosting logo](https://www.att.jobs/job/dallas/at-and-t-technology-development-program-internship/117/100954809776) | JPEG, 18,723 bytes; blue globe and black wordmark, centered opaque 256px white tile; checked 2026-10-22 |
| Universal Destinations & Experiences | `company_api_universalparks` | [Logo](https://jobs.universalparks.com/wp-content/uploads/sites/3245/2023/08/24151017/UDX-112x112-1.png) | [Official job structured data](https://jobs.universalparks.com/job/23996944/) | PNG, 112 × 112; globe/wordmark, 256px white tile; visually checked 2026-10-22 |
| NBCUniversal | `company_api_nbcuniversal` | [Logo](https://c.smartrecruiters.com/sr-company-logo-prod-aws-dc5/62913a6c84a0d2068a683c44/huge?r=s3-eu-central-1&_1768924974356) | [Official corporate job page](https://jobs.smartrecruiters.com/NBCUniversal3/744000157212462) | PNG, 301 × 160; peacock/black wordmark on white tile; visually checked 2026-10-22; subsidiary DreamWorks image deliberately excluded |
| Universal Music Group | `company_api_universalmusic` | [Logo](https://www.universalmusic.com/wp-content/uploads/2017/09/universal-logo.png) | [Official careers touch icon](https://www.universalmusic.com/careers/) | PNG, 200 × 200; white globe/wordmark on black, centered with white padding; visually checked 2026-10-22; Workday white-on-transparent mark excluded |
| Cursor | `company_api_cursor` | [Official 192px PNG](https://cursor.com/marketing-static/icon-192x192-light.png) | [Careers icon link](https://cursor.com/careers) | PNG, 192 × 192, 6,694 bytes; dark cube on centered opaque 256px white tile; visually checked 2026-10-22 |
| Verizon | `company_api_verizon` | [Logo](https://verizon.wd12.myworkdayjobs.com/en-US/verizon-careers/assets/logo) | [Official Workday og:image](https://verizon.wd12.myworkdayjobs.com/en-US/verizon-careers) | PNG, 3321 × 1361, 48,727 bytes; red wordmark centered on 256px white tile; original/tile visually checked 2026-10-22 |
| Datadog | `company_api_datadog` | [Logo](https://careers.dd-static.net/img/dd_logo_n_70x75.png) | [Official careers header](https://careers.datadoghq.com/early-careers/) | PNG, 70 × 75, 2,674 bytes; purple dog mark on centered 256px white tile; visually checked 2026-10-22; small source scales softly |
| Discord | `company_api_discord` | [Logo](https://s2-recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/400/025/200/original/New_Linkedin_Logo_LinkedIn.png?1725582586) | [Official linked Greenhouse board](https://job-boards.greenhouse.io/discord) | PNG, 1080 × 1080, 35,728 bytes; white Clyde mark on blue; original and centered white tile visually verified 2026-10-23 |
| Stripe | `company_api_stripe` | [Logo](https://images.stripeassets.com/fzn2n1nzq965/4vVgZi0ZMoEzOhkcv7EVwK/8cce6fdcf2733b2ec8e99548908847ed/favicon.png?w=180&h=180) | [Official careers touch-icon link](https://stripe.com/careers/search) | PNG, 180 × 180, 3,143 bytes; white slanted mark on purple square, centered on white 256px tile; visually checked 2026-10-22 |
| Booz Allen Hamilton | `company_api_boozallen` | [Logo](https://bah.wd1.myworkdayjobs.com/BAH_Jobs/assets/logo) | [Official Workday board og:image](https://bah.wd1.myworkdayjobs.com/BAH_Jobs) | PNG, 85 × 85; cyan square/black mark on centered white tile; checked 2026-10-22; enlargement retains source resolution |
| Cole Engineering Services | `company_api_coleengineering` | [Logo](https://coleengineering.com/wp-content/uploads/2021/09/LOGOs_CESI-222x58.png) | [Official careers header](https://coleengineering.com/careers/) | PNG, 9,246 bytes; CESI triangle mark centered on a white 256px tile, visually checked 2026-10-22 |
| Walmart | `company_api_walmart` | [Logo](https://walmart.wd504.myworkdayjobs.com/WalmartExternal/assets/logo) | [Official Workday board](https://walmart.wd504.myworkdayjobs.com/WalmartExternal) | PNG, 324 × 354; yellow spark, centered opaque 256px white tile; visually checked 2026-10-17 |
| Optiver | `company_api_optiver` | [Logo](https://www.optiver.com/favicon/favicon.png) | [Official careers favicon link](https://www.optiver.com/join-us/jobs/) | PNG, 192 × 192; orange employer mark, centered opaque 256px white tile; checked 2026-10-17 |
| Publix | `company_api_publix` | [Logo](https://wpvip.publix.com/jobs/wp-content/uploads/sites/17/2022/09/PBX-Logo.png) | [Official job search](https://jobs.publix.com/jobs/) | PNG, 56 × 56, 1,001 bytes; green P centered on 256px white tile; visually checked 2026-10-17; small original scales softly |
| Amazon | `company_api_amazon` | [Logo](https://assets.aboutamazon.com/2e/d7/ac71f1f344c39f8949f48fc89e71/amazon-logo-squid-ink-smile-orange.png) | [Official press-center download](https://press.aboutamazon.com/logos?p=4) | PNG, 6110 × 2047; centered white tile; checked 2026-10-17 |
| Shopify | `company_api_shopify` | [Logo](https://cdn.shopify.com/b/shopify-brochure2-assets/c97c60ca19c64a8b5378d9f9e971f7bd.png) | [Official careers touch-icon link](https://www.shopify.com/careers) | PNG, 120 × 120; green bag mark, centered 256px white tile; checked 2026-10-16 |
| Anduril Industries | `company_api_anduril` | [Logo](https://s7-recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/400/316/500/original/Anduril-Logo-Vertical-Black.png?1701715631) | [Official Greenhouse application](https://job-boards.greenhouse.io/andurilindustries/jobs/5148079007) | PNG, 1507 × 1661; centered 256px white tile; checked 2026-10-16 |
| Cisco | `company_api_cisco` | [Logo](https://cdn.phenompeople.com/CareerConnectResources/CISCISGLOBAL/images/ciscologo_new-1754584302586.png) | [Official early-career page](https://careers.cisco.com/global/en/entry-level-careers) | PNG, 200 × 100; checked 2026-10-16; cyan mark centered on 256px white tile |
| Visa | `company_api_visa` | [Logo](https://cdn.visa.com/v2/assets/images/logos/visa/blue/logo.png) | [Official careers navigation](https://corporate.visa.com/en/careers.html) | PNG, 208 × 68; checked 2026-10-16; blue mark on white tile |
| Coinbase | `company_api_coinbase` | [Logo](https://www.coinbase.com/assets/sw-cache/a_BIaaMV9S.png) | [Official careers Apple touch icon](https://www.coinbase.com/careers/positions) | PNG, 180 × 180; checked 2026-10-16 |
| Docusign | `company_api_docusign` | [Logo](https://www.docusign.com/assets/images/apple-touch-icon-180x180.png) | [Official homepage touch-icon link](https://www.docusign.com/) | PNG, 180 × 180; checked 2026-10-16 |
| Abbott | `company_api_abbott` | [Logo](https://cdn.phenompeople.com/CareerConnectResources/ABLAUS/images/abbott-Logo-1664276039945.png) | [Evidence](https://www.jobs.abbott/us/en/search-results) | PNG, 120 × 30 |
| Adobe | `company_api_adobe` | [Logo](https://cdn.phenompeople.com/CareerConnectResources/ADOBUS/images/Header-1649064948136.png) | [Evidence](https://careers.adobe.com/us/en/search-results) | PNG, 178 × 50 |
| AMD | `company_api_amd` | [Logo](https://cms.jibecdn.com/prod/amd/assets/PORTAL-LOGOS-AMD-en-us-1667879205202.jpg) | [Evidence](https://careers.amd.com/students/) | JPEG, 261 × 63 |
| Apple | `company_api_apple` | [Logo](https://www.apple.com/ac/structured-data/images/knowledge_graph_logo.png) | [Evidence](https://www.apple.com/) | PNG, 302 × 302 |
| Blue Origin | `company_api_blueorigin` | [Logo](https://blueorigin.wd5.myworkdayjobs.com/wday/cxs/blueorigin/BlueOrigin/sidebarimage/b6a537a459a91001ed94ec58de490000) | [Official Workday board, Blue Origin Feather Logo](https://blueorigin.wd5.myworkdayjobs.com/en-US/BlueOrigin) | PNG, 120 × 119; checked 2026-10-16 |
| Axiom Space | `company_api_axiomspace` | [Logo](https://axiomspace.wd5.myworkdayjobs.com/External_Career_Site/assets/logo) | [Official Workday board](https://axiomspace.wd5.myworkdayjobs.com/External_Career_Site) | PNG, 85 × 85; checked 2026-10-16 |
| F5 | `company_api_f5` | [Logo](https://ffive.wd5.myworkdayjobs.com/f5jobs/assets/logo) | [Official Workday board header](https://ffive.wd5.myworkdayjobs.com/f5jobs) | PNG, 85 × 85; checked 2026-10-16 |
| Capital One | `company_api_capitalone` | [Logo](https://www.capitalone.com/assets/shell/apple-touch-icon.png) | [Evidence](https://www.capitalone.com/) | PNG, 180 × 180 |
| DoorDash | `company_api_doordash` | [Logo](https://recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/000/016/513/original/DoorDash_icon_RGB.png?1713287029) | [Official application page](https://job-boards.greenhouse.io/doordashusa/jobs/8263774) | PNG, 132 × 75; checked 2026-10-15 |
| Dropbox | `company_api_dropbox` | [Logo](https://www.dropbox.jobs/images/favicon.png) | [Evidence](https://www.dropbox.jobs/en/jobs/) | PNG, 96 × 96 |
| eBay | `company_api_ebay` | [Logo](https://static.ebayinc.com/static/assets/Uploads/PressRoom/Local/eBay-Logo.png?dl=1) | [Official press-room download](https://www.ebayinc.com/stories/press-room/) | PNG, 2481 × 1059; checked 2026-10-16 |
| Epic Systems | `company_api_epic` | [Logo](https://media.epic.com/careers/site/images/header/site-logo.png) | [Evidence](https://careers.epic.com/jobs/) | PNG, 200 × 79 |
| Google | `company_api_google` | [Logo](https://www.google.com/images/branding/google_wordmark/v1/1x/googlelogo_color_white_background_272x92dp.png) | [Official homepage](https://www.google.com/) | PNG, 272 × 92; checked 2026-10-15 |
| Hudson River Trading | `company_api_hrt` | [Logo](https://upload.wikimedia.org/wikipedia/commons/3/3b/HRT_Primary_Logo_-_Full_Color.png) | [Evidence](https://commons.wikimedia.org/wiki/File:HRT_Primary_Logo_-_Full_Color.png) | PNG, 721 × 420 |
| IBM | `company_api_ibm` | [Logo](https://public.dhe.ibm.com/software/data/sw-library/analytics/infographics/cognitive-business/cog-bus.hyperesources/IBM-logo.png) | [Evidence](https://public.dhe.ibm.com/software/data/sw-library/analytics/infographics/cognitive-business/cog-bus.hyperesources/) | PNG, 180 × 67 |
| Jane Street | `company_api_janestreet` | [Logo](https://www.janestreet.com/static/img/share-image.png) | [Official careers social-image metadata](https://www.janestreet.com/join-jane-street/open-roles/) | PNG, 1200 × 630, concentric mark and wordmark on blue; checked 2026-10-16 |
| Leidos | `company_api_leidos` | [Logo](https://www.leidos.com/themes/custom/lp/apple-touch-icon.png) | [Evidence](https://www.leidos.com/) | PNG, 180 × 180 |
| Lockheed Martin | `company_api_lockheed` | [Logo](https://static.vscdn.net/images/careers/demo/lockheedmartin-sandbox/1730745402::LM-logo-Blue.png) | [Evidence](https://lockheedmartin.eightfold.ai/careers) | PNG, 1924 × 343 |
| Micron | `company_api_micron` | [Logo](https://www.micron.com/content/dam/micron/global/favicon/apple-icon-180x180.png) | [Official university careers page](https://www.micron.com/about/careers/university-recruiting) | PNG, 180 × 180; checked 2026-10-15 |
| Morgan Stanley | `company_api_morganstanley` | [Logo](https://www.morganstanley.com/etc.clientlibs/msdotcomr4/clientlibs/components/site/resources/img/logo-black.png) | [Official careers header](https://www.morganstanley.com/careers/career-opportunities-search?opportunity=sg) | PNG, 1000 × 144; checked 2026-10-17; original and centered white tile visually verified |
| Microsoft | `company_api_microsoft` | [Logo](https://careers.microsoft.com/content/dam/microsoftcareersvnext/en/images/system-icons-do-not-delete-/fav-icon.png) | [Evidence](https://careers.microsoft.com) | PNG, 329 × 333 |
| Netflix | `company_api_netflix` | [Logo](https://static.vscdn.net/images/careers/demo/netflix/1696343898::favicon-transparentbckgrnd.png) | [Evidence](https://explore.jobs.netflix.net/careers) | PNG, 2084 × 2084 |
| Notion | `company_api_notion` | [Logo](https://www.notion.com/front-static/logo-ios.png) | [Evidence](https://www.notion.com/) | PNG, 512 × 512 |
| NVIDIA | `company_api_nvidia` | [Logo](https://static.vscdn.net/images/careers/demo/nvidia-sandbox/1702300182::Fav+Icon) | [Evidence](https://jobs.nvidia.com/careers) | PNG, 512 × 512 |
| Pinterest | `company_api_pinterest` | [Logo](https://s.pinimg.com/webapp/logo_transparent_144x144-3da7a67b.png) | [Evidence](https://www.pinterest.com/) | PNG, 144 × 144 |
| Ramp | `company_api_ramp` | [Logo](https://ramp.com/apple-touch-icon.png) | [Evidence](https://ramp.com/careers) | PNG, 180 × 180 |
| Riot Games | `company_api_riot` | [Logo](https://www.riotgames.com/assets/img/meta/87021767499a895b42bbe1e6a9edaf27/apple-touch-icon-precomposed-180x180.png) | [Official careers page](https://www.riotgames.com/en/work-with-us/jobs) | PNG, 180 × 180; checked 2026-10-16 |
| Robinhood | `company_api_robinhood` | [Logo](https://v.fastcdn.co/u/62ba1c13/65631118-0-RH-Favicon---Neon.jpg) | [Evidence](https://careers.robinhood.com/) | JPEG, 500 × 500 |
| Twilio | `company_api_twilio` | [Logo](https://www.twilio.com/content/dam/twilio-com/core-assets/social/apple-touch-icon.png) | [Official careers page](https://www.twilio.com/en-us/careers) | PNG, 180 × 180; checked 2026-10-16 |
| Uber | `company_api_uber` | [Logo](https://www.dropbox.com/scl/fi/4bz0iticgwbgt4tj1qsdf/UberCareerSiteLogo.png?rlkey=439e0w9pthmda64eqtglty90p&st=g5psxwym&dl=0&raw=1) | [Official tenant image metadata](https://iaziqy.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/UberCareers/) | PNG, 86 × 52; checked 2026-10-15 |
| Voloridge Investment Management | `company_api_voloridge` | [Logo](https://voloridge.com/sites/default/files/Voloridge_logo.jpg) | [Official careers page structured organization logo](https://www.voloridge.com/join-our-team) | JPEG, 1200 × 854; checked 2026-10-16 |
| SpaceX | `company_api_spacex` | [Logo](https://s2-recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/400/071/500/original/SPACEX_LOGO_black2.png?1538526201) | [Officially linked application page](https://job-boards.greenhouse.io/spacex/jobs/8621756002) | PNG, 1024 × 512; checked 2026-10-16 |
| xAI / SpaceXSI | `company_api_xai` | [Logo](https://x.ai/icon.png?icon.2jebtfdg6783w.png?dpl=270e6ec7856a61e2e1689c74197e8f37497ebd48) | [Official careers page icon](https://x.ai/careers/open-roles) | PNG, 512 × 512; checked 2026-10-16 |
| Waymo | `company_api_waymo` | [Logo](https://d25wby5c7p9100.cloudfront.net/public/uploads/7aa1560c45e6a24542622ddbbcda96ee/companies/logos/7aa1560c45e6a24542622ddbbcda96ee/thumb/waymo_logo.png?1705403769) | [Evidence](https://careers.withwaymo.com/jobs/search) | PNG, 117 × 100 |

- HRT's first-party site displays its current mark in the browser, but its image requests returned HTTP 403 to anonymous clients. The selected [Wikimedia copy](https://commons.wikimedia.org/wiki/File:HRT_Primary_Logo_-_Full_Color.png) matches that mark. Credit: Hudson River Trading; [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/); the tile is resized and padded with white; the mark is unchanged. All other selected assets are hosted by the employer or the CDN used by its official website/careers page.
- DoorDash uses the orange company mark from its officially linked Greenhouse application page. The anonymous CDN image request, original artwork and centered opaque white tile were verified; the custom career-site image returned HTTP 403 and is not used.
- Micron uses the official corporate black m mark from its university page’s Apple touch icon, not an Eightfold favicon. Its transparent original and centered opaque white tile were visually checked; the anonymous image GET passed.
- Twilio uses its official red Apple touch icon with the white four-dot mark. The anonymous image GET, original and centered white tile were verified on 2026-10-16.
- Uber uses the black-backed Uber wordmark explicitly linked in its official Oracle page’s `og:image`, hosted on Dropbox. The exact public share URL works without account credentials; the original and centered white tile were visually checked. Its Oracle favicon was a featureless black image and was rejected.
- AMD uses the official black portal wordmark, bundled as `originals/amd.jpg` and a centered white `amd.png` tile. The site header variant is white on transparent and unsuitable for white cards.
- IBM uses its official eight-bar wordmark rather than the site's bee icon. Epic is Epic Systems, not Epic Games. Generic Ashby/Greenhouse favicons, product artwork, social-network badges and tracking pixels are not employer logos.

- Blue Origin uses the official Workday sidebar feather mark, white on a blue circle. Its anonymous PNG request and generated centered white tile were visually verified; the source logo check passed.

- Axiom Space uses its official Workday header image: a white wordmark on a black square. Anonymous HTTP 200/image-PNG, decoded dimensions, original identity and centered opaque 256px white tile were verified on 2026-10-16. The original is 85px, so the enlarged tile retains that source resolution limit.

## White tile assets

- F5 uses the white F5 lettering in a red circle from its official Workday header. Anonymous HTTP 200, PNG MIME/signature, original identity and the centered opaque 256px white tile were verified; the read-only logo smoke passed. Enlargement retains the 85px source resolution limit.

- Riot uses its official white fist mark on a black square, linked as the careers page's Apple touch icon. The anonymous image GET, 180px original and centered 256px opaque white tile were verified on 2026-10-16; the tile retains the black background for contrast.

- All registered employers have a bundled 256×256 opaque RGB PNG. The visible mark is centered both horizontally and vertically, scaled proportionally to fit within 192×192px, leaving at least 32px of white padding. No stretching, cropping of artwork, runtime image processing or external image hosting is required. Discord still places the square thumbnail at the card’s upper right.
- Original artwork lives under `job_bot/company_sources/logo_assets/originals/`; final files live directly under `logo_assets/`. `python -m scripts.build_company_logo_tiles` uses Pillow only during development to flatten transparency, trim empty outer whitespace and build the tiles offline. Visually inspect every new asset and run `tests/test_company_logo_tiles.py`.
- IBM uses the official black positive 8-bar mark from [IBM’s SVG source](https://github.com/IBM/bamoe-docs/blob/main/images/ibm-8-bar-logo.svg), retained locally alongside its raster export. Abbott uses the dark-lettering [official horizontal JPEG](https://www.nutritionnews.abbott/content/dam/an/newsroom/us/en/images/assetlibrary/logo/Abbott%20Logo%20horizontal.jpg) from its [asset library](https://www.nutritionnews.abbott/media-center/asset-library/). These replace the white wordmarks in the historical URL catalog for tile rendering; other originals use the table’s assets.
- `company_logo_cards.py` uploads a separate PNG for each primary, consolidated, direct-category and All Jobs card. Filenames include a content hash so repairs can detect changed artwork. Discord may omit embed-only uploads from `Message.attachments`; verification accepts the expected official CDN/channel/hash filename and 256px dimensions, as well as explicit matching attachments. Source URLs remain provenance metadata, not expiring Discord CDN URLs.

## Adding or refreshing a logo

- Before registering a source, find its logo on the official company/careers page or its confirmed ATS tenant. Prefer a readable PNG/JPEG company mark or branded app icon. Discord thumbnails need an image response, not SVG, ICO, an HTML page, or a search-result URL.
- Fetch the exact public URL without cookies/tokens. Verify HTTP 200, image MIME/signature, sensible dimensions and visual company identity. Document the exact asset, evidence page, verification date and any third-party provenance here; update the catalog together. Do not manufacture CDN paths or infer an employer from the ATS hostname.
- During development or explicit maintenance, run the read-only `python -m scripts.smoke_company_logos` check (never scheduled or invoked by collection/posting); it checks every catalog URL with bounded requests and no database or Discord access. `--source dropbox` checks one source. Inspect new/replaced images visually as well: byte signatures cannot identify the employer or detect a generic placeholder.
- Run `python -m pytest tests/test_company_logos.py tests/test_new_company_source_workflow.py`. Catalog coverage must match the registry; an adapter without a verified logo fails the coverage test. The shared workflow verifies persistence and thumbnails in primary, category and All Jobs copies.
- Keep logo lookups out of adapters' job requests. The shared runner attaches `company_logo_url` before ingestion; the publisher also consults the catalog for queued/merged direct jobs that lack persisted logo metadata. Resolution requires direct-source provenance and a matching normalized company name. Bundled catalog tiles take precedence over saved source logos. Any job with `company_api_*` or `direct_*` provenance and no catalog/saved logo gets the default thumbnail; it never uses automatic discovery or its cache.
- Existing sent cards are not automatically edited. Deployment/restart activates these choices for subsequent sends; unrelated aggregator-only jobs keep the existing automatic branding behavior. Runtime routing and fallback details belong in [ARCHITECTURE.md](ARCHITECTURE.md#publishing).

## Existing-card repair

- `python -m scripts.repair_direct_logos --environment prod` scans configured primary, consolidated and direct channels plus active and archived public threads. Use `--environment dev` for development. The default is read-only; it reports already-correct cards, proposed updates and unmatched employers.
- After reviewing the scan, add `--apply --audit <new-jsonl-path>` for an explicitly requested repair. The repair uploads bundled tiles, retains existing attachments and authenticates through REST without starting the bot, accessing the database or collecting jobs. It uses only the stored logo catalog.
- Eligibility requires the authenticated bot as author, a job marker, and either DS footer attribution or a configured direct destination. Company fields must match a catalog employer. Other authors, category menus, digests and aggregator-only cards are excluded; unmatched employers are reported and cause a nonzero exit.
- Up to three independent channels are processed concurrently, honoring Discord client rate limits. Every edit re-fetches the message, records its original embeds in the audit, changes only logo thumbnails and adds their image attachments, and fetches again to verify. Content, links, warnings, fields and markers are preserved; no new messages are posted. Archived threads are temporarily reopened only when needed and restored afterward. HTTP 500/502/503/504 failures retry the affected channel up to twice after 5/10 seconds, rescanning to skip successful edits; safe diagnostics retain channel/status/impact without response bodies. Other or exhausted Discord failures stop the operation, cancel outstanding channel tasks and restore reopened threads; inspect the audit and rerun the dry-run to resume safely. Already-correct thumbnails are skipped.

### Verified repair: 2026-10-08

- Updated 275 production and 50 development cards, covering primary/consolidated DS postings, direct category threads and All Jobs copies. Logos came exclusively from the maintained catalog; no runtime logo discovery, database writes, deployment or bot restart was used.
- Final read-only scans found all 275 production and 50 development cards already correct, with zero pending updates or unmatched companies. Every target received explicit read-back verification. Two HTTP 503 interruptions were recovered by rescanning and skipping completed edits.
- Original embeds and edit receipts are saved locally under `/tmp/direct-logo-{dev,prod,prod-resume,prod-retry2}-audit-20261008.jsonl`; the interrupted edit's confirmation is in `/tmp/direct-logo-prod-recovered-verification-20261008.json`. Final scan logs are `/tmp/direct-logo-{prod,dev}-final-20261008.log`. These temporary audit files are not checked into Git.

### Centered white tiles: 2026-10-08

- Replaced remote thumbnails on the same 275 production and 50 development cards with bundled, centered 256px white PNG uploads, including primary/consolidated cards, DS categories and All Jobs. Card content and existing attachments were retained. All 18 company tiles passed visual and geometry checks; the package build includes every tile.
- Discord’s returned IBM PNG matched the bundled bytes exactly. The first three development uploads succeeded but exposed Discord’s omission of embed-only files from `Message.attachments`; verification was corrected and the resumed pass skipped those completed cards. Production verified all 275 edits without interruption. Final read-only scans confirmed 275 production and 50 development tiles already correct, with zero remaining changes or unmatched employers.
- White-tile audit files are `/tmp/direct-logo-white-{dev,dev-resume,prod}-audit-20261008.jsonl`; scan logs are `/tmp/direct-logo-white-{dev,prod}-final-20261008.log`. The future-publishing code is prepared locally; this repair did not deploy or restart the service.

- eBay uses its official press-room multicolor wordmark, verified as HTTP 200/image-PNG and bundled with a centered 256px white tile. The student-board JPEG was visually correct but served as `application/octet-stream`, so it was replaced before registration handoff. Generic Phenom artwork and the careers shopping-bag icon are not used.

- Voloridge uses the official blue rising-bars mark and black Investment Management wordmark from the careers page’s organization metadata. Anonymous HTTP 200/image-JPEG, the 1200×854 original, and the centered opaque 256px white tile were visually verified; the shared logo smoke passed.

- SpaceX uses the black wordmark from its officially linked Greenhouse application page. The anonymous image GET, original and centered 256px opaque white tile were verified; the shared logo smoke passed.

- Coinbase uses the official blue C Apple touch icon. Anonymous HTTP 200/image-PNG, the 180px original and centered opaque 256px white tile were visually verified; the shared logo smoke passed.

- D. E. Shaw & Co. (`company_api_deshaw`) uses its blue wordmark and green rising line from the [official organization logo](https://www.deshaw.com/assets/images/logo/DESCO_Logo.jpg), linked by [careers-page organization metadata](https://www.deshaw.com/careers). Anonymous HTTP 200/image-JPEG, the 620×156 original, and the centered opaque 256px white tile were visually verified on 2026-10-16; the shared logo smoke passed. Reviewed original: `logo_assets/originals/deshaw.jpg`.

- xAI / SpaceXSI uses the official careers site's black brand symbol on white, discovered through its icon link. This is the employer's mark, not a Greenhouse favicon. The hosted application logo is white on transparent, so the official dark site variant supplies the reviewed original and centered 256px tile. Anonymous image GET, MIME/signature and visual identity passed.

### Prepared but inactive: Northrop Grumman

- Checked 2026-10-16: the [official careers navigation](https://jobs.northropgrumman.com/careers) supplies [this PNG wordmark](https://static.vscdn.net/images/careers/demo/ngc-sandbox/1721198072::Sample+NG+PCS+Logo+Large), anonymously returned as HTTP 200/image-PNG, 385×131, opaque white lettering on black. The reviewed original and centered 256px opaque white tile are bundled as `northropgrumman.png`; visual identity and padding were checked. The runtime catalog remains unchanged while source registration is pending; see [Northrop Grumman status](DIRECT_SCRAPER_CURLS.md#northrop-grumman).

Northrop Grumman is locally registered with its reviewed bundled tile and official logo URL; live activation remains pending deployment.

Meta’s reviewed blue infinity tile and official image-WebP URL are restored locally; the shared logo smoke passed on 2026-10-18. Live activation remains pending deployment.

RTX (`company_api_rtx`) uses the black RTX wordmark from the [official Workday logo](https://globalhr.wd5.myworkdayjobs.com/en-US/REC_RTX_Ext_Gateway/assets/logo). On 2026-10-19 the anonymous response passed HTTP 200/image-PNG signature checks (45,609 bytes); the 1884×722 original and centered opaque white 256px tile were visually verified. Both are bundled as `rtx.png`; deployment remains pending.

- Boeing: `company_api_boeing` uses the [official TalentBrew PNG](https://tbcdn.talentbrew.com/company/185/v2_1/img/Boeing_112x112.png) from [Boeing job metadata](https://jobs.boeing.com/job/tukwila/boeing-engineering-and-technology-innovation-graduate-researcher-program-software-engineering-artif/185/100364523072). Checked 2026-10-22: HTTP 200/image-PNG, 112 × 112, 4,968 bytes; blue symbol/wordmark and generated centered opaque 256px white tile visually verified. Bundled original and tile retain the small source resolution.


- Skydio (`company_api_skydio`) uses the [official Apple touch icon](https://www.skydio.com/assets/apple-touch-icon.png) linked by its [careers page](https://www.skydio.com/careers). Checked 2026-10-22: HTTP 200/image-PNG, 180 × 180, 4,043 bytes; white Skydio mark on black. The original and centered opaque 256px white tile were visually verified and the source logo smoke passed. Bundled as `skydio.png`; activation awaits deployment.

- Palantir (`company_api_palantir`, checked 2026-10-22) uses the [Wikimedia PNG](https://upload.wikimedia.org/wikipedia/commons/3/37/Palantir_company_logo.png), 640 × 154, 15,245 bytes, with [provenance](https://commons.wikimedia.org/wiki/File:Palantir_company_logo.png) crediting Palantir and its official website. It visually matches the official Lever tenant's black mark/wordmark; original and centered white tile were reviewed, and the read-only checker passed HTTP 200, PNG MIME and signature. The official ATS raster is accessible but served as `application/octet-stream`, failing the strict MIME check; the official careers social image has a small white mark within a large black canvas. This documented raster mirror avoids those unsuitable assets without changing verification rules. Commons labels the simple logo public domain; Palantir retains its trademark.

- Cursor uses the official 192×192 PNG icon linked from its careers page. Anonymous HTTP 200/image-PNG, the dark cube mark and the centered opaque 256px white tile were verified; the shared logo smoke passed.

Disney (`company_api_disney`) uses the black Disney Careers wordmark referenced by the [official search page](https://join.disneycareers.com/global/en/search-results): [public PNG](https://assets.phenompeople.com/CareerConnectResources/previewcms/TWNTWDUS/images/DisneyOnboardinglogo-1768818064062.png). Checked 2026-10-22: HTTP 200, PNG signature/MIME, 5,061 bytes. The reviewed original and centered opaque 256px white tile are bundled; visual inspection confirmed the employer wordmark. No logo discovery runs during collection or publishing.

- T-Mobile uses the magenta-and-white T raster explicitly identified by its official JobPosting hiring-organization metadata. The CloudFront PNG returned HTTP 200/image-PNG on October 22, 2026; the reviewed original and centered 256px white tile are bundled under `tmobile`. Catalog provenance is in `company_sources/logos.py`; the shared read-only logo smoke passes.

- Humana (`company_api_humana`, checked 2026-10-23) uses the green H mark linked in the [official careers footer](https://careers.humana.com/us/en/search-results): [official PNG](https://cdn.phenompeople.com/CareerConnectResources/HUMHUMUS/images/2023_Humana_Big-H-Solid_R_RGB_Green-1721660594599.png). Anonymous HTTP 200/image-PNG, 1,590×1,800, 24,174 bytes; original and centered opaque 256px white tile visually verified. Both assets are bundled under `humana`; the read-only logo smoke passed.

### BAE Systems

- Verified October 23, 2026 on the [official careers page](https://jobs.baesystems.com/global/en/early-career): [red BAE Systems PNG wordmark](https://cdn.phenompeople.com/CareerConnectResources/BAE1US/images/v-1787052708769-logo.png). The reviewed original and proportional centered 256px white tile are bundled as `baesystems.png`; runtime cards use the existing catalog and attachment path.

- Northrop Grumman tile refresh, 2026-10-23: the existing official white-on-black wordmark is proportionally centered with more white padding on its 256px tile. The original source image and catalog URL remain unchanged; visual inspection and all 87 logo checks passed.

### ZipRecruiter provenance

- `company_api_ziprecruiter`: [official careers touch-icon](https://www.ziprecruiter.com/zrs/starterview/63a271f9/apple-touch-icon.png), linked by [careers HTML](https://www.ziprecruiter.com/careers). Checked 2026-10-23: HTTP 200, PNG, 180 × 180, 2,560 bytes. The green office-chair mark on dark teal and its centered white 256px tile were visually reviewed; source and tile are bundled under `ziprecruiter.png`.


### Zipline provenance

- `company_api_zipline` uses the [official Apple touch icon](https://www.zipline.com/apple-touch-icon.png), linked by its [careers HTML](https://www.zipline.com/open-roles). Checked 2026-10-23: anonymous HTTP 200, PNG MIME/signature, 180 × 180, 5,842 bytes. The white paired mark on purple and its centered opaque 256px white tile were visually reviewed. Original and tile are bundled as `zipline.png`; the read-only logo smoke passed.

### Atlassian provenance

- `company_api_atlassian`: the [official careers page](https://www.atlassian.com/company/careers/all-jobs) renders the blue company logo in its consent panel from [this exact PNG](https://cdn.cookielaw.org/logos/42dec10d-7eac-4f9f-af3b-e0072302f8ff/adbbaf04-7e06-4ccd-9074-1ade85d2de71/fb29e5f5-b866-4412-b330-07ef65c09b84/Atlassian-horizontal-blue-rgb-540x67-4ecbd8e.png). Checked October 23, 2026: HTTP 200, image/png signature/MIME, 11,922 bytes. Reviewed original and centered opaque 256px white tile are bundled under `atlassian.png`; the read-only logo checker passed.

### Procter & Gamble (P&G)

- `company_api_proctergamble`: [official careers social-image PNG](https://assets.phenompeople.com/CareerConnectResources/prod/PGBPGNGLOBAL/images/ProcterGamble_logo_1024x512-1790168020536.png), linked by the [U.S. careers search](https://www.pgcareers.com/us/en/search-results); verified 2026-10-23.
- The blue circular P&G mark and generated opaque white 256px tile were visually reviewed. Original: `logo_assets/originals/proctergamble.png`; tile: `logo_assets/proctergamble.png`. The generic source-logo smoke verifies anonymous access.

### Mercury provenance

- `company_api_mercury` uses the dark Mercury circular mark in its [official Greenhouse application header](https://job-boards.greenhouse.io/mercury/jobs/6233910004): [exact public PNG](https://s4-recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/400/607/000/original/mercury-logo-icon-200px.png?1791236640). Checked October 26, 2026: HTTP 200, image/png, 186,373 bytes, 800 × 800 pixels. The transparent original and proportional 256px opaque white tile with 32px padding were visually verified; the read-only catalog smoke passed.

- Astrolab (`company_api_astrolab`): [official touch icon](https://www.astrolab.space/wp-content/uploads/fbrfg/apple-touch-icon.png), linked by the [employer homepage](https://www.astrolab.space/). PNG, 180 × 180; orange mark visually reviewed October 27 and bundled on a centered 256px white tile.

- Plaid (`company_api_plaid`): [official touch icon](https://plaid.com/assets/img/favicons/apple-touch-icon.png), linked by [careers](https://plaid.com/careers/). PNG, 180 × 180; interwoven multicolor mark reviewed October 27 and bundled on a centered white tile.

- Brex (`company_api_brex`): [official raster logo](https://brand.brex.com/transform/785ec060-0fdc-4bd2-b4ee-492f2ab70f20/BB-rebrand-image-2) from the [brand announcement](https://www.brex.com/journal/rebranding-brex). PNG, 1400 × 370; dark flag/wordmark reviewed October 27 and bundled centered on white.

- Block (`company_api_block`): [official raster icon](https://block.xyz/brand_reskin/favicon/reskin-064p.png) from [careers](https://block.xyz/careers/jobs). PNG, 64 × 64; black nine-square mark reviewed on white October 27. The bundled 256px tile retains the small original's resolution.

- Adyen (`company_api_adyen`): [official homepage social image](https://media.ffycdn.net/eu/adyen/etXSmwzbMgCn9pF1reLE.png), linked by the [homepage](https://www.adyen.com/). Response is JPEG despite its PNG URL suffix, 1200 × 628; white Adyen wordmark on green, reviewed October 27 and preserved inside a white tile. A mislabeled Orb image was rejected during review and is not bundled.

- Chime (`company_api_chime`): [official Greenhouse wordmark](https://s2-recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/400/491/500/original/Chime-Wordmark-Chime-Green-RGB.png?1741118555), linked by [application header](https://job-boards.greenhouse.io/chime/jobs/8569366002). PNG, 2596 × 747; green wordmark reviewed October 27 and bundled centered on white.

- Affirm (`company_api_affirm`): [official Greenhouse icon](https://s3-recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/400/119/500/original/Instagram_Profile.jpg?1621444255), from the [application header](https://job-boards.greenhouse.io/affirm/jobs/8011590003). JPEG, 2000 × 2000; black letter and purple arch reviewed October 27 and bundled centered on white.

### Mastercard

- Official careers apple-touch icon: https://cdn.phenompeople.com/CareerConnectResources/MASRUS/en_us/desktop/assets/images/h/apple-touch-icon.png?v=1664289649272. Reviewed red/orange overlapping circles on white, 180×180; original retained and centered tile generated.

### JPMorganChase

- Official apple-touch icon https://www.jpmorganchase.com/etc.clientlibs/cws/clientlibs/clientlib-base/resources/jpmc/images/jpmc-favicon-152.png: reviewed white JPMC letters on brown, 152×152. Original retained and white centered tile generated.

### Citi

- Official careers-linked Workday logo https://citi.wd5.myworkdayjobs.com/2/assets/logo; reviewed blue citi wordmark with red arc, 194×78. Replaces the undersized 16px favicon. Original retained and centered on a white tile.

### Intel

- Official Workday asset https://intel.wd1.myworkdayjobs.com/External/assets/logo; reviewed white Intel wordmark on blue,1200×630 source. Original retained and centered white tile generated.

### Qualcomm

- Official careers PNG https://static.vscdn.net/images/careers/demo/qualcomm/1686215981::Qualcomm-Favicon.png; reviewed blue Q mark on transparency,1040×1132. Original retained and centered on white.

### Arm

- Verified official Arm Software organization avatar `https://avatars.githubusercontent.com/u/5690313?v=4`; the organization links arm.com. Reviewed turquoise wordmark on white, 200×200; original and centered tile retained. The corporate PNG failed Python TLS validation and is not used; TLS verification remains enabled.

### Chewy

- Official application-board JPEG https://wd5.myworkdaysite.com/recruiting/chewy/External/assets/logo; reviewed blue Chewy wordmark. Original retained and white centered tile generated.


### Epic Games

- Official GitHub organization https://github.com/EpicGames links epicgames.com. Verified raster avatar https://avatars.githubusercontent.com/u/6615685?v=4; reviewed white EPIC GAMES shield on dark gray,460×460. Original and white tile retained. Corporate pages challenged anonymous HTTP; no challenge bypass used.

### Airbnb

- Official careers page publishes the reviewed451×493 coral Airbnb mark/wordmark PNG. Original and white tile retained; the obsolete apple-touch-icon path returns HTML and is not used.

### Cloudflare

- Official GitHub organization links cloudflare.com. Its reviewed orange cloud logo avatar is saved as original and centered tile; public JPEG URL is recorded in the catalog.

### Dell

- Reviewed152px white Dell wordmark on blue from the official Oracle careers favicon endpoint. Original PNG and white tile retained.

### Fidelity Investments

- Official GitHub fidelity organization links fidelity.com. Reviewed green medallion raster avatar, original and white tile saved. Workday asset is white-on-transparent and is not used on white tiles.

### Vanguard

- Official careers wordmark PNG (Logo-Vanguard.png), red lettering334×84, visually reviewed; original and white tile saved. Workday logo was rejected because its MIME was PNG while its signature was JPEG.

### Wells Fargo

- Official Workday careers asset: reviewed white Wells Fargo wordmark on red,1875×980 PNG. Original and white tile retained.

### Zoox

- Official careers apple-touch-icon PNG,180px black ZOOX letters on pale green rounded square, visually reviewed; original and white tile retained.

### Red Hat

- Official Workday raster logo: red hat and white wordmark on opaque black,1626×655 PNG. Original and centered white tile retained after visual review.

### Visible-art centering

- Tile generation trims exterior pixels with luminance difference above 20 from white, matching visual-geometry validation. It centers the visible bounds again after resampling, retaining the anti-aliased exterior. This handles faint shading and thin tips, including Fidelity’s medallion; originals remain unchanged.

### Electronic Arts (EA)

- Official electronicarts GitHub organization is verified for ea.com. Reviewed its 188×188 PNG avatar: white EA mark on a dark circular badge. The exact raster original and centered white 256px tile are stored; public URL https://avatars.githubusercontent.com/u/1637638?s=200&v=4. The corporate 60px PNG was inspected but replaced with this sharper official asset.

### TikTok and ByteDance — 2026-11-29

- TikTok uses the black wordmark linked by its [careers header](https://lifeattiktok.com/search): [official PNG](https://cdn.sanity.io/images/sq5fussn/production/4d4d3af55ae6c50e0d12cae05cb581c72f14cf06-5538x2225.png), 5538×2225. ByteDance uses the blue header wordmark from [its careers search](https://joinbytedance.com/search): [official PNG](https://sf16-sg.tiktokcdn.com/obj/eden-sg/0eh7lpquhpanuhf/overseaCMSAssets/images/25e7bd32b6e8b3db70fce5c555b187a5dc9d809a-580x100.png), 580×100.
- Both anonymous GETs returned HTTP 200/image-PNG. Reviewed originals and centered opaque white 256px tiles are bundled under the respective registry keys; no logo requests occur during collection. Deployment is pending.
