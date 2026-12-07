"""Fetch the latest readings of MeteoNetwork stations that sit at or near a launch.

Writes extra-stations.json next to index.html. The page reads it as a same-origin file,
so the MeteoNetwork token never reaches the browser.

Credentials, from repository secrets:
- MNW_TOKEN: a MeteoNetwork v3 token, used as is if set; or
- MNW_EMAIL and MNW_PASSWORD: the myMeteoNetwork account. The script logs in once, keeps the
  token encrypted with the password in TOKEN_FILE (saved in the Actions cache between runs)
  and logs in again only when MeteoNetwork refuses it. A new token can be created at most
  once an hour, so logging in on every run would fail.
Without any of them the script leaves the existing file untouched and exits successfully.
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = "https://api.meteonetwork.it/v3/data-realtime/"
LOGIN = "https://api.meteonetwork.it/v3/login"
TOKEN_FILE = os.path.join(os.path.dirname(__file__), "..", ".mnw-token.enc")
UA = "liguria-launch-board (github.com/AlviseZ/liguria-launch-board)"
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


def main():
    try:
        token, can_retry = get_token()
    except urllib.error.HTTPError as err:
        print(f"Login refused: HTTP {err.code} {err.read()[:200]!r}. Check MNW_EMAIL and MNW_PASSWORD;"
              " a new token can be created at most once an hour.", file=sys.stderr)
        return 1
    if not token:
        print("No MeteoNetwork credentials set (MNW_TOKEN, or MNW_EMAIL and MNW_PASSWORD): nothing to do.")
        return 0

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
