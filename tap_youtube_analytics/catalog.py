"""Discovery without an API call: every stream the tap has, from definitions.py. Whether the
sign-in can read a stream is found out when it syncs (a report type YouTube doesn't offer the
channel is skipped with a notice), so discovery never needs a sign-in."""

from __future__ import annotations

from singer import metadata
from singer.catalog import Catalog, CatalogEntry, Schema

from tap_youtube_analytics.definitions import REPORTS, STREAMS, keys_of, schema_of


def replication_method(stream: str) -> str:
    return "INCREMENTAL" if stream in REPORTS or stream == "audience_retention" else "FULL_TABLE"


def discover() -> Catalog:
    entries = []
    for stream in STREAMS:
        schema = schema_of(stream)
        keys = keys_of(stream)
        mdata = metadata.to_map(
            metadata.get_standard_metadata(schema=schema, key_properties=keys, replication_method=replication_method(stream))
        )
        for column in ("channel_id", "date"):
            if column in schema["properties"]:
                mdata = metadata.write(mdata, ("properties", column), "inclusion", "automatic")
        entries.append(
            CatalogEntry(
                stream=stream,
                tap_stream_id=stream,
                key_properties=keys,
                schema=Schema.from_dict(schema),
                metadata=metadata.to_list(mdata),
            )
        )
    return Catalog(entries)
