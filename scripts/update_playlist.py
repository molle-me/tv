"""Build the molle-iptv playlists.

The point of this workflow is that a visitor who clicks a channel gets a
picture. Two things stand in the way, and both are handled here:

  * roughly half of the public streams out there don't work in a browser at
    all — see stream_status() — so they're tested and the dead ones dropped.
    A stream that merely refuses *this* machine is kept and marked instead:
    the build runs in the United States and the audience does not, and DR1
    and DR2 answer perfectly well on a home connection.
  * the source playlists are barely categorised. A quarter of them arrive as
    "Undefined", and one source labels its groups by country instead. Nobody
    browses 3,000 uncategorised channels, so the category, country and region
    are filled in from iptv-org's API by tvg-id rather than guessed. Only the
    channels iptv-org has never heard of, which is every channel of the free
    ad-supported services, get their genre from their own group and name.

Three files come out:

  playlist.m3u8       validated. Only channels a browser can actually play,
                      from any hosting. This is the one to embed.

  playlist-all.m3u8   everything we merged, enriched but unvalidated. Correct
                      for VLC and TiviMate, which don't care about http:// or
                      CORS and can play a great deal more.

  playlist-kodi.m3u8  the same channels as playlist-all, shaped for Kodi's
                      IPTV Simple Client — see kodi_ready().
"""

import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from urllib.parse import urljoin, urlparse

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FAST = "https://raw.githubusercontent.com/BuddyChewChew/app-m3u-generator/main/playlists/"
SOURCES = [
    ("iptv-org/index", "https://iptv-org.github.io/iptv/index.m3u"),
    ("Free-TV/IPTV", "https://raw.githubusercontent.com/Free-TV/IPTV/master/playlist.m3u8"),
    # Sampled 2026-11-20 against the two above: new channels / share answering
    ("TDTChannels", "https://www.tdtchannels.com/lists/tv.m3u8"),        # 378 / 65 %, Spain
    ("M3UPT", "https://m3upt.com/iptv"),                                # 864 / 95 %, Portugal
    ("Nexonic", "https://nexonic-technologies.github.io/nexonic-iptv/playlists/all.m3u"),  # 705 / 90 %
    # Sampled 2026-12-07 with the redirect check below, same measure. Samsung
    # TV Plus plays in no browser (every stream sits behind a jump without
    # CORS and carries a session), so it fills the app lists only.
    ("Samsung TV Plus", FAST + "samsungtvplus_all.m3u"),                # 2,681 / 0 %, 11 countries
    ("Roku Channel", FAST + "roku_all.m3u"),                            # 254 / 100 %, US
    ("i.mjh.nz/au", "https://i.mjh.nz/au/all/raw-tv.m3u8"),             # 211 / 70 %, Australia
    ("i.mjh.nz/nz", "https://i.mjh.nz/nz/raw-tv.m3u8"),                 # 35 / 68 %, New Zealand
    ("german-tv-m3u", "https://raw.githubusercontent.com/josxha/german-tv-m3u/main/german-tv.m3u"),   # 30 / 43 %
    ("OpenIPTVItaly", "https://raw.githubusercontent.com/xN1ckuz/OpenIPTVItaly/main/OpenIPTVItaly.m3u"),  # 83 / 50 %
    # Added 2026-12-28 from the November branch of the old repo. Pluto never
    # passes the browser check (its CORS is pinned to pluto.tv) and Tubi is
    # US-only, so these mostly widen the app lists; Pluto has ~290 Danish.
    ("Plex", FAST + "plex_all.m3u"),                                    # 2,877, 20+ countries
    ("Pluto TV", FAST + "plutotv_all.m3u"),                             # 3,171, 20+ countries
    ("Tubi", FAST + "tubi_all.m3u"),                                    # 177, US
    # Not curated: only entries on a host that could be the broadcaster's
    # are taken, see from_broadcaster(). TRT, daioncdn and ercdn pass.
    ("hayatiptv/iptv", "https://raw.githubusercontent.com/hayatiptv/iptv/master/index.m3u"),  # 453, Turkey
    # Kept in this repo: channels the lists above miss, chosen by hand. They
    # carry their own attributes and face the same checks as everything else.
    ("extra/albanian", "extra/albanian.m3u8"),
]

# Sources whose entries carry no id iptv-org knows, and no country either, so
# nothing would place them. The whole source is one country's.
SOURCE_COUNTRY = {"Roku Channel": "US", "i.mjh.nz/au": "AU", "i.mjh.nz/nz": "NZ",
                  "german-tv-m3u": "DE", "OpenIPTVItaly": "IT", "Tubi": "US",
                  "hayatiptv/iptv": "TR"}

# Sources that file every channel under its country ("United Kingdom"). That
# group is the only place they say where a channel belongs.
GROUP_IS_COUNTRY = {"Samsung TV Plus", "Plex", "Pluto TV"}

# Sources that are not curated the way iptv-org and Free-TV are. They mix
# broadcasters' own streams with restreams of other people's channels, so an
# entry is only taken when its stream lives on a host that could plausibly be
# the broadcaster's: no bare IP addresses, no CORS proxies, no restream
# services, no paid platforms.
UNVETTED = {"hayatiptv/iptv"}
RESTREAM_HOSTS = (
    "tvsms.club", "onrender.com", "corsproxy.org", "ayakkabiparti.lol",
    "iptv2022.com", "baskentaudiovideo.xyz", "blutv.com", "kekikakademi.org",
    "rtmp.org", "tv4.live", "tvxclnt.com", "ipfox.org", "yilmaztv.com",
    "ath.cx", "obsfullhd.tv", "mdstream.net", "cakal.click", "etvserver.com",
    "raw.githubusercontent.com",
)

# For channels iptv-org doesn't know: the genre is read from the source's own
# group and the channel's name. First match wins, so the narrow words come
# before the broad ones.
CATEGORY_WORDS = [
    ("Adult", r"\bxxx\b"),
    ("Entertainment", r"adult (?:swim|anim)"),   # cartoons, but not for kids
    ("Kids & Family", r"\bkids?\b|famil|cartoon|anim(?:e|ation)|junior|baby|toon"),
    ("News", r"news|nachricht|noticias|notizie|weather|politi|business"),
    ("Sports", r"sport|football|soccer|golf|fight|racing|\bnfl\b|\bnba\b|\bufc\b|poker"),
    ("Music", r"music|musik|m[uú]sica|hits|\bmtv\b"),
    ("Religious", r"relig|faith|church|gospel|bible"),
    ("Documentary", r"docu|science|nature|histor|animal|wild|planet|space|educat"),
    ("Lifestyle", r"cook|food|lifestyle|travel|home|garden|fashion|\bauto|\bcars?\b"),
    ("Movies & Series", r"movie|film|cine|kino|series|crime|drama|classic|western|horror|sci-fi|thriller"),
    ("Entertainment", r"comed|entertain|reality|game|unterhaltung|talk|pop culture"),
]

API = "https://iptv-org.github.io/api"

# iptv-org publishes 30 categories. That is far too many to put in front of
# someone who just wants to watch something, so they collapse into these.
# Anything unmapped or missing becomes "General" — an honest bucket, and
# iptv-org's own largest one — rather than a dumping ground called Undefined.
CATEGORY = {
    "news": "News", "legislative": "News", "weather": "News", "business": "News",
    "sports": "Sports", "outdoor": "Sports",
    "movies": "Movies & Series", "series": "Movies & Series", "classic": "Movies & Series",
    "entertainment": "Entertainment", "comedy": "Entertainment",
    "music": "Music",
    "kids": "Kids & Family", "family": "Kids & Family", "animation": "Kids & Family",
    "documentary": "Documentary", "education": "Documentary",
    "science": "Documentary", "culture": "Documentary",
    "religious": "Religious",
    "lifestyle": "Lifestyle", "cooking": "Lifestyle", "travel": "Lifestyle",
    "auto": "Lifestyle", "shop": "Lifestyle",
    "xxx": "Adult",
}
FALLBACK_CATEGORY = "General"

# Continent-level regions only. iptv-org publishes 42, but most are
# overlapping ("EMEA", "EU", "Balkan", "Nordics") and would file one channel
# under three headings. These five cover every country exactly once, except
# the handful that genuinely straddle two — Turkey, Russia — which take the
# first match in this order.
CONTINENT_ORDER = [("EUR", "Europe"), ("ASIA", "Asia"), ("AFR", "Africa"),
                   ("AMER", "Americas"), ("OCE", "Oceania")]

VALIDATE = os.environ.get("VALIDATE", "1") != "0"
WORKERS = int(os.environ.get("VALIDATE_WORKERS", "64"))
TIMEOUT = float(os.environ.get("VALIDATE_TIMEOUT", "8"))
LIMIT = int(os.environ.get("VALIDATE_LIMIT", "0"))  # 0 = no limit; for local runs
# A channel from the last published list that could not be reached gets one
# more go this long after the first pass, long enough for a CDN hiccup to
# pass, and with more patience. Only those: thousands of hosts in the sources
# are simply gone, and asking each of them twice would add minutes to every
# build for no channel at all.
RETRY_PAUSE = float(os.environ.get("VALIDATE_RETRY_PAUSE", "20"))
RETRY_TIMEOUT = float(os.environ.get("VALIDATE_RETRY_TIMEOUT", "15"))
# answers that say "not now" rather than "no": a retry may get another one
SOFT_STATUS = {408, 425, 429}
# Refuse to publish a tested list that shrank below this share of the last
# one. A runner whose network has a bad few minutes fails half the streams at
# once, and that must not reach everyone who embeds the list. 0 turns it off.
MIN_KEPT = float(os.environ.get("MIN_KEPT", "0.6"))

PUBLISHED = "playlist.m3u8"
STATS = Counter()   # numbers for the run summary, filled in as the build goes

UA = "Mozilla/5.0 (compatible; molle-iptv/1.0; +https://github.com/molle-me/tv)"
PROBE_ORIGIN = "https://molle-iptv.example"

# Some geo-gated broadcasters (RAI's relinker is the known one) don't refuse an
# out-of-country request. They redirect it to a short "not available in your
# country" clip and answer 200. The redirect target gives it away: it is the
# same file whichever channel was asked for. (Idea from Free-TV/IPTV.)
GEOBLOCK_DECOYS = ("video_no_available.mp4",)

# IPTV Simple reads one XMLTV url from the playlist header, and only when the
# user has not set one. Our audience is Danish, so Denmark is the default;
# iptv-epg.org keys its guide on the same channel ids as iptv-org.
KODI_EPG = "https://iptv-epg.org/files/epg-dk.xml.gz"


def fetch(url, attempts=3, pause=10):
    """GET with a couple of retries. iptv-org's API and the raw GitHub host
    both drop the odd request, and one dropped request used to cost a whole
    source — or all the metadata — for twelve hours."""
    for attempt in range(1, attempts + 1):
        try:
            resp = requests.get(url, timeout=30)
            resp.raise_for_status()
            return resp
        except requests.RequestException:
            if attempt == attempts:
                raise
            time.sleep(pause)


def fetch_text(url):
    if "://" not in url:    # a list kept in this repo
        with open(os.path.join(ROOT, url), encoding="utf-8") as f:
            return f.read()
    return fetch(url).text


def fetch_json(url):
    return fetch(url).json()


def load_metadata():
    """tvg-id -> {language, category, country, region}, plus an adult id set.

    Playlist ids look like "DR1.dk@SD"; channels.json keys on "DR1.dk", so the
    feed suffix is stripped before matching.
    """
    meta, nsfw = {}, set()
    try:
        channels = fetch_json(f"{API}/channels.json")
        countries = {c["code"]: c["name"] for c in fetch_json(f"{API}/countries.json")}
        regions = fetch_json(f"{API}/regions.json")
        feeds = fetch_json(f"{API}/feeds.json")
        languages = {l["code"]: l["name"] for l in fetch_json(f"{API}/languages.json")}
    except Exception as e:
        # Publishing without it files every channel under "General" with no
        # country, and tv.html's genre and country menus go empty. The lists
        # from the last good build are far better than that, so stop here and
        # let the next scheduled run try again.
        print(f"ERROR: metadata unavailable after retries ({e}); "
              "leaving the published playlists alone.", file=sys.stderr)
        sys.exit(1)

    by_code = {r["code"]: r for r in regions}
    country_region = {}
    for code, name in CONTINENT_ORDER:
        for cc in by_code.get(code, {}).get("countries", []):
            country_region.setdefault(cc, name)  # first continent listed wins

    for ch in channels:
        if ch.get("is_nsfw"):
            nsfw.add(ch["id"])
        cats = ch.get("categories") or []
        cc = ch.get("country") or ""
        meta[ch["id"]] = {
            "category": next((CATEGORY[c] for c in cats if c in CATEGORY),
                             FALLBACK_CATEGORY),
            "country": countries.get(cc, ""),
            "region": country_region.get(cc, ""),
        }

    # language lives on the feed, not the channel: the same channel can carry
    # different languages on different feeds
    # — and so does where it is meant to be watched. Pluto's Danish feed of an
    # American series is "7thHeaven.se@DK": the channel is filed under Sweden,
    # the feed is broadcast to Denmark, with Danish subtitles. Filed by the
    # channel, 136 of the 153 feeds iptv-org lists for Denmark landed under
    # Sweden here. Only country-level areas count; "r/EUR" says nothing useful.
    lang, area = {}, {}
    for feed in feeds:
        key = f"{feed['channel']}@{feed['id']}"
        codes = feed.get("languages") or []
        if codes:
            lang[key] = languages.get(codes[0], codes[0])
        cc = [a[2:] for a in feed.get("broadcast_area") or [] if a.startswith("c/")]
        if cc:
            area[key] = cc

    print(f"Metadata: {len(meta)} channels, {len(lang)} feeds, "
          f"{len(area)} with a country-level broadcast area, {len(nsfw)} flagged adult")
    return meta, lang, area, nsfw, countries, country_region


# A feed sent to more countries than this is a pan-regional one; its own
# country then says more than a dropdown entry in every one of them.
MAX_AREA_COUNTRIES = 4


def guess_category(extinf):
    """Our genre for a channel iptv-org doesn't know, from its group and name."""
    group = (re.search(r'group-title="([^"]*)"', extinf) or [None, ""])[1]
    text = f"{group} {extinf.rsplit(',', 1)[-1]}".casefold()
    return next((cat for cat, words in CATEGORY_WORDS if re.search(words, text)),
                FALLBACK_CATEGORY)


def enrich(extinf, meta, lang, area, nsfw, countries, country_region):
    """Returns the #EXTINF line with our attributes filled in."""
    tvg_id = (re.search(r'tvg-id="([^"]*)"', extinf) or [None, ""])[1]
    channel_id = tvg_id.split("@")[0]

    info = meta.get(channel_id, {})
    country, region = info.get("country", ""), info.get("region", "")
    if not country:
        # Not in iptv-org's data — but a source may still have given us a bare
        # country code, either in tvg-country or as the ".dk" in the tvg-id.
        # Expanding it fills the country *and* the region for free.
        existing = (re.search(r'tvg-country="([^"]*)"', extinf) or [None, ""])[1]
        suffix = (re.search(r'\.([a-z]{2})(?:@|$)', channel_id) or [None, ""])[1]
        cc = (existing or suffix).upper()
        if cc in countries:
            country = countries[cc]
            region = region or country_region.get(cc, "")

    # where the feed is broadcast beats where the channel is from
    sent_to = [c for c in area.get(tvg_id, []) if c in countries]
    if 0 < len(sent_to) <= MAX_AREA_COUNTRIES:
        country = ";".join(countries[c] for c in sent_to)
        region = country_region.get(sent_to[0], region)

    attrs = {
        "tvg-language": lang.get(tvg_id, ""),
        "tvg-country": country,
        "tvg-region": region,
        # Marked rather than removed. Whoever embeds this decides — the flag
        # is here so hiding them is one filter, not a fork of the playlist.
        "tvg-adult": "1" if channel_id in nsfw else "",
    }
    # Overwrite rather than fill in blanks: one source already ships
    # tvg-country as a bare code ("IT"), and a dropdown holding both "IT" and
    # "Italy" is worse than one holding neither.
    for key, value in attrs.items():
        if not value:
            continue
        if f'{key}="' in extinf:
            extinf = re.sub(f'{key}="[^"]*"', f'{key}="{value}"', extinf, count=1)
        else:
            extinf = extinf.replace("#EXTINF:-1", f'#EXTINF:-1 {key}="{value}"', 1)

    # always restate the group: the sources disagree about what it means, and
    # one of them puts the country there
    category = info.get("category") or guess_category(extinf)
    if 'group-title="' in extinf:
        extinf = re.sub(r'group-title="[^"]*"', f'group-title="{category}"', extinf, count=1)
    else:
        extinf = extinf.replace("#EXTINF:-1", f'#EXTINF:-1 group-title="{category}"', 1)
    return extinf


def place(extinf, source, code_of):
    """The #EXTINF line with the country its source vouches for, as a code.

    enrich() expands a bare code into the country's name and continent, so
    this is all a source without iptv-org ids needs to land somewhere.
    """
    # every rewrite anchors on "#EXTINF:-1"; a few entries carry a duration
    extinf = re.sub(r"^#EXTINF:\s*-?\d+(?:\.\d+)?", "#EXTINF:-1", extinf.rstrip())
    cc = SOURCE_COUNTRY.get(source, "")
    if source in GROUP_IS_COUNTRY:
        group = (re.search(r'group-title="([^"]*)"', extinf) or [None, ""])[1]
        cc = code_of.get(group.casefold(), "")
        # the group was a country, not a genre: keep it out of the genre guess
        extinf = re.sub(r'group-title="[^"]*"', 'group-title=""', extinf, count=1)
    if cc and 'tvg-country="' not in extinf:
        extinf = extinf.replace("#EXTINF:-1", f'#EXTINF:-1 tvg-country="{cc}"', 1)
    return extinf


def from_broadcaster(url):
    """False for a stream an unvetted source can't be trusted to carry."""
    host = (urlparse(url).hostname or "").lower()
    if not host or re.fullmatch(r"[\d.]+|[0-9a-f:]+", host):
        return False
    return not any(host == h or host.endswith("." + h) for h in RESTREAM_HOSTS)


def merge(sources, meta, lang, area, nsfw, countries, country_region):
    """Returns (entries, options, per_country): (#EXTINF, url) pairs, url ->
    option lines, and the ids dedupe() must keep apart by country.

    The url is not always the line after #EXTINF. iptv-org puts
    "#EXTVLCOPT:http-user-agent=…" between the two for channels whose server
    insists on a browser's User-Agent, and taking the next line blindly once
    published those option lines *as the url*. The options are kept aside
    rather than dropped: VLC and Kodi send them as headers, and for those
    channels that is the difference between a picture and a refusal.
    """
    entries, options, seen, per_country = [], {}, set(), set()
    code_of = {n.casefold(): c for c, n in countries.items()}
    for name, url in sources:
        try:
            lines = fetch_text(url).split("\n")
        except Exception as e:
            print(f"WARNING: Failed to fetch {name}: {e}", file=sys.stderr)
            STATS["sources failed"] += 1
            continue
        before = len(entries)
        for i, line in enumerate(lines):
            if not line.startswith("#EXTINF"):
                continue
            opts, j = [], i + 1
            while j < len(lines) and lines[j].startswith("#") and not lines[j].startswith("#EXTINF"):
                if lines[j].startswith(("#EXTVLCOPT", "#KODIPROP")):
                    opts.append(lines[j].strip())
                j += 1
            url_line = lines[j].strip() if j < len(lines) else ""
            # "://" also turns away placeholders like "[NO PUBLIC STREAM]"
            if "://" not in url_line or url_line.startswith("#") or url_line in seen:
                continue
            if name in UNVETTED and not from_broadcaster(url_line):
                continue
            entries.append((enrich(place(line, name, code_of), meta, lang, area, nsfw,
                                   countries, country_region), url_line))
            if opts:
                options[url_line] = opts
            if name in GROUP_IS_COUNTRY:
                per_country.add(tvg_id(line))
            seen.add(url_line)
        print(f"{name}: +{len(entries) - before} channels")
    return entries, options, per_country


def stream_status(url, timeout=None):
    """("ok" | "restricted" | "dead", the address to publish), from where this
    build happens to run.

    The distinction matters because the build runs on a GitHub runner in the
    United States while the audience is somewhere else entirely. DR1 and DR2
    answer 200 on a home connection and refuse the runner, and an earlier version of
    this check deleted them for it — channels that had never once failed for
    an actual visitor.

    So an access refusal is not evidence that a stream is dead. It is evidence
    that *this machine* may not watch it, which is a different fact and not
    one worth deleting a channel over. Those are kept and marked; the player
    can tell the visitor a channel may need to be in its home country.

    Nor is a 200 evidence that it plays. A master playlist that answers can
    point at variants that 404, or at segments served without CORS headers —
    hls.js fetches both with XHR, so both need them. The check therefore
    follows the playlist one level down, the way the player will.

    A fourth answer, "unreachable", means the request itself failed: timeout,
    reset, 408/425/429, 5xx. That says more about the moment than about the
    stream, so validate() gives those that were published last time a second
    chance, with the longer timeout, before calling them dead.

    The address to publish is usually the one listed. It differs when the
    listed one only redirects, without CORS, to a stream that has it: see hop().
    """
    if not url.startswith("https://"):
        return "dead", url     # mixed content: nobody can play it in a browser
    try:
        verdict, final_url, body = hop(url, timeout=timeout)
        publish = url
        if verdict == "redirect":
            # The listed address is a jump without CORS (jmp2.uk is the big
            # one: it fronts every Samsung TV Plus and Roku channel). The
            # browser stops at that jump; the stream behind it is fine. So
            # publish the stream's own address, but only a plain one: an
            # address with a query string usually carries a session or a
            # token, and that would be stale long before the next build.
            if urlparse(final_url).query:
                return "dead", url
            publish, verdict = final_url, "ok"
        if verdict != "ok":
            return verdict, url
        if not body.lstrip().startswith("#EXTM3U"):
            return "dead", url     # an error page, a DASH manifest, raw TS — hls.js plays none
        children = next_hops(body)
        if not children:
            return "ok", publish   # nothing listed in what we read; don't guess
        is_master = "#EXT-X-STREAM-INF" in body
        # hls.js moves to another variant when one won't load, so one that
        # works is enough; of the rest, the most forgiving answer stands
        verdicts = []
        for child in children:
            try:
                # a segment is fetched for a kilobyte, not in full
                verdict, _, child_body = hop(urljoin(final_url, child),
                                             None if is_master else {"Range": "bytes=0-1023"},
                                             timeout)
            except requests.RequestException:
                verdict = "unreachable"
            if verdict == "redirect":
                verdict = "dead"   # one level down there is no address to swap
            if verdict == "ok" and is_master and not child_body.lstrip().startswith("#EXTM3U"):
                verdict = "dead"
            if verdict == "ok":
                return "ok", publish
            verdicts.append(verdict)
        return min(verdicts, key=("restricted", "unreachable", "dead").index), url
    except requests.exceptions.SSLError:
        return "dead", url         # a browser refuses a bad certificate just the same
    except requests.RequestException:
        return "unreachable", url
    except Exception:
        return "dead", url


def cors_ok(resp):
    return resp.headers.get("Access-Control-Allow-Origin") in ("*", PROBE_ORIGIN)


def hop(url, extra_headers=None, timeout=None):
    """One request, judged as hls.js on someone else's page would see it.

    Returns (verdict, final url, start of the body). Network failures are
    left to raise, so stream_status() can tell them apart from refusals.

    A browser runs the CORS check on every response, redirects included, so
    a stream behind a jump that leaves the header off never loads, however
    open the stream itself is. That case is "redirect": the stream works, the
    address does not.
    """
    headers = {"User-Agent": UA, "Origin": PROBE_ORIGIN, **(extra_headers or {})}
    with requests.get(url, timeout=timeout or TIMEOUT, stream=True, headers=headers) as resp:
        if any(decoy in resp.url for decoy in GEOBLOCK_DECOYS):
            return "restricted", resp.url, ""
        if resp.status_code in (401, 403, 451):
            return "restricted", resp.url, ""
        if resp.status_code in SOFT_STATUS or resp.status_code >= 500:
            return "unreachable", resp.url, ""
        if resp.status_code not in (200, 206):    # 206: a ranged segment
            return "dead", resp.url, ""
        if not cors_ok(resp):
            return "dead", resp.url, ""    # useless to every embedder, wherever they are
        if not resp.url.startswith("https://"):
            return "dead", resp.url, ""
        body = resp.raw.read(65536, decode_content=True).decode("utf-8", "replace")
        if body.lstrip().startswith("#EXTM3U") and "http://" in body:
            return "dead", resp.url, ""    # mixed content one level down
        jump = any(not cors_ok(r) or not r.url.startswith("https://") for r in resp.history)
        return ("redirect" if jump else "ok"), resp.url, body


def next_hops(playlist):
    """The uris the player may fetch next, best first; empty if none.

    For a master playlist: up to three variants. For a media playlist: the
    *last* segment only — in a live window the first one is the oldest and may
    already be gone from the CDN, while the player starts near the end.

    Tags some servers send without their "#" — "EXT-X-VERSION:6" — are not
    uris and are skipped. A plain colon is not enough to tell: Wowza paths
    carry one ("_definst_/smil:channel.smil/chunklist.m3u8").
    """
    uris = [line.strip() for line in playlist.splitlines()
            if line.strip() and not line.startswith("#")
            and not re.match(r"EXT[A-Z-]*:", line.strip())]
    if not uris:
        return []
    return uris[:3] if "#EXT-X-STREAM-INF" in playlist else uris[-1:]


def validate(entries, seen=frozenset()):
    """Check every entry; return the ones a browser can play, or may in its
    home country. `seen` holds the stream urls and tvg-ids published last
    time: only those get a second try when they did not answer. The tvg-id
    catches the channels published past a jump, whose listed address is not
    the one in the playlist."""
    targets = entries[:LIMIT] if LIMIT else entries
    print(f"Validating {len(targets)} streams, {WORKERS} at a time ({TIMEOUT}s timeout)…")
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(lambda e: stream_status(e[1]), targets))
        # One blip from a runner on the other side of the world should not cost
        # a channel twelve hours off the list. Only failures that might be
        # passing get the second go (a 404 is an answer, not a blip), and only
        # for channels that were on the list: a host that never answers is
        # not worth a second wait.
        again = [i for i, (status, _) in enumerate(results) if status == "unreachable"
                 and (targets[i][1] in seen or (tvg_id(targets[i][0]) or None) in seen)]
        recovered = 0
        if again:
            print(f"Retrying {len(again)} unreachable streams from the last list "
                  f"in {RETRY_PAUSE:.0f}s ({RETRY_TIMEOUT}s timeout)…")
            time.sleep(RETRY_PAUSE)
            for i, result in zip(again, pool.map(
                    lambda i: stream_status(targets[i][1], timeout=RETRY_TIMEOUT), again)):
                results[i] = result
            recovered = sum(results[i][0] != "unreachable" for i in again)
            print(f"  {recovered} answered the second time.")

    kept = []
    counts = Counter()
    for (extinf, listed), (status, url) in zip(targets, results):
        status = "dead" if status == "unreachable" else status
        counts[status] += 1
        if status == "dead":
            continue
        counts["moved"] += url != listed
        if status == "restricted" and 'tvg-geo="' not in extinf:
            # kept deliberately: this build could not watch it, but the
            # visitor may well be in the country that can
            extinf = extinf.replace("#EXTINF:-1", '#EXTINF:-1 tvg-geo="restricted"', 1)
        kept.append((extinf, url))

    total = max(len(targets), 1)
    print(f"Playable here: {counts['ok']} ({counts['ok']/total*100:.1f}%)  "
          f"kept as geo-restricted: {counts['restricted']}  "
          f"dropped as dead: {counts['dead']}  "
          f"published past a jump without CORS: {counts['moved']}")
    STATS.update(checked=len(targets), playable=counts["ok"],
                 restricted=counts["restricted"], dead=counts["dead"],
                 moved=counts["moved"], retried=len(again), recovered=recovered)
    return kept


ATTRS = re.compile(r'\s[\w-]+="[^"]*"')
NOISE = re.compile(r'\([^)]*\)|\[[^\]]*\]|\b(?:HD|SD|FHD|UHD|4K)\b|[ⒼⓈ®™]', re.I)


def channel_name(extinf):
    bare = ATTRS.sub("", extinf[extinf.index(":") + 1:])
    return bare.split(",", 1)[1].strip() if "," in bare else ""


def tvg_id(extinf):
    return (re.search(r'tvg-id="([^"]*)"', extinf) or [None, ""])[1]


def dedupe(entries, per_country=frozenset()):
    """One row per channel.

    The same channel arrives from several sources under names that differ only
    in decoration — "DR1", "DR1 Ⓖ", "DR1 (1080p) [Geo-blocked]" — so URL
    deduplication never catches them and the list reads as repetitive. Strip
    the decoration, then keep the highest resolution of each.

    Run this *after* validation, so a working 720p beats a dead 1080p.

    Ids in per_country come from a service that runs one line-up per country,
    and there "Rakuten Action Movies" in Germany and in the UK are two channels
    in two languages. Those are only folded within the same country.
    """
    best = {}       # key -> (position, extinf, url, resolution)
    unnamed = []    # nothing to compare on; keep every one, untouched
    for position, (extinf, url) in enumerate(entries):
        name = channel_name(extinf)
        # \W is unicode-aware here, so Cyrillic and Greek names survive it
        key = re.sub(r'[\W_]+', '', NOISE.sub(" ", name), flags=re.UNICODE).casefold()
        if not key:
            unnamed.append((position, extinf, url))
            continue
        if tvg_id(extinf) in per_country:
            key += "|" + (re.search(r'tvg-country="([^"]*)"', extinf) or [None, ""])[1]
        res = int((re.search(r'\((\d{3,4})[pi]\)', name) or [None, 0])[1])
        if key not in best or res > best[key][3]:
            # keep the first sighting's position, so the order stays stable
            position = best[key][0] if key in best else position
            best[key] = (position, extinf, url, res)

    rows = [(p, e, u) for p, e, u, _ in best.values()] + unnamed
    rows.sort(key=lambda r: r[0])
    kept = [(e, u) for _, e, u in rows]
    removed = len(entries) - len(kept)
    if removed:
        print(f"Deduplicated {removed} repeated channels ({removed/len(entries)*100:.1f}%).")
    return kept


def kodi_ready(entries):
    """The entries with their tvg-id reduced to what an XMLTV guide uses.

    iptv-org names a *feed*, "DR1.dk@SD"; every guide names the channel,
    "DR1.dk". IPTV Simple matches the two exactly, so with the feed left on not
    one programme would ever be found. Only Kodi's copy is changed: tv.html
    keys channels on the full id, and SD and HD feeds must stay distinct there.
    """
    return [(re.sub(r'(tvg-id="[^"@]*)@[^"]*"', r'\1"', extinf, count=1), url)
            for extinf, url in entries]


def write(path, entries, options=None, header="#EXTM3U"):
    """Options go between #EXTINF and the url, where VLC and Kodi look for
    them. playlist.m3u8 is written without: its readers take the line after
    #EXTINF as the url. Returns the channel count per group."""
    options = options or {}
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"{header}\n")
        for extinf, url in entries:
            for opt in options.get(url, []):
                extinf = f"{extinf}\n{opt}"
            f.write(f"{extinf}\n{url}\n")
    groups = Counter((re.search(r'group-title="([^"]*)"', e) or [None, ""])[1]
                     for e, _ in entries)
    print(f"Wrote {path}: {len(entries)} channels in {len(groups)} groups.")
    return groups


def read_urls(path):
    """The stream urls of a playlist we published before, if there is one."""
    try:
        with open(path, encoding="utf-8") as f:
            return {line.strip() for line in f if line.startswith("http")}
    except OSError:
        return set()


def read_ids(path):
    """The tvg-ids of a playlist we published before, if there is one."""
    try:
        with open(path, encoding="utf-8") as f:
            return {tvg_id(line) for line in f if line.startswith("#EXTINF")} - {""}
    except OSError:
        return set()


def summarise(previous, playable, groups, everything):
    """A short report on the run's page, so nobody has to read the log."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    now = {url for _, url in playable}
    countries = Counter(c for e, _ in playable
                        for c in (re.search(r'tvg-country="([^"]*)"', e) or [None, ""])[1].split(";")
                        if c)
    rows = [
        ("Merged from sources", STATS["merged"]),
        ("Sources that failed to load", STATS["sources failed"]),
        ("In `playlist-all.m3u8` and `playlist-kodi.m3u8`", everything),
        ("Checked", STATS["checked"]),
        ("Playable in a browser", STATS["playable"]),
        ("Kept as geo-restricted", STATS["restricted"]),
        ("Dropped as dead", STATS["dead"]),
        ("Published past a jump without CORS", STATS["moved"]),
        ("Retried after no answer", STATS["retried"]),
        ("…and answered the second time", STATS["recovered"]),
        (f"Published in `{PUBLISHED}`", len(playable)),
        ("Countries", len(countries)),
        ("New since the last build", len(now - previous) if previous else "–"),
        ("Gone since the last build", len(previous - now) if previous else "–"),
    ]
    lines = ["### Playlist build", "", "| | |", "|---|---:|"]
    lines += [f"| {k} | {v:,} |" if isinstance(v, int) else f"| {k} | {v} |" for k, v in rows]
    lines += ["", "| Genre | Channels |", "|---|---:|"]
    lines += [f"| {g} | {n:,} |" for g, n in groups.most_common()]
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main():
    previous = read_urls(PUBLISHED)
    seen = previous | read_ids(PUBLISHED)   # what earns a second try
    meta, lang, area, nsfw, countries, country_region = load_metadata()
    entries, options, per_country = merge(SOURCES, meta, lang, area, nsfw,
                                          countries, country_region)
    if not entries:
        print("ERROR: All sources failed.", file=sys.stderr)
        sys.exit(1)
    STATS["merged"] = len(entries)

    everything = dedupe(entries, per_country)
    write("playlist-all.m3u8", everything, options)
    write("playlist-kodi.m3u8", kodi_ready(everything), options,
          header=f'#EXTM3U x-tvg-url="{KODI_EPG}"')

    if not VALIDATE:
        print("VALIDATE=0 — publishing the merge unchecked.")
        write(PUBLISHED, dedupe(entries, per_country))
        return

    # Validate everything *before* deduplicating, so that when a channel comes
    # in several variants the survivor is the best one that actually works,
    # not the highest number that happens to be dead.
    playable = dedupe(validate(entries, seen), per_country)
    if not playable:
        # Never publish an empty playlist over a good one: a network problem
        # here would otherwise wipe the list every embedder points at.
        print(f"ERROR: nothing passed validation; leaving {PUBLISHED} alone.",
              file=sys.stderr)
        sys.exit(1)
    if previous and not LIMIT and len(playable) < len(previous) * MIN_KEPT:
        # The same for a partial outage. A real collapse that size would be
        # worth a human looking at it anyway; MIN_KEPT=0 lets it through.
        print(f"ERROR: only {len(playable)} channels passed against "
              f"{len(previous)} last time; leaving {PUBLISHED} alone.", file=sys.stderr)
        sys.exit(1)
    summarise(previous, playable, write(PUBLISHED, playable), len(everything))


if __name__ == "__main__":
    main()
