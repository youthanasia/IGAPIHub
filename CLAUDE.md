# IGAPIHub: notes for Claude

Local FastAPI + vanilla-JS dashboard for growing the Instagram account **@r3dlinejohn**
(Instagram account ID `17841480810318271`). Start with `.\run.ps1` (self-setup), open
http://localhost:8000. Overview of code and tabs: README.md. Meta setup: docs/META_SETUP.md.

## Working agreements

- John wants Claude to do the work itself (not hand it to the Storyboard relay agents).
- Task board: Storyboard at http://192.168.0.175:8787/board?project=igapihub (MCP endpoint
  `/mcp`, tools `create_task`, `update_task`, `claim_task` etc.). Tasks #980–#989 belong to this
  project; claim as agent `claude-code` and keep statuses/notes current.
- Never print, log or commit the access token, `.env`, or `data/`. httpx request logging is
  deliberately silenced in app/main.py because Graph URLs carry the token.
- Commit messages end with a `Co-Authored-By: Claude …` line. Push to origin/main
  (github.com/youthanasia/IGAPIHub).

- Caching: post list 1h, post insights 6h, comments 30 min, audience 24h, follower lookups 7 days
  (`api_cache`, `media_cache`, `account_lookup`). Refresh buttons bypass. Replying/hiding/deleting
  clears the comment cache; publishing clears the post list.
- Tasks #990–#997 (Dec 2026): unfollow list, trial tracker, audience, best time, hashtags, saved
  replies, weekly summary, export reminder. Audience (`follower_demographics`) is untested on the
  real account; it retries with `timeframe=this_month` if the plain call is rejected.

- Experiments (#998–#1000): app/experiments.py scores reels on reach at 24h (media_snapshots), compares
  arms on log reach with a pooled t-interval. Hashtag search (`ig_hashtag_search`, top/recent_media) and
  business-discovery page posts are untested on the real account; hashtag search may need Meta's
  Instagram Public Content Access feature. `tzdata` is required on Windows for zoneinfo.

- The dashboard runs on John's other laptop (192.168.0.175). With `ALLOWED_CLIENTS=192.168.0.6` in
  its `.env`, Claude on the dev laptop (192.168.0.6) can reach it at http://192.168.0.175:8000.
  Read-only checks are fine; don't publish, delete or reply to comments without John asking.

## Meta API facts learned the hard way (Dec 2026)

- New Meta apps no longer get "API setup with Instagram login"; only **Unified login**, which
  requires a business portfolio. Tokens from it are **Facebook Graph API** tokens (`EAA…`, used on
  graph.facebook.com), not Instagram-login tokens (graph.instagram.com rejects them: "Cannot parse").
- `/me` on graph.facebook.com is not the Instagram account; the dashboard addresses the IG account
  by ID. With no linked Facebook Page, the account couldn't be auto-discovered, so the ID is
  entered in Settings ("Instagram account ID").
- The app (Unified login) has two configurations; the selected one (…8282) includes
  `instagram_manage_insights`. Permissions page shows `instagram_business_*` as "Ready for testing".

## Current status / open problem (task #989)

Working: connection, follower count (710), media list (24 reels), likes/comment counts.

**Open:** every insights call returns `(#10) Application does not have permission for this action`,
even after regenerating the token. Unknown whether the token actually carries the insights scope:
- Settings → token info calls `debug_token`. Self-debug fails ("#100 must provide an app access
  token…"), and the app credentials in `.env` are rejected ("Error validating application. Cannot
  get application info") — `IG_APP_ID`/`IG_APP_SECRET` are probably the Instagram app ID/secret
  rather than App settings → Basic App ID/secret. Fix `.env` first, restart, re-save the token.
- Then: if scopes lack insights → get a token via the configuration's login URL instead of the
  "Generate token" button. If scopes include insights → check business portfolio asset access
  (Business settings → Instagram accounts / System users → insights permission for the account).

Untested against the real account so far: comments tab, publishing (do a deliberate test post
with John's agreement), trial reels (`trial_params` graduation_strategy — unverified param),
follows/unfollows breakdown mapping (FOLLOWER vs NON_FOLLOWER).
