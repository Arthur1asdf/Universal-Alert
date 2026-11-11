"""Inventory exhaustion must render actionable operator diagnostics."""
import time
from types import SimpleNamespace

import pytest

from job_bot.company_sources.discovery_limits import incomplete_inventory
from test_stripe_company_source import operator_output


@pytest.mark.asyncio
async def test_inventory_limit_has_measured_context_and_no_partial_success(config_factory):
    source = SimpleNamespace(source_id='company_api_limit_test', api_url='https://jobs.example/jobs', max_pages=2)
    error = incomplete_inventory(ValueError, source, rows=40, pages=2, started=time.monotonic()-1)
    output = await operator_output(config_factory(), error)
    for token in ('company_api_limit_test', 'rows=40', 'pages=2', 'page_limit=2',
                  'elapsed_seconds=', 'unavailable', 'no partial snapshot', 'next scheduled poll'):
        assert token in output['attachment']
