"""Read-only verification of public direct-source logos; no DB, secrets or Discord."""
from __future__ import annotations

import argparse
import asyncio

from job_bot.company_sources.logos import COMPANY_LOGOS, CompanyLogo
from job_bot.utils.http import AsyncHttpClient

MAX_BYTES = 2 * 1024 * 1024


def image_format(body: bytes) -> str | None:
    if body.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if body.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if body.startswith((b'GIF87a', b'GIF89a')):
        return 'image/gif'
    if body.startswith(b'RIFF') and body[8:12] == b'WEBP':
        return 'image/webp'
    return None


async def check_logo(client: AsyncHttpClient, source_id: str, logo: CompanyLogo) -> tuple[bool, str]:
    expected = 'HTTP 200 with matching PNG/JPEG/GIF/WebP MIME and signature, at most 2 MiB'
    context = f'{source_id} GET {logo.url}'
    try:
        response = await client.request('GET', logo.url, expected_status=tuple(range(100, 600)))
        async with response:
            body = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                body.extend(chunk)
                if len(body) > MAX_BYTES:
                    break
            mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
            safe_mime = mime if mime in {'image/png', 'image/jpeg', 'image/gif', 'image/webp', 'text/html'} else 'other/missing'
            detected = image_format(bytes(body))
            ok = response.status == 200 and len(body) <= MAX_BYTES and detected is not None and detected == mime
            observed = f'HTTP {response.status}, MIME={safe_mime}, signature={detected}, bytes={len(body)}'
    except Exception as exc:
        ok = False
        observed = f'transport/read failure={type(exc).__name__}; HTTP/body evidence unavailable'
    message = f'{"PASS" if ok else "FAIL"} {context}: {observed}'
    if not ok:
        message += f'; expected {expected}; no files, database or messages changed; cause unknown; no retry; inspect the evidence page and replace/reverify the asset.'
    return ok, message


async def run(source: str | None) -> bool:
    selected = {key: value for key, value in COMPANY_LOGOS.items()
                if source is None or key == 'company_api_' + source}
    semaphore = asyncio.Semaphore(4)
    async with AsyncHttpClient(timeout_seconds=25, retries=0, user_agent='CS-Job-Poster logo verification/1.0') as client:
        async def check(key, logo):
            async with semaphore:
                return await check_logo(client, key, logo)
        results = await asyncio.gather(*(check(key, logo) for key, logo in selected.items()))
    for _, message in results:
        print(message)
    print(f'{sum(ok for ok, _ in results)}/{len(results)} logos passed; visual identity must be checked separately.')
    return all(ok for ok, _ in results)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', choices=sorted(key.removeprefix('company_api_') for key in COMPANY_LOGOS))
    args = parser.parse_args()
    raise SystemExit(0 if asyncio.run(run(args.source)) else 1)


if __name__ == '__main__':
    main()
