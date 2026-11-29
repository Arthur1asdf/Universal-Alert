from __future__ import annotations

from job_bot.company_sources.companies.bytedance import ByteDanceSource

from job_bot.company_sources.companies.tiktok import TikTokSource

from job_bot.company_sources.companies.ea import EASource

from job_bot.company_sources.companies.redhat import RedHatSource

from job_bot.company_sources.companies.zoox import ZooxSource

from job_bot.company_sources.companies.wellsfargo import WellsFargoSource

from job_bot.company_sources.companies.vanguard import VanguardSource

from job_bot.company_sources.companies.fidelity import FidelitySource

from job_bot.company_sources.companies.dell import DellSource

from job_bot.company_sources.companies.cloudflare import CloudflareSource

from job_bot.company_sources.companies.airbnb import AirbnbSource

from job_bot.company_sources.companies.epicgames import EpicGamesSource

from job_bot.company_sources.companies.chewy import ChewySource

from job_bot.company_sources.companies.arm import ArmSource

from job_bot.company_sources.companies.qualcomm import QualcommSource

from job_bot.company_sources.companies.intel import IntelSource

from job_bot.company_sources.companies.citi import CitiSource

from job_bot.company_sources.companies.jpmorgan import JPMorganSource

from job_bot.company_sources.companies.mastercard import MastercardSource

from job_bot.company_sources.companies.affirm import AffirmSource

from job_bot.company_sources.companies.chime import ChimeSource

from job_bot.company_sources.companies.adyen import AdyenSource

from job_bot.company_sources.companies.block import BlockSource

from job_bot.company_sources.companies.brex import BrexSource

from job_bot.company_sources.companies.plaid import PlaidSource

from job_bot.company_sources.companies.astrolab import AstrolabSource

from job_bot.company_sources.companies.mercury import MercurySource

from job_bot.company_sources.companies.proctergamble import ProcterGambleSource

from job_bot.company_sources.companies.rivian import RivianSource

from job_bot.company_sources.companies.linkedin import LinkedInSource

from job_bot.company_sources.companies.atlassian import AtlassianSource

from job_bot.company_sources.companies.salesforce import SalesforceSource

from job_bot.company_sources.companies.zipline import ZiplineSource

from job_bot.company_sources.companies.vercel import VercelSource

from job_bot.company_sources.companies.rippling import RipplingSource

from job_bot.company_sources.companies.snowflake import SnowflakeSource

from job_bot.company_sources.companies.ziprecruiter import ZipRecruiterSource

from job_bot.company_sources.companies.akunacapital import AkunaCapitalSource
from job_bot.company_sources.companies.playstation import PlayStationSource
from job_bot.company_sources.companies.humana import HumanaSource

from job_bot.company_sources.companies.reddit import RedditSource
from job_bot.company_sources.companies.discord import DiscordSource
from job_bot.company_sources.companies.baesystems import BAESystemsSource
from job_bot.company_sources.companies.att import ATTSource
from job_bot.company_sources.companies.universalparks import UniversalParksSource
from job_bot.company_sources.companies.nbcuniversal import NBCUniversalSource
from job_bot.company_sources.companies.universalmusic import UniversalMusicSource
from job_bot.company_sources.companies.tmobile import TMobileSource
from job_bot.company_sources.companies.disney import DisneySource
from job_bot.company_sources.companies.verizon import VerizonSource
from job_bot.company_sources.companies.cursor import CursorSource
from job_bot.company_sources.companies.skydio import SkydioSource
from job_bot.company_sources.companies.palantir import PalantirSource
from job_bot.company_sources.companies.coleengineering import ColeEngineeringSource
from job_bot.company_sources.companies.boeing import BoeingSource
from job_bot.company_sources.companies.meta import MetaSource
from job_bot.company_sources.companies.rtx import RTXSource

from job_bot.company_sources.companies.northropgrumman import NorthropGrummanSource
from job_bot.company_sources.companies.walmart import WalmartSource
from job_bot.company_sources.companies.optiver import OptiverSource
from job_bot.company_sources.companies.publix import PublixSource
from job_bot.company_sources.companies.amazon import AmazonSource
from job_bot.company_sources.companies.coinbase import CoinbaseSource

from job_bot.company_sources.companies.axiomspace import AxiomSpaceSource
from job_bot.company_sources.companies.visa import VisaSource
from job_bot.company_sources.companies.cisco import CiscoSource
from job_bot.company_sources.companies.boozallen import BoozAllenSource
from job_bot.company_sources.companies.datadog import DatadogSource
from job_bot.company_sources.companies.stripe import StripeSource
from job_bot.company_sources.base import CompanySource
from job_bot.company_sources.companies.morganstanley import MorganStanleySource
from job_bot.company_sources.companies.anduril import AndurilSource
from job_bot.company_sources.companies.abbott import AbbottSource
from job_bot.company_sources.companies.blueorigin import BlueOriginSource
from job_bot.company_sources.companies.apple import AppleSource
from job_bot.company_sources.companies.amd import AMDSource
from job_bot.company_sources.companies.adobe import AdobeSource
from job_bot.company_sources.companies.capitalone import CapitalOneSource
from job_bot.company_sources.companies.notion import NotionSource
from job_bot.company_sources.companies.epic import EpicSource
from job_bot.company_sources.companies.ebay import EbaySource
from job_bot.company_sources.companies.docusign import DocusignSource
from job_bot.company_sources.companies.deshaw import DEShawSource
from job_bot.company_sources.companies.doordash import DoorDashSource
from job_bot.company_sources.companies.dropbox import DropboxSource
from job_bot.company_sources.companies.google import GoogleSource
from job_bot.company_sources.companies.robinhood import RobinhoodSource
from job_bot.company_sources.companies.hrt import HRTSource
from job_bot.company_sources.companies.ibm import IBMSource
from job_bot.company_sources.companies.janestreet import JaneStreetSource
from job_bot.company_sources.companies.lockheed import LockheedSource
from job_bot.company_sources.companies.leidos import LeidosSource
from job_bot.company_sources.companies.microsoft import MicrosoftSource
from job_bot.company_sources.companies.micron import MicronSource
from job_bot.company_sources.companies.nvidia import NvidiaSource
from job_bot.company_sources.companies.netflix import NetflixSource
from job_bot.company_sources.companies.pinterest import PinterestSource
from job_bot.company_sources.companies.ramp import RampSource
from job_bot.company_sources.companies.riot import RiotSource
from job_bot.company_sources.companies.twilio import TwilioSource
from job_bot.company_sources.companies.uber import UberSource
from job_bot.company_sources.companies.waymo import WaymoSource
from job_bot.company_sources.companies.voloridge import VoloridgeSource
from job_bot.company_sources.companies.spacex import SpaceXSource
from job_bot.company_sources.companies.xai import XAISource
from job_bot.company_sources.companies.f5 import F5Source
from job_bot.company_sources.companies.shopify import ShopifySource
from job_bot.company_sources.companies.spotify import SpotifySource
from job_bot.company_sources.companies.drw import DRWSource
from job_bot.company_sources.companies.whatnot import WhatnotSource
from job_bot.utils.http import AsyncHttpClient


COMPANY_SOURCE_REGISTRY: dict[str, type[CompanySource]] = {
    "bytedance": ByteDanceSource,
    "tiktok": TikTokSource,
    "ea": EASource,
    "redhat": RedHatSource,
    "zoox": ZooxSource,
    "wellsfargo": WellsFargoSource,
    "vanguard": VanguardSource,
    "fidelity": FidelitySource,
    "dell": DellSource,
    "cloudflare": CloudflareSource,
    "airbnb": AirbnbSource,
    "epicgames": EpicGamesSource,
    "chewy": ChewySource,
    "arm": ArmSource,
    "qualcomm": QualcommSource,
    "intel": IntelSource,
    "citi": CitiSource,
    "jpmorgan": JPMorganSource,
    "mastercard": MastercardSource,
    "affirm": AffirmSource,
    "chime": ChimeSource,
    "adyen": AdyenSource,
    "block": BlockSource,
    "brex": BrexSource,
    "plaid": PlaidSource,
    "astrolab": AstrolabSource,
    "mercury": MercurySource,
    "proctergamble": ProcterGambleSource,
    "rivian": RivianSource,
    "linkedin": LinkedInSource,
    "atlassian": AtlassianSource,
    "salesforce": SalesforceSource,
    "zipline": ZiplineSource,
    "vercel": VercelSource,
    "whatnot": WhatnotSource,
    "snowflake": SnowflakeSource,
    "ziprecruiter": ZipRecruiterSource,
    "akunacapital": AkunaCapitalSource,
    "playstation": PlayStationSource,
    "spotify": SpotifySource,
    "drw": DRWSource,
    "humana": HumanaSource,
    "reddit": RedditSource,
    "discord": DiscordSource,
    "baesystems": BAESystemsSource,
    "att": ATTSource,
    "universalparks": UniversalParksSource,
    "nbcuniversal": NBCUniversalSource,
    "universalmusic": UniversalMusicSource,
    "tmobile": TMobileSource,
    "disney": DisneySource,
    "verizon": VerizonSource,
    "cursor": CursorSource,
    "datadog": DatadogSource,
    "stripe": StripeSource,
    "skydio": SkydioSource,
    "palantir": PalantirSource,
    "boozallen": BoozAllenSource,
    "coleengineering": ColeEngineeringSource,
    "boeing": BoeingSource,
    "meta": MetaSource,
    "rtx": RTXSource,
    "northropgrumman": NorthropGrummanSource,
    "walmart": WalmartSource,
    "optiver": OptiverSource,
    "publix": PublixSource,
    "amazon": AmazonSource,
    "cisco": CiscoSource,
    "morganstanley": MorganStanleySource,
    "f5": F5Source,
    "shopify": ShopifySource,
    "visa": VisaSource,
    "coinbase": CoinbaseSource,
    "anduril": AndurilSource,
    "axiomspace": AxiomSpaceSource,
    "abbott": AbbottSource,
    "blueorigin": BlueOriginSource,
    "apple": AppleSource,
    "amd": AMDSource,
    "adobe": AdobeSource,
    "capitalone": CapitalOneSource,
    "notion": NotionSource,
    "epic": EpicSource,
    "ebay": EbaySource,
    "docusign": DocusignSource,
    "deshaw": DEShawSource,
    "doordash": DoorDashSource,
    "dropbox": DropboxSource,
    "google": GoogleSource,
    "robinhood": RobinhoodSource,
    "hrt": HRTSource,
    "rippling": RipplingSource,
    "ibm": IBMSource,
    "janestreet": JaneStreetSource,
    "lockheed": LockheedSource,
    "leidos": LeidosSource,
    "microsoft": MicrosoftSource,
    "micron": MicronSource,
    "nvidia": NvidiaSource,
    "netflix": NetflixSource,
    "pinterest": PinterestSource,
    "ramp": RampSource,
    "riot": RiotSource,
    "spacex": SpaceXSource,
    "xai": XAISource,
    "twilio": TwilioSource,
    "uber": UberSource,
    "waymo": WaymoSource,
    "voloridge": VoloridgeSource,
}


def create_company_source(
    source_key: str, http_client: AsyncHttpClient
) -> CompanySource:
    """Construct one registered first-party company source."""

    try:
        source_class = COMPANY_SOURCE_REGISTRY[source_key]
    except KeyError as exc:
        raise ValueError(f"Unknown company source: {source_key}") from exc
    return source_class(http_client)
