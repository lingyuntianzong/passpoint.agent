"""Real live web search and webpage content extraction (no mocks/fakes)."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
import re
from typing import Any
from urllib.parse import quote_plus, unquote, urlparse
import xml.etree.ElementTree as ET

import httpx
import lxml.html


BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

WIKI_HEADERS = {
    "User-Agent": "PassPointAgent/2.0 (Academic Study Planning Agent; contact@passpoint.local)",
    "Accept": "application/json",
}


@dataclass
class SearchHit:
    title: str
    url: str
    snippet: str
    engine: str


def _clean_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


async def _search_360(client: httpx.AsyncClient, query: str, limit: int = 6) -> list[SearchHit]:
    hits: list[SearchHit] = []
    try:
        resp = await client.get(
            "https://www.so.com/s",
            params={"q": query},
            headers=BROWSER_HEADERS,
            timeout=10.0,
        )
        if resp.status_code != 200 or not resp.text:
            return hits
        doc = lxml.html.fromstring(resp.text)
        for li in doc.xpath('//li[contains(@class,"res-list")]'):
            anchors = li.xpath(".//h3//a")
            if not anchors:
                continue
            a = anchors[0]
            title = _clean_whitespace(a.text_content())
            url = (a.get("data-mdurl") or a.get("href") or "").strip()
            if not title or not url or url.startswith("javascript:"):
                continue
            if url.startswith("/"):
                url = "https://www.so.com" + url
            desc_parts = li.xpath(
                './/p[contains(@class,"res-desc")]//text() | '
                './/div[contains(@class,"res-rich")]//text() | '
                './/span[contains(@class,"res-desc")]//text()'
            )
            snippet = _clean_whitespace(" ".join(desc_parts))[:280]
            if not snippet:
                snippet = _clean_whitespace(li.text_content().replace(title, "", 1))[:220]
            hits.append(SearchHit(title=title, url=url, snippet=snippet, engine="360搜索"))
            if len(hits) >= limit:
                break
    except Exception:
        pass
    return hits


async def _search_wikipedia(client: httpx.AsyncClient, query: str, lang: str = "zh", limit: int = 3) -> list[SearchHit]:
    hits: list[SearchHit] = []
    try:
        # Use concise core subject keywords if query is long
        resp = await client.get(
            f"https://{lang}.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": query,
                "format": "json",
                "utf8": "1",
                "srlimit": str(limit),
            },
            headers=WIKI_HEADERS,
            timeout=8.0,
        )
        if resp.status_code != 200:
            return hits
        data = resp.json()
        for item in data.get("query", {}).get("search", [])[:limit]:
            title = item.get("title", "").strip()
            raw_snip = re.sub(r"<[^>]+>", "", item.get("snippet", ""))
            snippet = _clean_whitespace(raw_snip)[:280]
            url = f"https://{lang}.wikipedia.org/wiki/{quote_plus(title.replace(' ', '_'))}"
            hits.append(SearchHit(title=f"{title} - 维基百科({lang})", url=url, snippet=snippet, engine=f"Wikipedia-{lang}"))
    except Exception:
        pass
    return hits


async def _search_bing_rss(client: httpx.AsyncClient, query: str, limit: int = 4) -> list[SearchHit]:
    hits: list[SearchHit] = []
    try:
        resp = await client.get(
            "https://www.bing.com/search",
            params={"q": query, "format": "rss", "mkt": "zh-CN", "setlang": "zh-Hans"},
            headers=BROWSER_HEADERS,
            timeout=9.0,
        )
        if resp.status_code != 200 or "<rss" not in resp.text:
            return hits
        root = ET.fromstring(resp.text)
        for item in root.findall(".//item")[:limit]:
            title = _clean_whitespace(item.findtext("title") or "")
            link = (item.findtext("link") or "").strip()
            desc = _clean_whitespace(item.findtext("description") or "")[:260]
            if not title or not link:
                continue
            # Filter out obvious unrelated fallback spam
            if "walmart.com" in link.lower() and "walmart" not in query.lower():
                continue
            hits.append(SearchHit(title=title, url=link, snippet=desc, engine="Bing"))
    except Exception:
        pass
    return hits


async def live_web_search(query: str, *, max_results: int = 8) -> dict[str, Any]:
    """Execute a real live multi-engine web search and return deduplicated hits."""
    clean_query = query.strip()
    if not clean_query:
        return {"query": "", "results": [], "engines_used": [], "error": "搜索词不能为空"}

    # Build a shorter encyclopedia term from the first 1-2 tokens for Wikipedia
    tokens = [t for t in re.split(r"[\s,，、]+", clean_query) if t]
    wiki_term = tokens[0] if tokens else clean_query
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", clean_query))

    async with httpx.AsyncClient(follow_redirects=True, verify=True) as client:
        tasks = [
            _search_360(client, clean_query, limit=max_results),
            _search_wikipedia(client, wiki_term, lang="zh" if has_cjk else "en", limit=3),
            _search_bing_rss(client, clean_query, limit=4),
        ]
        groups = await asyncio.gather(*tasks, return_exceptions=True)

    merged: list[SearchHit] = []
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    engines_used: list[str] = []

    for g in groups:
        if isinstance(g, Exception) or not g:
            continue
        for hit in g:
            norm_url = hit.url.split("#")[0].rstrip("/")
            norm_title = hit.title.lower()
            if norm_url in seen_urls or norm_title in seen_titles:
                continue
            seen_urls.add(norm_url)
            seen_titles.add(norm_title)
            if hit.engine not in engines_used:
                engines_used.append(hit.engine)
            merged.append(hit)
            if len(merged) >= max_results:
                break

    return {
        "query": clean_query,
        "count": len(merged),
        "engines_used": engines_used,
        "results": [asdict(h) for h in merged[:max_results]],
    }


async def _fetch_wikipedia_article(client: httpx.AsyncClient, url: str) -> dict[str, Any] | None:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not host.endswith("wikipedia.org"):
        return None
    lang = host.split(".")[0]
    parts = [p for p in parsed.path.split("/") if p]
    if not parts:
        return None
    title = unquote(parts[-1]).replace("_", " ")
    resp = await client.get(
        f"https://{lang}.wikipedia.org/w/api.php",
        params={
            "action": "query",
            "titles": title,
            "prop": "extracts",
            "explaintext": "1",
            "exchars": "6500",
            "redirects": "1",
            "format": "json",
        },
        headers=WIKI_HEADERS,
        timeout=12.0,
    )
    if resp.status_code != 200:
        return None
    pages = resp.json().get("query", {}).get("pages", {})
    for page in pages.values():
        extract = (page.get("extract") or "").strip()
        if extract:
            return {
                "ok": True,
                "url": url,
                "title": page.get("title") or title,
                "content": extract[:6000],
                "source_type": f"wikipedia_{lang}",
            }
    return None


async def fetch_webpage_content(url: str, *, max_chars: int = 5500) -> dict[str, Any]:
    """Fetch a real webpage and extract clean readable text (honestly reporting blocks/errors)."""
    clean_url = url.strip()
    parsed = urlparse(clean_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return {"ok": False, "url": clean_url, "error": "URL 无效，仅支持 http/https 链接"}

    async with httpx.AsyncClient(follow_redirects=True, verify=True) as client:
        # Special clean path for Wikipedia API
        try:
            wiki = await _fetch_wikipedia_article(client, clean_url)
            if wiki:
                return wiki
        except Exception:
            pass

        try:
            resp = await client.get(clean_url, headers=BROWSER_HEADERS, timeout=12.0)
        except Exception as exc:
            return {"ok": False, "url": clean_url, "error": f"网络访问失败：{type(exc).__name__}"}

        if resp.status_code >= 400:
            return {"ok": False, "url": str(resp.url), "error": f"目标网页返回 HTTP {resp.status_code}，无法直接抓取正文"}

        content_type = (resp.headers.get("content-type") or "").lower()
        if "text/plain" in content_type:
            return {
                "ok": True,
                "url": str(resp.url),
                "title": parsed.hostname,
                "content": resp.text[:max_chars],
                "source_type": "text",
            }
        if "html" not in content_type and "xml" not in content_type:
            return {"ok": False, "url": str(resp.url), "error": f"不支持的内容类型：{content_type}"}

        raw_bytes = resp.content[:800_000]
        html_text = ""
        for enc in (resp.encoding, "utf-8", "gb18030"):
            if not enc:
                continue
            try:
                html_text = raw_bytes.decode(enc, errors="strict")
                break
            except Exception:
                continue
        if not html_text:
            html_text = raw_bytes.decode("utf-8", errors="replace")

        try:
            doc = lxml.html.fromstring(html_text)
        except Exception:
            return {"ok": False, "url": str(resp.url), "error": "网页 HTML 解析失败"}

        title_nodes = doc.xpath("//title/text()")
        title = _clean_whitespace(title_nodes[0]) if title_nodes else parsed.hostname

        # Detect anti-bot/security verification pages honestly (never bypass)
        lower_title = title.lower()
        if any(flag in lower_title for flag in ("安全验证", "captcha", "verify", "access denied", "just a moment")):
            return {
                "ok": False,
                "url": str(resp.url),
                "title": title,
                "error": "该网站启用了访问验证或反爬限制，建议参考其他公开来源或搜索摘要",
            }

        # Strip boilerplate tags
        for bad in doc.xpath("//script | //style | //noscript | //nav | //footer | //header | //aside | //iframe | //svg"):
            parent = bad.getparent()
            if parent is not None:
                parent.remove(bad)

        # Prefer semantic main/article container if substantial
        main_nodes = doc.xpath("//article | //main | //*[@id='content'] | //*[@class='article-content']")
        root_node = main_nodes[0] if main_nodes and len(main_nodes[0].text_content()) > 250 else doc

        blocks: list[str] = []
        seen_lines: set[str] = set()
        for el in root_node.xpath(".//h1 | .//h2 | .//h3 | .//h4 | .//p | .//li"):
            txt = _clean_whitespace(el.text_content())
            if len(txt) < 6 or txt in seen_lines:
                continue
            seen_lines.add(txt)
            tag = el.tag.lower() if isinstance(el.tag, str) else "p"
            if tag in ("h1", "h2", "h3", "h4"):
                blocks.append(f"## {txt}")
            else:
                blocks.append(txt)
            if sum(len(b) for b in blocks) > max_chars + 500:
                break

        extracted = "\n".join(blocks).strip()
        if len(extracted) < 120:
            extracted = _clean_whitespace(root_node.text_content())

        return {
            "ok": True,
            "url": str(resp.url),
            "title": title,
            "content": extracted[:max_chars],
            "source_type": "webpage",
        }
