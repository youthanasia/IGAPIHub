# Connecting the dashboard to Instagram

One-time setup, about 15–20 minutes. You only need to do this for your own account; no Meta
App Review is required while the app is in development mode and you're an admin on it.

Meta reorganises its developer dashboard often, so button names below may differ slightly.

## 1. Make the Instagram account Professional

In the Instagram app: **Settings → Account type and tools → Switch to professional account**.
Choose **Creator** or **Business** (both work). It's free and reversible.

> Note: Business accounts get a smaller music library for Reels. Creator accounts keep more
> of it. If you use trending audio a lot, choose Creator.

## 2. Create a Meta developer app

1. Go to https://developers.facebook.com and log in (register as a developer if asked).
2. **My Apps → Create app**.
3. Use case: choose **Manage messaging & content on Instagram** (or "Other" → app type **Business**).
4. Give it a name (e.g. "IGAPIHub") and create it.

## 3. Add Instagram with Instagram Login

1. In the app dashboard, open **Instagram → API setup with Instagram login**.
2. Under **Generate access tokens**, click **Add account** and log in to your Instagram account.
   - If asked, add yourself as an **Instagram Tester** under **App roles → Roles**, then accept the
     invite in Instagram: **Settings → Apps and websites → Tester invites**.
3. Make sure these permissions are listed/enabled:
   - `instagram_business_basic`
   - `instagram_business_manage_insights`
   - `instagram_business_manage_comments`
   - `instagram_business_content_publish`
4. Click **Generate token** next to your account and copy it.

## 4. Put the app details in `.env`

Copy `.env.example` to `.env` in the project folder and fill in:

```
IG_APP_ID=...        # Instagram app ID (shown on the "API setup with Instagram login" page)
IG_APP_SECRET=...    # Instagram app secret (same page)
```

The secret lets the dashboard upgrade short-lived tokens to 60-day tokens. `.env` is ignored by
git, so it never goes to GitHub. Restart the dashboard after editing it.

## 5. Connect the dashboard

1. Start the dashboard (`.\run.ps1`) and open http://localhost:8000.
2. Go to **Settings**, paste the token, click **Save token**.
3. Open **Overview** and click **Sync now**.

The token lasts 60 days. The dashboard refreshes it automatically while it's running (when fewer
than 10 days are left). If it ever expires, generate a new one (step 3.4) and paste it again.

## Optional: publishing files from your PC

Instagram downloads media from a public URL, so to publish a file from your PC the dashboard
must be reachable from the internet:

1. In VS Code, open the **Ports** panel, forward port **8000**, and set its visibility to **Public**.
2. Put the forwarded address in `.env` as `PUBLIC_BASE_URL=https://xxxx-8000.uks1.devtunnels.ms`
   and restart.

Only uploaded media files (`/uploads/...`) and the login callback are served through that address;
the rest of the dashboard refuses remote requests. Alternatively, upload media to any public host
(e.g. cloud storage) and paste its https:// link in the Publish form.

## Optional: "Log in with Instagram" button

Instead of pasting tokens you can use the OAuth login. Instagram requires an HTTPS redirect, so:

1. Set up the public address above.
2. In the Meta app, under **Instagram → API setup with Instagram login → Set up Instagram business
   login**, add the redirect URL `https://<your tunnel address>/auth/callback`.
3. Add `IG_REDIRECT_URI=https://<your tunnel address>/auth/callback` to `.env` and restart.

## Troubleshooting

| Message | Fix |
|---|---|
| "Invalid OAuth access token" | Token expired or was revoked: generate and paste a new one. |
| Insights errors for some metrics | Normal: Meta doesn't offer every metric for every post type, and needs 100+ followers for some account metrics. The dashboard skips them. |
| "Application does not have permission" | A permission from step 3.3 is missing: add it, then generate a new token. |
| Post fails with a media error | The media URL isn't publicly reachable, or the file breaks Instagram's format rules (Reels: MP4/MOV, H.264, 3–90 s, 9:16 recommended). |
