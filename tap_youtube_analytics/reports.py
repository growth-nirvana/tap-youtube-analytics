"""Reporting API streams: YouTube's bulk daily reports (channel_basic_a3, playlist_combined_a2, ...).

How a report stream syncs for the sign-in's channel:

1. The report type: the newest version YouTube lists for the channel (reportTypes.list), e.g.
   channel_basic_a3 for channel_basic. A type the channel isn't offered is skipped with a notice.
2. The job: the channel's reporting job for that type (jobs.list), created if there is none.
   YouTube then makes a report per day from the job's day on, plus the 30 days before it, within
   48 hours; nothing is downloadable before that (a notice says so).
3. The days: every report of the job between start_date and end_date (reports.list). YouTube may
   re-issue a day (a backfill report: same day, later createTime); only the latest report of a day
   is read. A day whose latest report is newer than the bookmark changed.
4. What is written: every day from the first changed day to the last day YouTube has, each from
   its latest report. So the days a run writes for a channel are always contiguous and complete,
   and replacing the channel's rows from its first to its last written day replaces only days
   that were read again. A changed day older than a day YouTube no longer keeps (reports last 60
   days) can't be written without leaving a hole, so it is skipped with a notice.
5. The bookmark: the newest report createTime seen, per channel.

A report that fails to download fails the stream (REQUEST FAILED naming the channel): a day is
never skipped silently.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import tempfile
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from singer import get_logger

from tap_youtube_analytics.client import REPORTING_API, ApiError
from tap_youtube_analytics.context import PACIFIC, Run, convert, parse_day, parse_time
from tap_youtube_analytics.definitions import REPORTS, report_columns
from tap_youtube_analytics.notices import notice, progress, request_failed

LOGGER = get_logger()


class ReportCatalog:
    """The channel's report types and jobs, listed once per run."""

    def __init__(self, run: Run) -> None:
        self.run = run
        self._types: Optional[List[str]] = None
        self._jobs: Optional[Dict[str, Dict[str, Any]]] = None

    def types(self) -> List[str]:
        if self._types is None:
            self._types = [t["id"] for t in self.run.client.pages(f"{REPORTING_API}/reportTypes", {}, "reportTypes") if t.get("id")]
        return self._types

    def newest(self, family: str) -> Optional[str]:
        pattern = re.compile(rf"^{re.escape(family)}_a(\d+)$")
        found = [(int(m.group(1)), t) for t in self.types() for m in [pattern.match(t)] if m]
        return max(found)[1] if found else None

    def jobs(self) -> Dict[str, Dict[str, Any]]:
        if self._jobs is None:
            self._jobs = {}
            for job in self.run.client.pages(f"{REPORTING_API}/jobs", {}, "jobs"):
                kind = job.get("reportTypeId")
                if kind and kind not in self._jobs:
                    self._jobs[kind] = job
        return self._jobs

    def job_for(self, report_type: str) -> tuple[Dict[str, Any], bool]:
        """(job, created now)."""
        job = self.jobs().get(report_type)
        if job:
            return job, False
        job = self.run.client.post_json(f"{REPORTING_API}/jobs", {"reportTypeId": report_type, "name": f"aria {report_type}"})
        self.jobs()[report_type] = job
        return job, True


def report_day(report: Dict[str, Any]) -> Optional[date]:
    start = parse_time(report.get("startTime"))
    return start.astimezone(PACIFIC).date() if start else None


def latest_per_day(reports: List[Dict[str, Any]]) -> Dict[date, Dict[str, Any]]:
    """Each day's latest report (a backfill report replaces the day's earlier one)."""
    out: Dict[date, Dict[str, Any]] = {}
    for report in reports:
        day = report_day(report)
        created = parse_time(report.get("createTime"))
        if day is None or created is None or not report.get("downloadUrl"):
            continue
        held = out.get(day)
        if held is None or parse_time(held["createTime"]) < created:
            out[day] = report
    return out


def plan_days(latest: Dict[date, Dict[str, Any]], since: Optional[str]) -> tuple[List[date], List[date]]:
    """(days to write, changed days skipped). Days to write run without a gap from the first
    changed day YouTube still keeps every later day of, to the last day it has."""
    cutoff = parse_time(since) if since else None
    changed = sorted(d for d, r in latest.items() if cutoff is None or parse_time(r["createTime"]) > cutoff)
    if not changed:
        return [], []
    days = sorted(latest)
    # The contiguous run of days ending at the last one.
    tail_start = days[-1]
    for day in reversed(days[:-1]):
        if day == tail_start - timedelta(days=1):
            tail_start = day
        else:
            break
    skipped = [d for d in changed if d < tail_start]
    kept = [d for d in changed if d >= tail_start]
    if not kept:
        return [], skipped
    return [d for d in days if d >= kept[0]], skipped


def hash_dimensions(raw: Dict[str, Any], dimensions: List[str]) -> str:
    """Fivetran's _fivetran_id counterpart: a fingerprint of the row's dimension values as
    YouTube wrote them."""
    values = {d: raw.get(d) for d in dimensions}
    return hashlib.md5(json.dumps(values, sort_keys=True).encode("utf-8")).hexdigest()


def rows_of(text_file: io.TextIOBase, stream: str, report: Dict[str, Any], unknown: set) -> Any:
    _family, dimensions, _metrics = REPORTS[stream]
    columns = report_columns(stream)
    reader = csv.DictReader(text_file)
    for name in reader.fieldnames or []:
        if name not in columns:
            unknown.add(name)
    for raw in reader:
        if not raw:
            continue
        record: Dict[str, Any] = {}
        for column, kind in columns.items():
            if column in ("dimensions_hash_key", "report_id", "report_type_id", "create_time"):
                continue
            record[column] = convert(raw.get(column), kind, column)
        record["dimensions_hash_key"] = hash_dimensions(raw, dimensions)
        record["report_id"] = report.get("id")
        record["report_type_id"] = report.get("reportTypeId")
        record["create_time"] = report.get("createTime")
        yield record


def sync_report(run: Run, reports: ReportCatalog, stream: str) -> None:
    family = REPORTS[stream][0]
    channel = run.own_channel()
    if not channel:
        notice("no_channel", stream, None, "The sign-in has no YouTube channel, so there are no reports to read.")
        return
    if run.channel_ids and channel not in run.channel_ids:
        notice(
            "channel_not_signed_in",
            stream,
            channel,
            "Reports are read for the channel that signed in, which is not one of the connection's channels; sign in with the channel to sync.",
        )
        return
    try:
        report_type = reports.newest(family)
        if report_type is None:
            notice("report_type_unavailable", stream, channel, f"YouTube offers this channel no {family} report.")
            return
        job, created = reports.job_for(report_type)
        if created:
            notice(
                "reporting_job_created",
                stream,
                channel,
                f"Created YouTube's {report_type} reporting job today. YouTube makes its first reports (today and the 30 days before) within 48 hours; until then this table stays empty.",
                report_type=report_type,
            )
            return
        listed = list(
            run.client.pages(
                f"{REPORTING_API}/jobs/{job['id']}/reports",
                {
                    "startTimeAtOrAfter": f"{run.start_date.isoformat()}T00:00:00Z",
                    "startTimeBefore": f"{(run.end_date + timedelta(days=1)).isoformat()}T00:00:00Z",
                },
                "reports",
            )
        )
        latest = latest_per_day(listed)
        since = run.bookmark(stream, channel).get("create_time")
        days, skipped = plan_days(latest, since)
        if skipped:
            notice(
                "report_days_skipped",
                stream,
                channel,
                f"YouTube re-issued {len(skipped)} day(s) ({skipped[0].isoformat()} to {skipped[-1].isoformat()}) older than a day it no longer keeps; they were not written, so no day in between is lost.",
                first=skipped[0].isoformat(),
                last=skipped[-1].isoformat(),
            )
        LOGGER.info(
            "%s: %s %s report(s) listed for %s days, %s day(s) to write%s",
            stream,
            len(listed),
            report_type,
            len(latest),
            len(days),
            f" ({days[0].isoformat()} to {days[-1].isoformat()})" if days else "",
        )
        fields = run.selected_fields(stream)
        unknown: set = set()
        rows = 0
        for n, day in enumerate(days, start=1):
            report = latest[day]
            with tempfile.TemporaryFile() as raw:
                run.client.download(report["downloadUrl"], raw)
                raw.seek(0)
                text = io.TextIOWrapper(raw, encoding="utf-8", newline="")
                for record in rows_of(text, stream, report, unknown):
                    run.write(stream, record, fields)
                    rows += 1
                text.detach()
            progress(stream, n, len(days), "days")
        if unknown:
            LOGGER.info("%s: columns in %s the tap does not keep: %s", stream, report_type, ", ".join(sorted(unknown)))
        newest = max((r["createTime"] for r in listed if r.get("createTime")), key=parse_time, default=None)
        # A run cut at an end_date (a one-run override) saw only part of the reports: the bookmark
        # stays, so the days after it are still read as changed next time.
        if newest and not run.config.get("end_date") and (since is None or parse_time(newest) > parse_time(since)):
            run.set_bookmark(stream, channel, {"create_time": newest, "report_type": report_type})
        LOGGER.info("%s: %s rows from %s day(s) for channel %s", stream, rows, len(days), channel)
    except ApiError as exc:
        request_failed(exc, stream, channel)
        raise
