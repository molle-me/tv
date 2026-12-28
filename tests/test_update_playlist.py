"""Offline checks for the playlist build. Nothing here touches the network:
every request is answered by a fake.

Run with:  python -m unittest discover -s tests
"""

import io
import os
import sys
import tempfile
import unittest
from unittest import mock

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import update_playlist as up  # noqa: E402

OPEN = {"Access-Control-Allow-Origin": "*"}
MEDIA = b"#EXTM3U\n#EXTINF:6,\nseg1.ts\n#EXTINF:6,\nseg2.ts\n"
MASTER = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nlow.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=2\nhigh.m3u8\n"


class Fake:
    """Just enough of a requests.Response for hop()."""

    def __init__(self, url, status=200, headers=OPEN, body=b"", history=()):
        self.url, self.status_code, self.headers = url, status, dict(headers)
        self.history = list(history)
        self.raw = io.BytesIO(body)
        read = self.raw.read
        self.raw.read = lambda n, decode_content=True: read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Web:
    """A tiny internet: url -> Fake, or an exception to raise."""

    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def get(self, url, **kw):
        self.asked.append(url)
        page = self.pages.get(url, Fake(url, status=404))
        if isinstance(page, Exception):
            raise page
        return page

    def __enter__(self):
        self.patch = mock.patch.object(up.requests, "get", self.get)
        self.patch.start()
        return self

    def __exit__(self, *exc):
        self.patch.stop()


A = "https://cdn.example/live/a.m3u8"
SEG = "https://cdn.example/live/seg2.ts"


class StreamStatus(unittest.TestCase):

    def status(self, pages, url=A):
        with Web(pages):
            return up.stream_status(url)

    def test_plain_http_is_dead_without_asking(self):
        with Web({}) as web:
            self.assertEqual(up.stream_status("http://cdn.example/a.m3u8")[0], "dead")
        self.assertEqual(web.asked, [])

    def test_open_media_playlist_with_a_live_segment_is_ok(self):
        self.assertEqual(self.status({A: Fake(A, body=MEDIA), SEG: Fake(SEG, 206)}), ("ok", A))

    def test_only_the_newest_segment_is_fetched(self):
        with Web({A: Fake(A, body=MEDIA), SEG: Fake(SEG, 206)}) as web:
            up.stream_status(A)
        self.assertEqual(web.asked, [A, SEG])

    def test_echoed_origin_is_ok(self):
        echo = {"Access-Control-Allow-Origin": up.PROBE_ORIGIN}
        self.assertEqual(self.status({A: Fake(A, headers=echo, body=MEDIA),
                                      SEG: Fake(SEG, 206, headers=echo)})[0], "ok")

    def test_cors_pinned_elsewhere_is_dead(self):
        pinned = {"Access-Control-Allow-Origin": "http://pluto.tv"}
        self.assertEqual(self.status({A: Fake(A, headers=pinned, body=MEDIA)})[0], "dead")

    def test_segment_without_cors_is_dead(self):
        self.assertEqual(self.status({A: Fake(A, body=MEDIA), SEG: Fake(SEG, 206, headers={})})[0],
                         "dead")

    def test_http_inside_the_manifest_is_dead(self):
        body = b"#EXTM3U\n#EXTINF:6,\nhttp://cdn.example/seg.ts\n"
        self.assertEqual(self.status({A: Fake(A, body=body)})[0], "dead")

    def test_an_error_page_is_dead(self):
        self.assertEqual(self.status({A: Fake(A, body=b"<html>Not here</html>")})[0], "dead")

    def test_refusal_is_restricted_not_dead(self):
        for code in (401, 403, 451):
            self.assertEqual(self.status({A: Fake(A, status=code)})[0], "restricted")

    def test_geoblock_clip_is_restricted(self):
        clip = "https://rai.example/video_no_available.mp4"
        self.assertEqual(self.status({A: Fake(clip, history=[Fake(A, 302)])})[0], "restricted")

    def test_busy_server_is_unreachable(self):
        for code in (408, 425, 429, 500, 503):
            self.assertEqual(self.status({A: Fake(A, status=code)})[0], "unreachable")

    def test_the_retry_timeout_reaches_every_request(self):
        timeouts = []

        def get(url, **kw):
            timeouts.append(kw["timeout"])
            return Fake(A, body=MEDIA) if url == A else Fake(SEG, 206)
        with mock.patch.object(up.requests, "get", get):
            up.stream_status(A, timeout=15)
            up.stream_status(A)
        self.assertEqual(timeouts, [15, 15, up.TIMEOUT, up.TIMEOUT])

    def test_missing_stream_is_dead(self):
        self.assertEqual(self.status({})[0], "dead")

    def test_timeout_and_reset_are_unreachable(self):
        self.assertEqual(self.status({A: requests.ReadTimeout()})[0], "unreachable")
        self.assertEqual(self.status({A: requests.ConnectionError()})[0], "unreachable")

    def test_bad_certificate_is_dead(self):
        self.assertEqual(self.status({A: requests.exceptions.SSLError()})[0], "dead")

    def test_master_with_one_working_variant_is_ok(self):
        high = "https://cdn.example/live/high.m3u8"
        pages = {A: Fake(A, body=MASTER), high: Fake(high, body=MEDIA), SEG: Fake(SEG, 206)}
        self.assertEqual(self.status(pages)[0], "ok")   # low.m3u8 404s; high carries it

    def test_master_whose_variants_refuse_is_restricted(self):
        low, high = "https://cdn.example/live/low.m3u8", "https://cdn.example/live/high.m3u8"
        pages = {A: Fake(A, body=MASTER), low: Fake(low, 403), high: Fake(high, 404)}
        self.assertEqual(self.status(pages)[0], "restricted")


class JumpWithoutCors(unittest.TestCase):
    """A browser checks CORS on the redirect too. jmp2.uk does not send it."""

    J = "https://jmp2.uk/rok-1.m3u8"

    def test_stream_behind_the_jump_is_published_instead(self):
        final = "https://live.roku.example/abc/live.m3u8"
        seg = "https://live.roku.example/abc/seg2.ts"
        pages = {self.J: Fake(final, body=MEDIA, history=[Fake(self.J, 302, headers={})]),
                 seg: Fake(seg, 206)}
        with Web(pages):
            self.assertEqual(up.stream_status(self.J), ("ok", final))

    def test_an_address_with_a_session_is_not_published(self):
        final = "https://ads.example/master/x/playlist.m3u8?session=123"
        pages = {self.J: Fake(final, body=MEDIA, history=[Fake(self.J, 302, headers={})])}
        with Web(pages):
            self.assertEqual(up.stream_status(self.J), ("dead", self.J))

    def test_jump_that_sends_cors_is_left_alone(self):
        final = "https://live.example/x/live.m3u8"
        seg = "https://live.example/x/seg2.ts"
        pages = {self.J: Fake(final, body=MEDIA, history=[Fake(self.J, 302)]), seg: Fake(seg, 206)}
        with Web(pages):
            self.assertEqual(up.stream_status(self.J), ("ok", self.J))


class NextHops(unittest.TestCase):

    def test_master_offers_up_to_three_variants(self):
        body = "#EXTM3U\n" + "".join(f"#EXT-X-STREAM-INF:BANDWIDTH={i}\nv{i}.m3u8\n" for i in range(5))
        self.assertEqual(up.next_hops(body), ["v0.m3u8", "v1.m3u8", "v2.m3u8"])

    def test_media_playlist_offers_the_newest_segment(self):
        self.assertEqual(up.next_hops(MEDIA.decode()), ["seg2.ts"])

    def test_tags_without_their_hash_are_not_uris(self):
        self.assertEqual(up.next_hops("#EXTM3U\nEXT-X-VERSION:6\nchunk.ts\n"), ["chunk.ts"])

    def test_a_colon_in_a_path_is_still_a_uri(self):
        body = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\n_definst_/smil:ch.smil/chunklist.m3u8\n"
        self.assertEqual(up.next_hops(body), ["_definst_/smil:ch.smil/chunklist.m3u8"])


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def row(name, country="", tvg_id="", url=None):
    extinf = f'#EXTINF:-1 tvg-id="{tvg_id}" tvg-country="{country}",{name}'
    return extinf, url or f"https://cdn.example/{abs(hash((name, country, tvg_id)))}.m3u8"


class Dedupe(unittest.TestCase):

    def test_decorated_names_fold_into_the_sharpest(self):
        rows = [row("DR1"), row("DR1 Ⓖ"), row("DR1 (1080p) [Geo-blocked]"), row("DR2")]
        kept = up.dedupe(rows)
        self.assertEqual([up.channel_name(e) for e, _ in kept],
                         ["DR1 (1080p) [Geo-blocked]", "DR2"])

    def test_first_position_is_kept(self):
        kept = up.dedupe([row("B"), row("A (720p)"), row("A (1080p)")])
        self.assertEqual([up.channel_name(e) for e, _ in kept], ["B", "A (1080p)"])

    def test_per_country_line_ups_stay_apart(self):
        rows = [row("Rakuten Action", "United Kingdom", "GB1"),
                row("Rakuten Action", "Germany", "DE1"),
                row("Rakuten Action", "Germany", "DE2")]
        self.assertEqual(len(up.dedupe(rows)), 1)
        self.assertEqual(len(up.dedupe(rows, {"GB1", "DE1", "DE2"})), 2)

    def test_nameless_entries_are_all_kept(self):
        self.assertEqual(len(up.dedupe([row(""), row("")])), 2)


COUNTRIES = {"US": "United States", "DE": "Germany", "AL": "Albania", "DK": "Denmark"}
REGIONS = {"US": "Americas", "DE": "Europe", "AL": "Europe", "DK": "Europe"}


def enrich(extinf, meta=None, lang=None, area=None):
    return up.enrich(extinf, meta or {}, lang or {}, area or {}, set(), COUNTRIES, REGIONS)


class Placing(unittest.TestCase):
    CODES = {n.casefold(): c for c, n in COUNTRIES.items()}

    def test_a_one_country_source_vouches_for_its_channels(self):
        line = up.place('#EXTINF:-1 tvg-id="98ca" group-title="Sports",Unbeaten', "Roku Channel", self.CODES)
        out = enrich(line)
        self.assertIn('tvg-country="United States"', out)
        self.assertIn('tvg-region="Americas"', out)
        self.assertIn('group-title="Sports"', out)

    def test_a_group_that_names_a_country_becomes_the_country(self):
        line = up.place('#EXTINF:-1 tvg-id="DE9" group-title="Germany",Kino Klassiker',
                        "Samsung TV Plus", self.CODES)
        out = enrich(line)
        self.assertIn('tvg-country="Germany"', out)
        self.assertIn('group-title="Movies & Series"', out)

    def test_a_duration_does_not_hide_the_entry(self):
        line = up.place('#EXTINF:1600 tvg-id="x",Something', "Roku Channel", self.CODES)
        self.assertTrue(line.startswith('#EXTINF:-1 tvg-country="US"'))

    def test_hand_picked_entries_keep_their_own_attributes(self):
        line = ('#EXTINF:-1 tvg-region="Europe" tvg-country="Albania" tvg-language="Albanian" '
                'group-title="News",News 24')
        out = enrich(up.place(line, "extra/albanian", self.CODES))
        for attr in ('tvg-country="Albania"', 'tvg-language="Albanian"', 'group-title="News"'):
            self.assertIn(attr, out)

    def test_iptv_org_knowledge_wins_over_the_guess(self):
        meta = {"DR1.dk": {"category": "General", "country": "Denmark", "region": "Europe"}}
        out = enrich('#EXTINF:-1 tvg-id="DR1.dk@SD" group-title="Sports",DR1', meta)
        self.assertIn('group-title="General"', out)
        self.assertIn('tvg-country="Denmark"', out)

    def test_feed_broadcast_area_beats_the_channel_country(self):
        meta = {"7thHeaven.se": {"category": "Entertainment", "country": "Sweden", "region": "Europe"}}
        out = enrich('#EXTINF:-1 tvg-id="7thHeaven.se@DK",7th Heaven', meta, area={"7thHeaven.se@DK": ["DK"]})
        self.assertIn('tvg-country="Denmark"', out)


class GuessCategory(unittest.TestCase):

    def guess(self, group, name):
        return up.guess_category(f'#EXTINF:-1 group-title="{group}",{name}')

    def test_the_narrow_words_win(self):
        self.assertEqual(self.guess("", "Cartoon Classics"), "Kids & Family")
        self.assertEqual(self.guess("Sports", "Fight News"), "News")

    def test_group_and_name_both_count(self):
        self.assertEqual(self.guess("Crime", "Unsolved"), "Movies & Series")
        self.assertEqual(self.guess("", "Weather Now"), "News")

    def test_nothing_known_is_general(self):
        self.assertEqual(self.guess("", "&TV"), "General")

    def test_cartoons_for_grown_ups_are_neither_adult_nor_kids(self):
        self.assertEqual(self.guess("", "Adult Animation"), "Entertainment")
        self.assertEqual(self.guess("", "Adult Swim"), "Entertainment")

    def test_a_broadcaster_named_radio_is_not_music(self):
        self.assertEqual(self.guess("", "Radio Televizioni Shqiptar"), "General")


class Kodi(unittest.TestCase):

    def test_feed_suffix_is_dropped_for_the_guide(self):
        entries = [('#EXTINF:-1 tvg-id="DR1.dk@SD",DR1', "u"), ('#EXTINF:-1 tvg-id="X.dk",X', "v")]
        ids = [up.tvg_id(e) for e, _ in up.kodi_ready(entries)]
        self.assertEqual(ids, ["DR1.dk", "X.dk"])


class Validate(unittest.TestCase):

    def setUp(self):
        up.STATS.clear()   # validate() adds to it; each test counts its own run

    def test_retries_marks_and_moves(self):
        entries = [row("Ok", url="https://a/1"), row("Busy", url="https://a/2"),
                   row("Locked", url="https://a/3"), row("Gone", url="https://a/4"),
                   row("Jump", url="https://jmp/5")]
        answers = {"https://a/1": [("ok", "https://a/1")],
                   "https://a/2": [("unreachable", "https://a/2"), ("ok", "https://a/2")],
                   "https://a/3": [("restricted", "https://a/3")],
                   "https://a/4": [("unreachable", "https://a/4"), ("unreachable", "https://a/4")],
                   "https://jmp/5": [("ok", "https://cdn/5")]}
        seen = {"https://a/2", "https://a/4"}
        with mock.patch.object(up, "RETRY_PAUSE", 0), \
                mock.patch.object(up, "stream_status", lambda u, **kw: answers[u].pop(0)):
            kept = up.validate(entries, seen)
        self.assertEqual([u for _, u in kept], ["https://a/1", "https://a/2", "https://a/3", "https://cdn/5"])
        self.assertIn('tvg-geo="restricted"', kept[2][0])
        self.assertEqual((up.STATS["recovered"], up.STATS["dead"], up.STATS["moved"]), (1, 1, 1))

    def second_pass(self, entries, seen):
        asked = []

        def answer(url, timeout=None):
            asked.append((url, timeout))
            return "unreachable", url
        with mock.patch.object(up, "RETRY_PAUSE", 0), \
                mock.patch.object(up, "stream_status", answer):
            up.validate(entries, seen)
        return [a for a in asked[len(entries):]]

    def test_only_channels_from_the_last_list_are_retried(self):
        entries = [row("Was", url="https://a/1"), row("Never", url="https://a/2")]
        self.assertEqual(self.second_pass(entries, {"https://a/1"}),
                         [("https://a/1", up.RETRY_TIMEOUT)])

    def test_no_second_pass_without_a_last_list(self):
        entries = [row("A", url="https://a/1"), row("B", url="https://a/2")]
        self.assertEqual(self.second_pass(entries, set()), [])

    def test_a_channel_published_past_a_jump_is_known_by_its_id(self):
        # the playlist holds the stream's own address, not the jump's
        entries = [row("Jumped", tvg_id="Ch.us", url="https://jmp/1")]
        self.assertEqual(self.second_pass(entries, {"https://cdn/1", "Ch.us"}),
                         [("https://jmp/1", up.RETRY_TIMEOUT)])

    def test_an_empty_id_matches_nothing(self):
        entries = [row("NoId", url="https://a/1")]
        self.assertEqual(self.second_pass(entries, {"https://a/9"}), [])

    def test_ids_are_read_from_the_last_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "p.m3u8")
            with open(path, "w", encoding="utf-8") as f:
                f.write('#EXTM3U\n#EXTINF:-1 tvg-id="DR1.dk",DR1\nhttps://a/1\n'
                        '#EXTINF:-1 tvg-id="",X\nhttps://a/2\n')
            self.assertEqual(up.read_ids(path), {"DR1.dk"})
        self.assertEqual(up.read_ids(os.path.join(tmp, "gone.m3u8")), set())


class Publishing(unittest.TestCase):
    """main() must never replace a good playlist with a collapsed one."""

    def run_main(self, last_time, passing):
        entries = [row(f"Ch{i}", url=f"https://cdn.example/{i}.m3u8") for i in range(max(last_time, passing))]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(up, "ROOT", tmp):
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                up.write(up.PUBLISHED, entries[:last_time])
                before = read(up.PUBLISHED)
                with mock.patch.object(up, "load_metadata", return_value=({}, {}, {}, set(), {}, {})), \
                        mock.patch.object(up, "merge", return_value=(entries, {}, set())), \
                        mock.patch.object(up, "validate", return_value=entries[:passing]), \
                        mock.patch.object(up, "VALIDATE", True), mock.patch.object(up, "LIMIT", 0), \
                        mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": os.path.join(tmp, "summary.md")}):
                    try:
                        up.main()
                        exited = False
                    except SystemExit:
                        exited = True
                after = read(up.PUBLISHED)
                summary = os.path.exists("summary.md") and read("summary.md")
            finally:
                os.chdir(cwd)
        return exited, before == after, summary

    def test_a_collapse_is_not_published(self):
        exited, unchanged, _ = self.run_main(last_time=10, passing=5)
        self.assertTrue(exited)
        self.assertTrue(unchanged)

    def test_a_normal_build_is_published_with_a_summary(self):
        exited, unchanged, summary = self.run_main(last_time=10, passing=9)
        self.assertFalse(exited)
        self.assertFalse(unchanged)
        self.assertIn("Published in `playlist.m3u8` | 9", summary)

    def test_a_first_build_has_nothing_to_compare_with(self):
        with mock.patch.object(up, "MIN_KEPT", 0.6):
            exited, _, _ = self.run_main(last_time=0, passing=3)
        self.assertFalse(exited)


class Sources(unittest.TestCase):

    def test_every_source_has_a_unique_name(self):
        names = [n for n, _ in up.SOURCES]
        self.assertEqual(len(names), len(set(names)))

    def test_lists_kept_here_exist(self):
        for name, url in up.SOURCES:
            if "://" not in url:
                self.assertTrue(os.path.exists(os.path.join(up.ROOT, url)), url)

    def test_country_table_names_real_sources(self):
        names = {n for n, _ in up.SOURCES}
        self.assertLessEqual(set(up.SOURCE_COUNTRY) | up.GROUP_IS_COUNTRY, names)


if __name__ == "__main__":
    unittest.main()
