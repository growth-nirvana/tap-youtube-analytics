"""Data API streams: channels, videos, playlists, playlist_items, comments.

Each is read whole for every channel on every run (they change in place: titles, counts,
privacy), so a run's rows replace the channel's rows. Quota: the Data API charges 1 unit per
list call (50 items, 100 for comments); videos come from the channel's uploads playlist
(playlistItems.list), never search.list (100 units a call). A request YouTube refuses for one
channel fails with a REQUEST FAILED line naming it, so the run can set that channel aside.
"""

from __future__ import annotations

from typing import Any, Dict, Iterator, List, Optional

from singer import get_logger

from tap_youtube_analytics.client import DATA_API, ApiError
from tap_youtube_analytics.context import Run, convert, dig
from tap_youtube_analytics.definitions import CHANNEL_PARTS, DATA_STREAMS, PLAYLIST_PARTS, VIDEO_PARTS
from tap_youtube_analytics.notices import notice, request_failed

LOGGER = get_logger()
PAGE = 50


def to_record(stream: str, resource: Dict[str, Any]) -> Dict[str, Any]:
    columns, _keys = DATA_STREAMS[stream]
    return {name: convert(dig(resource, path), kind, name) for name, (path, kind) in columns.items()}


class Channels:
    """channels.list for the connection's channels, kept for the other streams (uploads playlist)."""

    def __init__(self, run: Run) -> None:
        self.run = run
        self._listed: Optional[Dict[str, Dict[str, Any]]] = None

    def listed(self) -> Dict[str, Dict[str, Any]]:
        if self._listed is None:
            self._listed = {}
            ids = self.run.channel_ids
            for start in range(0, len(ids), PAGE):
                chunk = ids[start : start + PAGE]
                body = self.run.client.get_json(f"{DATA_API}/channels", {"part": CHANNEL_PARTS, "id": ",".join(chunk), "maxResults": PAGE})
                for item in body.get("items") or []:
                    if item.get("id"):
                        self._listed[str(item["id"])] = item
            for missing in [c for c in ids if c not in self._listed]:
                notice("channel_unavailable", "channels", missing, "YouTube doesn't return this channel to the sign-in (deleted, or no longer reachable); its rows were left as they were.")
        return self._listed


def _uploads(channels: Channels, channel_id: str) -> Optional[str]:
    return dig(channels.listed().get(channel_id) or {}, "contentDetails.relatedPlaylists.uploads")


def _playlist_items(run: Run, playlist_id: str, part: str) -> Iterator[Dict[str, Any]]:
    try:
        yield from run.client.pages(f"{DATA_API}/playlistItems", {"part": part, "playlistId": playlist_id, "maxResults": PAGE})
    except ApiError as exc:
        # A channel with no uploads has no uploads playlist (404 playlistNotFound).
        if exc.status == 404:
            return
        raise


def _playlists(run: Run, channel_id: str) -> Iterator[Dict[str, Any]]:
    # The sign-in's own channel: mine=true, so private and unlisted playlists come too.
    params: Dict[str, Any] = {"part": PLAYLIST_PARTS, "maxResults": PAGE}
    if channel_id == run.own_channel():
        params["mine"] = "true"
    else:
        params["channelId"] = channel_id
    yield from run.client.pages(f"{DATA_API}/playlists", params)


def sync_channels(run: Run, channels: Channels) -> None:
    fields = run.selected_fields("channels")
    for channel_id, item in channels.listed().items():
        run.write("channels", to_record("channels", item), fields)


def sync_videos(run: Run, channels: Channels) -> None:
    fields = run.selected_fields("videos")
    for channel_id in channels.listed():
        try:
            uploads = _uploads(channels, channel_id)
            if not uploads:
                continue
            ids = [str(dig(i, "contentDetails.videoId")) for i in _playlist_items(run, uploads, "contentDetails") if dig(i, "contentDetails.videoId")]
            ids = list(dict.fromkeys(ids))
            written = 0
            for start in range(0, len(ids), PAGE):
                body = run.client.get_json(f"{DATA_API}/videos", {"part": VIDEO_PARTS, "id": ",".join(ids[start : start + PAGE]), "maxResults": PAGE})
                for item in body.get("items") or []:
                    record = to_record("videos", item)
                    record["channel_id"] = record.get("channel_id") or channel_id
                    run.write("videos", record, fields)
                    written += 1
            LOGGER.info("videos: %s of %s uploads for channel %s", written, len(ids), channel_id)
        except ApiError as exc:
            request_failed(exc, "videos", channel_id)
            raise


def sync_playlists(run: Run, channels: Channels) -> None:
    fields = run.selected_fields("playlists")
    for channel_id in channels.listed():
        try:
            for item in _playlists(run, channel_id):
                record = to_record("playlists", item)
                record["channel_id"] = record.get("channel_id") or channel_id
                run.write("playlists", record, fields)
        except ApiError as exc:
            request_failed(exc, "playlists", channel_id)
            raise


def sync_playlist_items(run: Run, channels: Channels) -> None:
    fields = run.selected_fields("playlist_items")
    for channel_id in channels.listed():
        try:
            for playlist in _playlists(run, channel_id):
                for item in _playlist_items(run, str(playlist["id"]), "id,snippet,contentDetails,status"):
                    record = to_record("playlist_items", item)
                    # The playlist's channel, not the video owner's.
                    record["channel_id"] = channel_id
                    run.write("playlist_items", record, fields)
        except ApiError as exc:
            request_failed(exc, "playlist_items", channel_id)
            raise


def _comment(resource: Dict[str, Any], thread: Optional[Dict[str, Any]], channel_id: str) -> Dict[str, Any]:
    item = dict(resource)
    if thread is not None:
        item["_thread"] = thread.get("snippet") or {}
        snippet = dict(item.get("snippet") or {})
        thread_snippet = thread.get("snippet") or {}
        snippet.setdefault("videoId", thread_snippet.get("videoId"))
        snippet.setdefault("channelId", thread_snippet.get("channelId"))
        item["snippet"] = snippet
    record = to_record("comments", item)
    record["channel_id"] = channel_id
    return record


def sync_comments(run: Run, channels: Channels) -> None:
    """Every comment thread on the channel's videos (commentThreads.list
    allThreadsRelatedToChannelId) and every reply: the replies a thread carries, or all of them
    from comments.list when it has more."""
    fields = run.selected_fields("comments")
    for channel_id in channels.listed():
        try:
            threads = 0
            for thread in run.client.pages(
                f"{DATA_API}/commentThreads",
                {"part": "snippet,replies", "allThreadsRelatedToChannelId": channel_id, "maxResults": 100, "textFormat": "html"},
            ):
                threads += 1
                top = dig(thread, "snippet.topLevelComment")
                if isinstance(top, dict):
                    run.write("comments", _comment(top, thread, channel_id), fields)
                replies: List[Dict[str, Any]] = list(dig(thread, "replies.comments") or [])
                total = int(dig(thread, "snippet.totalReplyCount") or 0)
                if total > len(replies):
                    replies = list(run.client.pages(f"{DATA_API}/comments", {"part": "snippet", "parentId": thread["id"], "maxResults": 100, "textFormat": "html"}))
                for reply in replies:
                    record = _comment(reply, None, channel_id)
                    record["video_id"] = record.get("video_id") or dig(thread, "snippet.videoId")
                    record["snippet_channel_id"] = record.get("snippet_channel_id") or dig(thread, "snippet.channelId")
                    run.write("comments", record, fields)
            LOGGER.info("comments: %s threads for channel %s", threads, channel_id)
        except ApiError as exc:
            # Comments turned off on the channel: no comments to read.
            if exc.status == 403 and exc.reason == "commentsDisabled":
                notice("comments_disabled", "comments", channel_id, "Comments are turned off on this channel.")
                continue
            request_failed(exc, "comments", channel_id)
            raise
