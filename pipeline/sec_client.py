"""Minimal SEC client. Identifies itself with SEC_CONTACT, as SEC's access policy requires.

The contact is read from the environment or .env, sent only to sec.gov hosts, and never logged.
"""
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

ROOT = Path(__file__).resolve().parent.parent
HOSTS = {"www.sec.gov", "data.sec.gov"}
MIN_INTERVAL = 0.14  # about 7 requests/s across all threads; SEC's limit is 10
_last = 0.0
_lock = threading.Lock()


def _contact():
    value = os.environ.get("SEC_CONTACT")
    env = ROOT / ".env"
    if not value and env.exists():
        for line in env.read_text().splitlines():
            key, _, val = line.partition("=")
            if key.strip() == "SEC_CONTACT":
                value = val.strip().strip("\"'")
    if not value:
        raise SystemExit("Set SEC_CONTACT in the environment or .env")
    return value


def get(url, **kwargs):
    global _last
    if urlparse(url).scheme != "https" or urlparse(url).hostname not in HOSTS:
        raise ValueError("SEC client only talks to SEC hosts")
    for attempt in range(4):
        with _lock:
            time.sleep(max(0, MIN_INTERVAL - (time.time() - _last)))
            _last = time.time()
        try:
            r = requests.get(url, headers={"User-Agent": f"company-list-script/1.0 {_contact()}"},
                             timeout=30, allow_redirects=False, **kwargs)
        except (requests.ConnectionError, requests.Timeout):
            if attempt == 3:
                raise
        else:
            if r.status_code not in (429, 500, 502, 503, 504):
                break
        time.sleep(5 * 2 ** attempt)
    if r.status_code != 200:
        raise RuntimeError(f"SEC returned HTTP {r.status_code} for {url}")
    return r


def download(url, dest):
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with get(url, stream=True) as r, open(tmp, "wb") as f:
        for chunk in r.iter_content(1 << 20):
            f.write(chunk)
    size = r.headers.get("Content-Length")
    if size and not r.headers.get("Content-Encoding") and int(size) != tmp.stat().st_size:
        raise RuntimeError(f"Truncated download: {url}")
    tmp.replace(dest)
    return dest
