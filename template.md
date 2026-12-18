---
title: "Synced data"
description: "See every account you've connected (Gmail, Google Calendar, Slack, Strava) and exactly what has been copied into your workspace. Shows made-up sample data until you connect your own."
thumbnail: "template.svg"
version: v1
format: v2
---

# Synced data

This file is the manifest for the **Synced data** template (slug:
`synced-data`). It is the one document a future agent reads to understand,
present, and adapt this template. If you are an agent in a workspace that was
created from this template, this file is your script: read all of it, then
follow "How to adapt it" below.

## What it is

See every account you've connected (Gmail, Google Calendar, Slack, Strava) and exactly what has been copied into your workspace. Shows made-up sample data until you connect your own.

Synced data is one window for the question "what of mine has been copied into
this workspace, and who uses it?". A sidebar lists each connected account
(Gmail, Google Calendar, Slack, Strava) under an Overview that shows how much
space each takes, when it last synced, and a button to sync it now. Each
account has three pages: **Data** (a summary, a records-per-week chart whose
bars filter the list, every copied record, and any record opened whole beside
the form it is stored in), **Used in** (the workspace's apps that read that
account's data), and **Settings** (how far back it copies, pausing, its recent
syncs, what the connection is allowed to do, and disconnecting). An **Add
connection** page connects another account: the person approves it in Imbue
Studio, and the app then sets up the copying on its own. In a new workspace
nothing real is connected, so the window shows invented sample data for a
made-up person ("Alex Rivera", with every address on an `.example` domain) so
it reads as it will once real accounts are connected. Nothing real ships with
the template, and the sample gives way as soon as the first account of the
person's own is set up.

## How it works

The snapshot includes these paths (each is a repo-root-relative path copied
from the original agent onto a clean default-workspace-template base):

- `system/apps/synced_data/`
- `system/supervisord.conf.d/synced-data.conf`

What each path is:

- `system/apps/synced_data/` -- the app, a standalone uv project. Its Flask
  server (`src/synced_data/runner.py`) serves the page and a JSON API
  documented at `/api/schema`. The page's source is TypeScript under
  `frontend/`; its built output is committed under `src/synced_data/assets/`,
  so nothing is built at boot. Inside `src/synced_data/`: `library.py` reads
  the store the workspace's syncing keeps under `data/` (read-only; the only
  thing it asks of the syncing is to run a sync); `connections.py` lists the
  connected accounts and files new connection requests through the latchkey
  gateway, which Imbue Studio holds for the person to approve, so no
  credential ever enters the workspace; `settings.py` changes what a source
  copies through the syncing's own config API, which checks the whole config
  before writing it; `copying.py` sets up copying for a newly approved
  account; `used_by.py` scans `system/apps/` for apps whose code reads each
  source; `sample.py` builds the invented sample data from a fixed seed, with
  dates counted back from today. `sources/strava_ingest.py` is the Strava
  download program the syncing runs as Strava's download step: standard
  library only, it reads the activity list strava.com's own Training page
  loads, through `latchkey curl`, keeps every activity as Strava returned it,
  and resumes where it left off. The tests are the `*_test.py` files and
  `test_synced_data_ratchets.py`.
- `system/supervisord.conf.d/synced-data.conf` -- the supervisord program
  `synced-data`. It syncs the app's own uv project, registers the app's
  manifest (`app.toml`) and URL with `system/scripts/forward_port.py` on port
  **8081**, then runs the server. The app declares
  `stop_when_no_windows = true`, so the shell stops it a minute after its last
  window closes and starts it again on the next request.

How it runs:

- **Which data it shows.** The sample shows when the store names no source of
  the person's own (or when `SYNCED_DATA_SAMPLE=1`, or a file named
  `sample-data` sits in the app's data folder `data/.apps/synced-data/`;
  `SYNCED_DATA_SAMPLE=0` turns it off). Changes made to the sample in the page
  last only until the app restarts, and nothing from it is ever written to the
  store.
- **Connecting an account.** Add connection asks Imbue Studio for the
  service's permission. Once the person approves, the app sets the copying up
  on a thread of its own, in three stages the page shows: *preparing* (the
  first time anything is copied in a workspace, it runs the workspace's own
  installer for its syncing, which downloads about 160 MB from GitHub, and
  waits for the syncing to answer), *adding* (it writes the source into the
  syncing's config: Gmail starts with the last 3 months, Slack with the last
  month of the channels the account is in, Google Calendar and Strava with
  everything; a source's Settings page widens it), and *starting* (it asks for
  the first sync, which the page then follows like any other). An account
  connected some other way, of one of these four kinds, shows a button that
  does the same.
- **Strava goes through the person's computer.** Strava blocks servers, so
  Strava requests travel through the person's own computer, and Imbue Studio
  must be open there for Strava to sync. The Settings page says so.
- **Disconnecting** takes the source out of the syncing's config and sets its
  copy aside under the app's data folder rather than deleting it.
- **Known gaps.** The app stops a minute after its last window closes, which
  can cut off the first-time install of the syncing; pressing the account's
  copy button again picks it up. Only Gmail, Google Calendar, Slack and Strava
  are copied by the app itself: any other service connects in Imbue Studio as
  usual, and its page in the sidebar offers a button that opens a chat with a
  prepared request to set the copy up (Ask in chat on Add connection does the
  same for a service not in the list).

## Recipe

This template is version `v1`. It is not a fork of the
workspace it came from -- it is DERIVED from it by a recipe: include these
paths, leave these out, apply these published-version rules. An update re-runs
the recipe against the current workspace and publishes the result as the next
version, so anything excluded stays excluded even though it still exists in the
source workspace.

The recipe is machine-read, so it lives in the sibling
[`template.toml`](template.toml) -- its `[recipe]` table -- along with
the structured requirements and the environment this template needs
installed. That file is authoritative for all of it; this one holds the prose.

## Requirements

Everything the adopting agent must deal with before this template is really
theirs. Two kinds of entry, handled at different times:

- **Activation** -- what must be SET UP before anything runs, in the
  machine-readable `requires_` forms below. The adopting agent acts on these
  ITSELF, first, before asking anything.
- **Adaptation** -- what must be DECIDED or REWIRED, in prose. Worked through
  interactively with the user, after activation.


Activation: none. The app boots and shows its sample with no permission,
secret, or model access, and it calls no LLM. The accounts it copies are
connected from inside the app, by the person, one at a time (see below), so
there is deliberately no `requires_permission` line: an adopting agent should
not request these permissions itself.

Adaptation:

- **Nothing of the person's own is connected yet; the window shows invented
  sample data.** To see their own data, the person connects any of Gmail,
  Google Calendar, Slack or Strava -- each optional -- from the app's **Add
  connection** page and approves it in Imbue Studio. The app then copies it
  on its own; the first one also triggers a one-time download of about 160 MB
  for the workspace's syncing, which takes a few minutes. Strava additionally
  needs Imbue Studio open on the person's computer whenever it syncs. Resolve
  by opening Synced data, asking the person which of the four they want, and
  having them press Add account / Connect for each.

## Environment

What this template needs INSTALLED, beyond what the template already has.
Declared in `template.toml`'s `[environment]` table; an adopting agent
converges it at ITS OWN pinned apt snapshot timestamp, so package versions come
out consistent with the rest of that agent's environment rather than frozen to
whatever this publisher happened to have.

Nothing extra -- runs on the stock workspace environment.

The app's Python dependencies install from its own `uv.lock` when its program
starts, and its page ships already built, so there is no Node build. The
workspace's syncing is not installed up front: the app runs the installer that
ships with the workspace the first time the person connects an account
(about 160 MB, fetched from GitHub), and the Strava download program needs
only the system `python3` and the stock `latchkey` command.

## How to adapt it

Instructions for the NEXT agent -- the one adapting this template into a
new agent. This is the `use-template` skill's template path; in short:

1. Read this entire file first, especially "Requirements" below. It holds two
   kinds of entry and they are handled at different times: the machine-readable
   `requires_` lines are ACTIVATION (set them up before anything runs), and
   the prose bullets are ADAPTATION (decide or rewire them afterwards).
2. Present the template to the user in plain, non-technical language: what
   it is, what it does, and what it needs from them (name the activation
   requirements).
3. Ask whether they want to use the same connectors (e.g. their own Slack).
   If YES: ACTIVATE FIRST -- initiate every `requires_permission` line NOW
   via a latchkey permission request (see the `connect-external-service` skill; the request
   opens the approval/login flow in the Imbue Studio app), wire up any
   `requires_secret` values, start the services, and get the app showing
   THE USER'S OWN DATA. Done for a data-backed app means the user can open it
   and see their own data -- NOT that a service starts or an endpoint returns
   200. Then tell them it is live and to take a look.
4. Only AFTER that (or immediately, if they chose different connectors -- the
   swap is then the first adaptation) ask: "How do you want to adapt it?"
5. Work through each requirement interactively, one at a time. Translate each
   into plain language, ask for a decision only when you genuinely need one,
   and resolve the obvious ones yourself.
6. When done, append a dated entry to "Adaptation history" below (never
   rewrite earlier entries) and commit.

## Publication history

This template's changelog: what each published version changed. The PUBLISHER
appends one entry per version (newest last); earlier entries are never rewritten.
This is distinct from "Adaptation history" below, which is the ADOPTERS' log.

### v1 (2026-12-18) -- first version: the Synced data window with its Data, Used in and Settings pages, Add connection that starts copying on its own, and invented sample data until the person connects an account

## Adaptation history

Each agent that adapts this template appends one dated entry below. Earlier
entries are never rewritten.
