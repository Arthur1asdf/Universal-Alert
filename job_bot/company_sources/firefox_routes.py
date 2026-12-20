"""Opt specific public job boards into the shared Firefox slot."""
from job_bot.company_sources.companies.visa import BOARDS as VISA_BOARDS
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.company_sources.workday_board import WorkdayBoardSource

FIREFOX_SOURCES = frozenset({
    "axiomspace", "blueorigin", "boozallen", "f5", "intel", "leidos", "redhat",
    "universalmusic", "vanguard", "visa", "walmart",
})


def browser_routes(config, proxy_routes) -> dict[str, tuple[str, ...]]:
    """An explicitly configured source proxy retains its existing transport."""
    routes = {}
    for key, proxy in proxy_routes.items():
        if proxy is not None:
            continue
        if key == "rippling" and config.rippling_firefox_enabled:
            routes[key] = (COMPANY_SOURCE_REGISTRY[key].api_url,)
            continue
        if key not in FIREFOX_SOURCES or not config.workday_firefox_enabled:
            continue
        source = COMPANY_SOURCE_REGISTRY[key]
        if issubclass(source, WorkdayBoardSource):
            routes[key] = (f"https://{source.host}/wday/cxs/{source.tenant}/{source.board}",)
        elif key == "visa":
            routes[key] = tuple(f"{source.api_url}/{board}" for board in VISA_BOARDS)
        else:
            routes[key] = (source.api_url,)
    return routes
