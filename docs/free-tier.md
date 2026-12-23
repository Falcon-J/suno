# Running Suno for free

| Part | Free option | Limit to know |
|---|---|---|
| Backend | Render free web service | Sleeps after 15 min idle; first request takes ~50 s to wake |
| Keep-alive | [cron-job.org](https://cron-job.org) or UptimeRobot pinging `/health` every 10 min | Render's free hours (750/month) cover one always-on service |
| Database | [Neon](https://neon.tech) or Supabase free Postgres, set as `DATABASE_URL` | Without it, SQLite is wiped on every restart (accounts, contacts, call log) |
| Voice | Bolna $5 signup credit, ~6¢/min | Trial accounts can only call verified numbers |
| Alerts | Web Push, built into phones | On iPhone it needs iOS 16.4+ and the app on the Home Screen |
| Evals | Gemini or Groq free API key via `LLM_BASE_URL` | Rate limits; run a few cases at a time with `--only` |

## Why keep-alive matters

When a call starts, Bolna asks `/lookup` who is calling and waits only a few seconds. If Render is asleep, the lookup misses that window and Suno greets the caller without knowing who they are, so someone important gets treated as unknown. A ping every 10 minutes keeps the app awake.

Set it up on cron-job.org: new cron job, URL `https://<your-app>.onrender.com/health`, every 10 minutes.

## Moving to Postgres

1. Create a free project on Neon and copy the connection string (`postgresql://…`).
2. In Render → Environment, set `DATABASE_URL` to it and save. Tables are created on startup.
Move before you invite anyone. Accounts, sign-ins and each person's Bolna key live in this database, so losing it signs everyone out for good.
