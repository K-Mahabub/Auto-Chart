"""Thin Facebook Graph API client (Messenger Send API, profiles, OAuth helpers)."""
import logging

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)
TIMEOUT = httpx.Timeout(20.0)


def graph_url(path: str) -> str:
    return f"https://graph.facebook.com/{get_settings().graph_version}/{path.lstrip('/')}"


class GraphError(Exception):
    pass


def _check(resp: httpx.Response) -> dict:
    try:
        data = resp.json()
    except ValueError:
        data = {}
    if resp.status_code >= 400 or "error" in data:
        raise GraphError(f"Graph API {resp.status_code}: {data.get('error', resp.text)}")
    return data


# ---------- Send API ----------
MAX_TEXT = 2000  # Messenger limit per message


def _chunks(text: str) -> list[str]:
    out, buf = [], ""
    for line in text.split("\n"):
        while len(line) > MAX_TEXT:
            if buf:
                out.append(buf); buf = ""
            out.append(line[:MAX_TEXT]); line = line[MAX_TEXT:]
        if len(buf) + len(line) + 1 > MAX_TEXT:
            out.append(buf); buf = line
        else:
            buf = f"{buf}\n{line}" if buf else line
    if buf:
        out.append(buf)
    return out


def send_text(page_token: str, psid: str, text: str, messaging_type: str = "RESPONSE") -> list[str]:
    """Send a text reply. Returns the message ids."""
    mids = []
    with httpx.Client(timeout=TIMEOUT) as client:
        for part in _chunks(text):
            resp = client.post(
                graph_url("me/messages"),
                params={"access_token": page_token},
                json={"recipient": {"id": psid}, "messaging_type": messaging_type, "message": {"text": part}},
            )
            mids.append(_check(resp).get("message_id", ""))
    return mids


def send_action(page_token: str, psid: str, action: str = "typing_on") -> None:
    try:
        with httpx.Client(timeout=TIMEOUT) as client:
            client.post(graph_url("me/messages"), params={"access_token": page_token},
                        json={"recipient": {"id": psid}, "sender_action": action})
    except httpx.HTTPError:
        pass


def get_user_profile(page_token: str, psid: str) -> dict:
    try:
        with httpx.Client(timeout=TIMEOUT) as client:
            resp = client.get(graph_url(psid), params={"fields": "first_name,last_name,profile_pic",
                                                       "access_token": page_token})
            return _check(resp)
    except (httpx.HTTPError, GraphError) as e:
        log.info("profile lookup failed for %s: %s", psid, e)
        return {}


def download(url: str) -> tuple[bytes, str]:
    """Download an attachment (image/audio). Returns (bytes, content_type)."""
    with httpx.Client(timeout=httpx.Timeout(60.0), follow_redirects=True) as client:
        resp = client.get(url)
        resp.raise_for_status()
        return resp.content, resp.headers.get("content-type", "")


# ---------- OAuth / page management ----------
def oauth_dialog_url(redirect_uri: str, state: str) -> str:
    s = get_settings()
    params = {"client_id": s.fb_app_id, "redirect_uri": redirect_uri, "state": state, "response_type": "code"}
    if s.fb_login_config_id:
        # Facebook Login for Business: the permissions are set in the configuration on developers.facebook.com
        params["config_id"] = s.fb_login_config_id
    else:
        params["scope"] = "pages_show_list,pages_messaging,pages_manage_metadata"
    params = httpx.QueryParams(params)
    return f"https://www.facebook.com/{s.graph_version}/dialog/oauth?{params}"


def exchange_code(code: str, redirect_uri: str) -> str:
    s = get_settings()
    with httpx.Client(timeout=TIMEOUT) as client:
        short = _check(client.get(graph_url("oauth/access_token"), params={
            "client_id": s.fb_app_id, "client_secret": s.fb_app_secret,
            "redirect_uri": redirect_uri, "code": code}))["access_token"]
        # long-lived user token -> page tokens derived from it do not expire
        long = _check(client.get(graph_url("oauth/access_token"), params={
            "grant_type": "fb_exchange_token", "client_id": s.fb_app_id,
            "client_secret": s.fb_app_secret, "fb_exchange_token": short}))["access_token"]
    return long


def list_pages(user_token: str) -> list[dict]:
    pages, url = [], graph_url("me/accounts")
    params = {"fields": "id,name,access_token,tasks", "limit": 100, "access_token": user_token}
    with httpx.Client(timeout=TIMEOUT) as client:
        while url:
            data = _check(client.get(url, params=params))
            pages.extend(data.get("data", []))
            url = data.get("paging", {}).get("next")
            params = None  # "next" already carries the query
    return pages


def subscribe_page(page_id: str, page_token: str) -> None:
    with httpx.Client(timeout=TIMEOUT) as client:
        _check(client.post(graph_url(f"{page_id}/subscribed_apps"), params={
            "subscribed_fields": "messages,messaging_postbacks", "access_token": page_token}))


def unsubscribe_page(page_id: str, page_token: str) -> None:
    with httpx.Client(timeout=TIMEOUT) as client:
        _check(client.delete(graph_url(f"{page_id}/subscribed_apps"), params={"access_token": page_token}))
