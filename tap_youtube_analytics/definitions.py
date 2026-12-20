"""What the tap syncs: every stream, its columns, their types and keys.

Columns and types follow Fivetran's YouTube Analytics schema (its ERD, connector-schema.md), so
SQL written for Fivetran's tables reads these: report tables keep YouTube's coded dimensions
(device_type, traffic_source_type, ...) as the integers the Reporting API sends, and the Data API
tables are flattened the way Fivetran flattens them (snippet_title, statistics_view_count, ...).
Every table also has `channel_id`, the channel the row belongs to.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

# --- Reporting API (bulk daily reports) -------------------------------------------------------

# A report's coded dimensions: integers, as YouTube sends them (Fivetran keeps them as Int).
INT_DIMENSIONS = {
    "device_type",
    "operating_system",
    "traffic_source_type",
    "playback_location_type",
    "sharing_service",
    "annotation_type",
    "card_type",
    "end_screen_element_type",
}
# Metrics that are rates, shares or durations (numbers); every other metric is a count.
FLOAT_METRIC_SUFFIXES = ("_rate", "_ctr", "_percentage", "_minutes", "_seconds")

_BASE = ["date", "channel_id", "video_id", "live_or_on_demand", "subscribed_status", "country_code"]
_PLAYLIST_BASE = ["date", "channel_id", "playlist_id", "video_id", "live_or_on_demand", "subscribed_status", "country_code"]
_VIEWS = [
    "engaged_views",
    "views",
    "watch_time_minutes",
    "average_view_duration_seconds",
    "average_view_duration_percentage",
    "red_views",
    "red_watch_time_minutes",
]
_ANNOTATIONS = [
    "annotation_click_through_rate",
    "annotation_close_rate",
    "annotation_impressions",
    "annotation_clickable_impressions",
    "annotation_closable_impressions",
    "annotation_clicks",
    "annotation_closes",
]
_CARDS = [
    "card_click_rate",
    "card_teaser_click_rate",
    "card_impressions",
    "card_teaser_impressions",
    "card_clicks",
    "card_teaser_clicks",
]
_PLAYLIST_VIEWS = [
    "engaged_views",
    "views",
    "watch_time_minutes",
    "average_view_duration_seconds",
    "playlist_starts",
    "playlist_saves_added",
    "playlist_saves_removed",
]
_REACH = ["video_thumbnail_impressions", "video_thumbnail_impressions_ctr"]

# stream -> (report type family, dimensions, metrics). The family is the report type id without its
# version (channel_basic_a3 -> channel_basic): the tap uses the newest version YouTube offers the
# channel (reportTypes.list), so a new version is picked up without a release.
REPORTS: Dict[str, Tuple[str, List[str], List[str]]] = {
    "channel_basic": (
        "channel_basic",
        _BASE,
        [
            "engaged_views",
            "views",
            "comments",
            "likes",
            "dislikes",
            "videos_added_to_playlists",
            "videos_removed_from_playlists",
            "shares",
            "watch_time_minutes",
            "average_view_duration_seconds",
            "average_view_duration_percentage",
            *_ANNOTATIONS,
            *_CARDS,
            "subscribers_gained",
            "subscribers_lost",
            "red_views",
            "red_watch_time_minutes",
        ],
    ),
    "channel_province": (
        "channel_province",
        [*_BASE, "province_code"],
        [
            "engaged_views",
            "views",
            "watch_time_minutes",
            "average_view_duration_seconds",
            "average_view_duration_percentage",
            *_ANNOTATIONS,
            *_CARDS,
            "red_views",
            "red_watch_time_minutes",
        ],
    ),
    "channel_playback_location": ("channel_playback_location", [*_BASE, "playback_location_type", "playback_location_detail"], _VIEWS),
    "channel_traffic_source": ("channel_traffic_source", [*_BASE, "traffic_source_type", "traffic_source_detail"], _VIEWS),
    "channel_device_os": ("channel_device_os", [*_BASE, "device_type", "operating_system"], _VIEWS),
    "channel_demographics": ("channel_demographics", [*_BASE, "age_group", "gender"], ["views_percentage"]),
    "channel_sharing_service": ("channel_sharing_service", [*_BASE, "sharing_service"], ["shares"]),
    "channel_annotations": ("channel_annotations", [*_BASE, "annotation_type", "annotation_id"], _ANNOTATIONS),
    "channel_cards": ("channel_cards", [*_BASE, "card_type", "card_id"], _CARDS),
    "channel_end_screens": (
        "channel_end_screens",
        [*_BASE, "end_screen_element_type", "end_screen_element_id"],
        ["end_screen_element_clicks", "end_screen_element_impressions", "end_screen_element_click_rate"],
    ),
    "channel_subtitles": ("channel_subtitles", [*_BASE, "subtitle_language", "subtitle_language_autotranslated"], _VIEWS),
    "channel_combined": (
        "channel_combined",
        [*_BASE, "playback_location_type", "traffic_source_type", "device_type", "operating_system"],
        _VIEWS,
    ),
    "channel_reach_basic": ("channel_reach_basic", ["date", "channel_id", "video_id"], _REACH),
    "channel_reach_combined": (
        "channel_reach_combined",
        ["date", "channel_id", "video_id", "traffic_source_type", "traffic_source_detail", "operating_system", "device_type"],
        _REACH,
    ),
    "playlist_basic": ("playlist_basic", _PLAYLIST_BASE, _PLAYLIST_VIEWS),
    "playlist_province": ("playlist_province", [*_PLAYLIST_BASE, "province_code"], _PLAYLIST_VIEWS),
    "playlist_playback_location": (
        "playlist_playback_location",
        [*_PLAYLIST_BASE, "playback_location_type", "playback_location_detail"],
        _PLAYLIST_VIEWS,
    ),
    "playlist_traffic_source": (
        "playlist_traffic_source",
        [*_PLAYLIST_BASE, "traffic_source_type", "traffic_source_detail"],
        _PLAYLIST_VIEWS,
    ),
    "playlist_device_os": ("playlist_device_os", [*_PLAYLIST_BASE, "device_type", "operating_system"], _PLAYLIST_VIEWS),
    "playlist_combined": (
        "playlist_combined",
        [*_PLAYLIST_BASE, "playback_location_type", "traffic_source_type", "device_type", "operating_system"],
        _PLAYLIST_VIEWS,
    ),
}
# Columns every report row carries besides its dimensions and metrics: which report it came from.
REPORT_META = ["dimensions_hash_key", "report_id", "report_type_id", "create_time"]
REPORT_KEYS = ["dimensions_hash_key", "date"]


def metric_type(name: str) -> str:
    return "number" if name.endswith(FLOAT_METRIC_SUFFIXES) else "integer"


def dimension_type(name: str) -> str:
    return "integer" if name in INT_DIMENSIONS else "string"


def report_columns(stream: str) -> Dict[str, str]:
    """column -> JSON schema type (date is a date)."""
    _family, dims, mets = REPORTS[stream]
    cols: Dict[str, str] = {}
    for d in dims:
        cols[d] = "date" if d == "date" else dimension_type(d)
    for m in mets:
        cols[m] = metric_type(m)
    cols["dimensions_hash_key"] = "string"
    cols["report_id"] = "string"
    cols["report_type_id"] = "string"
    cols["create_time"] = "date-time"
    return cols


# --- Data API (metadata) and Analytics API ---------------------------------------------------

# column -> (path in the API resource, type). Types: string, integer, number, boolean, date-time,
# date, json (an object or list, kept as JSON text as Fivetran does).
Column = Tuple[str, str]

CHANNEL: Dict[str, Column] = {
    "id": ("id", "string"),
    "channel_id": ("id", "string"),
    "branding_settings": ("brandingSettings", "json"),
    "content_details_likes": ("contentDetails.relatedPlaylists.likes", "string"),
    "content_details_uploads": ("contentDetails.relatedPlaylists.uploads", "string"),
    "content_owner_details": ("contentOwnerDetails", "json"),
    "etag": ("etag", "string"),
    "kind": ("kind", "string"),
    "localizations": ("localizations", "json"),
    "snippet_country": ("snippet.country", "string"),
    "snippet_custom_url": ("snippet.customUrl", "string"),
    "snippet_default_language": ("snippet.defaultLanguage", "string"),
    "snippet_description": ("snippet.description", "string"),
    "snippet_localized": ("snippet.localized", "json"),
    "snippet_published_at": ("snippet.publishedAt", "date-time"),
    "snippet_thumbnails": ("snippet.thumbnails", "json"),
    "snippet_title": ("snippet.title", "string"),
    "statistics_hidden_subscriber_count": ("statistics.hiddenSubscriberCount", "boolean"),
    "statistics_subscriber_count": ("statistics.subscriberCount", "integer"),
    "statistics_video_count": ("statistics.videoCount", "integer"),
    "statistics_view_count": ("statistics.viewCount", "integer"),
    "status": ("status", "json"),
    "topic_details": ("topicDetails", "json"),
}
CHANNEL_PARTS = "id,snippet,contentDetails,statistics,status,brandingSettings,contentOwnerDetails,localizations,topicDetails"

VIDEO: Dict[str, Column] = {
    "id": ("id", "string"),
    "channel_id": ("snippet.channelId", "string"),
    "snippet_channel_id": ("snippet.channelId", "string"),
    "content_details_caption": ("contentDetails.caption", "string"),
    "content_details_definition": ("contentDetails.definition", "string"),
    "content_details_dimension": ("contentDetails.dimension", "string"),
    "content_details_duration": ("contentDetails.duration", "string"),
    "content_details_has_custom_thumbnail": ("contentDetails.hasCustomThumbnail", "boolean"),
    "content_details_licensed_content": ("contentDetails.licensedContent", "boolean"),
    "content_details_projection": ("contentDetails.projection", "string"),
    "content_details_region_restriction": ("contentDetails.regionRestriction", "json"),
    "etag": ("etag", "string"),
    "kind": ("kind", "string"),
    "player_embed_height": ("player.embedHeight", "integer"),
    "player_embed_html": ("player.embedHtml", "string"),
    "player_embed_width": ("player.embedWidth", "integer"),
    "privacy_status": ("status.privacyStatus", "string"),
    "snippet_category_id": ("snippet.categoryId", "string"),
    "snippet_channel_title": ("snippet.channelTitle", "string"),
    "snippet_default_audio_language": ("snippet.defaultAudioLanguage", "string"),
    "snippet_default_language": ("snippet.defaultLanguage", "string"),
    "snippet_description": ("snippet.description", "string"),
    "snippet_live_broadcast_content": ("snippet.liveBroadcastContent", "string"),
    "snippet_localized": ("snippet.localized", "json"),
    "snippet_published_at": ("snippet.publishedAt", "date-time"),
    "snippet_tags": ("snippet.tags", "json"),
    "snippet_thumbnails": ("snippet.thumbnails", "json"),
    "snippet_title": ("snippet.title", "string"),
    # Fivetran keeps the Data API's counts as the strings the API sends.
    "statistics_comment_count": ("statistics.commentCount", "string"),
    "statistics_dislike_count": ("statistics.dislikeCount", "string"),
    "statistics_favorite_count": ("statistics.favoriteCount", "string"),
    "statistics_like_count": ("statistics.likeCount", "string"),
    "statistics_view_count": ("statistics.viewCount", "string"),
    "status_embeddable": ("status.embeddable", "boolean"),
    "status_failure_reason": ("status.failureReason", "string"),
    "status_license": ("status.license", "string"),
    "status_made_for_kids": ("status.madeForKids", "boolean"),
    "status_public_stats_viewable": ("status.publicStatsViewable", "boolean"),
    "status_publish_at": ("status.publishAt", "date-time"),
    "status_rejection_reason": ("status.rejectionReason", "string"),
    "status_self_declared_made_for_kids": ("status.selfDeclaredMadeForKids", "boolean"),
    "upload_status": ("status.uploadStatus", "string"),
}
VIDEO_PARTS = "id,snippet,contentDetails,statistics,status,player"

PLAYLIST: Dict[str, Column] = {
    "id": ("id", "string"),
    "channel_id": ("snippet.channelId", "string"),
    "snippet_channel_id": ("snippet.channelId", "string"),
    "content_details_item_count": ("contentDetails.itemCount", "integer"),
    "etag": ("etag", "string"),
    "kind": ("kind", "string"),
    "localizations": ("localizations", "json"),
    "player_embed_html": ("player.embedHtml", "string"),
    "privacy_status": ("status.privacyStatus", "string"),
    "snippet_channel_title": ("snippet.channelTitle", "string"),
    "snippet_default_language": ("snippet.defaultLanguage", "string"),
    "snippet_description": ("snippet.description", "string"),
    "snippet_localized": ("snippet.localized", "json"),
    "snippet_published_at": ("snippet.publishedAt", "date-time"),
    "snippet_thumbnails": ("snippet.thumbnails", "json"),
    "snippet_title": ("snippet.title", "string"),
}
PLAYLIST_PARTS = "id,snippet,contentDetails,status,player,localizations"

# Not a Fivetran table: every playlist's items, offered for joining videos to playlists.
PLAYLIST_ITEM: Dict[str, Column] = {
    "id": ("id", "string"),
    "channel_id": ("snippet.channelId", "string"),
    "playlist_id": ("snippet.playlistId", "string"),
    "video_id": ("contentDetails.videoId", "string"),
    "etag": ("etag", "string"),
    "kind": ("kind", "string"),
    "snippet_position": ("snippet.position", "integer"),
    "snippet_published_at": ("snippet.publishedAt", "date-time"),
    "snippet_title": ("snippet.title", "string"),
    "snippet_description": ("snippet.description", "string"),
    "snippet_thumbnails": ("snippet.thumbnails", "json"),
    "snippet_channel_id": ("snippet.channelId", "string"),
    "snippet_channel_title": ("snippet.channelTitle", "string"),
    "snippet_video_owner_channel_id": ("snippet.videoOwnerChannelId", "string"),
    "snippet_video_owner_channel_title": ("snippet.videoOwnerChannelTitle", "string"),
    "content_details_note": ("contentDetails.note", "string"),
    "content_details_video_published_at": ("contentDetails.videoPublishedAt", "date-time"),
    "privacy_status": ("status.privacyStatus", "string"),
}

# A comment (top-level or reply). can_reply, is_public and total_reply_count are the thread's
# (top-level comments only), as in Fivetran's table.
COMMENT: Dict[str, Column] = {
    "id": ("id", "string"),
    "channel_id": ("snippet.channelId", "string"),
    "snippet_channel_id": ("snippet.channelId", "string"),
    "video_id": ("snippet.videoId", "string"),
    "can_reply": ("_thread.canReply", "boolean"),
    "etag": ("etag", "string"),
    "is_public": ("_thread.isPublic", "boolean"),
    "kind": ("kind", "string"),
    "snippet_author_channel_id": ("snippet.authorChannelId.value", "string"),
    "snippet_author_channel_url": ("snippet.authorChannelUrl", "string"),
    "snippet_author_display_name": ("snippet.authorDisplayName", "string"),
    "snippet_author_profile_image_url": ("snippet.authorProfileImageUrl", "string"),
    "snippet_can_rate": ("snippet.canRate", "boolean"),
    "snippet_like_count": ("snippet.likeCount", "integer"),
    "snippet_moderation_status": ("snippet.moderationStatus", "string"),
    "snippet_parent_id": ("snippet.parentId", "string"),
    "snippet_published_at": ("snippet.publishedAt", "date-time"),
    "snippet_text_display": ("snippet.textDisplay", "string"),
    "snippet_text_original": ("snippet.textOriginal", "string"),
    "snippet_updated_at": ("snippet.updatedAt", "date-time"),
    "snippet_viewer_rating": ("snippet.viewerRating", "string"),
    "total_reply_count": ("_thread.totalReplyCount", "integer"),
}

AUDIENCE_RETENTION: Dict[str, str] = {
    "channel_id": "string",
    "video_id": "string",
    "date": "date",
    "elapsed_video_time_ratio": "string",
    "audience_watch_ratio": "number",
    "relative_retention_performance": "number",
}

# stream -> (columns, key properties)
DATA_STREAMS: Dict[str, Tuple[Dict[str, Column], List[str]]] = {
    "channels": (CHANNEL, ["id"]),
    "videos": (VIDEO, ["id"]),
    "playlists": (PLAYLIST, ["id"]),
    "playlist_items": (PLAYLIST_ITEM, ["id"]),
    "comments": (COMMENT, ["id"]),
}
AUDIENCE_RETENTION_KEYS = ["channel_id", "video_id", "date", "elapsed_video_time_ratio"]

STREAMS: List[str] = [*DATA_STREAMS, *REPORTS, "audience_retention"]


def json_type(kind: str) -> Dict[str, Any]:
    if kind == "date":
        return {"type": ["null", "string"], "format": "date"}
    if kind == "date-time":
        return {"type": ["null", "string"], "format": "date-time"}
    if kind == "json":
        return {"type": ["null", "string"]}
    return {"type": ["null", kind]}


def columns_of(stream: str) -> Dict[str, str]:
    """column -> type for any stream."""
    if stream in REPORTS:
        return report_columns(stream)
    if stream == "audience_retention":
        return dict(AUDIENCE_RETENTION)
    cols, _keys = DATA_STREAMS[stream]
    return {name: kind for name, (_path, kind) in cols.items()}


def keys_of(stream: str) -> List[str]:
    if stream in REPORTS:
        return list(REPORT_KEYS)
    if stream == "audience_retention":
        return list(AUDIENCE_RETENTION_KEYS)
    return list(DATA_STREAMS[stream][1])


def schema_of(stream: str) -> Dict[str, Any]:
    keys = set(keys_of(stream))
    props = {}
    for name, kind in columns_of(stream).items():
        prop = json_type(kind)
        if name in keys:
            prop = {**prop, "type": [t for t in prop["type"] if t != "null"]}
        props[name] = prop
    return {"type": "object", "additionalProperties": False, "properties": props}
