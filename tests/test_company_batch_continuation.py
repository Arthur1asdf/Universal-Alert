"""Shared runner commits each batch before continuing a source's initial scan."""
from types import SimpleNamespace

import pytest

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database


@pytest.mark.asyncio
@pytest.mark.parametrize('fail_second', [False, True])
async def test_batch_continuation_commits_before_next_fetch(config_factory, monkeypatch, fail_second):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    observed = []

    class Source:
        source_id = 'company_api_batch_test'
        company_name = 'Batch Test'
        source_url = 'https://example.com/jobs'

        def __init__(self, http):
            self.completed = 0

        def restore_checkpoint(self, value):
            self.completed = int(value or 0)

        async def fetch(self):
            saved = await database.get_company_source_checkpoint(self.source_id)
            assert int(saved or 0) == self.completed
            observed.append(self.completed)
            if fail_second and self.completed == 1:
                raise RuntimeError('controlled batch failure')
            next_value = self.completed + 1
            return CompanySourceResult(self.source_id, [], 1, checkpoint=str(next_value),
                                       continue_after_checkpoint=next_value < 3)

    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, 'batch_test', Source)
    runner = CompanySourceRunner(config=config, database=database, pipeline=SimpleNamespace())
    try:
        if fail_second:
            with pytest.raises(RuntimeError) as caught:
                await runner.run('batch_test', SimpleNamespace())
            assert 'Earlier 1 batch(es)' in caught.value.scrape_failure.describe()
            assert observed == [0, 1]
            assert await database.get_company_source_checkpoint(Source.source_id) == '1'
        else:
            result = await runner.run('batch_test', SimpleNamespace())
            assert result.pages_checked == 3 and observed == [0, 1, 2]
            assert await database.get_company_source_checkpoint(Source.source_id) == '3'
    finally:
        await database.close()
