"""No network: a fake requests session answers by URL."""

from __future__ import annotations

import io
import json
from datetime import date

import pytest
import singer

from tap_youtube_analytics import client as client_mod
from tap_youtube_analytics.catalog import discover
from tap_youtube_analytics.client import ANALYTICS_API, DATA_API, REPORTING_API, ApiError, Client
from tap_youtube_analytics.context import Run, convert
from tap_youtube_analytics.data_api import Channels, sync_comments, sync_videos
from tap_youtube_analytics.definitions import REPORTS, STREAMS, report_columns, schema_of
from tap_youtube_analytics.reports import ReportCatalog, latest_per_day, plan_days, rows_of, sync_report
from tap_youtube_analytics.sync import sync

CHANNEL = "UCabcdefghij-klmnop_qrst"
SECRET = "very-secret-refresh-token"


class Response:
    def __init__(self, status=200, body=None, content=b""):
        self.status_code = status
        self._body = body
        self.content = content

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body

    def iter_content(self, chunk_size=1):
        yield self.content

    def close(self):
        pass


class Session:
    """routes: list of (method, url, predicate(params) or None, [responses...]); the first match
    answers with its next response (the last one repeats)."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def post(self, url, data=None, headers=None, timeout=None):
        return self.request("POST", url, data=data)

    def request(self, method, url, params=None, json=None, headers=None, timeout=None, stream=False, data=None):
        self.calls.append((method, url, dict(params or {}), json))
        if url == client_mod.TOKEN_URL:
            return Response(200, {"access_token": "at", "expires_in": 3600})
        for route in self.routes:
            m, u, pred, answers = route
            if m == method and url == u and (pred is None or pred(params or {})):
                return answers.pop(0) if len(answers) > 1 else answers[0]
        raise AssertionError(f"unexpected {method} {url} {params}")


def make_run(routes, catalog=None, state=None, **config):
    cfg = {"client_id": "id", "client_secret": "s", "refresh_token": SECRET, "channel_ids": [CHANNEL], "start_date": "2026-11-01", **config}
    client = Client(cfg, session=Session(routes), sleep=lambda s: None)
    return Run(client, cfg, state or {}, catalog, today=date(2026, 12, 20)), client


def mine():
    return ("GET", f"{DATA_API}/channels", lambda p: p.get("mine") == "true", [Response(200, {"items": [{"id": CHANNEL}]})])


def capture(capsys):
    out = capsys.readouterr().out
    return [json.loads(line) for line in out.splitlines() if line.strip()]


# --- definitions and discovery ------------------------------------------------------------


def test_discovery_needs_no_api_and_has_every_stream():
    catalog = discover()
    assert [s.tap_stream_id for s in catalog.streams] == STREAMS
    assert len(REPORTS) == 20
    basic = catalog.get_stream("channel_basic")
    assert basic.key_properties == ["dimensions_hash_key", "date"]
    props = basic.schema.to_dict()["properties"]
    assert props["date"] == {"type": ["string"], "format": "date"}
    assert props["views"]["type"] == ["null", "integer"]
    assert props["watch_time_minutes"]["type"] == ["null", "number"]


def test_coded_dimensions_stay_integers_like_fivetran():
    cols = report_columns("channel_combined")
    assert cols["device_type"] == cols["operating_system"] == cols["traffic_source_type"] == cols["playback_location_type"] == "integer"
    assert cols["country_code"] == "string"
    assert report_columns("channel_reach_basic")["video_thumbnail_impressions_ctr"] == "number"


def test_convert_refuses_a_value_that_is_not_its_type_without_saying_it():
    with pytest.raises(ValueError) as err:
        convert("12.5", "integer", "views")
    assert "views" in str(err.value) and "12.5" not in str(err.value)
    assert convert("20261201", "date", "date") == "2026-12-01"
    assert convert({"a": 1}, "json", "x") == '{"a": 1}'
    assert convert("", "integer", "views") is None


# --- report days ----------------------------------------------------------------------------


def rep(day, created, rid=None):
    return {
        "id": rid or f"r{day}{created}",
        "reportTypeId": "channel_basic_a3",
        "startTime": f"2026-12-{day:02d}T08:00:00Z",
        "endTime": f"2026-12-{day + 1:02d}T08:00:00Z",
        "createTime": f"2026-12-{created:02d}T10:00:00Z",
        "downloadUrl": f"https://youtubereporting.googleapis.com/v1/media/CHANNEL/{day}-{created}?alt=media",
    }


def test_a_backfill_report_replaces_its_day():
    latest = latest_per_day([rep(1, 3), rep(1, 9), rep(2, 4)])
    assert latest[date(2026, 12, 1)]["createTime"].startswith("2026-12-09")
    assert set(latest) == {date(2026, 12, 1), date(2026, 12, 2)}


def test_days_written_run_from_the_first_changed_day_without_a_gap():
    latest = latest_per_day([rep(1, 3), rep(2, 4), rep(3, 5), rep(4, 6), rep(2, 10)])
    days, skipped = plan_days(latest, "2026-12-06T10:00:00Z")
    # Day 2 was re-issued after the bookmark: days 2..4 are written, day 1 is not.
    assert days == [date(2026, 12, 2), date(2026, 12, 3), date(2026, 12, 4)] and skipped == []
    assert plan_days(latest, "2026-12-10T10:00:00Z") == ([], [])
    assert plan_days(latest, None)[0] == sorted(latest)


def test_a_changed_day_before_a_day_youtube_dropped_is_skipped_not_spread():
    latest = latest_per_day([rep(1, 12), rep(3, 5), rep(4, 6)])
    days, skipped = plan_days(latest, "2026-12-06T10:00:00Z")
    assert days == [] and skipped == [date(2026, 12, 1)]


def test_rows_are_typed_and_keyed():
    text = io.StringIO(
        "date,channel_id,video_id,live_or_on_demand,subscribed_status,country_code,device_type,operating_system,views,watch_time_minutes,engaged_views,new_col\n"
        f"20261201,{CHANNEL},v1,on_demand,subscribed,US,101,5,12,3.5,10,x\n"
    )
    unknown = set()
    rows = list(rows_of(text, "channel_device_os", rep(1, 3), unknown))
    assert rows[0]["date"] == "2026-12-01" and rows[0]["device_type"] == 101 and rows[0]["views"] == 12
    assert rows[0]["watch_time_minutes"] == 3.5 and rows[0]["red_views"] is None
    assert rows[0]["report_type_id"] == "channel_basic_a3" and len(rows[0]["dimensions_hash_key"]) == 32
    assert unknown == {"new_col"}


# --- report streams -------------------------------------------------------------------------


def types_route(*types):
    return ("GET", f"{REPORTING_API}/reportTypes", None, [Response(200, {"reportTypes": [{"id": t} for t in types]})])


def test_first_run_creates_the_newest_job_and_says_reports_come_later(capsys, caplog):
    routes = [
        mine(),
        types_route("channel_basic_a2", "channel_basic_a3"),
        ("GET", f"{REPORTING_API}/jobs", None, [Response(200, {"jobs": []})]),
        ("POST", f"{REPORTING_API}/jobs", None, [Response(200, {"id": "job1", "reportTypeId": "channel_basic_a3"})]),
    ]
    run, client = make_run(routes)
    sync_report(run, ReportCatalog(run), "channel_basic")
    posted = [c for c in client.session.calls if c[0] == "POST" and c[1].endswith("/jobs")]
    assert posted[0][3]["reportTypeId"] == "channel_basic_a3"
    assert any("YOUTUBE NOTICE" in r.getMessage() and "reporting_job_created" in r.getMessage() for r in caplog.records)
    assert run.counts == {}


def test_reports_write_every_day_from_the_first_changed_day(capsys):
    csv_body = "date,channel_id,video_id,live_or_on_demand,subscribed_status,country_code,views\n20261202,{c},v,on_demand,subscribed,US,7\n"
    reports = [rep(1, 3), rep(2, 4), rep(3, 5), rep(2, 9)]
    routes = [
        mine(),
        types_route("channel_basic_a3"),
        ("GET", f"{REPORTING_API}/jobs", None, [Response(200, {"jobs": [{"id": "job1", "reportTypeId": "channel_basic_a3"}]})]),
        ("GET", f"{REPORTING_API}/jobs/job1/reports", None, [Response(200, {"reports": reports})]),
    ]
    for r in reports:
        routes.append(("GET", r["downloadUrl"], None, [Response(200, content=csv_body.format(c=CHANNEL).encode())]))
    state = {"bookmarks": {"channel_basic": {CHANNEL: {"create_time": "2026-12-05T10:00:00Z"}}}}
    run, client = make_run(routes, state=state)
    sync_report(run, ReportCatalog(run), "channel_basic")
    downloaded = [c[1] for c in client.session.calls if "/media/" in c[1]]
    assert downloaded == [rep(2, 9)["downloadUrl"], rep(3, 5)["downloadUrl"]]
    assert run.counts["channel_basic"] == 2
    assert run.state["bookmarks"]["channel_basic"][CHANNEL]["create_time"] == "2026-12-09T10:00:00Z"


def test_a_report_that_fails_to_download_fails_the_stream_naming_the_channel(caplog):
    routes = [
        mine(),
        types_route("channel_basic_a3"),
        ("GET", f"{REPORTING_API}/jobs", None, [Response(200, {"jobs": [{"id": "job1", "reportTypeId": "channel_basic_a3"}]})]),
        ("GET", f"{REPORTING_API}/jobs/job1/reports", None, [Response(200, {"reports": [rep(1, 3)]})]),
        ("GET", rep(1, 3)["downloadUrl"], None, [Response(403, {"error": {"code": 403, "message": "nope", "errors": [{"reason": "forbidden"}]}})]),
    ]
    run, _client = make_run(routes)
    with pytest.raises(ApiError):
        sync_report(run, ReportCatalog(run), "channel_basic")
    line = next(r.getMessage() for r in caplog.records if "REQUEST FAILED" in r.getMessage())
    detail = json.loads(line.split("REQUEST FAILED ", 1)[1])
    assert detail["account_id"] == CHANNEL and detail["status"] == 403 and detail["stream"] == "channel_basic"
    assert SECRET not in line and "Bearer" not in line
    assert run.state["bookmarks"] == {}


# --- Data API -------------------------------------------------------------------------------


def channels_route():
    item = {"id": CHANNEL, "snippet": {"title": "Chan", "publishedAt": "2020-01-01T00:00:00Z"}, "statistics": {"viewCount": "100", "hiddenSubscriberCount": False},
            "contentDetails": {"relatedPlaylists": {"uploads": "UUx"}}}
    return ("GET", f"{DATA_API}/channels", lambda p: "id" in p, [Response(200, {"items": [item]})])


def test_videos_come_from_the_uploads_playlist_not_search(capsys):
    routes = [
        mine(),
        channels_route(),
        ("GET", f"{DATA_API}/playlistItems", lambda p: p.get("pageToken") is None,
         [Response(200, {"items": [{"contentDetails": {"videoId": "v1"}}], "nextPageToken": "p2"})]),
        ("GET", f"{DATA_API}/playlistItems", lambda p: p.get("pageToken") == "p2", [Response(200, {"items": [{"contentDetails": {"videoId": "v2"}}]})]),
        ("GET", f"{DATA_API}/videos", None, [Response(200, {"items": [
            {"id": "v1", "snippet": {"channelId": CHANNEL, "title": "A", "tags": ["x"]}, "statistics": {"viewCount": "5"}, "status": {"privacyStatus": "private"}},
            {"id": "v2", "snippet": {"channelId": CHANNEL}},
        ]})]),
    ]
    run, client = make_run(routes)
    sync_videos(run, Channels(run))
    assert not any(c[1].endswith("/search") for c in client.session.calls)
    records = [m for m in capture(capsys) if m["type"] == "RECORD"]
    assert [r["record"]["id"] for r in records] == ["v1", "v2"]
    first = records[0]["record"]
    assert first["statistics_view_count"] == "5" and first["privacy_status"] == "private" and first["snippet_tags"] == '["x"]'
    assert first["channel_id"] == CHANNEL


def test_comments_read_every_reply(capsys):
    thread = {"id": "t1", "snippet": {"videoId": "v1", "channelId": CHANNEL, "canReply": True, "isPublic": True, "totalReplyCount": 3,
                                      "topLevelComment": {"id": "c1", "snippet": {"textDisplay": "hi", "likeCount": 2}}},
              "replies": {"comments": [{"id": "r1", "snippet": {"parentId": "c1"}}]}}
    routes = [
        mine(),
        channels_route(),
        ("GET", f"{DATA_API}/commentThreads", None, [Response(200, {"items": [thread]})]),
        ("GET", f"{DATA_API}/comments", None, [Response(200, {"items": [{"id": f"r{n}", "snippet": {"parentId": "c1"}} for n in (1, 2, 3)]})]),
    ]
    run, _client = make_run(routes)
    sync_comments(run, Channels(run))
    rows = [m["record"] for m in capture(capsys) if m["type"] == "RECORD"]
    assert [r["id"] for r in rows] == ["c1", "r1", "r2", "r3"]
    assert rows[0]["total_reply_count"] == 3 and rows[0]["can_reply"] is True and rows[0]["video_id"] == "v1"
    assert rows[1]["video_id"] == "v1" and rows[1]["snippet_parent_id"] == "c1" and rows[1]["total_reply_count"] is None


# --- client ---------------------------------------------------------------------------------


def test_server_errors_are_retried_and_a_daily_quota_is_not():
    quota = {"error": {"code": 403, "message": "quota", "errors": [{"reason": "quotaExceeded"}]}}
    session = Session([
        ("GET", f"{DATA_API}/x", None, [Response(500, {}), Response(200, {"ok": 1})]),
        ("GET", f"{DATA_API}/q", None, [Response(403, quota)]),
    ])
    client = Client({"client_id": "i", "client_secret": "s", "refresh_token": SECRET}, session=session, sleep=lambda s: None)
    assert client.get_json(f"{DATA_API}/x") == {"ok": 1}
    with pytest.raises(ApiError) as err:
        client.get_json(f"{DATA_API}/q")
    assert err.value.reason == "quotaExceeded" and err.value.transient and err.value.attempts == 1


def test_a_refused_refresh_token_says_invalid_grant_and_nothing_secret(caplog):
    class Refusing(Session):
        def post(self, url, data=None, headers=None, timeout=None):
            return Response(400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."})

    client = Client({"client_id": "i", "client_secret": "s", "refresh_token": SECRET}, session=Refusing([]), sleep=lambda s: None)
    with pytest.raises(ApiError) as err:
        client.get_json(f"{DATA_API}/x")
    assert err.value.reason == "invalid_grant"
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "invalid_grant" in text and SECRET not in text


# --- end to end ---------------------------------------------------------------------------


def test_sync_writes_a_schema_for_every_selected_stream_even_without_rows(capsys):
    catalog = discover()
    for entry in catalog.streams:
        if entry.tap_stream_id in ("channels", "channel_reach_basic"):
            entry.metadata = singer.metadata.to_list(singer.metadata.write(singer.metadata.to_map(entry.metadata), (), "selected", True))
    routes = [
        mine(),
        channels_route(),
        types_route("channel_reach_basic_a1"),
        ("GET", f"{REPORTING_API}/jobs", None, [Response(200, {"jobs": [{"id": "j", "reportTypeId": "channel_reach_basic_a1"}]})]),
        ("GET", f"{REPORTING_API}/jobs/j/reports", None, [Response(200, {})]),
    ]
    run, client = make_run(routes, catalog=catalog)
    sync(client, run.config, catalog, {})
    messages = capture(capsys)
    assert {m["stream"] for m in messages if m["type"] == "SCHEMA"} == {"channels", "channel_reach_basic"}
    channel = [m["record"] for m in messages if m["type"] == "RECORD"][0]
    assert channel["statistics_view_count"] == 100 and channel["snippet_title"] == "Chan" and channel["channel_id"] == CHANNEL


def test_audience_retention_reads_recent_videos_day_by_day(capsys):
    from tap_youtube_analytics.analytics import sync_audience_retention

    routes = [
        mine(),
        channels_route(),
        ("GET", f"{DATA_API}/playlistItems", None, [Response(200, {"items": [
            {"contentDetails": {"videoId": "new", "videoPublishedAt": "2026-12-10T00:00:00Z"}},
            {"contentDetails": {"videoId": "old", "videoPublishedAt": "2025-01-01T00:00:00Z"}},
        ]})]),
        ("GET", f"{ANALYTICS_API}/reports", None, [Response(200, {
            "columnHeaders": [{"name": "elapsedVideoTimeRatio"}, {"name": "audienceWatchRatio"}, {"name": "relativeRetentionPerformance"}],
            "rows": [[0.01, 1.2, 0.5]],
        })]),
    ]
    run, client = make_run(routes, state={"bookmarks": {"audience_retention": {CHANNEL: {"date": "2026-12-15"}}}})
    sync_audience_retention(run, Channels(run))
    asked = [c[2] for c in client.session.calls if c[1] == f"{ANALYTICS_API}/reports"]
    # Days 16 and 17 (three days before the 20th), only the video from the last 90 days.
    assert [(a["startDate"], a["filters"]) for a in asked] == [("2026-12-16", "video==new"), ("2026-12-17", "video==new")]
    rows = [m["record"] for m in capture(capsys) if m["type"] == "RECORD"]
    assert rows[0] == {"channel_id": CHANNEL, "video_id": "new", "date": "2026-12-16", "elapsed_video_time_ratio": "0.01",
                       "audience_watch_ratio": 1.2, "relative_retention_performance": 0.5}
    assert run.state["bookmarks"]["audience_retention"][CHANNEL] == {"date": "2026-12-17"}


def test_every_schema_has_channel_id():
    for stream in STREAMS:
        assert "channel_id" in schema_of(stream)["properties"], stream
