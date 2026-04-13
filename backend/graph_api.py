"""
InstaFlow v2 — Official Instagram Graph API Client
Only uses official Meta/Instagram Graph API endpoints.
Zero ban risk.
"""

import httpx, logging, asyncio, random, re
from typing import Optional, List

logger = logging.getLogger(__name__)
GRAPH  = "https://graph.facebook.com/v19.0"


class GraphAPIError(Exception):
    def __init__(self, msg: str, code: int = 0):
        super().__init__(msg)
        self.code = code


class InstagramGraphAPI:
    def __init__(self, access_token: str, ig_user_id: str):
        self.token      = access_token
        self.ig_user_id = ig_user_id

    async def _get(self, path: str, params: dict = None) -> dict:
        return await self._req("GET", path, params={"access_token": self.token, **(params or {})})

    async def _post(self, path: str, data: dict = None) -> dict:
        return await self._req("POST", path, data={"access_token": self.token, **(data or {})})

    async def _req(self, method: str, path: str, **kw) -> dict:
        url = f"{GRAPH}{path}"
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(timeout=20.0) as client:
                    r = await client.request(method, url, **kw)
                body = r.json()
                if "error" in body:
                    err  = body["error"]
                    code = err.get("code", 0)
                    msg  = err.get("message", "Unknown error")
                    if code in (4, 17, 32, 613) or "rate" in msg.lower():
                        wait = (attempt + 1) * 60
                        logger.info(f"Rate limited — waiting {wait}s")
                        await asyncio.sleep(wait)
                        continue
                    raise GraphAPIError(f"API Error {code}: {msg}", code)
                return body
            except httpx.TimeoutException:
                if attempt == 2: raise GraphAPIError("Request timed out")
                await asyncio.sleep(5)
            except GraphAPIError: raise
            except Exception as e:
                if attempt == 2: raise GraphAPIError(f"Request failed: {e}")
                await asyncio.sleep(3)
        raise GraphAPIError("Max retries exceeded")

    # ── Account ──────────────────────────────────────────────────────────

    async def verify_token(self) -> dict:
        me = await self._get(f"/{self.ig_user_id}",
            {"fields": "id,name,username,followers_count,media_count"})
        return {"valid": True, "ig_user_id": me.get("id"), "username": me.get("username",""),
                "name": me.get("name",""), "followers": me.get("followers_count", 0)}

    async def check_dm_permission(self) -> bool:
        try:
            resp = await self._get("/me/permissions")
            perms = {p["permission"] for p in resp.get("data",[]) if p.get("status") == "granted"}
            return "instagram_manage_messages" in perms
        except Exception:
            return False

    # ── Media ─────────────────────────────────────────────────────────────

    async def get_media_list(self, limit: int = 10) -> List[dict]:
        resp = await self._get(f"/{self.ig_user_id}/media",
            {"fields": "id,caption,media_type,timestamp,permalink", "limit": limit})
        return resp.get("data", [])

    async def get_latest_media_id(self) -> Optional[str]:
        medias = await self.get_media_list(limit=1)
        return medias[0]["id"] if medias else None

    async def get_media_id_from_url(self, url: str) -> Optional[str]:
        # Try oEmbed first
        try:
            resp = await self._get("/instagram_oembed", {"url": url, "fields": "media_id"})
            if resp.get("media_id"):
                return resp["media_id"]
        except Exception:
            pass
        # Fallback: match shortcode against user media list
        m = re.search(r'/(p|reel|tv|reels)/([A-Za-z0-9_-]+)', url)
        if m:
            shortcode = m.group(2)
            try:
                medias = await self.get_media_list(limit=50)
                for media in medias:
                    if shortcode in media.get("permalink", ""):
                        return media["id"]
            except Exception:
                pass
        return None

    # ── Comments ──────────────────────────────────────────────────────────

    async def get_comments(self, media_id: str, limit: int = 50) -> List[dict]:
        resp = await self._get(f"/{media_id}/comments",
            {"fields": "id,text,username,timestamp,from", "limit": limit})
        return resp.get("data", [])

    async def reply_to_comment(self, media_id: str, message: str,
                                reply_to_id: Optional[str] = None) -> dict:
        data = {"message": message}
        if reply_to_id:
            data["reply_to_id"] = reply_to_id
        return await self._post(f"/{media_id}/comments", data)

    # ── DMs ───────────────────────────────────────────────────────────────

    async def send_dm(self, recipient_ig_id: str, message: str) -> dict:
        """Requires instagram_manage_messages (Advanced Access)."""
        return await self._post("/me/messages", {
            "recipient": {"id": recipient_ig_id},
            "message":   {"text": message}
        })

    # ── Subscribe to webhooks ─────────────────────────────────────────────

    async def subscribe_to_webhooks(self, app_id: str, app_secret: str,
                                     callback_url: str, verify_token: str) -> dict:
        """Subscribe this IG user to webhook events."""
        # First get app token
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(f"{GRAPH}/oauth/access_token", params={
                "client_id": app_id, "client_secret": app_secret,
                "grant_type": "client_credentials"
            })
            app_token = r.json().get("access_token", "")

        # Subscribe
        return await self._post(f"/{app_id}/subscriptions", {
            "object":       "instagram",
            "callback_url": callback_url,
            "fields":       "comments,mentions,messages",
            "verify_token": verify_token,
            "access_token": f"{app_id}|{app_secret}"
        })


# ── Utilities ─────────────────────────────────────────────────────────────────

async def exchange_for_long_lived_token(app_id: str, app_secret: str,
                                         short_token: str) -> dict:
    async with httpx.AsyncClient(timeout=15.0) as client:
        r = await client.get(f"{GRAPH}/oauth/access_token", params={
            "grant_type": "fb_exchange_token", "client_id": app_id,
            "client_secret": app_secret, "fb_exchange_token": short_token
        })
        body = r.json()
        if "error" in body:
            raise GraphAPIError(body["error"].get("message", "Token exchange failed"))
        return body


async def verify_and_connect(app_id: str, app_secret: str,
                               access_token: str, ig_user_id: str) -> dict:
    api = InstagramGraphAPI(access_token, ig_user_id)
    try:
        me    = await api.verify_token()
        dm_ok = await api.check_dm_permission()
        return {
            "valid":      True,
            "username":   me["username"],
            "ig_user_id": me["ig_user_id"],
            "followers":  me["followers"],
            "dm_enabled": dm_ok,
            "message":    "✅ Fully connected!" if dm_ok else
                          "✅ Connected! Comment replies work now. DMs need Advanced Access approval."
        }
    except GraphAPIError as e:
        return {"valid": False, "error": str(e)}


# ── Keyword helpers ───────────────────────────────────────────────────────────

def parse_keywords(raw: str) -> List[str]:
    raw = raw.strip()
    if raw == "*": return ["*"]
    parts = [k.strip().strip('"').strip("'").lower() for k in raw.split(",")]
    return [k for k in parts if k]

def matches_keyword(keywords: List[str], text: str) -> bool:
    if keywords == ["*"]: return True
    t = text.lower()
    return any(kw in t for kw in keywords)

def personalize(message: str, username: str, link_url: str = "",
                follow_link: str = "") -> str:
    from datetime import datetime
    msg = message
    msg = msg.replace("{username}",    f"@{username}")
    msg = msg.replace("{name}",        username)
    msg = msg.replace("{date}",        datetime.now().strftime("%d %b %Y"))
    msg = msg.replace("{follow_link}", follow_link)
    if link_url:
        msg = msg.replace("[LINK]", link_url)
    return msg
