# MOLL∆ Television

A self-updating playlist of free, public TV channels — and, more to the point,
a workflow that throws away the ones that don't work.

Anyone can merge a few public m3u files. The problem is that roughly half the
streams in them can't play in a web browser at all, so a visitor clicks a
channel and gets nothing, with no explanation. This repo exists to fix that
part. Every 12 hours a GitHub Action merges the sources, fills in the missing
metadata, tests every stream, and publishes only the ones that answered.

Watch it at [molle.me/tv.html](https://molle.me/tv.html).

## What is where

| Path | What it is |
|---|---|
| `playlist.m3u8`, `playlist-all.m3u8`, `playlist-kodi.m3u8` | The output, rebuilt every 12 hours. They stay at the top level: players and embedders point at these addresses. |
| `scripts/update_playlist.py` | The build: merge, enrich, test, publish. |
| `scripts/discover_sources.py` | The weekly source check. |
| `extra/` | Hand-picked channels the public lists miss. |
| `site/tv.html` | The page at molle.me/tv.html. The live copy on the web host is uploaded from here. |
| `tests/` | Offline tests. They run before every build. |
| `.github/workflows/` | `refresh.yml` builds the playlists, `discover.yml` checks the sources. |

## The three playlists

| File | Channels | For |
|---|---|---|
| `playlist.m3u8` | verified | **Web pages.** Every channel was reachable over https with open CORS at build time. This is the one to embed. |
| `playlist-all.m3u8` | everything | **VLC, TiviMate.** Native players don't care about https or CORS, so they can play a great deal more. |
| `playlist-kodi.m3u8` | everything | **Kodi.** The same channels, with ids a TV guide can match — see [Kodi](#kodi). |

All are deduplicated and carry `group-title`, `tvg-country`, `tvg-region` and
`tvg-language` on every entry. The two native-player lists also keep the
`#EXTVLCOPT:http-user-agent` / `http-referrer` lines some channels need.

## Kodi

1. Install **PVR IPTV Simple Client** (Add-ons → Install from repository →
   PVR clients).
2. Set *M3U → Location* to *Remote path* and the URL to
   `https://raw.githubusercontent.com/molle-me/tv/main/playlist-kodi.m3u8`.
3. That's it: the guide comes along. The playlist header names
   `https://iptv-epg.org/files/epg-dk.xml.gz`, which IPTV Simple uses whenever
   the add-on has no EPG location of its own.

The header holds one guide, and it is the Danish one — IPTV Simple reads only
the first url there. For another country, put its file from
[iptv-epg.org](https://iptv-epg.org) (`epg-se.xml.gz`, `epg-de.xml.gz`, …)
under *EPG → XMLTV URL*; on Kodi 20 or later, add an extra add-on instance per
country. `playlist-all.m3u8` won't find a guide in Kodi: its ids name the feed
(`DR1.dk@SD`) and guides name the channel (`DR1.dk`).

## Where the channels come from

| Source | Adds |
|---|---|
| [iptv-org](https://github.com/iptv-org/iptv) | The bulk, worldwide, and the metadata everything else is filed by |
| [Free-TV/IPTV](https://github.com/Free-TV/IPTV) | Free-to-air channels, curated by country |
| [TDTChannels](https://www.tdtchannels.com) | Spain |
| [M3UPT](https://m3upt.com) | Portugal |
| [Nexonic](https://github.com/nexonic-technologies/nexonic-iptv) | Mixed, worldwide |
| Samsung TV Plus, Roku Channel, via [BuddyChewChew](https://github.com/BuddyChewChew/app-m3u-generator) | Free ad-supported channels. Samsung TV Plus plays only in apps. |
| [i.mjh.nz](https://i.mjh.nz) | Australian and New Zealand free-to-air |
| [german-tv-m3u](https://github.com/josxha/german-tv-m3u) | German public broadcasters, regional and local |
| [OpenIPTVItaly](https://github.com/xN1ckuz/OpenIPTVItaly) | Italian national and regional channels |
| `extra/` | Hand-picked: Albanian-language channels so far |

Channels iptv-org knows are filed by its data. The free ad-supported services
use ids of their own, so their country comes from the source itself and the
genre is read from the channel's name and group.

To add a hand-picked channel, put it in a file under `extra/` with its
`tvg-country`, `tvg-region`, `tvg-language` and `group-title` filled in, and
list the file in `SOURCES`. It is tested like everything else and drops out
by itself when it stops answering.

## Use it on your own site

```html
<script src="https://cdn.jsdelivr.net/npm/hls.js@1.7.4/dist/hls.min.js"
        integrity="sha384-p9vgU/7IYJWd3I4STrtqxqR/2cAQlhIX7D/HrTnIMEjjcUox165b7se7sxmm3zDg"
        crossorigin="anonymous"></script>
<video id="tv" controls playsinline></video>
<script>
  const PLAYLIST =
    'https://raw.githubusercontent.com/molle-me/tv/main/playlist.m3u8';

  fetch(PLAYLIST).then(r => r.text()).then(text => {
    const lines = text.split('\n');
    const channels = [];
    for (let i = 0; i < lines.length; i++) {
      if (!lines[i].startsWith('#EXTINF')) continue;
      const name = lines[i].split(',').pop().trim();
      const url  = (lines[i + 1] || '').trim();
      const attr = k => (lines[i].match(new RegExp(k + '="([^"]*)"')) || [])[1] || '';
      if (url.startsWith('http')) {
        channels.push({ name, url, country: attr('tvg-country'),
                        region: attr('tvg-region'), group: attr('group-title') });
      }
    }
    // channels[] is now ready to filter by region, country or group
    play(channels[0].url);
  });

  function play(url) {
    const video = document.getElementById('tv');
    if (Hls.isSupported()) {
      const hls = new Hls();
      hls.loadSource(url);
      hls.attachMedia(video);
      hls.on(Hls.Events.MANIFEST_PARSED, () => video.play().catch(() => {}));
    } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
      video.src = url;                       // Safari plays HLS natively
    }
  }
</script>
```

Point a region dropdown at `tvg-region` (five continents), a country dropdown
at `tvg-country`, and a genre dropdown at `group-title` (ten categories). That
is the whole navigation — no other setup, no server, no API key.

## Why a channel gets dropped

`stream_status()` in `scripts/update_playlist.py` is the whole policy, and
each rule is a real failure that used to reach visitors:

1. **Not https.** An `http://` stream is blocked as mixed content on any https
   page. Nothing in the page can override this — it is enforced by the browser
   itself. Retrying those over https recovers about 5%, so it isn't worth it.
   They stay in `playlist-all.m3u8`, where VLC plays them happily.
2. **CORS that doesn't allow you.** hls.js fetches over XHR, so a stream needs
   `Access-Control-Allow-Origin`. `*` works for everyone, and so does a server
   that echoes back whichever origin asked. One pinned to somebody else's
   origin — Pluto returns `http://pluto.tv` — is useless to every embedder.
3. **`http://` inside the manifest.** A playlist can answer `200` over https
   and still point every variant at `http://`. The failure then lands one hop
   later, where it looks like nothing happened at all.
4. **Not a playlist.** A `200` that turns out to be an HTML error page, a DASH
   manifest or a raw transport stream is no use to hls.js.
5. **A broken next hop.** The check follows the playlist the way the player
   will: the first variant of a master playlist, or the newest segment of a
   media playlist (fetched for one kilobyte). Rules 2–3 apply there too.
6. **A redirect without CORS.** The browser runs the CORS check on every
   response, redirects included. jmp2.uk, which fronts every Roku and Samsung
   TV Plus channel and many of iptv-org's, answers with a bare `302`, so the
   stream behind it never loads however open it is. When the stream itself
   passes, `playlist.m3u8` gets the stream's own address instead. Only a plain
   address is used: one with a query string usually carries a session that
   would be stale long before the next build. The app lists keep the
   original address, which native players follow without a fuss.

**One failure is not a verdict.** A channel that was in the last
`playlist.m3u8` and now times out, resets or answers `408`, `425`, `429` or a
`5xx` gets a second attempt twenty seconds after the first pass, with a 15 s
timeout instead of 8 s; only a stream that fails both is dropped. A `404` is an
answer and is not retried. Neither is a stream that was not on the list last
time: thousands of hosts in the sources are simply gone, and asking each of
them twice would add minutes to every build.

**Geo-restricted channels are kept, not dropped.** The build runs on a GitHub
runner in the United States; your visitors are somewhere else. A stream that
answers `401`, `403` or `451` is not dead — it simply won't serve *that
machine*. DR1 and DR2 refuse the runner and answer `200` on a home connection, and
an earlier version of this check deleted them for it. Those channels stay in
the list carrying `tvg-geo="restricted"`, so a player can tell the visitor a
channel may need to be watched from its home country instead of pretending it
doesn't exist. The same goes for broadcasters that answer `200` with a "not
available in your country" clip instead of refusing — they are recognised by
the clip they redirect to.

The retry, the geo-block decoys and the one-hop-deeper check are ideas taken
from [Free-TV/IPTV](https://github.com/Free-TV/IPTV)'s `check_channels.py` and
[Romaxa55/world_ip_tv](https://github.com/Romaxa55/world_ip_tv); the code here
is our own.

## When a build goes wrong

A build that fails publishes nothing, and the playlists from the last good
build stay up. It fails on purpose when:

- **the tests fail.** They run offline in seconds, before any network work.
- **iptv-org's metadata does not load.** Publishing without it would file
  every channel under "General" with no country.
- **the tested list collapses.** If fewer than 60% of the channels in the
  last `playlist.m3u8` pass, the runner's network is the likelier culprit. A
  run started by hand can lower the bar with its `min_kept` input, or turn it
  off with `0`.

Each run writes a summary on its page in the Actions tab: how many channels
were merged, tested, kept as geo-restricted, dropped, retried, published, and
how many came and went since the last build, by genre.

## Keeping the sources honest: the source scout

The build only merges what is in `SOURCES`. `scripts/discover_sources.py`, run
by the weekly **Discover Sources** workflow (Mondays 05:41 UTC, or on demand),
looks after that list:

1. **Health-check every existing source.** Two sources once 404'd silently for
   weeks and the list shrank by half before anyone noticed. A source that does
   not answer with a playlist now fails the run, and GitHub mails the owner.
2. **Score candidates.** Each candidate in `CANDIDATES` is fetched, compared
   against the channels we already have, and probe-tested on a sample of its
   streams. One that adds at least 40 new URLs, of which at least 30% of a
   sample answer, is reported as worth adding. A person then moves it into
   `SOURCES` with its numbers, the way the ones there now got in.
3. **Nothing is changed automatically.** A source that is down this week may
   be back next week, and validation already protects the published playlists.

To suggest a source, add its URL to `CANDIDATES` in
`scripts/discover_sources.py`. The sources tried and turned down are listed
there too, with the reason, so nobody tries them again for nothing.

## Running it yourself

```bash
pip install -r requirements.txt
python -m unittest discover -s tests   # offline, seconds
python scripts/update_playlist.py
```

| Variable | Default | |
|---|---|---|
| `VALIDATE` | `1` | `0` skips validation — much faster when you only want to see the merge |
| `VALIDATE_WORKERS` | `64` | parallel requests |
| `VALIDATE_TIMEOUT` | `8` | seconds per stream |
| `VALIDATE_LIMIT` | `0` | cap the number checked, for quick local runs |
| `VALIDATE_RETRY_PAUSE` | `20` | seconds before unreachable streams from the last list get their second try |
| `VALIDATE_RETRY_TIMEOUT` | `15` | seconds per stream on that second try |
| `MIN_KEPT` | `0.6` | refuse to publish below this share of the last tested list; `0` turns it off |

A full validated build takes a while — it opens one request per stream.

## Legal

This merges playlists of streams that broadcasters publish freely and
publicly. It hosts no video and circumvents nothing. Check what applies where
you are before redistributing, and don't add sources for paid services.

## License

Apache 2.0
