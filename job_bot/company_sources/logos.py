"""Verified direct-source company logos. See docs/COMPANY_LOGOS.md for provenance.

Use raster company marks, never an ATS favicon or an arbitrary image from a page.
Keep this catalog complete when adding a registered company source.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from job_bot.utils.normalization import normalize_company_name


@dataclass(frozen=True)
class CompanyLogo:
    company_name: str
    url: str
    evidence_url: str
    verified_on: str


COMPANY_LOGOS: dict[str, CompanyLogo] = {
    "company_api_bytedance": CompanyLogo("ByteDance",
        "https://sf16-sg.tiktokcdn.com/obj/eden-sg/0eh7lpquhpanuhf/overseaCMSAssets/images/25e7bd32b6e8b3db70fce5c555b187a5dc9d809a-580x100.png",
        "https://joinbytedance.com/search", "2026-11-29"),
    "company_api_tiktok": CompanyLogo("TikTok",
        "https://cdn.sanity.io/images/sq5fussn/production/4d4d3af55ae6c50e0d12cae05cb581c72f14cf06-5538x2225.png",
        "https://lifeattiktok.com/search", "2026-11-29"),
    "company_api_ea": CompanyLogo("Electronic Arts",
        "https://avatars.githubusercontent.com/u/1637638?s=200&v=4",
        "https://github.com/electronicarts", "2026-10-28"),
    "company_api_redhat": CompanyLogo('Red Hat', 'https://redhat.wd5.myworkdayjobs.com/Jobs/assets/logo', 'https://www.redhat.com/en/jobs', "2026-10-27"),
    "company_api_zoox": CompanyLogo('Zoox', 'https://zoox.com/common/favicons/apple-touch-icon.png', 'https://zoox.com/careers', "2026-10-27"),
    "company_api_wellsfargo": CompanyLogo('Wells Fargo', 'https://wd1.myworkdaysite.com/recruiting/wf/WellsFargoJobs/assets/logo', 'https://www.wellsfargojobs.com/', "2026-10-27"),
    "company_api_vanguard": CompanyLogo('Vanguard', 'https://www.vanguardjobs.com/wp-content/uploads/sites/3823/2024/08/Logo-Vanguard.png', 'https://www.vanguardjobs.com/', "2026-10-27"),
    "company_api_fidelity": CompanyLogo('Fidelity Investments', 'https://avatars.githubusercontent.com/u/63367356?v=4', 'https://github.com/fidelity', "2026-10-27"),
    "company_api_dell": CompanyLogo('Dell', 'https://enterpriseplatform.dell.com/hcmRestApi/CandidateExperience/siteFavicon/favicon-152x152.png?siteNumber=CX_1001&size=152x152', 'https://jobs.dell.com/', "2026-10-27"),
    "company_api_cloudflare": CompanyLogo('Cloudflare',
        'https://avatars.githubusercontent.com/u/314135?v=4',
        'https://github.com/cloudflare', "2026-10-27"),
    "company_api_airbnb": CompanyLogo('Airbnb',
        'https://careers.airbnb.com/wp-content/uploads/sites/7/2019/01/airbnb_vertical_lockup_web-high-res.png?fit=451%2C493',
        'https://careers.airbnb.com/positions/', "2026-10-27"),
    "company_api_epicgames": CompanyLogo('Epic Games',
        'https://avatars.githubusercontent.com/u/6615685?v=4',
        'https://github.com/EpicGames', "2026-10-27"),
    "company_api_chewy": CompanyLogo('Chewy', 'https://wd5.myworkdaysite.com/recruiting/chewy/External/assets/logo', 'https://careers.chewy.com/us/en/search-results', "2026-10-27"),
    "company_api_arm": CompanyLogo('Arm', 'https://avatars.githubusercontent.com/u/5690313?v=4', 'https://github.com/ARM-software', "2026-10-27"),
    "company_api_qualcomm": CompanyLogo('Qualcomm', 'https://static.vscdn.net/images/careers/demo/qualcomm/1686215981::Qualcomm-Favicon.png', 'https://careers.qualcomm.com/careers', "2026-10-27"),
    "company_api_intel": CompanyLogo('Intel', 'https://intel.wd1.myworkdayjobs.com/External/assets/logo', 'https://jobs.intel.com/', "2026-10-27"),
    "company_api_citi": CompanyLogo('Citi', 'https://citi.wd5.myworkdayjobs.com/2/assets/logo', 'https://jobs.citi.com', "2026-10-27"),
    "company_api_jpmorgan": CompanyLogo('JPMorganChase', 'https://www.jpmorganchase.com/etc.clientlibs/cws/clientlibs/clientlib-base/resources/jpmc/images/jpmc-favicon-152.png', 'https://www.jpmorganchase.com/careers/explore-opportunities', "2026-10-27"),
    "company_api_mastercard": CompanyLogo('Mastercard', 'https://cdn.phenompeople.com/CareerConnectResources/MASRUS/en_us/desktop/assets/images/h/apple-touch-icon.png?v=1664289649272', 'https://careers.mastercard.com/us/en/search-results', "2026-10-27"),
    "company_api_affirm": CompanyLogo('Affirm',
        'https://s3-recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/400/119/500/original/Instagram_Profile.jpg?1621444255',
        'https://job-boards.greenhouse.io/affirm/jobs/8011590003', "2026-10-27"),
    "company_api_chime": CompanyLogo('Chime',
        'https://s2-recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/400/491/500/original/Chime-Wordmark-Chime-Green-RGB.png?1741118555',
        'https://job-boards.greenhouse.io/chime/jobs/8569366002', "2026-10-27"),
    "company_api_adyen": CompanyLogo("Adyen",
        "https://media.ffycdn.net/eu/adyen/etXSmwzbMgCn9pF1reLE.png",
        "https://www.adyen.com/", "2026-10-27"),
    "company_api_block": CompanyLogo("Block",
        "https://block.xyz/brand_reskin/favicon/reskin-064p.png",
        "https://block.xyz/careers/jobs", "2026-10-27"),
    "company_api_brex": CompanyLogo("Brex",
        "https://brand.brex.com/transform/785ec060-0fdc-4bd2-b4ee-492f2ab70f20/BB-rebrand-image-2",
        "https://www.brex.com/journal/rebranding-brex", "2026-10-27"),
    "company_api_plaid": CompanyLogo("Plaid",
        "https://plaid.com/assets/img/favicons/apple-touch-icon.png",
        "https://plaid.com/careers/", "2026-10-27"),
    "company_api_astrolab": CompanyLogo("Astrolab",
        "https://www.astrolab.space/wp-content/uploads/fbrfg/apple-touch-icon.png",
        "https://www.astrolab.space/", "2026-10-27"),
    "company_api_mercury": CompanyLogo("Mercury",
        "https://s4-recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/400/607/000/original/mercury-logo-icon-200px.png?1791236640",
        "https://job-boards.greenhouse.io/mercury/jobs/6233910004", "2026-10-26"),
    "company_api_proctergamble": CompanyLogo("Procter & Gamble",
        "https://assets.phenompeople.com/CareerConnectResources/prod/PGBPGNGLOBAL/images/ProcterGamble_logo_1024x512-1790168020536.png",
        "https://www.pgcareers.com/us/en/search-results", "2026-10-23"),
    "company_api_rivian": CompanyLogo("Rivian",
        "https://rivian.com/apple-touch-icon.png",
        "https://rivian.com/", "2026-10-23"),
    "company_api_linkedin": CompanyLogo("LinkedIn",
        "https://c.smartrecruiters.com/sr-company-logo-prod-aws-dc5/5f2d95e63ff055086a07acbf/huge?r=s3-eu-central-1&_1732655220055",
        "https://jobs.smartrecruiters.com/LinkedIn3/744000156616169", "2026-10-23"),
    "company_api_atlassian": CompanyLogo("Atlassian",
        "https://cdn.cookielaw.org/logos/42dec10d-7eac-4f9f-af3b-e0072302f8ff/adbbaf04-7e06-4ccd-9074-1ade85d2de71/fb29e5f5-b866-4412-b330-07ef65c09b84/Atlassian-horizontal-blue-rgb-540x67-4ecbd8e.png",
        "https://www.atlassian.com/company/careers/all-jobs", "2026-10-23"),
    "company_api_salesforce": CompanyLogo("Salesforce",
        "https://www.salesforce.com/news/wp-content/uploads/sites/3/2021/05/Salesforce-logo.jpg",
        "https://www.salesforce.com/news/salesforce-logo/",
        "2026-10-23"),
    "company_api_zipline": CompanyLogo("Zipline",
        "https://www.zipline.com/apple-touch-icon.png",
        "https://www.zipline.com/open-roles", "2026-10-23"),
    "company_api_vercel": CompanyLogo("Vercel",
        "https://assets.vercel.com/image/upload/q_auto/front/favicon/vercel/apple-touch-icon-180x180.png",
        "https://vercel.com/careers", "2026-10-23"),
    "company_api_rippling": CompanyLogo("Rippling",
        "https://www.rippling.com/favicons/apple-touch-icon.png",
        "https://www.rippling.com/careers/open-roles", "2026-10-23"),
    'company_api_whatnot': CompanyLogo('Whatnot',
        'https://app.ashbyhq.com/api/images/org-theme-wordmark/9a8c595d-30c8-4deb-9e8e-a74df5bfbfc7/1b7398a2-451d-4c7a-a4c8-25566e22fe10/a49adc5f-bb30-4cf8-81db-178178f1ae15.png',
        'https://jobs.ashbyhq.com/whatnot', '2026-10-23'),
    'company_api_ziprecruiter': CompanyLogo('ZipRecruiter',
        'https://www.ziprecruiter.com/zrs/starterview/63a271f9/apple-touch-icon.png',
        'https://www.ziprecruiter.com/careers', '2026-10-23'),
    "company_api_snowflake": CompanyLogo("Snowflake",
        "https://www.snowflake.com/etc.clientlibs/snowflake-site/clientlibs/clientlib-react/resources/apple-touch-icon.png?v=3",
        "https://www.snowflake.com/en/", "2026-10-23"),
    "company_api_drw": CompanyLogo("DRW",
        "https://www.drw.com/img/favicon/apple-touch-icon.png?v=3",
        "https://www.drw.com/work-at-drw/listings", "2026-10-23"),
    'company_api_akunacapital': CompanyLogo('Akuna Capital',
        'https://akunacapital.com/wp-content/themes/akuna/apple-touch-icon.png',
        'https://akunacapital.com/careers/', '2026-10-23'),
    "company_api_playstation": CompanyLogo("PlayStation",
        'https://s4-recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/400/015/800/original/Screenshot_2026-04-16_at_10.37.35%E2%80%AFAM.png?1777987163',
        "https://job-boards.greenhouse.io/sonyinteractiveentertainmentglobal", "2026-10-23"),
    'company_api_spotify': CompanyLogo('Spotify',
        'https://www.lifeatspotify.com/icons/icon-512x512.png',
        'https://www.lifeatspotify.com/jobs', '2026-10-23'),
    'company_api_baesystems': CompanyLogo(
        'BAE Systems', 'https://cdn.phenompeople.com/CareerConnectResources/BAE1US/images/v-1787052708769-logo.png',
        'https://jobs.baesystems.com/global/en/early-career', '2026-10-23',
    ),
    'company_api_humana': CompanyLogo('Humana',
        'https://cdn.phenompeople.com/CareerConnectResources/HUMHUMUS/images/2023_Humana_Big-H-Solid_R_RGB_Green-1721660594599.png',
        'https://careers.humana.com/us/en/search-results', '2026-10-23'),
    'company_api_discord': CompanyLogo(
        'Discord',
        'https://s2-recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/400/025/200/original/New_Linkedin_Logo_LinkedIn.png?1725582586',
        'https://job-boards.greenhouse.io/discord', '2026-10-23',
    ),
    "company_api_reddit": CompanyLogo("Reddit",
        "https://recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/000/004/762/original/200x75.png?1705381755",
        "https://job-boards.greenhouse.io/reddit/jobs/8282760", "2026-10-23"),
    'company_api_att': CompanyLogo(
        'AT&T', 'https://tbcdn.talentbrew.com/company/117/FULL_v2_0/img/logo/ATT-Schema-logo20.jpg',
        'https://www.att.jobs/job/dallas/at-and-t-technology-development-program-internship/117/100954809776',
        '2026-10-22',
    ),
    'company_api_universalparks': CompanyLogo('Universal Destinations & Experiences',
        'https://jobs.universalparks.com/wp-content/uploads/sites/3245/2023/08/24151017/UDX-112x112-1.png',
        'https://jobs.universalparks.com/job/23996944/', '2026-10-22'),
    'company_api_nbcuniversal': CompanyLogo('NBCUniversal',
        'https://c.smartrecruiters.com/sr-company-logo-prod-aws-dc5/62913a6c84a0d2068a683c44/huge?r=s3-eu-central-1&_1768924974356',
        'https://jobs.smartrecruiters.com/NBCUniversal3/744000157212462', '2026-10-22'),
    'company_api_universalmusic': CompanyLogo('Universal Music Group',
        'https://www.universalmusic.com/wp-content/uploads/2017/09/universal-logo.png',
        'https://www.universalmusic.com/careers/', '2026-10-22'),
    'company_api_tmobile': CompanyLogo(
        'T-Mobile', 'https://dokumfe7mps0i.cloudfront.net/oms/000000/image/2024/4/Y46PL_tmobile/tmobile_-1x-1.png',
        'https://careers.t-mobile.com/summer-2027-software-engineering-intern/job/F9EEFE5CE6031CEFCEC39A69DF82225F',
        '2026-10-22',
    ),
    "company_api_disney": CompanyLogo(
        "Disney",
        "https://assets.phenompeople.com/CareerConnectResources/previewcms/TWNTWDUS/images/DisneyOnboardinglogo-1768818064062.png",
        "https://join.disneycareers.com/global/en/search-results", "2026-10-22",
    ),
    'company_api_verizon': CompanyLogo(
        'Verizon', 'https://verizon.wd12.myworkdayjobs.com/en-US/verizon-careers/assets/logo',
        'https://verizon.wd12.myworkdayjobs.com/en-US/verizon-careers', '2026-10-22',
    ),
    'company_api_cursor': CompanyLogo(
        'Cursor', 'https://cursor.com/marketing-static/icon-192x192-light.png',
        'https://cursor.com/careers', '2026-10-22',
    ),
    'company_api_palantir': CompanyLogo(
        'Palantir',
        'https://upload.wikimedia.org/wikipedia/commons/3/37/Palantir_company_logo.png',
        'https://commons.wikimedia.org/wiki/File:Palantir_company_logo.png', '2026-10-22',
    ),
    'company_api_stripe': CompanyLogo(
        'Stripe',
        'https://images.stripeassets.com/fzn2n1nzq965/4vVgZi0ZMoEzOhkcv7EVwK/8cce6fdcf2733b2ec8e99548908847ed/favicon.png?w=180&h=180',
        'https://stripe.com/careers/search', '2026-10-22',
    ),
    'company_api_datadog': CompanyLogo(
        'Datadog', 'https://careers.dd-static.net/img/dd_logo_n_70x75.png',
        'https://careers.datadoghq.com/early-careers/', '2026-10-22',
    ),
    'company_api_skydio': CompanyLogo(
        'Skydio', 'https://www.skydio.com/assets/apple-touch-icon.png',
        'https://www.skydio.com/careers', '2026-10-22',
    ),
    'company_api_boozallen': CompanyLogo(
        'Booz Allen Hamilton', 'https://bah.wd1.myworkdayjobs.com/BAH_Jobs/assets/logo',
        'https://bah.wd1.myworkdayjobs.com/BAH_Jobs', '2026-10-22',
    ),
    'company_api_coleengineering': CompanyLogo(
        'Cole Engineering Services',
        'https://coleengineering.com/wp-content/uploads/2021/09/LOGOs_CESI-222x58.png',
        'https://coleengineering.com/careers/', '2026-10-22',
    ),
    'company_api_boeing': CompanyLogo(
        'Boeing', 'https://tbcdn.talentbrew.com/company/185/v2_1/img/Boeing_112x112.png',
        'https://jobs.boeing.com', '2026-10-22',
    ),
    'company_api_rtx': CompanyLogo(
        'RTX',
        'https://globalhr.wd5.myworkdayjobs.com/en-US/REC_RTX_Ext_Gateway/assets/logo',
        'https://globalhr.wd5.myworkdayjobs.com/en-US/REC_RTX_Ext_Gateway',
        '2026-10-19',
    ),
    'company_api_walmart': CompanyLogo(
        'Walmart',
        'https://walmart.wd504.myworkdayjobs.com/WalmartExternal/assets/logo',
        'https://walmart.wd504.myworkdayjobs.com/WalmartExternal',
        '2026-10-17',
    ),
    'company_api_optiver': CompanyLogo(
        'Optiver',
        'https://www.optiver.com/favicon/favicon.png',
        'https://www.optiver.com/join-us/jobs/',
        '2026-10-17',
    ),
    'company_api_publix': CompanyLogo(
        'Publix',
        'https://wpvip.publix.com/jobs/wp-content/uploads/sites/17/2022/09/PBX-Logo.png',
        'https://jobs.publix.com/jobs/',
        '2026-10-17',
    ),
    'company_api_amazon': CompanyLogo(
        'Amazon',
        'https://assets.aboutamazon.com/2e/d7/ac71f1f344c39f8949f48fc89e71/amazon-logo-squid-ink-smile-orange.png',
        'https://press.aboutamazon.com/logos?p=4',
        '2026-10-17',
    ),
    'company_api_cisco': CompanyLogo(
        'Cisco',
        'https://cdn.phenompeople.com/CareerConnectResources/CISCISGLOBAL/images/ciscologo_new-1754584302586.png',
        'https://careers.cisco.com/global/en/entry-level-careers',
        '2026-10-16',
    ),
    'company_api_morganstanley': CompanyLogo(
        'Morgan Stanley',
        'https://www.morganstanley.com/etc.clientlibs/msdotcomr4/clientlibs/components/site/resources/img/logo-black.png',
        'https://www.morganstanley.com/careers/career-opportunities-search?opportunity=sg',
        '2026-10-16',
    ),
    'company_api_shopify': CompanyLogo(
        'Shopify',
        'https://cdn.shopify.com/b/shopify-brochure2-assets/c97c60ca19c64a8b5378d9f9e971f7bd.png',
        'https://www.shopify.com/careers',
        '2026-10-16',
    ),
    'company_api_f5': CompanyLogo(
        'F5',
        'https://ffive.wd5.myworkdayjobs.com/f5jobs/assets/logo',
        'https://ffive.wd5.myworkdayjobs.com/f5jobs',
        '2026-10-16',
    ),
    'company_api_xai': CompanyLogo(
        'SpaceXSI',
        'https://x.ai/icon.png?icon.2jebtfdg6783w.png?dpl=270e6ec7856a61e2e1689c74197e8f37497ebd48',
        'https://x.ai/careers/open-roles',
        '2026-10-16',
    ),
    'company_api_deshaw': CompanyLogo(
        'D. E. Shaw & Co.',
        'https://www.deshaw.com/assets/images/logo/DESCO_Logo.jpg',
        'https://www.deshaw.com/careers',
        '2026-10-16',
    ),
    'company_api_visa': CompanyLogo(
        'Visa',
        'https://cdn.visa.com/v2/assets/images/logos/visa/blue/logo.png',
        'https://corporate.visa.com/en/careers.html',
        '2026-10-16',
    ),
    'company_api_coinbase': CompanyLogo(
        'Coinbase',
        'https://www.coinbase.com/assets/sw-cache/a_BIaaMV9S.png',
        'https://www.coinbase.com/careers/positions',
        '2026-10-16',
    ),
    'company_api_anduril': CompanyLogo(
        'Anduril Industries',
        'https://s7-recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/400/316/500/original/Anduril-Logo-Vertical-Black.png?1701715631',
        'https://job-boards.greenhouse.io/andurilindustries/jobs/5148079007',
        '2026-10-16',
    ),
    'company_api_janestreet': CompanyLogo(
        'Jane Street',
        'https://www.janestreet.com/static/img/share-image.png',
        'https://www.janestreet.com/join-jane-street/open-roles/',
        '2026-10-16',
    ),
    'company_api_spacex': CompanyLogo(
        'SpaceX',
        'https://s2-recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/400/071/500/original/SPACEX_LOGO_black2.png?1538526201',
        'https://job-boards.greenhouse.io/spacex/jobs/8621756002',
        '2026-10-16',
    ),
    'company_api_voloridge': CompanyLogo(
        'Voloridge Investment Management',
        'https://voloridge.com/sites/default/files/Voloridge_logo.jpg',
        'https://www.voloridge.com/join-our-team',
        '2026-10-16',
    ),
    'company_api_northropgrumman': CompanyLogo(
        'Northrop Grumman',
        'https://static.vscdn.net/images/careers/demo/ngc-sandbox/1721198072::Sample+NG+PCS+Logo+Large',
        'https://jobs.northropgrumman.com/careers',
        '2026-10-17',
    ),
    'company_api_meta': CompanyLogo(
        'Meta',
        'https://static.xx.fbcdn.net/rsrc.php/y3/r/7ngPh_7s-rQ.webp',
        'https://www.metacareers.com/profile/job_details/1098116586180702/',
        '2026-10-18',
    ),
    'company_api_ebay': CompanyLogo(
        'eBay',
        'https://static.ebayinc.com/static/assets/Uploads/PressRoom/Local/eBay-Logo.png?dl=1',
        'https://www.ebayinc.com/stories/press-room/',
        '2026-10-16',
    ),
    'company_api_axiomspace': CompanyLogo(
        'Axiom Space',
        'https://axiomspace.wd5.myworkdayjobs.com/External_Career_Site/assets/logo',
        'https://axiomspace.wd5.myworkdayjobs.com/External_Career_Site',
        '2026-10-16',
    ),
    'company_api_blueorigin': CompanyLogo(
        'Blue Origin',
        'https://blueorigin.wd5.myworkdayjobs.com/wday/cxs/blueorigin/BlueOrigin/sidebarimage/b6a537a459a91001ed94ec58de490000',
        'https://blueorigin.wd5.myworkdayjobs.com/en-US/BlueOrigin',
        '2026-10-16',
    ),
    'company_api_abbott': CompanyLogo(
        'Abbott',
        'https://cdn.phenompeople.com/CareerConnectResources/ABLAUS/images/abbott-Logo-1664276039945.png',
        'https://www.jobs.abbott/us/en/search-results',
        "2026-10-08",
    ),
    'company_api_adobe': CompanyLogo(
        'Adobe',
        'https://cdn.phenompeople.com/CareerConnectResources/ADOBUS/images/Header-1649064948136.png',
        'https://careers.adobe.com/us/en/search-results',
        "2026-10-08",
    ),
    'company_api_amd': CompanyLogo(
        'AMD',
        'https://cms.jibecdn.com/prod/amd/assets/PORTAL-LOGOS-AMD-en-us-1667879205202.jpg',
        'https://careers.amd.com/students/',
        '2026-10-08',
    ),
    'company_api_apple': CompanyLogo(
        'Apple',
        'https://www.apple.com/ac/structured-data/images/knowledge_graph_logo.png',
        'https://www.apple.com/',
        "2026-10-08",
    ),
    'company_api_capitalone': CompanyLogo(
        'Capital One',
        'https://www.capitalone.com/assets/shell/apple-touch-icon.png',
        'https://www.capitalone.com/',
        "2026-10-08",
    ),
    'company_api_docusign': CompanyLogo(
        'Docusign',
        'https://www.docusign.com/assets/images/apple-touch-icon-180x180.png',
        'https://www.docusign.com/',
        '2026-10-16',
    ),
    'company_api_doordash': CompanyLogo(
        'DoorDash',
        'https://recruiting.cdn.greenhouse.io/external_greenhouse_job_boards/logos/000/016/513/original/DoorDash_icon_RGB.png?1713287029',
        'https://job-boards.greenhouse.io/doordashusa/jobs/8263774',
        '2026-10-15',
    ),
    'company_api_dropbox': CompanyLogo(
        'Dropbox',
        'https://www.dropbox.jobs/images/favicon.png',
        'https://www.dropbox.jobs/en/jobs/',
        "2026-10-08",
    ),
    'company_api_epic': CompanyLogo(
        'Epic Systems',
        'https://media.epic.com/careers/site/images/header/site-logo.png',
        'https://careers.epic.com/jobs/',
        "2026-10-08",
    ),
    'company_api_google': CompanyLogo(
        'Google',
        'https://www.google.com/images/branding/google_wordmark/v1/1x/googlelogo_color_white_background_272x92dp.png',
        'https://www.google.com/',
        '2026-10-15',
    ),
    'company_api_hrt': CompanyLogo(
        'Hudson River Trading',
        'https://upload.wikimedia.org/wikipedia/commons/3/3b/HRT_Primary_Logo_-_Full_Color.png',
        'https://commons.wikimedia.org/wiki/File:HRT_Primary_Logo_-_Full_Color.png',
        "2026-10-08",
    ),
    'company_api_ibm': CompanyLogo(
        'IBM',
        'https://public.dhe.ibm.com/software/data/sw-library/analytics/infographics/cognitive-business/cog-bus.hyperesources/IBM-logo.png',
        'https://public.dhe.ibm.com/software/data/sw-library/analytics/infographics/cognitive-business/cog-bus.hyperesources/',
        "2026-10-08",
    ),
    'company_api_leidos': CompanyLogo(
        'Leidos',
        'https://www.leidos.com/themes/custom/lp/apple-touch-icon.png',
        'https://www.leidos.com/',
        "2026-10-08",
    ),
    'company_api_lockheed': CompanyLogo(
        'Lockheed Martin',
        'https://static.vscdn.net/images/careers/demo/lockheedmartin-sandbox/1730745402::LM-logo-Blue.png',
        'https://lockheedmartin.eightfold.ai/careers',
        "2026-10-08",
    ),
    'company_api_micron': CompanyLogo(
        'Micron',
        'https://www.micron.com/content/dam/micron/global/favicon/apple-icon-180x180.png',
        'https://www.micron.com/about/careers/university-recruiting',
        '2026-10-15',
    ),
    'company_api_microsoft': CompanyLogo(
        'Microsoft',
        'https://careers.microsoft.com/content/dam/microsoftcareersvnext/en/images/system-icons-do-not-delete-/fav-icon.png',
        'https://careers.microsoft.com',
        "2026-10-08",
    ),
    'company_api_netflix': CompanyLogo(
        'Netflix',
        'https://static.vscdn.net/images/careers/demo/netflix/1696343898::favicon-transparentbckgrnd.png',
        'https://explore.jobs.netflix.net/careers',
        "2026-10-08",
    ),
    'company_api_notion': CompanyLogo(
        'Notion',
        'https://www.notion.com/front-static/logo-ios.png',
        'https://www.notion.com/',
        "2026-10-08",
    ),
    'company_api_nvidia': CompanyLogo(
        'NVIDIA',
        'https://static.vscdn.net/images/careers/demo/nvidia-sandbox/1702300182::Fav+Icon',
        'https://jobs.nvidia.com/careers',
        "2026-10-08",
    ),
    'company_api_pinterest': CompanyLogo(
        'Pinterest',
        'https://s.pinimg.com/webapp/logo_transparent_144x144-3da7a67b.png',
        'https://www.pinterest.com/',
        "2026-10-08",
    ),
    'company_api_ramp': CompanyLogo(
        'Ramp',
        'https://ramp.com/apple-touch-icon.png',
        'https://ramp.com/careers',
        "2026-10-08",
    ),
    'company_api_riot': CompanyLogo(
        'Riot Games',
        'https://www.riotgames.com/assets/img/meta/87021767499a895b42bbe1e6a9edaf27/apple-touch-icon-precomposed-180x180.png',
        'https://www.riotgames.com/en/work-with-us/jobs',
        '2026-10-16',
    ),
    'company_api_robinhood': CompanyLogo(
        'Robinhood',
        'https://v.fastcdn.co/u/62ba1c13/65631118-0-RH-Favicon---Neon.jpg',
        'https://careers.robinhood.com/',
        "2026-10-08",
    ),
    'company_api_twilio': CompanyLogo(
        'Twilio',
        'https://www.twilio.com/content/dam/twilio-com/core-assets/social/apple-touch-icon.png',
        'https://www.twilio.com/en-us/careers',
        '2026-10-16',
    ),
    'company_api_uber': CompanyLogo(
        'Uber',
        'https://www.dropbox.com/scl/fi/4bz0iticgwbgt4tj1qsdf/UberCareerSiteLogo.png?rlkey=439e0w9pthmda64eqtglty90p&st=g5psxwym&dl=0&raw=1',
        'https://iaziqy.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/UberCareers/',
        '2026-10-15',
    ),
    'company_api_waymo': CompanyLogo(
        'Waymo',
        'https://d25wby5c7p9100.cloudfront.net/public/uploads/7aa1560c45e6a24542622ddbbcda96ee/companies/logos/7aa1560c45e6a24542622ddbbcda96ee/thumb/waymo_logo.png?1705403769',
        'https://careers.withwaymo.com/jobs/search',
        "2026-10-08",
    ),
}


def company_logo_for_sources(company: str, source_ids: Iterable[str]) -> str | None:
    """Match explicit direct provenance AND the employer; never guess from URLs."""
    sources = set(source_ids)
    normalized = normalize_company_name(company)
    matches = {
        logo.url for source_id, logo in COMPANY_LOGOS.items()
        if source_id in sources and normalize_company_name(logo.company_name) == normalized
    }
    # Historical direct ATS observations have hashed board keys. A known employer
    # name is sufficient only after confirming that direct-source provenance exists.
    if not matches and any(source.startswith('direct_') for source in sources):
        matches = {logo.url for logo in COMPANY_LOGOS.values()
                   if normalize_company_name(logo.company_name) == normalized}
    return next(iter(matches)) if len(matches) == 1 else None
