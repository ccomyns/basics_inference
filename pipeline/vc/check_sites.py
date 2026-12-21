"""Visit each portfolio company's homepage once and record what is there now.

Resumable: hosts already in the output are skipped. Only public IP addresses are contacted, pages are capped
at 200 KB and never executed, and only a title plus any status sentences are kept.
"""
import asyncio
import html
import ipaddress
import json
import re
import socket
import ssl
import sys
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
import certifi
from aiohttp.abc import AbstractResolver
from aiohttp.resolver import ThreadedResolver

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "data/raw/vc/sites.jsonl"
CONCURRENCY = 200
STATUS = re.compile(
    r"[^.!?|]{0,120}\b(?:(?:has been|was|been|is) acquired by|is now (?:part of|a part of|owned by)|(?:has|have) joined|joins|joining forces"
    r"|(?:has|have|is|are|we're|we are) (?:shut|shutting|winding|wound|closed|closing|ceas\w+|sunset\w*|discontinu\w+)|no longer (?:in business|operating|available|in operation)"
    r"|ceased operations|out of business|thank you for (?:being|your support)|(?:nasdaq|nyse)\s*:)\b[^.!?|]{0,160}", re.I)
PARKED = re.compile(
    r"domain (?:is|may be|name is)?\s*(?:for sale|available for purchase)|buy this domain|this domain is (?:parked|for sale)|hugedomains|sedoparking|parkingcrew|dan\.com"
    r"|afternic|bodis|godaddy.{0,40}parked|parked free|domain has expired|expired domain|website is for sale|account (?:has been )?suspended|window\.park\b|/lander\b", re.I)


class PublicResolver(AbstractResolver):
    """Refuse hosts that resolve to private or local addresses, including after a redirect."""

    def __init__(self):
        self.inner = ThreadedResolver()

    async def resolve(self, host, port=0, family=socket.AF_INET):
        found = await self.inner.resolve(host, port, family)
        ok = [a for a in found if ipaddress.ip_address(a["host"]).is_global]
        if not ok:
            raise OSError("no public address")
        return ok

    async def close(self):
        await self.inner.close()


def host(url):
    try:
        h = urlparse(url if "//" in url else "//" + url).hostname or ""
    except ValueError:
        return None
    h = h.lower().strip(".")
    if not re.fullmatch(r"[^\s/@]+\.[^\s/@.\d][^\s/@.]*", h):  # also rejects bare IP addresses
        return None
    return h


async def visit(session, h):
    row = {"host": h}
    loop = asyncio.get_running_loop()
    try:
        await asyncio.wait_for(loop.getaddrinfo(h, 443, family=socket.AF_INET), 15)
    except asyncio.TimeoutError:
        return {**row, "error": "dns_timeout"}
    except (socket.gaierror, UnicodeError) as e:
        return {**row, "error": "dns_not_found" if getattr(e, "errno", None) == socket.EAI_NONAME else "dns_error"}
    for scheme in ("https", "http"):
        try:
            async with session.get(f"{scheme}://{h}/", max_redirects=8) as r:
                body = (await r.content.read(200_000)).decode(r.charset or "utf-8", "replace")
                row.update(http=r.status, final=r.url.host)
                title = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
                row["title"] = re.sub(r"\s+", " ", html.unescape(title[1])).strip()[:200] if title else None
                text = re.sub(r"(?is)<(script|style|noscript|svg).*?</\1>", " ", body)
                text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " | ", text)))
                row["text_length"] = len(re.sub(r"[\s|]+", " ", text))
                row["parked"] = bool(PARKED.search(body if len(body) < 20_000 else text[:3000]))
                row["signals"] = [re.sub(r"[\s|]+", " ", m[0]).strip()[:300] for m in list(STATUS.finditer(text[:40_000]))[:5]]
                return row
        except (aiohttp.ClientError, OSError, ValueError, LookupError) as e:
            row["error"] = type(e).__name__
        except asyncio.TimeoutError:
            row["error"] = "timeout"
    return row


async def main(hosts):
    queue = iter(hosts)
    done = 0
    connector = aiohttp.TCPConnector(limit=CONCURRENCY, resolver=PublicResolver(), ssl=ssl.create_default_context(cafile=certifi.where()), ttl_dns_cache=300)
    async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=15), cookie_jar=aiohttp.DummyCookieJar(),
                                     headers={"User-Agent": "Mozilla/5.0 (compatible; company-list-script/1.0)", "Accept": "text/html"},
                                     max_line_size=16384, max_field_size=32768) as session:
        with open(OUT, "a", encoding="utf-8") as out:
            async def worker():
                nonlocal done
                for h in queue:
                    try:
                        row = await visit(session, h)
                    except Exception as e:  # one broken site must not stop the run
                        row = {"host": h, "error": type(e).__name__}
                    out.write(json.dumps(row, ensure_ascii=False) + "\n")
                    done += 1
                    if done % 2000 == 0:
                        out.flush()
                        print(done, "of", len(hosts), flush=True)
            await asyncio.gather(*(worker() for _ in range(CONCURRENCY)))
    print("finished", done)


if __name__ == "__main__":
    records = json.loads((ROOT / "crunchmini_all_data.json").read_text())["portfolio_records"]
    seen = {json.loads(line)["host"] for line in OUT.read_text().splitlines()} if OUT.exists() else set()
    todo = sorted({h for r in records if r["company_website_url"] and (h := host(r["company_website_url"]))} - seen)
    if sys.argv[1:] == ["--retry"]:  # second attempt for failures, also trying the address with or without www
        latest = {}
        for line in OUT.read_text().splitlines():
            row = json.loads(line)
            latest[row["host"]] = row
        failed = [h for h, row in latest.items() if "http" not in row]
        todo = sorted({v for h in failed for v in (h, h.removeprefix("www.") if h.startswith("www.") else "www." + h)})
    elif len(sys.argv) > 1:
        todo = todo[::max(1, len(todo) // int(sys.argv[1]))]
    print(len(todo), "hosts", flush=True)
    from concurrent.futures import ThreadPoolExecutor
    loop = asyncio.new_event_loop()
    loop.set_default_executor(ThreadPoolExecutor(CONCURRENCY))  # DNS lookups run here
    loop.run_until_complete(main(todo))
