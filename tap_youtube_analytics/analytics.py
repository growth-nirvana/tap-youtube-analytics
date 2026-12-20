"""audience_retention: how much of each recent video viewers watched, by point in the video
(YouTube Analytics API, elapsedVideoTimeRatio), one row per channel, video, day and ratio.

As Fivetran does: videos uploaded in the last `audience_retention_video_days` (90) and days up to
three days ago (YouTube Analytics settles a few days late). Each run reads the days after the
channel's bookmark (the first run, the last `audience_retention_first_days` of them, 7), at most 31
days a run, one request per video and day. Days are only ever read once, so a run's days for a
channel were never written before.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Dict, List

from singer import get_logger

from tap_youtube_analytics.client import ANALYTICS_API, ApiError
from tap_youtube_analytics.context import Run, convert, dig, parse_day, parse_time
from tap_youtube_analytics.data_api import Channels, _playlist_items, _uploads
from tap_youtube_analytics.notices import notice, progress, request_failed

LOGGER = get_logger()
SETTLE_DAYS = 3
MAX_DAYS = 31


def sync_audience_retention(run: Run, channels: Channels) -> None:
    stream = "audience_retention"
    channel = run.own_channel()
    if not channel or (run.channel_ids and channel not in run.channel_ids):
        notice("channel_not_signed_in", stream, channel or None, "Audience retention is read for the channel that signed in only.")
        return
    try:
        last = run.end_date if run.config.get("end_date") else run.today - timedelta(days=SETTLE_DAYS)
        last = min(last, run.today - timedelta(days=SETTLE_DAYS))
        done = parse_day(run.bookmark(stream, channel).get("date"))
        first_days = int(run.config.get("audience_retention_first_days") or 7)
        first = done + timedelta(days=1) if done else last - timedelta(days=first_days - 1)
        first = max(first, run.start_date, last - timedelta(days=MAX_DAYS - 1))
        if first > last:
            LOGGER.info("%s: nothing new for channel %s (read to %s)", stream, channel, done)
            return
        video_days = int(run.config.get("audience_retention_video_days") or 90)
        since = run.today - timedelta(days=video_days)
        uploads = _uploads(channels, channel)
        videos: List[tuple[str, Any]] = []
        for item in _playlist_items(run, uploads, "contentDetails") if uploads else []:
            published = parse_time(dig(item, "contentDetails.videoPublishedAt"))
            video = dig(item, "contentDetails.videoId")
            if video and published and published.date() >= since:
                videos.append((str(video), published.date()))
        days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
        fields = run.selected_fields(stream)
        asked = 0
        total = sum(1 for _v, p in videos for d in days if d >= p)
        for video, published in videos:
            for day in days:
                if day < published:
                    continue
                body = run.client.get_json(
                    f"{ANALYTICS_API}/reports",
                    {
                        "ids": "channel==MINE",
                        "startDate": day.isoformat(),
                        "endDate": day.isoformat(),
                        "metrics": "audienceWatchRatio,relativeRetentionPerformance",
                        "dimensions": "elapsedVideoTimeRatio",
                        "filters": f"video=={video}",
                    },
                )
                asked += 1
                names = [h.get("name") for h in body.get("columnHeaders") or []]
                for row in body.get("rows") or []:
                    values: Dict[str, Any] = dict(zip(names, row))
                    record = {
                        "channel_id": channel,
                        "video_id": video,
                        "date": day.isoformat(),
                        "elapsed_video_time_ratio": None if values.get("elapsedVideoTimeRatio") is None else str(values["elapsedVideoTimeRatio"]),
                        "audience_watch_ratio": convert(values.get("audienceWatchRatio"), "number", "audience_watch_ratio"),
                        "relative_retention_performance": convert(values.get("relativeRetentionPerformance"), "number", "relative_retention_performance"),
                    }
                    run.write(stream, record, fields)
                if asked % 50 == 0:
                    progress(stream, asked, total, "requests")
        LOGGER.info("%s: %s videos x %s day(s) (%s to %s), %s requests for channel %s", stream, len(videos), len(days), first, last, asked, channel)
        if not run.config.get("end_date"):
            run.set_bookmark(stream, channel, {"date": last.isoformat()})
    except ApiError as exc:
        request_failed(exc, stream, channel)
        raise
