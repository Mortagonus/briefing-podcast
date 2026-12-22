#!/usr/bin/env python3
"""Publish Market Briefing audio episodes to the GitHub Pages podcast feed.

Usage:
    python3 tools/publish_podcast.py <repo_dir> <audio.m4a> [<audio.m4a> ...]

Each audio file must be named "Market Briefing YYYY.MM.DD (Audio).m4a".
Copies new episodes into episodes/ as YYYY-MM-DD.m4a, keeps only the KEEP
most recent, rewrites feed.xml and index.html. Committing is done by the
caller (orphan single commit + force push keeps the repo small).
"""
import datetime as dt
import email.utils
import filecmp
import html
import json
import os
import re
import shutil
import subprocess
import sys

KEEP = 5
BASE = "https://mortagonus.github.io/briefing-podcast"
TITLE = "Market Briefing (Audio)"
AUTHOR = "Eric Areiter"
DESC = ("Eric's daily Market Briefing as a two-host audio deep dive: the session, "
        "movers, earnings, research and sections. Private feed.")
NAME_RE = re.compile(r"Market Briefing (\d{4})\.(\d{2})\.(\d{2}) \(Audio\)\.m4a$")
# EXTRAS (Eric 2026-12-06): experimental side episodes, e.g. "Watchlist Ideas 2026.12.06 (Audio).m4a",
# published alongside the daily briefings without counting against the briefings' KEEP (the feed total is still capped by FEED_MAX).
EXTRA_RE = re.compile(r"Watchlist Ideas (\d{4})\.(\d{2})\.(\d{2}) \(Audio\)\.m4a$")
EXTRA_KEEP = 10
# FEED_MAX (Eric 2026-12-21): "Just keep the most recent 5 episodes in the public audio feed" -- briefings and extras
# together; the newest FEED_MAX by date stay, everything older is deleted from episodes/ and the history.
FEED_MAX = 5


def duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "json", path], capture_output=True, text=True, check=True).stdout
    return int(float(json.loads(out)["format"]["duration"]))


def hms(sec):
    return f"{sec // 3600:d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def main():
    repo, files = sys.argv[1], sys.argv[2:]
    ep_dir = os.path.join(repo, "episodes")
    os.makedirs(ep_dir, exist_ok=True)
    # REVISIONS: replacing an episode that already exists with different audio bumps its
    # revision, which gives it a new guid and enclosure URL so podcast apps fetch the new file
    # instead of replaying their cached copy. First publishes keep the original guid.
    rev_path = os.path.join(ep_dir, "revisions.json")
    revs = json.load(open(rev_path)) if os.path.exists(rev_path) else {}
    extra_meta_path = os.path.join(ep_dir, "extras.json")
    extra_meta = json.load(open(extra_meta_path)) if os.path.exists(extra_meta_path) else {}
    for f in files:
        mx = EXTRA_RE.search(os.path.basename(f))
        if mx:
            key = f"wl-{mx[1]}-{mx[2]}-{mx[3]}"
            shutil.copyfile(f, os.path.join(ep_dir, key + ".m4a"))
            extra_meta[key] = {"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
            continue
        m = NAME_RE.search(os.path.basename(f))
        if not m:
            sys.exit(f"bad name: {f}")
        dst = os.path.join(ep_dir, f"{m[1]}-{m[2]}-{m[3]}.m4a")
        if os.path.exists(dst) and not filecmp.cmp(f, dst, shallow=False):
            key = f"{m[1]}-{m[2]}-{m[3]}"
            old = revs.get(key, {"rev": 1})
            old = old if isinstance(old, dict) else {"rev": old}
            revs[key] = {"rev": old["rev"] + 1,
                         "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
        key = f"{m[1]}-{m[2]}-{m[3]}"
        now_utc = dt.datetime.now(dt.timezone.utc)
        stamp = dt.datetime(int(m[1]), int(m[2]), int(m[3]), 16, 30,
                            tzinfo=dt.timezone(dt.timedelta(hours=-8)))
        if key not in revs and stamp > now_utc:
            # published before 4:30 PM PT: keep the real time, because podcast apps can
            # hide an episode whose pubDate is still in the future (2026-12-19)
            revs[key] = {"rev": 1, "at": now_utc.isoformat(timespec="seconds")}
        shutil.copyfile(f, dst)

    eps = sorted(e for e in os.listdir(ep_dir) if re.match(r"\d{4}-\d{2}-\d{2}\.m4a$", e))
    for old in eps[:-KEEP]:
        os.remove(os.path.join(ep_dir, old))
    eps = eps[-KEEP:]
    revs = {k: v for k, v in revs.items() if f"{k}.m4a" in eps}
    with open(rev_path, "w") as fh:
        json.dump(revs, fh, indent=1, sort_keys=True)

    extras = sorted(e for e in os.listdir(ep_dir) if re.match(r"wl-\d{4}-\d{2}-\d{2}\.m4a$", e))
    for old in extras[:-EXTRA_KEEP]:
        os.remove(os.path.join(ep_dir, old))
    extras = extras[-EXTRA_KEEP:]
    extra_meta = {k: v for k, v in extra_meta.items() if f"{k}.m4a" in extras}
    with open(extra_meta_path, "w") as fh:
        json.dump(extra_meta, fh, indent=1, sort_keys=True)

    combined = sorted([(e[:10], 1, e) for e in eps] + [(e[3:13], 0, e) for e in extras], reverse=True)
    for _, _, old in combined[FEED_MAX:]:
        os.remove(os.path.join(ep_dir, old))
    keep = {e for _, _, e in combined[:FEED_MAX]}
    eps = [e for e in eps if e in keep]
    extras = [e for e in extras if e in keep]
    revs = {k: v for k, v in revs.items() if f"{k}.m4a" in eps}
    extra_meta = {k: v for k, v in extra_meta.items() if f"{k}.m4a" in extras}
    with open(rev_path, "w") as fh:
        json.dump(revs, fh, indent=1, sort_keys=True)
    with open(extra_meta_path, "w") as fh:
        json.dump(extra_meta, fh, indent=1, sort_keys=True)

    items, rows = [], []
    dated = []   # (pub, item, row) -- briefings and extras merged newest first
    for e in extras:
        p = os.path.join(ep_dir, e)
        d = dt.date.fromisoformat(e[3:13])
        at = extra_meta.get(e[:-4], {}).get("at")
        pub = dt.datetime.fromisoformat(at) if at else dt.datetime(
            d.year, d.month, d.day, 15, 30, tzinfo=dt.timezone(dt.timedelta(hours=-8)))
        title = f"Watchlist Ideas (experimental) — {d.strftime('%a %b')} {d.day}, {d.year}"
        secs = duration(p)
        item = f"""    <item>
      <title>{html.escape(title)}</title>
      <description>{html.escape('Experimental: two hosts debate bullish vs bearish stock and January 2028 LEAPS ideas from the Seeking Alpha watchlist for the coming week. Research discussion, not personal advice.')}</description>
      <enclosure url="{BASE}/episodes/{e}" length="{os.path.getsize(p)}" type="audio/x-m4a"/>
      <guid isPermaLink="false">{e[:-4]}</guid>
      <pubDate>{email.utils.format_datetime(pub)}</pubDate>
      <itunes:duration>{hms(secs)}</itunes:duration>
      <itunes:episodeType>bonus</itunes:episodeType>
      <itunes:explicit>false</itunes:explicit>
    </item>"""
        dated.append((pub, item, f'<li><a href="episodes/{e}">{html.escape(title)}</a> · {hms(secs)}</li>'))
    for e in reversed(eps):
        p = os.path.join(ep_dir, e)
        d = dt.date.fromisoformat(e[:10])
        # publish time: 4:30 PM Pacific on the edition date (stable, ordered)
        pub = dt.datetime(d.year, d.month, d.day, 16, 30,
                          tzinfo=dt.timezone(dt.timedelta(hours=-8)))
        title = f"Market Briefing — {d.strftime('%a %b')} {d.day}, {d.year}"
        rv = revs.get(e[:10], {"rev": 1})
        rv = rv if isinstance(rv, dict) else {"rev": rv}
        if rv["rev"] > 1:
            # a replaced episode carries its real replacement time and says so in the title,
            # so the app's list shows it as the newer file (the 4:30 PM PT stamp hid the swap)
            title += " (updated)"
            if rv.get("at"):
                pub = dt.datetime.fromisoformat(rv["at"])
        elif rv.get("at"):
            pub = dt.datetime.fromisoformat(rv["at"])
        rev = rv["rev"]
        url = f"{BASE}/episodes/{e}" + (f"?v={rev}" if rev > 1 else "")
        guid = f"market-briefing-{e[:10]}" + (f"-r{rev}" if rev > 1 else "")
        secs = duration(p)
        items.append(f"""    <item>
      <title>{html.escape(title)}</title>
      <description>{html.escape('Audio edition of the ' + d.strftime('%Y.%m.%d') + ' Market Briefing.')}</description>
      <enclosure url="{url}" length="{os.path.getsize(p)}" type="audio/x-m4a"/>
      <guid isPermaLink="false">{guid}</guid>
      <pubDate>{email.utils.format_datetime(pub)}</pubDate>
      <itunes:duration>{hms(secs)}</itunes:duration>
      <itunes:episodeType>full</itunes:episodeType>
      <itunes:explicit>false</itunes:explicit>
    </item>""")
        rows.append(f'<li><a href="episodes/{e}">{html.escape(title)}</a> · {hms(secs)}</li>')
        dated.append((pub, items.pop(), rows.pop()))
    dated.sort(key=lambda x: x[0], reverse=True)
    items = [x[1] for x in dated]
    rows = [x[2] for x in dated]

    now = email.utils.format_datetime(dt.datetime.now(dt.timezone.utc))
    feed = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>{TITLE}</title>
    <link>{BASE}/</link>
    <atom:link href="{BASE}/feed.xml" rel="self" type="application/rss+xml"/>
    <language>en-us</language>
    <description>{html.escape(DESC)}</description>
    <lastBuildDate>{now}</lastBuildDate>
    <itunes:author>{AUTHOR}</itunes:author>
    <itunes:summary>{html.escape(DESC)}</itunes:summary>
    <itunes:image href="{BASE}/cover.jpg"/>
    <itunes:category text="Business"><itunes:category text="Investing"/></itunes:category>
    <itunes:explicit>false</itunes:explicit>
    <itunes:type>episodic</itunes:type>
    <itunes:block>Yes</itunes:block>
    <itunes:owner><itunes:name>{AUTHOR}</itunes:name></itunes:owner>
{chr(10).join(items)}
  </channel>
</rss>
"""
    with open(os.path.join(repo, "feed.xml"), "w") as fh:
        fh.write(feed)
    with open(os.path.join(repo, "index.html"), "w") as fh:
        fh.write(f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="robots" content="noindex,nofollow"><title>{TITLE}</title></head>
<body style="font-family:system-ui;max-width:640px;margin:40px auto">
<h1>{TITLE}</h1><p>Feed: <a href="feed.xml">{BASE}/feed.xml</a></p>
<ul>{''.join(rows)}</ul></body></html>
""")
    with open(os.path.join(repo, "robots.txt"), "w") as fh:
        fh.write("User-agent: *\nDisallow: /\n")
    open(os.path.join(repo, ".nojekyll"), "w").close()
    print("episodes:", ", ".join(eps), "| extras:", ", ".join(extras))


if __name__ == "__main__":
    main()
