"""Search study material on the web: Wikipedia, and Stack Overflow for programming.

No AI is involved. Only the words typed by the student leave this computer, and every request goes to one of
the fixed addresses below, so the search cannot be used to reach other machines.
"""
import gzip
import hashlib
import html
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib import error, request
from urllib.parse import quote, urlencode
from django.core.cache import cache

logger = logging.getLogger(__name__)
WIKIPEDIA = "https://{}.wikipedia.org/w/api.php?"
STACK = "https://api.stackexchange.com/2.3/search/advanced?"
PAGES = 6  # asked from each site
SNIPPET = 180
KEEP_SECONDS = 24 * 3600
HOURLY_LIMIT = 60  # new searches per account, so a public demo cannot flood the sites
MAX_BYTES = 2_000_000
MIN_SHARE = 0.3  # share of the searched wording that a page must have in its title or first paragraphs
BUSY = "資料來源暫時忙碌，請過一會兒再搜尋，或改用 Google 搜尋"
OFFLINE = "目前無法連線到網路資料來源，請確認網路，或改用 Google 搜尋"
# Words of a step title that say what to do, not what it is about.
ACTIONS = re.compile(r"^(?:請|先|再)?(?:複習|練習|預習|閱讀|整理|撰寫|完成|學習|了解|理解|研究|查詢|搜尋|比較)(?=.{2})")


class WebError(Exception):
    pass


@dataclass
class Page:
    title: str
    url: str
    site: str
    text: str


def get_json(url):
    """One answer of a site as JSON. Raises WebError."""
    site = url.split("/")[2]
    if cache.get(f"web-wait-{site}"):
        raise WebError(BUSY)
    try:
        with request.urlopen(request.Request(url, headers={"User-Agent": "StudyPlatform/1.0 (student project)", "Accept-Encoding": "gzip"}), timeout=10) as response:
            data = response.read(MAX_BYTES)
            if response.headers.get("Content-Encoding") == "gzip":
                data = gzip.decompress(data)
        return json.loads(data)
    except error.HTTPError as exc:
        logger.warning("Web search refused: %s %s", site, exc.code)
        if exc.code == 429:  # too many questions: leave the site alone for a while
            wait = exc.headers.get("Retry-After", "")
            cache.set(f"web-wait-{site}", 1, min(int(wait), 600) if wait.isdigit() else 30)
        raise WebError(BUSY) from exc
    except (error.URLError, OSError, ValueError, EOFError) as exc:
        logger.warning("Web search request failed: %s", type(exc).__name__)
        raise WebError(OFFLINE) from exc


def shorten(text):
    text = re.sub(r"\{\\(?:display|text)style[^\n]*\}", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= SNIPPET else text[:SNIPPET].rstrip() + "…"


def pairs(text):
    text = re.sub(r"[\W_]+", "", text.casefold())
    return {text[i:i + 2] for i in range(len(text) - 1)}


def terms(question):
    """The parts of a question: 二元樹的走訪 becomes 二元樹 and 走訪. Whole phrases rarely stand in an article."""
    return [part for part in re.split(r"[\s、，,。？?！!；;：:/（）()「」]+|(?<=[\u4e00-\u9fff]{2})(?:的|與|和|及|是什麼)|(?:是什麼|有哪些)$", question) if part and len(part) > 1] or [question]


def wikipedia(language, words):
    """Pages found by these words. Chinese pages are followed by links to the English version of the first ones."""
    options = {"action": "query", "generator": "search", "gsrsearch": " ".join(terms(words)) if language == "zh" else words, "gsrlimit": PAGES, "prop": "extracts|info|langlinks|pageprops", "inprop": "url|varianttitles", "ppprop": "disambiguation", "exintro": 1, "explaintext": 1, "exlimit": 20, "lllang": "en", "llprop": "url", "lllimit": 50, "format": "json", "formatversion": 2}
    if language == "zh":
        options["variant"] = "zh-tw"
    found = get_json(WIKIPEDIA.format(language) + urlencode(options)).get("query", {}).get("pages", [])
    pages, english, wanted, parts = [], [], pairs(words), [part.casefold() for part in terms(words)]
    def name_of(entry):
        return (entry.get("varianttitles") or {}).get("zh-tw") or entry["title"]
    # A page named after one of the terms comes first; otherwise the order of the site is kept.
    for entry in sorted(found, key=lambda entry: (name_of(entry).casefold() not in parts, entry.get("index", 0))):
        if not entry.get("extract") or "disambiguation" in entry.get("pageprops", {}):
            continue
        name = name_of(entry)
        if wanted and len(wanted & pairs(f"{name} {entry['title']} {entry['extract']}")) / len(wanted) < MIN_SHARE:
            continue  # it only mentions the words somewhere far down
        address = f"https://zh.wikipedia.org/zh-tw/{quote(entry['title'].replace(' ', '_'))}" if language == "zh" else entry["canonicalurl"]
        pages.append(Page(name, address, "維基百科" if language == "zh" else "英文維基百科", shorten(entry["extract"])))
        english += [Page(link["title"], link["url"], "英文維基百科", f"「{name}」的英文版條目") for link in entry.get("langlinks", [])[:1]]
    return pages + english[:3]


def encyclopedia(question):
    """Wikipedia pages. When the whole question finds little, pages named after its first term are added."""
    language = "en" if question.isascii() else "zh"
    pages, first = wikipedia(language, question), terms(question)[0]
    if len(pages) < 3 and first != question:
        try:
            more = [page for page in wikipedia(language, first) if first.casefold() in page.title.casefold()]
        except WebError:
            more = []  # the pages already found are still useful
        known = {page.url for page in more}
        pages = more + [page for page in pages if page.url not in known]
    return pages


def stack_overflow(words):
    found = get_json(STACK + urlencode({"site": "stackoverflow", "filter": "withbody", "order": "desc", "sort": "relevance", "accepted": "True", "pagesize": PAGES, "q": words}))
    if found.get("backoff"):
        cache.set("web-wait-api.stackexchange.com", 1, found["backoff"])  # the site asks for a pause
    return [Page(html.unescape(entry["title"]), entry["link"], "Stack Overflow", shorten(html.unescape(re.sub(r"<[^>]+>", " ", entry["body"])))) for entry in found["items"]]


def topic(title):
    """The subject of a step title: 複習二元樹的走訪 becomes 二元樹的走訪."""
    return ACTIONS.sub("", title.strip()).strip()


def allowed(user):
    key = f"web-search-{user.pk}"
    cache.add(key, 0, 3600)
    try:
        return cache.incr(key) <= HOURLY_LIMIT
    except ValueError:  # it ended between the two lines
        return True


def search_web(user, question):
    """(pages, names of the sites that could not be reached). Raises WebError when none could."""
    key = "web-" + hashlib.sha256(question.casefold().encode()).hexdigest()
    result = cache.get(key)
    if result:
        return result
    if not allowed(user):
        raise WebError("這個帳號一小時內搜尋太多次，請稍後再試，或改用 Google 搜尋")
    latin = " ".join(re.findall(r"[A-Za-z][\w+#.-]*", question))
    jobs = {"維基百科": lambda: encyclopedia(question)}
    if len(latin.split()) > 1:  # one word such as TCP says too little there
        jobs["Stack Overflow"] = lambda: stack_overflow(latin)
    pages, missing, reason = [], [], ""
    with ThreadPoolExecutor(2) as pool:
        for site, future in [(site, pool.submit(job)) for site, job in jobs.items()]:
            try:
                pages += future.result()
            except (WebError, KeyError, TypeError) as exc:
                reason = str(exc) if isinstance(exc, WebError) else OFFLINE
                missing.append(site)
    if len(missing) == len(jobs):
        raise WebError(reason)
    if not missing:
        cache.set(key, (pages, missing), KEEP_SECONDS)
    logger.info("Web search: %s pages, %s sites not reached", len(pages), len(missing))
    return pages, missing
