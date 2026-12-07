"""Fetch the latest readings of MeteoNetwork stations that sit at or near a launch.

Writes extra-stations.json next to index.html. The page reads it as a same-origin file,
so the MeteoNetwork token never reaches the browser.

Needs the MNW_TOKEN environment variable (a MeteoNetwork v3 token). Without it the
script leaves the existing file untouched and exits successfully.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = "https://api.meteonetwork.it/v3/data-realtime/"
OUT = os.path.join(os.path.dirname(__file__), "..", "extra-stations.json")

# MeteoNetwork station code -> launch id on the board, and the public station page.
STATIONS = {
    "lig299": {
        "site": "bonassola",
        "url": "https://www.meteonetwork.eu/it/weather-station/lig299-stazione-meteorologica-di-bonassola",
    },
}


def num(value):
    try:
        return None if value in (None, "") else float(value)
    except (TypeError, ValueError):
        return None


def utc_iso(text):
    """MeteoNetwork gives 'YYYY-MM-DD HH:MM:SS' in UTC; return ISO 8601 with a Z."""
    if not text:
        return None
    return text.strip().replace(" ", "T") + ("" if text.strip().endswith("Z") else "Z")


def fetch(code, token):
    req = urllib.request.Request(API + code, headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/json",
        "User-Agent": "liguria-launch-board (github.com/AlviseZ/liguria-launch-board)",
    })
    with urllib.request.urlopen(req, timeout=30) as res:
        if res.status == 204:
            return None
        rows = json.load(res)
    return rows[0] if isinstance(rows, list) and rows else None


def main():
    token = os.environ.get("MNW_TOKEN", "").strip()
    if not token:
        print("MNW_TOKEN is not set: nothing to do.")
        return 0

    stations = []
    for i, (code, meta) in enumerate(STATIONS.items()):
        if i:
            time.sleep(15)  # the realtime method allows 5 requests per minute
        try:
            row = fetch(code, token)
        except urllib.error.HTTPError as err:
            print(f"{code}: HTTP {err.code} {err.read()[:200]!r}", file=sys.stderr)
            if err.code == 401:
                print("The token was refused: create a new one and update the MNW_TOKEN secret.", file=sys.stderr)
                return 1
            continue
        except Exception as err:  # network trouble: keep the last good file
            print(f"{code}: {err}", file=sys.stderr)
            continue
        if not row:
            print(f"{code}: no data")
            continue
        stations.append({
            "code": code,
            "site": meta["site"],
            "url": meta["url"],
            "name": row.get("name") or code,
            "lat": num(row.get("latitude")),
            "lon": num(row.get("longitude")),
            "alt": num(row.get("altitude")),
            "speed": num(row.get("wind_speed")),
            "gust": num(row.get("wind_gust")),
            "dir": num(row.get("wind_direction_degree")),
            "time": utc_iso(row.get("observation_time_utc")),
        })
        print(f"{code}: {stations[-1]}")

    if not stations:
        print("No readings this time: existing file left as it is.")
        return 0

    data = {
        "fetchedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "MeteoNetwork, CC BY 4.0",
        "stations": stations,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
        f.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
