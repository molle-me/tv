"""Find new playlist sources; retire dead ones.

The main build only merges what is in SOURCES, so the list only grows when
somebody adds a source. This script runs weekly and does that maintenance:

  1. Health-check every source already in SOURCES. A source that no longer
     answers is a real problem — half the list once silently shrank when two
     sources 404'd — so the run fails, and GitHub mails the owner, instead of
     waiting for a human to notice the channel count falling.

  2. Score candidate sources. Each candidate is fetched, deduplicated against
     what we already have, sampled and probe-tested. A candidate only earns its
     place by adding enough new channels that actually answer. Everything
     that fails is reported and forgotten; nothing is added on a hunch.

  3. Write sources-report.md, and the run summary, so the run is auditable.
     A candidate that passes is reported, not added: a person moves it into
     SOURCES, with the numbers, the way the ones there now were added.

Nothing in SOURCES is changed automatically: a source that is down today may
be back next week, and validation already protects the published playlists
from whatever junk a bad source carries.
"""

import os
import random
import sys
from concurrent.futures import ThreadPoolExecutor

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(HERE, "update_playlist.py")

TIMEOUT = 10
SAMPLE = 20                # streams probed per candidate
MIN_SAMPLE_OK = 0.30       # at least this fraction of the sample must answer
MIN_NEW_CHANNELS = 40      # and it must add at least this many new URLs

UA = "Mozilla/5.0 (compatible; molle-iptv-scout/1.0; +https://github.com/molle-me/tv)"

# Curated candidates. Each is judged by the same sample validation as
# everything else and only reported if it passes.
#
# Not here, and why, so nobody adds them again without a reason
# (measured 2026-12-07 unless noted):
#   BuddyChewChew Pluto   CORS pinned to pluto.tv; urls carry a per-run device
#                         id, so every build would churn ~10 MB of diff
#   BuddyChewChew Plex    every url carries an X-Plex-Token
#   BuddyChewChew Tubi    United States only: all 40 sampled refused the rest
#   hayatiptv/iptv        mostly restreams of other people's channels
#   fanmingming/live      IPv6-only streams; GitHub runners have no IPv6
#   iptv-org country and category lists   subsets of iptv-org/index, add nothing
CANDIDATES = []


def read_sources():
    sys.path.insert(0, HERE)
    import update_playlist
    return update_playlist.SOURCES


def read_source(url, timeout=30):
    """The text of a source, whether it is online or kept in this repo."""
    if "://" not in url:
        with open(os.path.join(ROOT, url), encoding="utf-8") as f:
            return f.read()
    r = requests.get(url, timeout=timeout, headers={"User-Agent": UA})
    r.raise_for_status()
    return r.text


def stream_urls(text):
    return [l.strip() for l in text.split("\n")
            if l.strip().startswith("http")]


def probe(url):
    try:
        r = requests.get(url, timeout=TIMEOUT, stream=True,
                         headers={"User-Agent": UA})
        return r.status_code in (200, 301, 302)
    except Exception:
        return False
    finally:
        try:
            r.close()
        except Exception:
            pass


def health_check(sources):
    """Sources that did not answer with a playlist."""
    dead = []
    for name, url in sources:
        try:
            ok = "#EXTINF" in read_source(url)
        except Exception:
            ok = False
        print(f"{'OK  ' if ok else 'DEAD'} {name} ({url})")
        if not ok:
            dead.append((name, url))
    return dead


def evaluate_candidate(url, existing_urls):
    try:
        r = requests.get(url, timeout=30, headers={"User-Agent": UA})
        if r.status_code != 200:
            return None, f"fetch failed: HTTP {r.status_code}"
        urls = stream_urls(r.text)
    except Exception as e:
        return None, f"fetch failed: {e}"

    new_urls = [u for u in urls if u not in existing_urls]
    if len(new_urls) < MIN_NEW_CHANNELS:
        return None, f"only {len(new_urls)} new channels"

    random.seed(42)
    sample = random.sample(new_urls, min(SAMPLE, len(new_urls)))
    with ThreadPoolExecutor(8) as pool:
        oks = list(pool.map(probe, sample))
    ratio = sum(oks) / max(len(oks), 1)
    if ratio < MIN_SAMPLE_OK:
        return None, f"sample {ratio:.0%} answered (< {MIN_SAMPLE_OK:.0%})"

    print(f"PASS {url}: {len(new_urls)} new, sample {ratio:.0%} ok")
    return {"url": url, "new": len(new_urls), "sample_ok": ratio}, None


def main():
    sources = read_sources()
    existing_urls = set()
    for _, url in sources:
        try:
            existing_urls.update(stream_urls(read_source(url)))
        except Exception as e:
            print(f"WARNING: could not read current source {url}: {e}",
                  file=sys.stderr)

    report = ["# Source scout report\n"]
    report.append(f"Existing channels across {len(sources)} sources: "
                  f"{len(existing_urls):,}\n")

    dead = health_check(sources)
    if dead:
        report.append("## Dead sources\n")
        for name, url in dead:
            report.append(f"- **{name}** `{url}` did not answer with a playlist. "
                          "It stays in SOURCES; check it by hand.\n")
    else:
        report.append("All existing sources answer.\n")

    if CANDIDATES:
        report.append("## Candidates\n")
    for url in CANDIDATES:
        result, reason = evaluate_candidate(url, existing_urls)
        if result:
            report.append(f"- ✅ **{url}**: {result['new']} new channels, "
                          f"sample {result['sample_ok']:.0%} answered. "
                          "Worth adding to SOURCES.\n")
        else:
            report.append(f"- ❌ {url}: {reason}\n")
            print(f"SKIP {url}: {reason}")

    text = "\n".join(report) + "\n"
    with open("sources-report.md", "w", encoding="utf-8") as f:
        f.write(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text)

    if dead:
        print(f"ERROR: {len(dead)} source(s) did not answer.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
