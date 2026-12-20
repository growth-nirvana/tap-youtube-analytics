"""Sync the selected streams, one at a time, in a fixed order: metadata first (the channel and
its uploads are listed once and shared), then the reports, then audience retention."""

from __future__ import annotations

from typing import Any, Callable, Dict, List

import singer

from tap_youtube_analytics.analytics import sync_audience_retention
from tap_youtube_analytics.client import ApiError, Client
from tap_youtube_analytics.context import Run
from tap_youtube_analytics.data_api import Channels, sync_channels, sync_comments, sync_playlist_items, sync_playlists, sync_videos
from tap_youtube_analytics.definitions import REPORTS, STREAMS
from tap_youtube_analytics.notices import request_failed
from tap_youtube_analytics.reports import ReportCatalog, sync_report

LOGGER = singer.get_logger()


def selected_streams(catalog: Any) -> List[str]:
    chosen = set()
    for entry in catalog.streams:
        mdata = singer.metadata.to_map(entry.metadata)
        if singer.metadata.get(mdata, (), "selected") or entry.is_selected():
            chosen.add(entry.tap_stream_id)
    return [s for s in STREAMS if s in chosen]


def sync(client: Client, config: Dict[str, Any], catalog: Any, state: Dict[str, Any]) -> Run:
    run = Run(client, config, state, catalog)
    channels = Channels(run)
    reports = ReportCatalog(run)
    data: Dict[str, Callable[[Run, Channels], None]] = {
        "channels": sync_channels,
        "videos": sync_videos,
        "playlists": sync_playlists,
        "playlist_items": sync_playlist_items,
        "comments": sync_comments,
        "audience_retention": sync_audience_retention,
    }
    streams = selected_streams(catalog)
    LOGGER.info("selected streams: %s; channels: %s", ", ".join(streams), ", ".join(run.channel_ids))
    for stream in streams:
        LOGGER.info("Beginning sync of '%s'", stream)
        # The table exists from the first run even when YouTube has nothing for it yet.
        run.write_schema(stream)
        try:
            if stream in REPORTS:
                sync_report(run, reports, stream)
            else:
                data[stream](run, channels)
        except ApiError as exc:
            # Listings shared by every channel (channels.list, reportTypes, jobs) name the one
            # channel when the connection has only one.
            if not getattr(exc, "reported", False):
                request_failed(exc, stream, run.channel_ids[0] if len(run.channel_ids) == 1 else None)
            raise
        LOGGER.info("Finished sync of '%s': %s rows", stream, run.counts.get(stream, 0))
    singer.write_state(run.state)
    LOGGER.info("requests made: %s", client.requests_made)
    return run
