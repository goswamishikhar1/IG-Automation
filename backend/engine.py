"""
InstaFlow v2 — Automation Engine
Handles both:
  1. Webhook events (real-time, instant)
  2. Polling fallback (every 2 min, catches anything webhooks miss)
"""

import asyncio, random, logging
from datetime import datetime, timedelta
from typing import Optional, List, Dict
from graph_api import (InstagramGraphAPI, GraphAPIError,
                        parse_keywords, matches_keyword, personalize)

logger = logging.getLogger(__name__)

# ── Live log buffer ───────────────────────────────────────────────────────────
_logs: List[dict] = []

def sync_log(level: str, msg: str):
    _logs.append({"time": datetime.now().strftime("%H:%M:%S"), "level": level, "msg": msg})
    if len(_logs) > 500: _logs.pop(0)
    (logger.error if level == "ERROR" else logger.info)(msg)

def get_live_logs(): return list(reversed(_logs))


class AutomationEngine:
    POLL_INTERVAL     = 120   # seconds between polls
    ACTION_DELAY_MIN  = 8     # min seconds between DMs/replies
    ACTION_DELAY_MAX  = 20    # max seconds between DMs/replies

    def __init__(self, db):
        self.db      = db
        self.running = False
        self._task: Optional[asyncio.Task] = None
        self._apis:  Dict[int, InstagramGraphAPI] = {}

    # ── Control ───────────────────────────────────────────────────────────

    def start(self) -> dict:
        if self.running: return {"status": "already_running"}
        self.running = True
        self._task   = asyncio.create_task(self._loop())
        sync_log("INFO", f"🚀 Engine started — polling every {self.POLL_INTERVAL}s + real-time webhooks")
        return {"status": "started"}

    def stop(self) -> dict:
        self.running = False
        if self._task: self._task.cancel()
        sync_log("INFO", "🛑 Engine stopped")
        return {"status": "stopped"}

    # ── API cache ─────────────────────────────────────────────────────────

    def get_api(self, account: dict) -> InstagramGraphAPI:
        aid = account["id"]
        if aid not in self._apis or self._apis[aid].token != account["access_token"]:
            self._apis[aid] = InstagramGraphAPI(account["access_token"], account["ig_user_id"])
        return self._apis[aid]

    # ── Main loop ─────────────────────────────────────────────────────────

    async def _loop(self):
        sync_log("INFO", "🔄 Polling loop active")
        while self.running:
            try:
                await self._tick()
            except asyncio.CancelledError: break
            except Exception as e: sync_log("ERROR", f"Engine tick error: {e}")
            await asyncio.sleep(self.POLL_INTERVAL)

    async def _tick(self):
        workflows = self.db.get_active_workflows()
        if not workflows:
            sync_log("INFO", "No active workflows")
            return

        by_account: Dict[int, list] = {}
        for wf in workflows:
            by_account.setdefault(wf["account_id"], []).append(wf)

        for aid, wfs in by_account.items():
            account = self.db.get_account(aid)
            if not account: continue
            api = self.get_api(account)
            sync_log("INFO", f"Checking {len(wfs)} workflow(s) for @{account['username']}")
            for wf in wfs:
                if not self.running: return
                try:
                    await self._process_workflow(api, wf, account)
                except GraphAPIError as e:
                    if e.code in (190, 102):
                        sync_log("ERROR", f"Token expired for @{account['username']} — re-connect account")
                    else:
                        sync_log("ERROR", f"API error in '{wf['name']}': {e}")
                except Exception as e:
                    sync_log("ERROR", f"Error in '{wf['name']}': {e}")
                await asyncio.sleep(random.uniform(5, 12))

    # ── Workflow processing ────────────────────────────────────────────────

    async def _process_workflow(self, api: InstagramGraphAPI, wf: dict, account: dict):
        media_id = await self._resolve_media(api, wf)
        if not media_id:
            sync_log("ERROR", f"[{wf['name']}] Cannot resolve media ID")
            return

        comments = await api.get_comments(media_id, limit=50)
        if not comments:
            sync_log("INFO", f"[{wf['name']}] 0 comments")
            return

        keywords   = parse_keywords(wf["trigger_keyword"])
        kw_display = "|".join(keywords) if keywords != ["*"] else "*"
        new_count  = 0

        for comment in comments:
            cid      = comment.get("id","")
            text     = comment.get("text","")
            username = comment.get("username","") or comment.get("from",{}).get("username","")
            uid      = comment.get("from",{}).get("id","")

            if username == account["username"]:
                self.db.mark_processed(wf["id"], cid); continue
            if self.db.is_comment_processed(wf["id"], cid): continue

            if matches_keyword(keywords, text):
                sync_log("INFO", f"[{wf['name']}] 🎯 [{kw_display}] @{username}: \"{text[:50]}\"")
                await self.execute_action(api, wf, account, comment, media_id, username, uid)
                new_count += 1
                await asyncio.sleep(random.uniform(self.ACTION_DELAY_MIN, self.ACTION_DELAY_MAX))

            self.db.mark_processed(wf["id"], cid)

        sync_log("INFO", f"[{wf['name']}] {'✅ '+str(new_count)+' trigger(s)' if new_count else 'Checked '+str(len(comments))+' comments — 0 new'}")

    async def _resolve_media(self, api: InstagramGraphAPI, wf: dict) -> Optional[str]:
        mid = (wf.get("media_id") or "").strip()
        if mid: return mid

        mode = wf.get("post_mode","specific")
        if mode == "specific" and wf.get("post_url"):
            mid = await api.get_media_id_from_url(wf["post_url"])
            if mid: self.db.set_workflow_media_id(wf["id"], mid)
            return mid
        elif mode == "latest":
            return await api.get_latest_media_id()
        return None

    # ── Action execution ───────────────────────────────────────────────────

    async def execute_action(self, api: InstagramGraphAPI, wf: dict, account: dict,
                              comment: dict, media_id: str, username: str, uid: str):
        action      = wf.get("action","dm")
        link_url    = (wf.get("link_url") or "").strip()
        follow_link = f"https://www.instagram.com/{account['username']}/"

        # 1. Comment reply
        if action in ("reply","both"):
            variations = [v for v in (wf.get("reply_variations") or []) if v.strip()]
            if variations:
                msg = personalize(random.choice(variations), username, link_url, follow_link)
                try:
                    await api.reply_to_comment(media_id, msg, comment.get("id"))
                    self._log(wf, account, "Reply", username, comment.get("text",""), "success")
                    sync_log("INFO", f"  💬 Reply to @{username}")
                except GraphAPIError as e:
                    self._log(wf, account, "Reply", username, comment.get("text",""), f"error: {e}")
                    sync_log("ERROR", f"  Reply failed @{username}: {e}")

        # 2. DM
        if action in ("dm","both") and uid:
            if self.db.is_in_follow_gate(wf["id"], uid):
                sync_log("INFO", f"  @{username} in follow gate — skipping"); return

            if wf.get("follow_gate_enabled"):
                await self._send_follow_gate(api, wf, account, comment, username, uid, link_url, follow_link)
            else:
                await self._send_dm(api, wf, account, comment, username, uid, link_url, follow_link)

    async def _send_dm(self, api, wf, account, comment, username, uid, link_url, follow_link):
        msg = personalize(wf.get("dm_message",""), username, link_url, follow_link)
        try:
            await api.send_dm(uid, msg)
            self._log(wf, account, "DM", username, comment.get("text",""), "success")
            sync_log("INFO", f"  ✉️  DM → @{username}")
        except GraphAPIError as e:
            status = "blocked — needs Advanced Access" if e.code == 200 else f"error: {e}"
            self._log(wf, account, "DM", username, comment.get("text",""), status)
            if e.code == 200:
                sync_log("INFO", f"  ⚠️  DM blocked — apply for instagram_manage_messages")
            else:
                sync_log("ERROR", f"  DM failed @{username}: {e}")

    async def _send_follow_gate(self, api, wf, account, comment, username, uid, link_url, follow_link):
        gate_msg = personalize(wf.get("follow_gate_message",""), username, link_url, follow_link)
        if follow_link not in gate_msg and "{follow_link}" not in wf.get("follow_gate_message",""):
            gate_msg += f"\n\n👉 Tap to follow: {follow_link}"
        try:
            await api.send_dm(uid, gate_msg)
            self.db.add_follow_gate({"workflow_id": wf["id"], "ig_user_id": uid,
                                      "username": username, "comment_id": comment.get("id",""),
                                      "media_id": comment.get("media",{}).get("id","")})
            self._log(wf, account, "Follow Gate DM", username, comment.get("text",""), "sent")
            sync_log("INFO", f"  🔒 Follow gate DM → @{username}")
        except GraphAPIError as e:
            sync_log("ERROR", f"  Follow gate DM failed @{username}: {e}")

    # ── Webhook event handler ─────────────────────────────────────────────

    async def handle_webhook_event(self, data: dict):
        """Called by the webhook POST endpoint in real-time."""
        if data.get("object") != "instagram": return

        for entry in data.get("entry", []):
            ig_id = entry.get("id","")

            # Handle comment changes
            for change in entry.get("changes", []):
                field = change.get("field","")
                value = change.get("value", {})

                if field == "comments":
                    await self._handle_webhook_comment(ig_id, value)
                elif field == "messages":
                    await self._handle_webhook_message(ig_id, value)

            # Handle direct messaging events
            for msg_event in entry.get("messaging", []):
                await self._handle_messaging_event(ig_id, msg_event)

    async def _handle_webhook_comment(self, ig_id: str, value: dict):
        cid      = value.get("id","")
        text     = value.get("text","")
        media_id = value.get("media",{}).get("id","")
        from_d   = value.get("from",{})
        username = from_d.get("username","")
        uid      = from_d.get("id","")

        sync_log("INFO", f"📨 Webhook comment: @{username}: \"{text[:50]}\"")

        active_wfs = self.db.get_active_workflows()
        for wf in active_wfs:
            account = self.db.get_account(wf["account_id"])
            if not account or account["ig_user_id"] != ig_id: continue
            if username == account["username"]: continue
            if self.db.is_comment_processed(wf["id"], cid): continue

            # Check media match
            wf_media = (wf.get("media_id") or "").strip()
            if wf_media and wf_media != media_id: continue

            keywords = parse_keywords(wf["trigger_keyword"])
            if not matches_keyword(keywords, text): continue

            api = self.get_api(account)
            await self.execute_action(api, wf, account, value, media_id, username, uid)
            self.db.mark_processed(wf["id"], cid)
            sync_log("INFO", f"  ✅ Webhook trigger processed for workflow '{wf['name']}'")

    async def _handle_webhook_message(self, ig_id: str, value: dict):
        """Handle incoming DM events (for future use)."""
        sync_log("INFO", f"📩 Webhook DM event for IG {ig_id}")

    async def _handle_messaging_event(self, ig_id: str, event: dict):
        """Handle messaging webhook events."""
        sender = event.get("sender",{}).get("id","")
        msg    = event.get("message",{})
        text   = msg.get("text","")
        if text:
            sync_log("INFO", f"📩 DM from {sender}: \"{text[:50]}\"")

    # ── Manual test ────────────────────────────────────────────────────────

    async def test_workflow(self, wid: int) -> dict:
        all_wfs = self.db.get_workflows()
        wf = next((w for w in all_wfs if w["id"] == wid), None)
        if not wf: return {"error": "Workflow not found"}

        account = self.db.get_account(wf["account_id"])
        if not account: return {"error": "Account not found — reconnect Instagram"}

        api     = self.get_api(account)
        results = {"workflow": wf["name"], "steps": []}

        def step(msg, ok=True):
            results["steps"].append({"ok": ok, "msg": msg})
            sync_log("INFO" if ok else "ERROR", f"[TEST] {msg}")

        # 1. Token
        step("Verifying access token...")
        try:
            me = await api.verify_token()
            step(f"✅ Token valid — @{me['username']} ({me['followers']} followers)")
        except GraphAPIError as e:
            step(f"❌ Token invalid: {e}", False); return results

        # 2. DM permission
        step("Checking DM permission (instagram_manage_messages)...")
        dm_ok = await api.check_dm_permission()
        if dm_ok: step("✅ DM permission granted — DMs will be sent!")
        else: step("⚠️ DM permission not yet approved. Comment replies work. Apply for Advanced Access for DMs.")

        # 3. Media
        step("Resolving post/reel media ID...")
        try:
            media_id = await self._resolve_media(api, wf)
            if not media_id:
                step("❌ Cannot resolve media ID. Check the URL is correct and post is public.", False)
                return results
            step(f"✅ Media ID: {media_id}")
        except Exception as e:
            step(f"❌ Media error: {e}", False); return results

        # 4. Comments
        step("Fetching comments via official API...")
        try:
            comments = await api.get_comments(media_id, limit=20)
            step(f"✅ Fetched {len(comments)} comment(s) — zero ban risk with official API")
        except GraphAPIError as e:
            step(f"❌ Cannot fetch comments: {e}", False); return results

        if not comments:
            step("⚠️ No comments on this post yet. Add a comment and test again."); return results

        # 5. Keyword match
        keywords   = parse_keywords(wf["trigger_keyword"])
        kw_display = " OR ".join(keywords) if keywords != ["*"] else "* (all comments)"
        matches    = [c for c in comments if matches_keyword(keywords, c.get("text",""))]
        step(f"Keyword [{kw_display}] matched {len(matches)}/{len(comments)} comment(s)")

        if not matches:
            samples = [f'@{c.get("username","?")}: "{c.get("text","")}"' for c in comments[:4]]
            step(f"⚠️ No keyword match yet. Samples: {' | '.join(samples)}", False)
            return results

        c    = matches[0]
        user = c.get("username","unknown")
        uid  = c.get("from",{}).get("id","")
        step(f"✅ Match found: @{user} → \"{c.get('text','')}\"")

        # 6. Preview + send test DM
        if wf.get("action") in ("dm","both") and wf.get("dm_message"):
            follow_link = f"https://www.instagram.com/{account['username']}/"
            preview = personalize(wf["dm_message"], user, wf.get("link_url",""), follow_link)
            step(f"📩 DM preview: \"{preview[:100]}\"")
            if dm_ok and uid:
                step(f"Sending test DM to @{user}...")
                try:
                    await api.send_dm(uid, preview)
                    self._log(wf, account, "DM (test)", user, c.get("text",""), "success")
                    step(f"✅ DM sent to @{user}! Everything working perfectly.")
                except GraphAPIError as e:
                    step(f"{'⚠️ Needs Advanced Access' if e.code==200 else '❌ DM failed: '+str(e)}", e.code != 200)
            elif not dm_ok:
                step("⚠️ DM test skipped — Advanced Access not approved yet. Apply at developers.facebook.com")

        # 7. Preview + send test reply
        if wf.get("action") in ("reply","both"):
            variations = [v for v in (wf.get("reply_variations") or []) if v.strip()]
            if variations:
                follow_link = f"https://www.instagram.com/{account['username']}/"
                preview = personalize(random.choice(variations), user, wf.get("link_url",""), follow_link)
                step(f"💬 Reply preview: \"{preview[:80]}\"")
                step("Posting test reply to first matched comment...")
                try:
                    await api.reply_to_comment(media_id, preview, c.get("id"))
                    step(f"✅ Reply posted to @{user}!")
                except GraphAPIError as e:
                    step(f"❌ Reply failed: {e}", False)

        return results

    def _log(self, wf, account, action, target_user, comment, status):
        self.db.add_log({"account_id": account["id"], "workflow_id": wf["id"],
                          "workflow_name": wf["name"], "action": action,
                          "target_user": target_user, "comment": comment, "status": status})
