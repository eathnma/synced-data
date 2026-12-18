# synced-data

The person's accounts copied into the workspace: each source, how much space it takes, and whether a sync is running now.

## Sample data

A workspace with none of its own synced data (one made from a shared template, say) shows a made-up person's Gmail,
Google Calendar, Slack and Strava instead, so the page reads as it will once real
accounts are connected. Every name, address, message, event and workout in it is invented, built from a fixed seed in
`src/synced_data/sample.py` with dates counted back from today; nothing is read from or written to the person's
accounts or store, and changes made to it in the page last only until the app restarts.

It shows when `SYNCED_DATA_SAMPLE=1` (and never with `SYNCED_DATA_SAMPLE=0`), when the app's data folder holds a file
named `sample-data`, or otherwise when the sync engine's store isn't set up. Once real syncing is set up, the real data
replaces it.
