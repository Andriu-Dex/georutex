"""Send synthetic positions to the Traccar OsmAnd receiver."""

import os
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

from .traccar_client import TraccarApiError, TraccarConnectionError


def send_position(unique_id, *, latitude, longitude, timestamp, speed, accuracy, bearing=None):
    """Send one simulated fix; speed is in knots and timestamp is in UTC seconds."""
    base_url = os.environ.get("TRACCAR_OSMAND_URL") or "http://traccar:5055"
    params = {
        "id": unique_id,
        "lat": latitude,
        "lon": longitude,
        "timestamp": timestamp,
        "speed": speed,
        "accuracy": accuracy,
        "simulated": "true",
    }
    if bearing is not None:
        params["bearing"] = bearing
    separator = "&" if "?" in base_url else "?"
    try:
        with urlopen(base_url + separator + urlencode(params), timeout=5) as response:
            if not 200 <= response.status < 300:
                raise TraccarApiError("OsmAnd receiver rejected the position.", response.status)
    except HTTPError as exc:
        exc.close()
        raise TraccarApiError("OsmAnd receiver rejected the position.", exc.code) from None
    except (OSError, ValueError):
        raise TraccarConnectionError("Could not send position to the OsmAnd receiver.") from None
