"""名古屋港海上交通センターのページ取得。

先方は5分間隔で更新しているので、キャッシュも5分とする。
取得先はいずれも公開情報だが、不要な負荷をかけないよう直列に取得する。
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import httpx

BASE = "https://www6.kaiho.mlit.go.jp/nagoyako"
SCHEDULE_URL = f"{BASE}/schedule/NAGOYAKO/schedule_3.html"
CONTROL_URL = f"{BASE}/control.html"
SUIRO_URL = f"{BASE}/suiro.txt"

USER_AGENT = "harbor-control/0.1 (private schedule assistant)"
CACHE_SECONDS = 300
TIMEOUT = 30.0


@dataclass
class Page:
    url: str
    text: str
    fetched_at: float
    from_cache: bool = False

    @property
    def age(self) -> float:
        return time.time() - self.fetched_at


_cache: dict[str, Page] = {}


def _decode(raw: bytes) -> str:
    """schedule/control は UTF-8、suiro.txt は CP932。"""
    for enc in ("utf-8", "cp932", "euc-jp"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def get(url: str, *, force: bool = False) -> Page:
    hit = _cache.get(url)
    if hit and not force and hit.age < CACHE_SECONDS:
        return Page(hit.url, hit.text, hit.fetched_at, from_cache=True)

    with httpx.Client(
        timeout=TIMEOUT, follow_redirects=True, headers={"User-Agent": USER_AGENT}
    ) as client:
        resp = client.get(url)
        resp.raise_for_status()
        page = Page(url, _decode(resp.content), time.time())

    _cache[url] = page
    return page


def schedule(**kw) -> Page:
    return get(SCHEDULE_URL, **kw)


def control(**kw) -> Page:
    return get(CONTROL_URL, **kw)


def suiro(**kw) -> Page:
    return get(SUIRO_URL, **kw)


def from_file(path: Path) -> Page:
    """保存済み fixture を Page として読む（オフラインテスト用）。"""
    return Page(str(path), _decode(path.read_bytes()), path.stat().st_mtime)


def save_fixtures(directory: Path) -> dict[str, Path]:
    """現在の3ページを fixture として保存する。"""
    directory.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    for name, fn in (("schedule_3.html", schedule),
                     ("control.html", control),
                     ("suiro.txt", suiro)):
        page = fn(force=True)
        target = directory / name
        target.write_text(page.text, encoding="utf-8")
        out[name] = target
    return out
