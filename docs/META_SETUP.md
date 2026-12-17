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

1. Go to https://developers.facebook.com/apps (click **Get Started** and verify your account first if
   there's no **My Apps** link; if phone verification fails, use the credit-card option).
2. **Create app** → name it (avoid "Instagram"/"IG" in the name) → use case
   **Manage messaging & content on Instagram** → **I don't want to connect a business portfolio yet** →
   **Go to dashboard**.

## 3. Generate a token (Unified login, apps created from late 2025)

New apps no longer get "API setup with Instagram login"; they use **Unified login** instead.

1. **Use cases → Customize** (Instagram API) → **Permissions and features**: click **Add** next to
   `instagram_business_basic`, `instagram_business_content_publish`,
   `instagram_business_manage_comments`, `instagram_business_manage_insights`.
2. **API setup with Unified login**. If it asks for a **business portfolio**, create one (free:
   name, your name, email).
3. **1. Configure your app**: create a configuration if none exists (the default is fine).
4. **App roles → Roles → Add people → Instagram Tester**: add your Instagram username, then accept in
   the Instagram app under **Settings → Apps and websites → Tester invites**.
5. **2. Generate access tokens → Add account**, log in to Instagram, then **Generate token** and copy it.

The dashboard accepts both token types (Instagram API and Facebook Graph API) and works out which
one it has. Some Unified-login tokens never expire.

## 4. Put the app details in `.env` (optional but recommended)

Copy `.env.example` to `.env` (`run.ps1` does this on first run) and fill in, from
**App settings → Basic**:

```
IG_APP_ID=...
IG_APP_SECRET=...
```

These let the dashboard extend expiring tokens. `.env` is ignored by git. Restart after editing.

## 5. Connect the dashboard

1. Start the dashboard (`.\run.ps1`), open **Settings**, paste the token, click **Save token**.
2. Open **Overview** and click **Sync now**.

If the token expires, generate a new one (step 3.5) and paste it again.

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
