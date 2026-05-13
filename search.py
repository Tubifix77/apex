"""
search.py — lightweight web search for APEX tasks.
Uses DuckDuckGo HTML endpoint — no API key, no signup, free forever.

Usage:
    from search import web_search
    results = await web_search("python vs go REST API", n=5)
    # returns list of {title, url, snippet}
"""
import asyncio
import aiohttp
import re
import html as html_lib
from typing import List, Dict

DDG_URL = "https://html.duckduckgo.com/html/"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
TIMEOUT = aiohttp.ClientTimeout(total=15)


def _parse_results(html: str, n: int) -> List[Dict]:
    """Extract search results from DuckDuckGo HTML response."""
    results = []

    # Each result is in a <div class="result"> block
    # Title: <a class="result__a" href="...">title</a>
    # URL:   <a class="result__url">url</a>
    # Snippet: <a class="result__snippet">...</a>

    # Find all result blocks
    blocks = re.findall(
        r'class="result__a"[^>]*href="([^"]*)"[^>]*>(.*?)</a>.*?'
        r'class="result__url[^"]*"[^>]*>(.*?)</a>.*?'
        r'class="result__snippet[^"]*"[^>]*>(.*?)</a>',
        html, re.DOTALL
    )

    for href, title, url, snippet in blocks[:n]:
        # Clean HTML entities and tags
        title = html_lib.unescape(re.sub(r'<[^>]+>', '', title)).strip()
        url = html_lib.unescape(re.sub(r'<[^>]+>', '', url)).strip()
        snippet = html_lib.unescape(re.sub(r'<[^>]+>', '', snippet)).strip()

        if title and snippet:
            results.append({
                "title": title,
                "url": url,
                "snippet": snippet,
            })

    return results


async def web_search(query: str, n: int = 5) -> List[Dict]:
    """
    Search DuckDuckGo and return top n results.
    Returns list of {title, url, snippet} dicts.
    Returns empty list on failure — never raises.
    """
    try:
        async with aiohttp.ClientSession(
            headers=HEADERS, timeout=TIMEOUT
        ) as session:
            async with session.post(
                DDG_URL,
                data={"q": query, "b": "", "kl": "en-us"},
            ) as resp:
                if resp.status != 200:
                    print(f"[search] DDG returned {resp.status}")
                    return []
                html = await resp.text()

        results = _parse_results(html, n)
        print(f"[search] '{query[:50]}' -> {len(results)} results")
        return results

    except asyncio.TimeoutError:
        print(f"[search] timed out for: {query[:50]}")
        return []
    except Exception as e:
        print(f"[search] error: {e}")
        return []


def format_for_prompt(results: List[Dict]) -> str:
    """Format search results as a compact string to inject into a task prompt."""
    if not results:
        return ""
    lines = ["Web search results:\n"]
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r['title']}")
        lines.append(f"   {r['url']}")
        lines.append(f"   {r['snippet']}\n")
    return "\n".join(lines)


async def _test():
    results = await web_search("python vs go REST API performance 2025", n=5)
    print(f"\nFound {len(results)} results:\n")
    for r in results:
        print(f"  {r['title']}")
        print(f"  {r['url']}")
        print(f"  {r['snippet'][:100]}")
        print()
    print("--- formatted for prompt ---")
    print(format_for_prompt(results[:3]))

if __name__ == "__main__":
    asyncio.run(_test())
