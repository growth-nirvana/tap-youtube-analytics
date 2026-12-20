# tap-youtube-analytics (Growth Nirvana `aria` fork)

A [Singer](https://singer.io) tap for a YouTube channel's analytics, with
[Fivetran's YouTube Analytics](https://fivetran.com/docs/connectors/applications/youtube-analytics) tables and
columns. Forked from singer-io/tap-youtube-analytics 0.2.1; this fork's work is on the `aria` branch (tags
`v*-aria.*`), `master` stays singer-io's. Aria (aria-singer-taps, connector `youtube_analytics`) installs a tag.

## Config

| Key | |
|---|---|
| `client_id`, `client_secret`, `refresh_token` | A Google OAuth client and a refresh token signed in with `https://www.googleapis.com/auth/yt-analytics.readonly` and `https://www.googleapis.com/auth/youtube.readonly` |
| `channel_ids` | The channels to sync (a list or comma-separated). A YouTube sign-in is one channel's: reports and audience retention are read for that channel |
| `start_date` | First day (`YYYY-MM-DD`) |
| `end_date` | Optional last day (a run with one keeps its report bookmarks) |
| `audience_retention_first_days` | Days of audience retention on a channel's first run (7) |
| `audience_retention_video_days` | Videos uploaded in this many days get audience retention (90) |
| `user_agent` | Optional |

Discovery makes no API call.

## Streams

Reporting API (bulk daily reports, one row per dimension combination and day; key `dimensions_hash_key` +
`date`): `channel_basic`, `channel_province`, `channel_playback_location`, `channel_traffic_source`,
`channel_device_os`, `channel_demographics`, `channel_sharing_service`, `channel_annotations`, `channel_cards`,
`channel_end_screens`, `channel_subtitles`, `channel_combined`, `channel_reach_basic`, `channel_reach_combined`,
`playlist_basic`, `playlist_province`, `playlist_playback_location`, `playlist_traffic_source`,
`playlist_device_os`, `playlist_combined`. Each uses the newest version of its report type YouTube offers the
channel and creates the reporting job when there is none: YouTube then makes reports for the job's day and the 30
days before within 48 hours, and keeps each report 60 days. Only each day's latest report is read (a backfill
report replaces its day), and the days a run writes always run without a gap from the first changed day to the
last, so replacing a channel's rows between its first and last written day replaces only days that were read
again. Coded dimensions (`device_type`, `traffic_source_type`, ...) stay the integers YouTube sends.

Data API, read whole every run: `channels`, `videos` (from the uploads playlist), `playlists`, `playlist_items`,
`comments` (every thread and reply). Columns flattened as Fivetran's (`snippet_title`, `statistics_view_count`).

Analytics API: `audience_retention` (channel, video, day, `elapsed_video_time_ratio`).

Every table has `channel_id`.

Not read: captions (need `youtube.force-ssl`), content owner and system-managed reports (need a content owner).

## Logs

`REQUEST FAILED {json}` (the request given up on: stream, channel as `account_id`, HTTP status, Google's reason),
`YOUTUBE NOTICE {json}` (reporting job created, days skipped, channel unavailable), `ARIA {json}` progress. No
token, secret or record value is logged.

## Tests

```
pip install . pytest && python -m pytest -q tests/unittests
```
