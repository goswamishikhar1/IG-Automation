"""
InstaFlow v2 — FastAPI Server
Webhook server + REST API + static frontend
"""

from fastapi import FastAPI, HTTPException, Request, BackgroundTasks
from fastapi.staticfiles import StaticFiles
from fastapi.responses import PlainTextResponse, JSONResponse
from pydantic import BaseModel
from typing import Optional, List
import uvicorn, os, sys, hmac, hashlib, logging

sys.path.insert(0, os.path.dirname(__file__))
from database import Database
from engine   import AutomationEngine, get_live_logs, sync_log
from graph_api import verify_and_connect, exchange_for_long_lived_token, GraphAPIError

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

app = FastAPI(title="InstaFlow v2", version="2.0.0")
db  = Database()
eng = AutomationEngine(db)

# ── Models ────────────────────────────────────────────────────────────────────

class ConnectReq(BaseModel):
    access_token:  str
    ig_user_id:    str
    app_id:        Optional[str] = ""
    app_secret:    Optional[str] = ""
    webhook_token: Optional[str] = "instaflow_verify"

class ExchangeReq(BaseModel):
    app_id:      str
    app_secret:  str
    short_token: str
    ig_user_id:  str

class WorkflowModel(BaseModel):
    account_id:          int
    name:                str
    post_mode:           str  = "specific"
    post_url:            Optional[str] = ""
    media_id:            Optional[str] = ""
    trigger_keyword:     str
    action:              str  = "dm"
    reply_variations:    Optional[List[str]] = []
    dm_message:          Optional[str] = ""
    follow_gate_enabled: bool = False
    follow_gate_message: Optional[str] = ""
    link_url:            Optional[str] = ""
    is_active:           bool = True

class StatusUpdate(BaseModel):
    is_active: bool

# ── Health ────────────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok", "version": "2.0.0", "engine": eng.running}

# ── Engine ────────────────────────────────────────────────────────────────────

@app.get("/api/engine/status")
async def engine_status():
    accs  = db.get_accounts()
    stats = db.get_stats()
    return {"running": eng.running, "accounts": len(accs), "stats": stats}

@app.post("/api/engine/start")
async def engine_start():
    if not db.get_accounts():
        raise HTTPException(400, "Connect at least one Instagram account first")
    if not db.get_active_workflows():
        raise HTTPException(400, "Create at least one active workflow first")
    return eng.start()

@app.post("/api/engine/stop")
async def engine_stop():
    return eng.stop()

# ── Accounts ──────────────────────────────────────────────────────────────────

@app.get("/api/accounts")
async def list_accounts():
    accounts = db.get_accounts()
    safe = []
    for a in accounts:
        s = {k: v for k, v in a.items() if k not in ("access_token","app_secret")}
        safe.append(s)
    return safe

@app.post("/api/accounts/connect")
async def connect_account(req: ConnectReq):
    result = await verify_and_connect(req.app_id, req.app_secret, req.access_token, req.ig_user_id)
    if not result["valid"]:
        raise HTTPException(400, result.get("error","Invalid credentials"))
    aid = db.upsert_account({
        "ig_user_id":    req.ig_user_id,
        "username":      result["username"],
        "access_token":  req.access_token,
        "app_id":        req.app_id,
        "app_secret":    req.app_secret,
        "webhook_token": req.webhook_token or "instaflow_verify",
        "dm_enabled":    int(result["dm_enabled"]),
    })
    sync_log("INFO", f"✅ Account connected: @{result['username']} (id={aid})")
    return {"id": aid, "username": result["username"],
            "dm_enabled": result["dm_enabled"], "message": result["message"]}

@app.post("/api/accounts/exchange-token")
async def exchange_token(req: ExchangeReq):
    try:
        result = await exchange_for_long_lived_token(req.app_id, req.app_secret, req.short_token)
        return {"access_token": result["access_token"],
                "expires_in":   result.get("expires_in", 5184000),
                "message": "✅ Long-lived token (valid ~60 days)"}
    except GraphAPIError as e:
        raise HTTPException(400, str(e))

@app.delete("/api/accounts/{aid}")
async def remove_account(aid: int):
    db.delete_account(aid)
    return {"status": "removed"}

# ── Workflows ─────────────────────────────────────────────────────────────────

@app.get("/api/workflows")
async def list_workflows(account_id: Optional[int] = None):
    return db.get_workflows(account_id)

@app.post("/api/workflows")
async def create_workflow(wf: WorkflowModel):
    wid = db.create_workflow(wf.model_dump())
    sync_log("INFO", f"Workflow created: '{wf.name}' (id={wid})")
    return {"id": wid, "status": "created"}

@app.put("/api/workflows/{wid}")
async def update_workflow(wid: int, wf: WorkflowModel):
    db.update_workflow(wid, wf.model_dump())
    return {"status": "updated"}

@app.patch("/api/workflows/{wid}/status")
async def set_status(wid: int, body: StatusUpdate):
    db.set_workflow_active(wid, body.is_active)
    return {"status": "updated"}

@app.post("/api/workflows/{wid}/duplicate")
async def duplicate_workflow(wid: int):
    new_id = db.duplicate_workflow(wid)
    return {"id": new_id, "status": "duplicated"}

@app.delete("/api/workflows/{wid}")
async def delete_workflow(wid: int):
    db.delete_workflow(wid)
    return {"status": "deleted"}

@app.post("/api/workflows/{wid}/test")
async def test_workflow(wid: int):
    return await eng.test_workflow(wid)

# ── Logs & Stats ──────────────────────────────────────────────────────────────

@app.get("/api/logs")
async def get_logs(account_id: Optional[int] = None, limit: int = 200):
    return db.get_logs(account_id, limit)

@app.delete("/api/logs")
async def clear_logs(account_id: Optional[int] = None):
    db.clear_logs(account_id)
    return {"status": "cleared"}

@app.get("/api/stats")
async def get_stats(account_id: Optional[int] = None):
    return {**db.get_stats(account_id), "engine_running": eng.running}

@app.get("/api/console")
async def get_console():
    return get_live_logs()

# ── Webhook ───────────────────────────────────────────────────────────────────

GLOBAL_VERIFY_TOKEN = os.environ.get("WEBHOOK_VERIFY_TOKEN", "instaflow_verify")

@app.get("/webhook")
async def webhook_verify(request: Request):
    """
    Meta calls this GET endpoint to verify the webhook URL.
    Must return the hub.challenge string exactly.
    """
    params    = dict(request.query_params)
    mode      = params.get("hub.mode","")
    token     = params.get("hub.verify_token","")
    challenge = params.get("hub.challenge","")

    sync_log("INFO", f"🔔 Webhook verify request: mode={mode} token={token}")

    if mode != "subscribe":
        raise HTTPException(400, "Invalid hub.mode")

    # Accept global token OR any account's webhook_token
    valid_tokens = {GLOBAL_VERIFY_TOKEN}
    for acc in db.get_accounts():
        wt = acc.get("webhook_token","")
        if wt: valid_tokens.add(wt)

    if token in valid_tokens:
        sync_log("INFO", f"✅ Webhook verified successfully — challenge returned")
        return PlainTextResponse(challenge)

    sync_log("ERROR", f"❌ Webhook verify failed — token '{token}' not recognized")
    raise HTTPException(403, "Verification token mismatch")


@app.post("/webhook")
async def webhook_receive(request: Request, background: BackgroundTasks):
    """
    Meta sends real-time events here (comments, DMs, etc.)
    We verify the signature then process in background.
    """
    body = await request.body()
    sig  = request.headers.get("X-Hub-Signature-256","")

    # Verify HMAC signature if we have app secrets
    verified = False
    for acc in db.get_accounts():
        secret = acc.get("app_secret","")
        if secret:
            expected = "sha256=" + hmac.new(
                secret.encode(), body, hashlib.sha256
            ).hexdigest()
            if hmac.compare_digest(sig, expected):
                verified = True
                break

    # If no accounts with secrets yet, accept unverified (dev mode)
    if not verified and not sig:
        verified = True
    elif not verified and sig:
        # Try global secret from env
        global_secret = os.environ.get("APP_SECRET","")
        if global_secret:
            expected = "sha256=" + hmac.new(
                global_secret.encode(), body, hashlib.sha256
            ).hexdigest()
            if hmac.compare_digest(sig, expected):
                verified = True

    if not verified:
        sync_log("ERROR", "❌ Webhook signature verification failed")
        raise HTTPException(403, "Signature verification failed")

    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"status": "ok"})

    sync_log("INFO", f"📨 Webhook event received: object={data.get('object','?')}")
    background.add_task(eng.handle_webhook_event, data)
    return JSONResponse({"status": "ok"})

# ── Webhook info endpoint ─────────────────────────────────────────────────────

@app.get("/webhook/info")
async def webhook_info(request: Request):
    """Returns the webhook URL to use in Meta developer console."""
    base = str(request.base_url).rstrip("/")
    return {
        "webhook_url":    f"{base}/webhook",
        "verify_token":   GLOBAL_VERIFY_TOKEN,
        "subscriptions":  ["comments", "mentions", "messages"],
        "note": "Use this URL and verify token in Meta developer console → Webhooks"
    }

# ── Static frontend ───────────────────────────────────────────────────────────

frontend = os.path.join(os.path.dirname(__file__), "..", "frontend")
if os.path.exists(frontend):
    app.mount("/", StaticFiles(directory=frontend, html=True), name="static")

# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    print(f"\n{'═'*55}")
    print(f"  🌊  InstaFlow v2 — Official Instagram Graph API")
    print(f"  🔔  Webhook URL: http://localhost:{port}/webhook")
    print(f"  🔑  Verify token: {GLOBAL_VERIFY_TOKEN}")
    print(f"  🌐  Dashboard:   http://localhost:{port}")
    print(f"{'═'*55}\n")
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=False)
