import httpx
import os
import re
from urllib.parse import quote

COVERR_KEY = os.getenv("COVERR_API_KEY")
UNSPLASH_KEY = os.getenv("UNSPLASH_ACCESS_KEY")
GIPHY_KEY = os.getenv("GIPHY_API_KEY")

STOPWORDS = {
    "close", "close-up", "wide", "shot", "aerial", "handheld", "slow", "motion",
    "night", "dark", "day", "dusk", "dawn", "the", "a", "an", "of", "in", "on",
    "at", "with", "and", "or", "for", "to", "from", "by", "up", "down", "over"
}

def extract_key_nouns(query: str):
    words = re.findall(r"[a-zA-Z]+", query.lower())
    nouns = [w for w in words if w not in STOPWORDS and len(w) > 2]
    return nouns if nouns else words[:2]

def build_simple_queries(query: str):
    nouns = extract_key_nouns(query)
    results = []
    if len(nouns) >= 2:
        results.append(f"{nouns[0]} {nouns[1]}")
    if nouns:
        results.append(nouns[0])
    results.append(query)
    seen = set()
    final = []
    for q in results:
        if q and q not in seen:
            seen.add(q)
            final.append(q)
    return final

async def fetch_video(query: str, fallback_query: str, output_path: str, exclude_urls: set = None):
    exclude_urls = exclude_urls or set()
    async with httpx.AsyncClient(timeout=30) as client:
        queries = build_simple_queries(query) + build_simple_queries(fallback_query)
        seen = set()
        queries = [q for q in queries if not (q in seen or seen.add(q))]

        # Tier 1: Coverr
        for q in queries:
            try:
                r = await client.get(
                    "https://api.coverr.co/videos",
                    params={"query": q, "api_key": COVERR_KEY, "page_size": 10, "urls": "true"}
                )
                if r.status_code == 200:
                    for hit in r.json().get("hits", []):
                        mp4_url = hit.get("urls", {}).get("mp4")
                        if mp4_url and mp4_url not in exclude_urls:
                            try:
                                await _download(client, mp4_url, output_path)
                                return {"type": "video", "path": output_path, "source": f"coverr:{q}", "url": mp4_url}
                            except Exception:
                                continue
            except Exception as e:
                print(f"Coverr failed '{q}': {e}")

        # Tier 2: Mixkit
        for q in queries:
            try:
                r = await client.get(
                    f"https://mixkit.co/free-stock-video/{quote(q.replace(' ', '-'))}/",
                    headers={"User-Agent": "Mozilla/5.0"}
                )
                if r.status_code == 200:
                    matches = re.findall(r'https://assets\.mixkit\.co/videos/[^"\']+\.mp4', r.text)
                    for m in matches:
                        if m not in exclude_urls:
                            await _download(client, m, output_path)
                            return {"type": "video", "path": output_path, "source": f"mixkit:{q}", "url": m}
            except Exception as e:
                print(f"Mixkit failed '{q}': {e}")

        # Tier 3: Wikimedia
        for q in queries:
            try:
                r = await client.get(
                    "https://commons.wikimedia.org/w/api.php",
                    params={
                        "action": "query",
                        "generator": "search",
                        "gsrsearch": f"filetype:video {q}",
                        "gsrnamespace": 6,
                        "gsrlimit": 10,
                        "prop": "imageinfo",
                        "iiprop": "url",
                        "format": "json"
                    },
                    headers={"User-Agent": "TelegramVideoBot/1.0"}
                )
                if r.status_code == 200:
                    for page in r.json().get("query", {}).get("pages", {}).values():
                        imageinfo = page.get("imageinfo", [])
                        if imageinfo and imageinfo[0].get("url"):
                            url = imageinfo[0]["url"]
                            if url.endswith((".mp4", ".webm")) and url not in exclude_urls:
                                try:
                                    await _download(client, url, output_path)
                                    return {"type": "video", "path": output_path, "source": f"wikimedia:{q}", "url": url}
                                except Exception:
                                    continue
            except Exception as e:
                print(f"Wikimedia failed '{q}': {e}")

        # Tier 4: Giphy
        for q in queries[:3]:
            gif_result = await fetch_gif(q, output_path, exclude_urls)
            if gif_result:
                return {"type": "video", "path": output_path, "source": f"giphy:{q}", "url": gif_result.get("url", "")}

        # Tier 5: Image fallback
        img_path = output_path.replace(".mp4", ".jpg")
        for q in queries:
            result = await fetch_image(q, img_path, exclude_urls)
            if result:
                return {"type": "image", "path": img_path, "source": f"{result['source']}:{q}", "url": result.get("url", "")}

    return None

async def fetch_image(query: str, output_path: str, exclude_urls: set = None):
    exclude_urls = exclude_urls or set()
    async with httpx.AsyncClient(timeout=30) as client:
        queries = build_simple_queries(query)

        # Tier 1: Unsplash
        for q in queries:
            try:
                r = await client.get(
                    "https://api.unsplash.com/search/photos",
                    params={"query": q, "per_page": 10},
                    headers={"Authorization": f"Client-ID {UNSPLASH_KEY}"}
                )
                if r.status_code == 200:
                    for res in r.json().get("results", []):
                        url = res["urls"]["regular"]
                        if url in exclude_urls:
                            continue
                        try:
                            await _download(client, url, output_path)
                            return {"path": output_path, "source": "unsplash", "url": url}
                        except Exception:
                            continue
                elif r.status_code == 401:
                    print("Unsplash key invalid (401). Skipping Unsplash.")
                    break
            except Exception as e:
                print(f"Unsplash failed: {e}")

        # Tier 2: Openverse
        for q in queries:
            try:
                r = await client.get(
                    "https://api.openverse.org/v1/images/",
                    params={"q": q, "license_type": "commercial,modification", "page_size": 15}
                )
                if r.status_code == 200:
                    for res in r.json().get("results", []):
                        url = res.get("url")
                        if not url or url in exclude_urls:
                            continue
                        try:
                            await _download(client, url, output_path)
                            return {"path": output_path, "source": "openverse", "url": url}
                        except Exception:
                            continue
            except Exception as e:
                print(f"Openverse failed: {e}")

        # Tier 3: Picsum (random, not query based)
        try:
            r = await client.get("https://picsum.photos/1920/1080", follow_redirects=True)
            if r.status_code == 200:
                with open(output_path, "wb") as f:
                    f.write(r.content)
                return {"path": output_path, "source": "picsum", "url": "picsum"}
        except Exception as e:
            print(f"Picsum failed: {e}")

    return None

async def fetch_gif(query: str, output_path: str, exclude_urls: set = None):
    exclude_urls = exclude_urls or set()
    async with httpx.AsyncClient(timeout=30) as client:
        try:
            r = await client.get(
                "https://api.giphy.com/v1/gifs/search",
                params={"api_key": GIPHY_KEY, "q": query, "limit": 10}
            )
            if r.status_code == 200:
                for gif in r.json().get("data", []):
                    mp4_url = gif["images"]["original_mp4"]["mp4"]
                    if mp4_url in exclude_urls:
                        continue
                    await _download(client, mp4_url, output_path)
                    return {"path": output_path, "source": "giphy", "url": mp4_url}
        except Exception as e:
            print(f"Giphy failed: {e}")
    return None

async def _download(client, url: str, output_path: str):
    r = await client.get(url, follow_redirects=True)
    r.raise_for_status()
    with open(output_path, "wb") as f:
        f.write(r.content)