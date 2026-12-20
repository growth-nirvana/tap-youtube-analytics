# Changelog

## 0.2.1+aria.1 (tag v0.2.1-aria.1, branch `aria`)
  * Fivetran's YouTube Analytics tables and columns: 20 channel, reach and playlist reports (Reporting API) with
    their own columns and Fivetran's types (coded dimensions kept as integers), channels, videos, playlists and
    comments flattened like Fivetran's (snippet_title, statistics_view_count, ...), audience_retention (Analytics
    API), playlist_items; `channel_id` on every table. Content owner and system-managed reports dropped (they need
    a content owner sign-in); captions need youtube.force-ssl and are not read.
  * Reports: the newest version of each report type the channel is offered, its job created when missing (a
    notice says reports come within 48 hours); only each day's latest report (backfills replace their day); the
    days written run without a gap from the first changed day to the last, so a load that replaces a channel's
    first..last day replaces only days read again; a report that fails to download fails the stream.
  * Videos from the uploads playlist (1 quota unit a page) instead of search.list (100); every run reads the
    metadata whole. Daily quota (quotaExceeded) is not retried; 429, 5xx and rate limits are.
  * Static discovery (no API call); `REQUEST FAILED {json}` lines naming the channel, `YOUTUBE NOTICE {json}`
    lines, `ARIA` progress lines; no token or secret is ever logged.

## 0.2.1
  * Sync update: made reporting stream incremental bookmarks inclusive by shifting `create_time` filtering back by 1 microsecond.

## 0.2.0
  * Streams the credentials cannot access are now excluded from the catalog during discovery instead of failing the entire discover run. [#16](https://github.com/singer-io/tap-youtube-analytics/pull/16)
  * Refactored discovery to a centralized access-check flow and added/updated unit tests for access checks and stream pruning.

## 0.1.0
  * Tap refactoring
  * Fixes dependabot issues
  * Updated dependencies to latest versions: requests==2.33.1, singer-python==6.8.0, pylint==4.0.5
  * Adds `parent-tap-stream-id` as discoverable metadata

## 0.0.1
  * Initial commit
