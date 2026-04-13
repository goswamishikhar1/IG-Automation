# Deploy InstaFlow v2 to Render (Free) — Step by Step

## Step 1: Push to GitHub
1. Create a new repo at github.com → name it `instaflow-v2`
2. Upload this entire folder to the repo (drag & drop the zip contents)

## Step 2: Deploy on Render
1. Go to https://render.com → sign up free
2. Click **New** → **Web Service**
3. Connect your GitHub repo → select `instaflow-v2`
4. Render auto-detects `render.yaml` — settings are filled automatically:
   - Build: `pip install -r backend/requirements.txt`
   - Start: `cd backend && python main.py`
   - Port: 10000
5. Set environment variable: `WEBHOOK_VERIFY_TOKEN` = any secret string (e.g. `cocooninn_verify_2024`)
6. Click **Create Web Service**
7. Wait ~3 minutes for deploy

## Step 3: Get your live URL
After deploy, Render gives you:
```
https://instaflow-v2.onrender.com
```

Your webhook URL will be:
```
https://instaflow-v2.onrender.com/webhook
```

## Step 4: Configure Meta webhook
1. Go to developers.facebook.com → your app → Webhooks
2. Callback URL: `https://instaflow-v2.onrender.com/webhook`
3. Verify Token: whatever you set in WEBHOOK_VERIFY_TOKEN env var
4. Subscribe to: `comments`, `mentions`, `messages`
5. Click Verify and Save ✅

## IMPORTANT: Render Free Tier Note
Free tier spins down after 15 min inactivity.
→ Use UptimeRobot (free) to ping `/health` every 10 min to keep it awake:
   1. Go to uptimerobot.com → Add Monitor
   2. URL: `https://instaflow-v2.onrender.com/health`
   3. Check every 5 minutes → your server stays alive 24/7 for free

## Environment Variables for Render
| Variable | Value | Required |
|---|---|---|
| PORT | 10000 | Yes (auto-set) |
| WEBHOOK_VERIFY_TOKEN | your_secret_string | Yes |
| APP_SECRET | your_meta_app_secret | Recommended |
| DB_PATH | /opt/render/project/src/backend/instaflow.db | Optional |
