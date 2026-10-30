from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional


@dataclass
class JobPosting:
    title: str
    company: str
    locations: List[str]
    source_name: str
    track: str
    url: str
    source_job_id: Optional[str] = None
    canonical_url: Optional[str] = None
    summary: str = ""
    posted_date: Optional[str] = None
    internship_season: Optional[str] = None
    season_term: Optional[str] = None
    employment_type: Optional[str] = None
    remote_status: str = "unknown"
    raw_data: Dict[str, Any] = field(default_factory=dict)
    status: str = "active"
    normalized_company: str = ""
    normalized_title: str = ""
    normalized_locations: List[str] = field(default_factory=list)
    canonical_location: str = ""
    provenance_tags: List[str] = field(default_factory=list)

    @property
    def location_display(self) -> str:
        if not self.locations:
            return "Unknown"
        return " | ".join(self.locations)


@dataclass
class CanonicalJob:
    id: Optional[int]
    track: str
    title: str
    company: str
    location: str
    canonical_url: str
    summary: str
    season_term: Optional[str]
    employment_type: Optional[str]
    remote_status: str
    status: str
    normalized_company: str
    normalized_title: str
    normalized_locations: List[str]
    source_names: List[str]
    provenance_tags: List[str]
    first_seen: datetime
    last_seen: datetime


@dataclass
class FeedIngestResult:
    canonical_id: int
    created: bool
    duplicate: bool
    merged_canonical_ids: List[int] = field(default_factory=list)
    delivery_state: Optional[str] = None


@dataclass
class AppConfig:
    discord_token: str
    discord_channel_id: int
    discord_new_grad_channel_id: Optional[int]
    discord_log_channel_id: Optional[int]
    schedule_timezone: str
    database_url: str
    sqlite_db_path: str
    company_blacklist: List[str]
    log_level: str
    enable_new_grad_source: bool
    request_timeout_seconds: int
    request_retries: int
    source_concurrency: int
    publish_delay_seconds: float
    user_agent: str
    company_seed_path: str
    poll_interval_seconds: int = 300
    recent_catchup_hours: int = 48
    digest_interval_seconds: int = 14_400
    digest_hour_local: int = 16
    digest_timezone: str = "America/New_York"
    company_source_poll_interval_seconds: int = 3600
    discord_internship_alert_role_id: Optional[int] = None
    discord_new_grad_alert_role_id: Optional[int] = None
    consolidated_internship_channel_id: Optional[int] = None
    consolidated_new_grad_channel_id: Optional[int] = None
    discord_notification_channel_id: Optional[int] = None
    discord_activity_log_channel_id: Optional[int] = None
    direct_scraper_intern_channel: Optional[int] = None
    direct_scraper_new_grad_channel: Optional[int] = None
    workday_copy_channel_id: Optional[int] = None
    workday_copy_track: str = "internship"
    workday_copy_thread: str = "swe"
    bot_environment: str = "unknown"
    discord_alert_user_id: Optional[int] = None

    def channel_id_for_track(self, track: str) -> Optional[int]:
        if track == "new_grad":
            return self.discord_new_grad_channel_id
        return self.discord_channel_id

    def alert_role_id_for_track(self, track: str) -> Optional[int]:
        if track == "new_grad":
            return self.discord_new_grad_alert_role_id
        return self.discord_internship_alert_role_id

    def consolidated_channel_id_for_track(self, track: str) -> Optional[int]:
        if track == "new_grad":
            return self.consolidated_new_grad_channel_id
        return self.consolidated_internship_channel_id

    def direct_scraper_channel_id_for_track(self, track: str) -> Optional[int]:
        if track == "new_grad":
            return self.direct_scraper_new_grad_channel
        if track == "internship":
            return self.direct_scraper_intern_channel
        return None

    @property
    def database_dsn(self) -> str:
        return self.database_url or self.sqlite_db_path
