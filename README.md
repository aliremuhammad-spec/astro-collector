# astro-collector

Free, slow, 15-day candidate collector for astrology-related YouTube and Telegram channels
(Arabic + English). **Data collection only: nothing here sends messages to anyone.**

Code and workflow live in this public repo. Secrets live in GitHub Secrets. Collected data
(including emails found in public channel descriptions) is committed to the **private**
repo `astro-data`.

## Pipeline (2 runs per day)
1. **YouTube Data API** – `search.list` discovery (own quota: 100/day, we use <= 90), then
   `channels.list` enrichment (subs, country, language, description, uploads) and last-upload activity.
2. **Dorks** – `site:t.me ...` queries through Bright Data SERP (Serper as fallback). Only search
   results are used; t.me / Telegram is never contacted.
3. **Extraction** – emails and t.me / Instagram / TikTok / website links from descriptions only.
4. **Scoring** – relevance, language, size class, activity, contact availability -> one score.
5. **Export** – `astro.sqlite`, `channels.csv`, `review_queue.csv` (top 300 for manual review).

## Budgets (hard caps in `config.py`)
| Source | Cap |
|---|---|
| YouTube search | 90/day (separate 100/day quota), <= 9,500 units/day |
| Bright Data | 300/day, 4,500/month (500 kept in reserve) |
| Serper | 150/day, 2,250 total (250 kept in reserve) |

The first daily run uses 60% of each daily budget, the second may use the rest. Queries are
stored in a queue table and never repeated (idempotent).

## Secrets / variables
Secrets: `YOUTUBE_API_KEY`, `BRIGHTDATA_API_KEY`, `SERPER_API_KEY`, `DATA_REPO_PAT`
(fine-grained PAT, Contents read/write on `astro-data` only). Variable: `BRIGHTDATA_ZONE` (e.g. `serp_api1`).

## Modes (`workflow_dispatch`)
`smoke` (one call per source) · `all` · `youtube` · `dorks` · `enrich` · `weekly` · `export`

## YouTube 30-day rule
YouTube-derived data must be refreshed or deleted within 30 days. The weekly job refreshes rows
older than 21 days, deletes channels that no longer exist, and purges anything older than 29 days.

## Outreach obligations (outside this tool)
Personal one-to-one messages, a clear way to opt out, small daily volume, honest sender identity
(CAN-SPAM / GDPR). The output is a candidate list that needs manual review, not a mailing list.

## Local test
`python test_offline.py` (mocked APIs, no network).
