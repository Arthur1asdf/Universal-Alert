"""Single-source, disposable Firefox process. No bot environment or stored profile."""
from __future__ import annotations

import asyncio
import json
import os
import select
import sys
from urllib.parse import urlencode, urlsplit

# Only public response evidence crosses the process boundary.
HEADERS = ("content-type", "retry-after", "cf-mitigated", "cf-ray", "server")
MAX_BYTES = 8 * 1024 * 1024


def isolate_stderr():
    # xvfb-run aliases stderr to the reply pipe. Playwright's driver makes its
    # inherited stderr nonblocking, which would also affect our stdout.
    with open(os.devnull, "wb") as sink:
        os.dup2(sink.fileno(), sys.stderr.fileno())


def write_reply(result):
    """Send exactly one complete UTF-8 JSON line, even across short writes."""
    fd = sys.stdout.fileno()
    pending = memoryview((json.dumps(result, ensure_ascii=False) + "\n").encode("utf-8"))
    while pending:
        try:
            sent = os.write(fd, pending)
        except BlockingIOError:
            select.select([], [fd], [])
            continue
        if sent == 0:
            raise BrokenPipeError
        pending = pending[sent:]


# Stay on the public board's origin. Never follow an API redirect or submit a form.
READ_PUBLIC_JSON = """async ({path, data, maxBytes}) => {
    const options = {mode: 'same-origin', redirect: 'error',
                     headers: {'Accept': 'application/json'}};
    if (data !== null) {
        options.method = 'POST';
        options.headers['Content-Type'] = 'application/json';
        options.body = JSON.stringify(data);
    }
    const response = await fetch(path, options);
    const headers = Object.fromEntries(response.headers.entries());
    const blocked = headers['cf-mitigated'] === 'challenge' || response.status === 429;
    const body = blocked ? '' : await response.text();
    if (body.length > maxBytes) throw new Error('oversize');
    return {status: response.status, headers, body};
}"""


def public_response(status, headers, body):
    if headers.get("cf-mitigated", "").strip().lower() == "challenge" or status == 429:
        body = ""
    if len(body.encode()) > MAX_BYTES:
        raise ValueError("oversize response")
    safe = {k: headers[k] for k in HEADERS if k in headers}
    return {"status": status, "headers": safe, "body": body}


async def read_page(response):
    headers = response.headers
    if headers.get("cf-mitigated", "").strip().lower() == "challenge" or response.status == 429:
        return public_response(response.status, headers, "")
    return public_response(response.status, headers, await response.text())


async def open_board(page, url, data):
    """Use the site's own initial listing response, including any refusal."""
    parsed = urlsplit(url)
    board = parsed.path.split("/")[4]
    params = dict(data["appliedFacets"])
    if data["searchText"]:
        params["q"] = data["searchText"]
    query = ("?" + urlencode(params, doseq=True)) if params else ""
    target = f"https://{parsed.hostname}/{board}{query}"
    first = asyncio.get_running_loop().create_future()

    def observe(response):
        if response.url == url and response.request.method == "POST" and not first.done():
            first.set_result(response)

    page.on("response", observe)
    try:
        doc = await page.goto(target, wait_until="domcontentloaded")
        if doc is None or not page.url.startswith(f"https://{parsed.netloc}/"):
            raise ValueError("unexpected board origin")
        if doc.status != 200 or doc.headers.get("cf-mitigated", "").strip().lower() == "challenge":
            return await read_page(doc)
        response = await first
        result = await read_page(response)
        if result["status"] == 200 and "cf-mitigated" not in result["headers"]:
            actual = response.request.post_data_json
            if not all(actual.get(key) == value for key, value in data.items()):
                raise ValueError("board query mismatch")
        return result
    finally:
        page.remove_listener("response", observe)


async def main():
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.firefox.launch(headless=False)
        try:
            page = await browser.new_page()
            first = True
            while line := await asyncio.to_thread(sys.stdin.buffer.readline):
                req = json.loads(line)
                url, data = req["url"], req["data"]
                parsed = urlsplit(url)
                if first:
                    result = await open_board(page, url, data)
                    first = False
                else:
                    if not page.url.startswith(f"https://{parsed.netloc}/"):
                        raise ValueError("unexpected origin")
                    result = public_response(**await page.evaluate(
                        READ_PUBLIC_JSON, {"path": parsed.path, "data": data, "maxBytes": MAX_BYTES},
                    ))
                write_reply(result)
                if (result["headers"].get("cf-mitigated", "").strip().lower() == "challenge"
                        or result["status"] == 429):
                    return
        finally:
            await browser.close()


if __name__ == "__main__":
    isolate_stderr()
    try:
        asyncio.run(main())
    except BrokenPipeError:
        pass  # The host stopped reading. Never append a second frame.
    except Exception as exc:
        write_reply({"error": type(exc).__name__})
