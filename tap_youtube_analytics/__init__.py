"""tap-youtube-analytics (Growth Nirvana's `aria` fork of singer-io's tap): YouTube channel
reports (Reporting API), audience retention (Analytics API) and channel, video, playlist and
comment metadata (Data API), with Fivetran's tables and columns."""

from __future__ import annotations

import json
import sys

import singer

from tap_youtube_analytics.catalog import discover
from tap_youtube_analytics.client import Client
from tap_youtube_analytics.sync import sync

LOGGER = singer.get_logger()

REQUIRED_CONFIG_KEYS = ["client_id", "client_secret", "refresh_token", "channel_ids", "start_date"]


@singer.utils.handle_top_exception(LOGGER)
def main() -> None:
    args = singer.utils.parse_args([] if "--discover" in sys.argv else REQUIRED_CONFIG_KEYS)
    if args.discover:
        json.dump(discover().to_dict(), sys.stdout, indent=2)
        return
    catalog = args.catalog or discover()
    sync(Client(args.config), args.config, catalog, args.state or {})


if __name__ == "__main__":
    main()
