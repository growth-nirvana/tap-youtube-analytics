"""What every stream shares in a run: the client, the config, the state, the channels and the
field selection; and turning API values into the tap's typed columns."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set

import singer
from singer import metadata

from tap_youtube_analytics.client import DATA_API, Client
from tap_youtube_analytics.definitions import columns_of, keys_of, schema_of

LOGGER = singer.get_logger()
# YouTube's report days run midnight to midnight Pacific Standard Time (UTC-8), all year.
PACIFIC = timezone(timedelta(hours=-8))


def channel_list(value: Any) -> List[str]:
    """channel_ids as a list or a comma-separated string -> ids, in order, without repeats."""
    items = value if isinstance(value, list) else str(value or "").split(",")
    out: List[str] = []
    for item in items:
        text = str(item.get("id") if isinstance(item, dict) else item).strip()
        if text and text not in out:
            out.append(text)
    return out


def parse_day(value: Any) -> Optional[date]:
    if not value:
        return None
    text = str(value).strip()
    if len(text) == 8 and text.isdigit():
        return date(int(text[:4]), int(text[4:6]), int(text[6:]))
    return datetime.fromisoformat(text[:10]).date()


def parse_time(value: Any) -> Optional[datetime]:
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def dig(resource: Mapping[str, Any], path: str) -> Any:
    value: Any = resource
    for part in path.split("."):
        if not isinstance(value, Mapping):
            return None
        value = value.get(part)
    return value


def convert(value: Any, kind: str, column: str) -> Any:
    """An API value as the column's type. A value that doesn't convert raises, naming the column
    (never the value): the tap never loads a wrong value silently."""
    if value is None or value == "":
        return None
    try:
        if kind == "json":
            return json.dumps(value, sort_keys=True, ensure_ascii=False)
        if kind == "integer":
            if isinstance(value, bool):
                raise ValueError
            number = float(value)
            if not number.is_integer():
                raise ValueError
            return int(number)
        if kind == "number":
            return float(value)
        if kind == "boolean":
            if isinstance(value, str):
                return value.strip().lower() == "true"
            return bool(value)
        if kind == "date":
            return parse_day(value).isoformat()
        return str(value)
    except (TypeError, ValueError):
        raise ValueError(f"column {column}: a value that is not {kind}") from None


class Run:
    def __init__(self, client: Client, config: Dict[str, Any], state: Dict[str, Any], catalog: Any = None, today: Optional[date] = None) -> None:
        self.client = client
        self.config = config
        self.state = state if isinstance(state, dict) else {}
        self.state.setdefault("bookmarks", {})
        self.catalog = catalog
        self.channel_ids = channel_list(config.get("channel_ids"))
        self.today = today or datetime.now(PACIFIC).date()
        self.start_date = parse_day(config.get("start_date")) or (self.today - timedelta(days=30))
        self.end_date = min(parse_day(config.get("end_date")) or self.today, self.today)
        self._own: Optional[str] = None
        self._schemas_written: Set[str] = set()
        self.counts: Dict[str, int] = {}

    # -- the sign-in's channel ---------------------------------------------------------------
    def own_channel(self) -> str:
        """The channel the sign-in belongs to (channels.list mine=true): the one whose reports and
        analytics the token reads. A YouTube sign-in is always one channel's."""
        if self._own is None:
            body = self.client.get_json(f"{DATA_API}/channels", {"part": "id", "mine": "true", "maxResults": 50})
            ids = [str(item.get("id")) for item in body.get("items") or [] if item.get("id")]
            self._own = ids[0] if ids else ""
        return self._own

    # -- fields ------------------------------------------------------------------------------
    def selected_fields(self, stream: str) -> List[str]:
        """The columns to write: every column, less those the catalog turned off (keys and
        channel_id always stay)."""
        columns = list(columns_of(stream))
        if self.catalog is None:
            return columns
        entry = self.catalog.get_stream(stream)
        if entry is None:
            return columns
        mdata = metadata.to_map(entry.metadata)
        keep = set(keys_of(stream)) | {"channel_id"}
        return [c for c in columns if c in keep or metadata.get(mdata, ("properties", c), "selected") is not False]

    # -- output ------------------------------------------------------------------------------
    def write_schema(self, stream: str) -> None:
        if stream not in self._schemas_written:
            singer.write_schema(stream, schema_of(stream), keys_of(stream))
            self._schemas_written.add(stream)

    def write(self, stream: str, record: Dict[str, Any], fields: Iterable[str]) -> None:
        self.write_schema(stream)
        singer.write_record(stream, {f: record.get(f) for f in fields})
        self.counts[stream] = self.counts.get(stream, 0) + 1

    def bookmark(self, stream: str, channel_id: str) -> Dict[str, Any]:
        value = self.state["bookmarks"].get(stream, {}).get(channel_id)
        return value if isinstance(value, dict) else {}

    def set_bookmark(self, stream: str, channel_id: str, value: Dict[str, Any]) -> None:
        self.state["bookmarks"].setdefault(stream, {})[channel_id] = value
        singer.write_state(self.state)
