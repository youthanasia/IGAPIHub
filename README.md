# Instagram Growth Dashboard

A local dashboard for managing and growing an Instagram account.

## Run it

```powershell
.\run.ps1
```

Then open http://localhost:8000. First-time setup on a new machine:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
```

## Features

- **Follower changes**: upload Instagram data exports (JSON) to see who unfollowed,
  new followers, who doesn't follow you back, and who you don't follow back.
- **Outreach tracker**: log accounts you've engaged with; statuses update
  automatically from each new export (followed back / unfollowed later).
- **Instagram API** *(next)*: live insights, comments, and scheduled publishing.

Data is stored locally in `data/dashboard.db` (SQLite).
