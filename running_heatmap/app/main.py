"""Build the heatmap once, using the Home Assistant app's settings."""

import logging
import sys

import httpx

import ha_options
import ha_settings
from heatmap import configure_logging
from heatmap import run
from heatmap.sources.garmin import GarminBusyError

RETRY_SOON = 75  # exit code: temporary problem, the server retries in an hour

ha_settings.migrate()
options = ha_options.load_options()
ha_options.apply_environment(options)
config = ha_options.build_config(options)

if __name__ == "__main__":
    configure_logging(level=logging.INFO)
    # httpx logs every request at INFO, which buries the useful lines.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        ha_options.import_strava_export(config)
        run(config)
    except Exception as err:
        logging.getLogger("main").exception("Update failed")
        # The server shows this last line on the status page.
        print(f"ERROR: {err}", file=sys.stderr, flush=True)
        sys.exit(RETRY_SOON if isinstance(err, (GarminBusyError, httpx.TransportError)) else 1)
