"""Fetch the latest readings of MeteoNetwork stations that sit at or near a launch.

Writes extra-stations.json next to index.html. The page reads it as a same-origin file,
so the MeteoNetwork token never reaches the browser.

Credentials, from repository secrets:
- MNW_TOKEN: a MeteoNetwork v3 token, used as is if set; or
- MNW_EMAIL and MNW_PASSWORD: the myMeteoNetwork account. The script logs in once, keeps the
  token encrypted with the password in TOKEN_FILE (saved in the Actions cache between runs)
  and logs in again only when MeteoNetwork refuses it. A new token can be created at most
  once an hour, so logging in on every run would fail.
Without any of them the script reads the station's public page instead (no account needed):
it carries the latest wind, gust, direction and the time of that reading.
"""
import html
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

API = "https://api.meteonetwork.it/v3/data-realtime/"
LOGIN = "https://api.meteonetwork.it/v3/login"
TOKEN_FILE = os.path.join(os.path.dirname(__file__), "..", ".mnw-token.enc")
UA = "liguria-launch-board (github.com/AlviseZ/liguria-launch-board)"
OUT = os.path.join(os.path.dirname(__file__), "..", "extra-stations.json")

# MeteoNetwork stations with an anemometer, near a launch and at a useful height.
# Chosen from all Ligurian stations (Dec 2026); position and height from each station's details page.
# Stations that only mirror an ARPAL anemometer are left out: the board reads ARPAL directly.
STATIONS = {
    "lig379": {"name": "Beigua, Casa della Miniera", "lat": 44.428, "lon": 8.597, "alt": 1072,
              "url": "https://www.meteonetwork.eu/it/weather-station/lig379-stazione-meteorologica-di-casa-della-miniera"},
    "lig391": {"name": "Monte Santa Croce (Monterosso)", "lat": 44.149, "lon": 9.679, "alt": 619,
              "url": "https://www.meteonetwork.eu/it/weather-station/lig391-stazione-meteorologica-di-monte-santa-croce"},
    "lig382": {"name": "Varazze, via Canavelle", "lat": 44.385, "lon": 8.579, "alt": 377,
              "url": "https://www.meteonetwork.eu/it/weather-station/lig382-stazione-meteorologica-di-via-canavelle"},
    "lig350": {"name": "Carpe (Toirano), Pluvio 1", "lat": 44.126, "lon": 8.164, "alt": 375,
              "url": "https://www.meteonetwork.eu/it/weather-station/lig350-stazione-meteorologica-di-pluvio-1"},
    "lig365": {"name": "Carpe (Toirano), San Bernardo", "lat": 44.142, "lon": 8.163, "alt": 372,
              "url": "https://www.meteonetwork.eu/it/weather-station/lig365-stazione-meteorologica-di-chiesa-san-bernardo-carpe"},
    "lig336": {"name": "Tovo (Andora)", "lat": 43.967, "lon": 8.102, "alt": 368,
              "url": "https://www.meteonetwork.eu/it/weather-station/lig336-stazione-meteorologica-di-tovo"},
    "lig338": {"name": "Suvero", "lat": 44.265, "lon": 9.776, "alt": 654,
              "url": "https://www.meteonetwork.eu/it/weather-station/lig338-stazione-meteorologica-di-suvero"},
    "lig368": {"name": "Termi (Vado Ligure)", "lat": 44.278, "lon": 8.412, "alt": 216,
              "url": "https://www.meteonetwork.eu/it/weather-station/lig368-stazione-meteorologica-di-termi"},
    "lig299": {"name": "Bonassola village", "lat": 44.183, "lon": 9.582, "alt": 6,
              "url": "https://www.meteonetwork.eu/it/weather-station/lig299-stazione-meteorologica-di-bonassola"},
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
        "User-Agent": UA,
    })
    with urllib.request.urlopen(req, timeout=30) as res:
        if res.status == 204:
            return None
        rows = json.load(res)
    return rows[0] if isinstance(rows, list) and rows else None


def login(email, password):
    boundary = "----llb" + os.urandom(8).hex()
    body = "".join(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
        for k, v in (("email", email), ("password", password))
    ) + f"--{boundary}--\r\n"
    req = urllib.request.Request(LOGIN, data=body.encode(), method="POST", headers={
        "Content-Type": "multipart/form-data; boundary=" + boundary,
        "Accept": "application/json",
        "User-Agent": UA,
    })
    with urllib.request.urlopen(req, timeout=30) as res:
        token = json.load(res).get("access_token")
    if not token:
        raise RuntimeError("login answered without a token")
    return token


def openssl(args, data, password):
    out = subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-a", "-A", *args, "-pass", "env:MNW_PASSWORD"],
                         input=data, capture_output=True, env={**os.environ, "MNW_PASSWORD": password})
    if out.returncode:
        raise RuntimeError(out.stderr.decode(errors="replace").strip())
    return out.stdout


def load_cached(password):
    try:
        with open(TOKEN_FILE, "rb") as f:
            return openssl(["-d"], f.read(), password).decode().strip() or None
    except FileNotFoundError:
        return None
    except Exception as err:
        print(f"Cached token unreadable ({err}): logging in again.")
        return None


def save_cached(token, password):
    with open(TOKEN_FILE, "wb") as f:
        f.write(openssl([], token.encode(), password))
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write("new_token=true\n")


def get_token(force_login=False):
    """Return (token, can_retry). can_retry is True when a fresh login is still possible."""
    direct = os.environ.get("MNW_TOKEN", "").strip()
    if direct:
        return direct, False
    email = os.environ.get("MNW_EMAIL", "").strip()
    password = os.environ.get("MNW_PASSWORD", "")
    if not email or not password:
        return None, False
    if not force_login:
        cached = load_cached(password)
        if cached:
            return cached, True
    print("Logging in to MeteoNetwork for a new token.")
    token = login(email, password)
    save_cached(token, password)
    return token, False


COMPASS16 = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
# Italian pages may write West as O.
CARDINAL = {c: i * 22.5 for i, c in enumerate(COMPASS16)}
CARDINAL.update({c.replace("W", "O"): v for c, v in list(CARDINAL.items()) if "W" in c})


def parse_public_page(page, now=None):
    """Latest reading from a MeteoNetwork station page, or None if it cannot be read."""
    now = now or datetime.now(timezone.utc)
    text = html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?s)<script.*?</script>|<style.*?</style>", " ", page)))
    text = re.sub(r"\s+", " ", text)
    wind = re.search(r"Vento ([\d.,]+) km/h \(([A-Z]{1,3}|--)\)", text)
    gust = re.search(r"Raffica ([\d.,]+) km/h", text)
    # The page builds "Ultimo rilevamento alle HH:MM" in script from the UTC hour and minute.
    when = re.search(r"maxTHour\s*=\s*(\d+)\s*-\s*hours;\s*let maxTMin\s*=\s*(\d+)", page)
    if not wind or not when or not gust:  # no gust value: the station has no anemometer
        return None
    calm = wind.group(2) == "--"
    if not calm and wind.group(2) not in CARDINAL:
        return None
    t = now.replace(hour=int(when.group(1)), minute=int(when.group(2)), second=0, microsecond=0)
    if t > now + timedelta(minutes=5):  # a reading from late yesterday
        t -= timedelta(days=1)
    return {
        "speed": float(wind.group(1).replace(",", ".")),
        "dir": None if calm else CARDINAL[wind.group(2)],
        "gust": float(gust.group(1).replace(",", ".")) if gust else None,
        "time": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def read_public(code, meta):
    req = urllib.request.Request(meta["url"], headers={"User-Agent": UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=30) as res:
        page = res.read().decode("utf-8", errors="replace")
    reading = parse_public_page(page)
    if not reading:
        print(f"{code}: public page not readable (layout changed?)", file=sys.stderr)
        return None
    return {"code": code, "url": meta["url"], "name": meta["name"],
            "lat": meta["lat"], "lon": meta["lon"], "alt": meta["alt"], **reading}


def write(stations, source):
    data = {
        "fetchedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": source,
        "stations": stations,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
        f.write("\n")


def main_public():
    stations = []
    for i, (code, meta) in enumerate(STATIONS.items()):
        if i:
            time.sleep(4)
        try:
            st = read_public(code, meta)
        except Exception as err:
            print(f"{code}: {err}", file=sys.stderr)
            continue
        if st:
            print(f"{code}: {st}")
            stations.append(st)
    if not stations:
        print("No readings this time: existing file left as it is.")
        return 0
    write(stations, "MeteoNetwork public station pages, CC BY 4.0")
    return 0


def main():
    try:
        token, can_retry = get_token()
    except urllib.error.HTTPError as err:
        print(f"Login refused: HTTP {err.code} {err.read()[:200]!r}. Check MNW_EMAIL and MNW_PASSWORD;"
              " a new token can be created at most once an hour.", file=sys.stderr)
        return 1
    if not token:
        print("No MeteoNetwork credentials set: reading the public station pages.")
        return main_public()

    stations = []
    for i, (code, meta) in enumerate(STATIONS.items()):
        if i:
            time.sleep(15)  # the realtime method allows 5 requests per minute
        try:
            try:
                row = fetch(code, token)
            except urllib.error.HTTPError as err:
                if err.code != 401 or not can_retry:
                    raise
                print("Cached token refused: logging in again.")
                token, can_retry = get_token(force_login=True)
                row = fetch(code, token)
        except urllib.error.HTTPError as err:
            print(f"{code}: HTTP {err.code} {err.read()[:200]!r}", file=sys.stderr)
            if err.code == 401:
                print("MeteoNetwork refused the credentials: check the MNW_* secrets.", file=sys.stderr)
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

    write(stations, "MeteoNetwork API, CC BY 4.0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
