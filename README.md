# IGAPIHub: Instagram Growth Dashboard

A local dashboard for managing and growing an Instagram account, using Meta's official
Instagram API plus Instagram's own data exports.

## Run it

```powershell
git clone https://github.com/youthanasia/IGAPIHub.git
cd IGAPIHub
.\run.ps1
```

The first run sets everything up and opens http://localhost:8000. After that, just `.\run.ps1`
(and `git pull` first to get updates). Connect your account under **Settings**; steps in
[docs/META_SETUP.md](docs/META_SETUP.md).

## Tabs

| Tab | What it does | Needs API token |
|---|---|---|
| **Overview** | This week vs last week, followers over time, daily follows vs unfollows, daily reach, audience (countries, cities, age, gender) | Yes |
| **Content** | Rank posts and reels by follows gained, reach, shares, saves, engagement, watch time; mark trial reels | Yes |
| **Post insights** | Trial reels vs normal reels at 24h/3d/7d, best day and time to post, hashtag reach | Yes |
| **Experiments** | Posting-time and hashtag tests (reach after 24h, likely range, what to post next), hashtags used by bigger pages (saved lists), hashtag research (30 tags/week) | Yes |
| **Comments** | Inbox of comments needing a reply; reply (with saved replies), hide, delete, mark done | Yes |
| **Publish** | Post now or schedule images, carousels, reels, stories, and trial reels | Yes |
| **Follower changes** | Upload Instagram data exports to see who unfollowed, who's new, and an outreach analysis (follow-back rate and speed); reminds you when the last export is a week old | No |
| **Not following back** | A daily unfollow list (Done / Keep; Done ones come back if a later export shows you still follow them), plus every account you follow that doesn't follow you, with follow dates and follower counts | No |
| **True fans** | Accounts that follow you that you don't follow back | No |
| **Outreach** | Log accounts you engage with; statuses update from each export | No |
| **Settings** | Connect, refresh or disconnect the access token | |

Tabs can be bookmarked directly, e.g. http://localhost:8000/#content.

## Background jobs

While the dashboard is running it:

- refreshes the access token when fewer than 10 days are left,
- syncs account insights once a day (daily history builds up over time),
- publishes scheduled posts when they're due (checked every 30 seconds).

Scheduled posts only go out while the dashboard is running.

## Data and security

- Everything is stored locally in `data/dashboard.db` (SQLite). `data/` and `.env` are ignored by git.
- The dashboard only answers requests from this PC. If `PUBLIC_BASE_URL` is set (for publishing
  uploaded files), only `/uploads/...` and the OAuth callback are reachable through it.

## Code

- `app/main.py`: app setup, export uploads, outreach tracker
- `app/ig.py`: Instagram API client and token handling
- `app/services.py`: insights, content ranking, comments, publishing, scheduler
- `app/routes_ig.py`: HTTP routes for the live Instagram features
- `app/exports.py`: Instagram data-export parser
- `static/`: the dashboard frontend (`app.js`, `ig.js`, `charts.js`)
