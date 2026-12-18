import httpx
import os
import re
import html
from urllib.parse import quote

COVERR_KEY = os.getenv("COVERR_API_KEY")
UNSPLASH_KEY = os.getenv("UNSPLASH_ACCESS_KEY")
GIPHY_KEY = os.getenv("GIPHY_API_KEY")

REQUEST_TIMEOUT = 30
WIKIMEDIA_UA = "MyDailyPhotosBot/4.0 (contact: viveksaini121008@gmail.com)"

STOPWORDS = {
    "close", "close-up", "wide", "shot", "aerial", "handheld", "slow", "motion",
    "night", "dark", "day", "dusk", "dawn", "the", "a", "an", "of", "in", "on",
    "at", "with", "and", "or", "for", "to", "from", "by", "up", "down", "over"
}

BLOCKED_WORDS = {
    "speaker", "audio", "sound", "microphone", "loudspeaker", "pronunciation",
    "map", "diagram", "logo", "icon", "screenshot", "chart",
    "graph", "poster", "banner", "schematic", "drawing",
    "coin", "stamp", "seal", "signature", "sign", "ogg", "mp3", "wav"
}

ALIASES = {
    "virat kolhi": "Virat Kohli", "virat kohli": "Virat Kohli",
    "ms dhoni": "MS Dhoni", "m s dhoni": "MS Dhoni", "m.s. dhoni": "MS Dhoni",
    "mahendra singh dhoni": "MS Dhoni", "mahendra dhoni": "MS Dhoni",
    "mahi": "MS Dhoni", "dhoni": "MS Dhoni",
    "kapil dev": "Kapil Dev", "kapildev": "Kapil Dev",
    "kapil sharma": "Kapil Sharma",
    "rohit sharma": "Rohit Sharma",
    "sachin tendulkar": "Sachin Tendulkar", "sachin tendukar": "Sachin Tendulkar",
    "hardik pandya": "Hardik Pandya",
    "jasprit bumrah": "Jasprit Bumrah",
    "salman khan": "Salman Khan",
    "shah rukh khan": "Shah Rukh Khan", "shahrukh khan": "Shah Rukh Khan",
    "akshay kumar": "Akshay Kumar",
    "amitabh bachchan": "Amitabh Bachchan",
    "allu arjun": "Allu Arjun",
    "prabhas": "Prabhas", "mahesh babu": "Mahesh Babu",
    "deepika padukone": "Deepika Padukone",
    "alia bhatt": "Alia Bhatt", "katrina kaif": "Katrina Kaif",
    "hrithik roshan": "Hrithik Roshan",
    "cristiano ronaldo": "Cristiano Ronaldo",
    "lionel messi": "Lionel Messi", "messi": "Lionel Messi",
    "neymar": "Neymar",
}

PERSON_VARIANTS = {
    "MS Dhoni": ["MS Dhoni", "M.S. Dhoni", "Mahendra Singh Dhoni"],
    "Virat Kohli": ["Virat Kohli"],
    "Rohit Sharma": ["Rohit Sharma"],
    "Sachin Tendulkar": ["Sachin Tendulkar"],
    "Kapil Dev": ["Kapil Dev"],
    "Kapil Sharma": ["Kapil Sharma"],
    "Salman Khan": ["Salman Khan"],
    "Shah Rukh Khan": ["Shah Rukh Khan", "Shahrukh Khan"],
    "Cristiano Ronaldo": ["Cristiano Ronaldo"],
    "Lionel Messi": ["Lionel Messi"],
    "Neymar": ["Neymar"],
}

PERSON_CATEGORIES = {
    "MS Dhoni": "Category:MS Dhoni",
    "Virat Kohli": "Category:Virat Kohli",
    "Rohit Sharma": "Category:Rohit Sharma",
    "Sachin Tendulkar": "Category:Sachin Tendulkar",
    "Kapil Dev": "Category:Kapil Dev",
    "Salman Khan": "Category:Salman Khan",
    "Shah Rukh Khan": "Category:Shah Rukh Khan",
    "Cristiano Ronaldo": "Category:Cristiano Ronaldo",
    "Lionel Messi": "Category:Lionel Messi",
    "Neymar": "Category:Neymar",
}

IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")


def normalize(value):
    value = html.unescape(str(value or ""))
    value = re.sub(r"<[^>]*>", " ", value)
    value = value.lower()
    value = re.sub(r"[^a-z0-9\s]", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def clean_metadata(value):
    value = html.unescape(str(value or ""))
    value = re.sub(r"<[^>]*>", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def is_valid_image_url(url):
    """Sirf real image files accept karo (audio/video/pdf reject)."""
    if not url:
        return False
    u = url.lower().split("?")[0]
    if not u.endswith(IMAGE_EXTS):
        return False
    if any(x in u for x in (".ogg", ".mp3", ".wav", ".webm", ".mp4", ".pdf", ".svg")):
        return False
    return True


def correct_query(query):
    key = normalize(query)
    if key in ALIASES:
        return ALIASES[key]
    for alias_key, canonical in ALIASES.items():
        if alias_key in key:
            return canonical
    return query.strip()


def is_person(query):
    key = normalize(query)
    if key in {normalize(n) for n in ALIASES.values()}:
        return True
    for alias_key in ALIASES:
        if alias_key in key:
            return True
    return False


def person_names(query):
    return PERSON_VARIANTS.get(query, [query])


def has_blocked_words(text):
    words = set(normalize(text).split())
    return bool(words.intersection(BLOCKED_WORDS))


def person_matches(query, title, tags):
    metadata = normalize(str(title) + " " + str(tags))
    if has_blocked_words(metadata):
        return False
    metadata_words = set(metadata.split())
    for name in person_names(query):
        target = normalize(name)
        if not target:
            continue
        if target in metadata:
            return True
        words = target.split()
        if len(words) > 1 and all(w in metadata_words for w in words):
            return True
    return False


def search_variations(query):
    if is_person(query):
        return list(dict.fromkeys(person_names(query)))
    return [query, query + " photos", query + " photography"]


def relevant(query, title, tags):
    metadata = normalize(str(title) + " " + str(tags))
    if has_blocked_words(metadata):
        return False
    if is_person(query):
        return person_matches(query, title, tags)
    target = normalize(query)
    if not target:
        return False
    words = set(metadata.split())
    return target in metadata or any(w in words for w in target.split() if len(w) > 2)


async def _wikimedia_category_images(client, category, output_path, exclude_urls):
    """Category se sirf valid image files lao."""
    try:
        r = await client.get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query", "format": "json",
                "generator": "categorymembers",
                "gcmtitle": category,
                "gcmtype": "file",
                "gcmlimit": 50,
                "prop": "imageinfo",
                "iiprop": "url|mime|extmetadata",
                "iiurlwidth": 1600,
            },
            timeout=REQUEST_TIMEOUT
        )
        if r.status_code != 200:
            print(f"Wikimedia category HTTP {r.status_code} for '{category}'")
            return None
        pages = r.json().get("query", {}).get("pages", {})
        for page in pages.values():
            title = page.get("title", "")
            info_list = page.get("imageinfo", [])
            if not info_list:
                continue
            info = info_list[0]
            mime = (info.get("mime") or "").lower()
            # Sirf image mime accept karo
            if mime and not mime.startswith("image/"):
                continue
            if mime == "image/svg+xml":
                continue
            image_url = info.get("thumburl") or info.get("url")
            if not is_valid_image_url(image_url) or image_url in exclude_urls:
                continue
            if has_blocked_words(title) or has_blocked_words(image_url):
                continue
            try:
                await _download(client, image_url, output_path)
                return {"path": output_path, "source": f"wikimedia-category:{category}", "url": image_url}
            except Exception:
                continue
    except Exception as e:
        print(f"Wikimedia category failed '{category}': {e}")
    return None


async def _wikimedia_images(client, query, output_path, exclude_urls):
    query = correct_query(query)

    # Step 1: Person ke liye category search (sabse accurate)
    if is_person(query):
        category = PERSON_CATEGORIES.get(query)
        if category:
            res = await _wikimedia_category_images(client, category, output_path, exclude_urls)
            if res:
                return res

    # Step 2: Search with bitmap filter (audio/video/PDF excluded)
    for term in search_variations(query):
        try:
            r = await client.get(
                "https://commons.wikimedia.org/w/api.php",
                params={
                    "action": "query", "format": "json",
                    "list": "search", "srnamespace": 6,
                    "srsearch": f"filetype:bitmap {term}",
                    "srlimit": 40,
                },
                timeout=REQUEST_TIMEOUT
            )
            if r.status_code != 200:
                print(f"Wikimedia HTTP {r.status_code} for '{term}'")
                continue
            titles = [item["title"] for item in r.json().get("query", {}).get("search", []) if item.get("title")]
            for start in range(0, len(titles), 10):
                batch = titles[start:start+10]
                image_response = await client.get(
                    "https://commons.wikimedia.org/w/api.php",
                    params={
                        "action": "query", "format": "json",
                        "prop": "imageinfo", "iiprop": "url|mime|extmetadata",
                        "iiurlwidth": 1600, "titles": "|".join(batch),
                    },
                    timeout=REQUEST_TIMEOUT
                )
                if image_response.status_code != 200:
                    continue
                pages = image_response.json().get("query", {}).get("pages", {})
                for page in pages.values():
                    title = page.get("title", "")
                    info_list = page.get("imageinfo", [])
                    if not info_list:
                        continue
                    info = info_list[0]
                    mime = (info.get("mime") or "").lower()
                    if mime and not mime.startswith("image/"):
                        continue
                    if mime == "image/svg+xml":
                        continue
                    metadata = info.get("extmetadata", {})
                    description = clean_metadata(metadata.get("ImageDescription", {}).get("value", ""))
                    artist = clean_metadata(metadata.get("Artist", {}).get("value", ""))
                    full_meta = f"{title} {description} {artist}"
                    if has_blocked_words(full_meta):
                        continue
                    if not relevant(query, full_meta, ""):
                        continue
                    image_url = info.get("thumburl") or info.get("url")
                    if not is_valid_image_url(image_url) or image_url in exclude_urls:
                        continue
                    try:
                        await _download(client, image_url, output_path)
                        return {"path": output_path, "source": f"wikimedia:{term}", "url": image_url}
                    except Exception:
                        continue
        except Exception as e:
            print(f"Wikimedia image failed '{term}': {e}")
    return None


async def fetch_image(query, output_path, exclude_urls=None, documentary=False):
    exclude_urls = exclude_urls or set()
    query = correct_query(query)
    async with httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT,
        headers={"User-Agent": WIKIMEDIA_UA}
    ) as client:
        if documentary or is_person(query):
            res = await _wikimedia_images(client, query, output_path, exclude_urls)
            if res:
                return res
            # Openverse fallback
            try:
                r = await client.get(
                    "https://api.openverse.org/v1/images/",
                    params={"q": query, "page_size": 20, "filter_dead": "true"}
                )
                if r.status_code == 200:
                    for item in r.json().get("results", []):
                        url = item.get("url")
                        if not is_valid_image_url(url) or url in exclude_urls:
                            continue
                        title = item.get("title", "")
                        tags = " ".join([t.get("name", "") for t in (item.get("tags") or []) if isinstance(t, dict)])
                        if is_person(query) and not person_matches(query, title, tags):
                            continue
                        if has_blocked_words(f"{title} {tags} {url}"):
                            continue
                        try:
                            await _download(client, url, output_path)
                            return {"path": output_path, "source": f"openverse:{query}", "url": url}
                        except Exception:
                            continue
            except Exception as e:
                print(f"Openverse failed: {e}")
        else:
            for term in search_variations(query):
                try:
                    r = await client.get(
                        "https://api.unsplash.com/search/photos",
                        params={"query": term, "per_page": 20, "content_filter": "high"},
                        headers={"Authorization": f"Client-ID {UNSPLASH_KEY}", "Accept-Version": "v1"}
                    )
                    if r.status_code == 200:
                        for item in r.json().get("results", []):
                            url = item.get("urls", {}).get("regular")
                            if not is_valid_image_url(url) or url in exclude_urls:
                                continue
                            alt = item.get("alt_description") or ""
                            desc = item.get("description") or ""
                            if not relevant(query, alt, desc):
                                continue
                            try:
                                await _download(client, url, output_path)
                                return {"path": output_path, "source": f"unsplash:{term}", "url": url}
                            except Exception:
                                continue
                    elif r.status_code == 401:
                        print("Unsplash key invalid (401).")
                        break
                except Exception as e:
                    print(f"Unsplash failed: {e}")

            try:
                r = await client.get(
                    "https://api.openverse.org/v1/images/",
                    params={"q": query, "page_size": 20, "filter_dead": "true"}
                )
                if r.status_code == 200:
                    for item in r.json().get("results", []):
                        url = item.get("url")
                        if not is_valid_image_url(url) or url in exclude_urls:
                            continue
                        title = item.get("title", "")
                        tags = " ".join([t.get("name", "") for t in (item.get("tags") or []) if isinstance(t, dict)])
                        if not relevant(query, title, tags):
                            continue
                        try:
                            await _download(client, url, output_path)
                            return {"path": output_path, "source": "openverse", "url": url}
                        except Exception:
                            continue
            except Exception as e:
                print(f"Openverse failed: {e}")

            res = await _wikimedia_images(client, query, output_path, exclude_urls)
            if res:
                return res

        try:
            r = await client.get("https://picsum.photos/1920/1080", follow_redirects=True)
            if r.status_code == 200:
                with open(output_path, "wb") as f:
                    f.write(r.content)
                return {"path": output_path, "source": "picsum", "url": "picsum"}
        except Exception as e:
            print(f"Picsum failed: {e}")
    return None


async def fetch_video(query, fallback_query, output_path, exclude_urls=None, documentary=False):
    exclude_urls = exclude_urls or set()
    query = correct_query(query)
    async with httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT,
        headers={"User-Agent": WIKIMEDIA_UA}
    ) as client:
        if documentary or is_person(query):
            for term in search_variations(query):
                try:
                    r = await client.get(
                        "https://commons.wikimedia.org/w/api.php",
                        params={
                            "action": "query", "generator": "search",
                            "gsrsearch": f"filetype:video {term}",
                            "gsrnamespace": 6, "gsrlimit": 10,
                            "prop": "imageinfo", "iiprop": "url", "format": "json"
                        },
                        timeout=REQUEST_TIMEOUT
                    )
                    if r.status_code == 200:
                        for page in r.json().get("query", {}).get("pages", {}).values():
                            imageinfo = page.get("imageinfo", [])
                            if imageinfo and imageinfo[0].get("url"):
                                url = imageinfo[0]["url"]
                                if url.endswith((".mp4", ".webm")) and url not in exclude_urls:
                                    try:
                                        await _download(client, url, output_path)
                                        return {"type": "video", "path": output_path, "source": f"wikimedia:{term}", "url": url}
                                    except Exception:
                                        continue
                except Exception as e:
                    print(f"Wikimedia video failed '{term}': {e}")
        for q in [query, fallback_query]:
            if not q: continue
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
        for q in [query, fallback_query]:
            if not q: continue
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
        img_path = output_path.replace(".mp4", ".jpg")
        result = await fetch_image(query, img_path, exclude_urls, documentary=documentary)
        if result:
            return {"type": "image", "path": img_path, "source": result["source"], "url": result.get("url", "")}
    return None


async def fetch_gif(query, output_path, exclude_urls=None):
    exclude_urls = exclude_urls or set()
    async with httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT,
        headers={"User-Agent": WIKIMEDIA_UA}
    ) as client:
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


async def _download(client, url, output_path):
    r = await client.get(
        url,
        follow_redirects=True,
        headers={"User-Agent": WIKIMEDIA_UA}
    )
    r.raise_for_status()
    with open(output_path, "wb") as f:
        f.write(r.content)