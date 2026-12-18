<p align="center">
  <img alt="Synced data" src="template.svg" width="480">
</p>

# Synced data

<p align="center">
  <a href="https://studio.imbue.com/open?git_url=https://github.com/eathnma/synced-data"><img alt="Open in Imbue Studio" height="64" src="https://img.shields.io/badge/Open%20in%20Imbue%20Studio-D8D1C0?style=for-the-badge"></a>
</p>

Didn't work? Create a Studio workspace and paste this to your agent:
` /use-template https://github.com/eathnma/synced-data`

## Why you care

See every account you've connected (Gmail, Google Calendar, Slack, Strava) and exactly what has been copied into your workspace. Shows made-up sample data until you connect your own.

Once an account is connected, its data quietly piles up in your workspace,
and it's hard to tell what was copied, how much space it takes, whether it's
up to date, or which of your apps read it. This window answers all of that,
with every copied email, event, message and workout one click away.

## How to use it

Open **Synced data** from your desktop. Until you connect anything, it shows
invented sample data for a made-up person, so you can look around first.

- **Overview** -- every connected account with its size, when it last
  synced, and whether it's up to date. **Sync all**, or the button on a row,
  brings it up to date now.
- **Pick an account in the sidebar** (Gmail, Google Calendar, Slack, Strava):
  - **Data** -- how many records, the oldest and newest, and the space they
    take; a records-per-week chart (click a bar to list just that week); a
    filter box; and every record. Open one to see it whole, beside the form
    it's stored in.
  - **Used in** -- which of your workspace's apps read this account's data.
  - **Settings** -- how far back it copies (3 months to everything), pausing
    it, its recent syncs, what the connection is allowed to do, and
    disconnecting (the copy is set aside, not deleted).
- **Add connection** -- pick Gmail, Google Calendar, Slack or Strava and
  approve it in Imbue Studio. The app sets up the copying by itself and
  starts the first sync: Gmail starts with the last 3 months, Slack the last
  month, Calendar and Strava everything. The sample disappears once your
  first account is set up.

The first account you connect also sets up the workspace's syncing, a
one-time download of about 160 MB that takes a few minutes.

## Ideas for making it yours

- **Have it copy another service on its own** -- Google Drive, GitHub,
  Notion or Linear -- so connecting it starts the copy with no chat.
- **Change what a new connection copies first**: a year of mail instead of
  three months, or Slack direct messages alongside channels.
- **Build something on top of the copied data** -- a weekly digest of Slack
  threads you were mentioned in, a training log from your Strava workouts.
  It shows up on that account's **Used in** page by itself.
- **Add a storage warning** on the Overview when an account grows past a
  size you choose.
- **Make the sample yours**: swap the made-up person for invented data that
  looks like your own team, for demos.

## Known gaps

- Closing the window while the first-time setup is downloading can stop it.
  Press the account's copy button again to pick it up.
- Services other than these four connect fine, but copying them goes through
  a chat: the account's page has a button that opens one with the request
  ready.
- Strava blocks servers, so it syncs through your computer: Imbue Studio has
  to be open there for Strava to sync.

## What this is

This repository is a published **Imbue Studio template**: a clean, bootable
snapshot of what an agent built, ready to adapt into your own. It is NOT the
generic workspace template -- it is this specific project.

[`template.md`](template.md) is the full manifest -- what it is, how it
works, what it needs to run, and what to adapt -- with the
machine-readable half (recipe, requirements, and the environment it needs
installed) in [`template.toml`](template.toml).
