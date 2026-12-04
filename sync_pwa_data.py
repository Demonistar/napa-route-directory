#!/usr/bin/env python3
"""
Pulls locations-live.json from Dropbox and writes it into this repo's data.json
in the format the Route Directory PWA expects. Run by the sync-pwa-data.yml
GitHub Action on a schedule. Exits 0 whether or not anything changed; the
workflow itself decides whether to commit based on git diff.

Each location with a real Dropbox video share link also gets a videoUpdatedAt
field: the video file's server_modified time (when the current file was
uploaded to Dropbox). The PWA uses it to flag recently changed videos. To
avoid re-querying every link on every scheduled run, the existing data.json is
read first and used as a cache: a link whose URL is unchanged keeps its stored
date and is not re-fetched, so only brand-new links (replacing a video always
produces a new share link) hit the Dropbox metadata API.
"""
import json
import os
import sys
import urllib.parse
import urllib.request
import urllib.error

DROPBOX_APP_KEY = os.environ["DROPBOX_APP_KEY"]
DROPBOX_REFRESH_TOKEN = os.environ["DROPBOX_REFRESH_TOKEN"]
DROPBOX_LIVE_PATH = "/Delivery Optimization/Delivery Walk Through Videos/NAPA Admin Data/locations-live.json"
DATA_JSON_PATH = "data.json"


def get_access_token() -> str:
    data = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "refresh_token": DROPBOX_REFRESH_TOKEN,
        "client_id": DROPBOX_APP_KEY,
    }).encode()
    req = urllib.request.Request("https://api.dropboxapi.com/oauth2/token", data=data, method="POST")
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())["access_token"]


def download_live_json(access_token: str) -> dict:
    req = urllib.request.Request(
        "https://content.dropboxapi.com/2/files/download",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Dropbox-API-Arg": json.dumps({"path": DROPBOX_LIVE_PATH}),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        if e.code == 409:
            print("locations-live.json not found in Dropbox yet; nothing to sync.")
            sys.exit(0)
        raise


def is_fetchable_video_url(url: str) -> bool:
    """Mirror of the PWA's isPlayableVideoUrl: real Dropbox share links only.
    Empty values and private "/home/..." browser paths can't be resolved to a
    shareable file, so they get no date and no API call."""
    return bool(url) and "dropbox.com" in url and "/home/" not in url


def fetch_video_server_modified(url: str, access_token: str) -> str:
    """Returns the server_modified timestamp (ISO 8601) of the file behind a
    Dropbox shared link, or "" if it can't be resolved. Never raises: a bad,
    moved, or revoked link just yields no date rather than failing the sync."""
    body = json.dumps({"url": url}).encode()
    req = urllib.request.Request(
        "https://api.dropboxapi.com/2/sharing/get_shared_link_metadata",
        data=body,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            meta = json.loads(resp.read())
    except (urllib.error.HTTPError, urllib.error.URLError, ValueError):
        return ""
    # Only a file link carries server_modified; a folder link won't.
    return meta.get("server_modified", "") or ""


def load_prev_video_dates(path: str) -> dict:
    """Builds a {videoUrl: videoUpdatedAt} map from the existing data.json so an
    unchanged link keeps its date without another Dropbox call."""
    try:
        with open(path) as f:
            prev = json.load(f)
    except (FileNotFoundError, ValueError):
        return {}
    dates = {}
    for loc in prev.get("locations", []):
        url = loc.get("videoUrl") or ""
        date = loc.get("videoUpdatedAt") or ""
        if url and date:
            dates[url] = date
    return dates


def to_pwa_shape(dropbox_data: dict, access_token: str, prev_dates: dict) -> dict:
    locations = []
    for loc in dropbox_data.get("locations", []):
        video_url = loc.get("videoUrl", "") or ""
        if is_fetchable_video_url(video_url):
            # Reuse the cached date when the link is unchanged; only a new link
            # (which replacing a video always produces) costs a fresh API call.
            video_updated_at = prev_dates.get(video_url)
            if video_updated_at is None:
                video_updated_at = fetch_video_server_modified(video_url, access_token)
        else:
            video_updated_at = ""
        locations.append({
            "id": loc.get("id", ""),
            "name": loc.get("siteName", ""),
            "accountNumber": loc.get("accountNumber", ""),
            "address": loc.get("address", ""),
            "city": loc.get("city", ""),
            "state": loc.get("state", ""),
            "zip": "",
            "notes": loc.get("instructions", ""),
            "videoUrl": video_url,
            "videoUpdatedAt": video_updated_at,
            "imageUrl": loc.get("imageUrl", ""),
            # Additional Generate-Links photos (Street View, Map View, etc.).
            "imageUrls": loc.get("imageUrls", []),
        })
    return {
        "updated": dropbox_data.get("publishedAt", "")[:10],
        "locations": locations,
    }


def main():
    access_token = get_access_token()
    dropbox_data = download_live_json(access_token)
    prev_dates = load_prev_video_dates(DATA_JSON_PATH)
    pwa_data = to_pwa_shape(dropbox_data, access_token, prev_dates)

    with open(DATA_JSON_PATH, "w") as f:
        json.dump(pwa_data, f, indent=2)
        f.write("\n")

    dated = sum(1 for loc in pwa_data["locations"] if loc["videoUpdatedAt"])
    print(f"Wrote {len(pwa_data['locations'])} locations to data.json ({dated} with video dates)")


if __name__ == "__main__":
    main()
