"""Synthetic parser/matcher CPU benchmark; temporary SQLite, no credentials or network."""
import asyncio
import json
import statistics
import tempfile
import time
from pathlib import Path

from job_bot.database import Database
from job_bot.github_feeds import FEEDS, JobObservation, parse_markdown_table
from job_bot.utils.normalization import normalize_job_posting
from job_bot.utils.posting_identity import PostingEvidence

ROWS = 2000


def measure(label, call):
    samples = []
    for _ in range(3):
        start = time.process_time()
        result = call()
        samples.append(time.process_time() - start)
    print(json.dumps({
        'operation': label, 'rows': ROWS,
        'median_cpu_seconds': round(statistics.median(samples), 6),
    }), flush=True)
    return result


async def main():
    definition = next(f for f in FEEDS if f.parser is parse_markdown_table)
    text = (
        '<h1>Jobs</h1><table><tr><th>Company</th><th>Role</th>'
        '<th>Location</th><th>Apply</th><th>Age</th></tr>'
        + ''.join(
            '<tr><td>Example Corp</td><td>Software Engineer Intern</td><td>Austin, TX</td>'
            f'<td><a href="https://example.com/jobs/{i+10000}">Apply</a></td><td>1d</td></tr>'
            for i in range(ROWS)
        ) + '</table>'
    )
    result = measure('parse', lambda: parse_markdown_table(text, definition))
    assert len(result[0]) == ROWS
    with tempfile.TemporaryDirectory() as directory:
        db = Database(str(Path(directory) / 'benchmark.db'))
        await db.initialize()
        try:
            observation = JobObservation(
                source_id='benchmark', source_label='Benchmark', source_url='https://example.com',
                external_id='10000', company='Example Corp', title='Software Engineer Intern',
                locations=['Austin, TX'], application_url='https://example.com/jobs/10000', track='internship',
            )
            await db.ingest_feed_job(
                job=normalize_job_posting(observation.to_job_posting()), source_id='benchmark',
                external_id='10000', source_label='Benchmark', source_url='https://example.com',
                source_ref='', posted_date=None, channel_id=111, suppress_delivery=True,
            )
            template = dict(db._connection.execute('SELECT * FROM canonical_jobs').fetchone())
            template.pop('id')
            columns = ','.join(template)
            sql = f'INSERT INTO canonical_jobs ({columns}) VALUES ({",".join("?" for _ in template)})'
            for i in range(1, ROWS):
                row = dict(template, canonical_url=f'https://example.com/jobs/{i+10000}',
                           dedupe_fingerprint=f'benchmark:{i}', observations='[]')
                db._connection.execute(sql, row.values())
            db._connection.commit()
            evidence = PostingEvidence.build(
                'Example Corp', 'Software Engineer Intern', ['Austin, TX'], 'https://example.com/jobs/10000',
            )
            ids = measure('match_one_against_company', lambda: db._matching_canonical_ids(evidence))
            assert ids == {1}
        finally:
            await db.close()


if __name__ == '__main__':
    asyncio.run(main())
