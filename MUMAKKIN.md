# MUMAKKIN copy of the BigBlueButton installer

This repository is MUMAKKIN's reviewed copy of [bigbluebutton/bbb-install](https://github.com/bigbluebutton/bbb-install)
(LGPL-3.0, see `LICENSE`). The meetings server installs and updates from here only, never straight from the source.

| | |
|---|---|
| Source branch | `v4.0.x-release` |
| Source commit | `3e5473675f054f0b31c8fa613c6c6b69f3502161` (2026-11-16) |
| `bbb-install.sh` SHA-256 | `9f376b7c0a95b589ac2810fc310c0ceacbb0c63d014925293095f368fbe6b411` |
| BigBlueButton line | `noble-400` (4.0 on Ubuntu 24.04) |
| Reviewed on | 2026-12-04 |
| Pinned by | the commit of this repository that the server's install command names (a commit cannot change; a tag can) |

The packages it installs are signed by BigBlueButton (apt checks the signature); after each install the server's exact
package list and packages are kept as a GitHub release of this repository, so the server can be rebuilt as it was.

## Taking a newer version
1. Fetch the source branch, read the diff of `bbb-install.sh` against the tag in use.
2. Merge it into `main` and update the table above.
3. Run the install command with the new commit on the meetings server (it upgrades in place).

## How the server is controlled: from GitHub only
The meetings server follows this repository like the platform's server follows its own: `mumakkin/bootstrap.sh` is
run once on it, and from then on `mumakkin/autodeploy.sh` (cron, every 2 minutes) takes every new commit on `main`:

| Changed on GitHub | What the server does |
|---|---|
| `mumakkin/settings.env` or `bbb-install.sh` | runs the installer again with those values (upgrades in place) |
| `mumakkin/configure.sh` or `mumakkin/branding/` | applies MUMAKKIN's Arabic, name, logo, first slide and colours |
| a new `mumakkin/hooks/YYYY-MM-DD-*.sh` | runs it once |

Log on the server: `/var/log/mumakkin-bbb-deploy.log`; the deployed commit: `/var/lib/mumakkin-bbb/deployed`.

## The meetings AI worker (decisions 938-940)

`mumakkin/ai-worker/` installs the platform's transcription worker on this server (`install.sh`, run by
`autodeploy.sh` when the folder changes). It asks the platform for work with its own device key, never while a meeting
is running here, and within the share of the server set in `worker.env`. Two private values are put on the server by
the manager himself, never through GitHub: `/etc/mumakkin/ai-worker.key` (the key the platform shows once when the
device «خادم الاجتماعات» is registered) and `/etc/mumakkin/ai-worker.env` (`HF_TOKEN=…`).

## The communication sender (decisions 963, 964, 975-977)

`mumakkin/comm-worker/` sends what the platform hands it through its door (`/api/public/worker`): mail, app
notifications, calendar events and social posts, with the same code the platform server used, and reports each result
back. It holds no database key. The manager registers the worker in the platform with its kinds of work and puts on
the server `/etc/mumakkin/comm-worker.key` and `/etc/mumakkin/comm-worker.env` (the providers' secrets). A kind moves
here when its platform sender is switched off in the setting `one.workers.platform_senders`; switching it back on is
the rollback.
