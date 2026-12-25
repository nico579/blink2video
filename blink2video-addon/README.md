# blink2video — Home Assistant add-on

This add-on runs [blink2video](https://github.com/nico579/blink2video) inside
Home Assistant. It is a thin wrapper around the published Docker image: the
dashboard, the clip archive and the daily/weekly/monthly assembly are exactly
the same as in the Docker install described in the main README.

It is an add-on, not a native integration: no entities, services or
automations are created. The dashboard and the clips are the interface.

## Install

1. In Home Assistant: **Settings → Add-ons → Add-on store**, then the
   three-dot menu → **Repositories**, and add
   `https://github.com/nico579/blink2video`.
2. Install **Blink2Video** from the store.
3. Open its **Configuration** tab and set the two options below. This step
   matters: with the default `trusted_hosts`, only `homeassistant.local` can
   open the dashboard.
4. Start the add-on.

Then open `http://<your-home-assistant>:8765`, or click **Blink2Video** in the
sidebar. On the very first run the settings panel appears (time zone, clips
folder), then the Blink sign-in page: address, password, and the code Blink
sends. Only a session token is stored, never the password.

Blink may then email you that a new device, an "iPhone 15 Pro", has signed in: that
is blink2video, whose Blink library presents itself as the Blink app on that phone.
If the email doesn't match a sign-in you made yourself, change your Blink password.

## Options

| Option | Default | Meaning |
|---|---|---|
| `timezone` | *(empty)* | Time zone used by the dashboard and the logs. Empty: Home Assistant's own, then whatever you pick in the dashboard settings. |
| `trusted_hosts` | `homeassistant.local` | Host names, IP addresses or subnets allowed to open the dashboard. |

Leave `timezone` empty unless you want to force a zone: once filled in, the
add-on re-applies it at every start, over any choice made in the dashboard.
Installed before version 0.31.3? Your options still say `Europe/Paris`:
clear the field to hand the choice back to the dashboard, which offers your
browser's zone in its settings.

`trusted_hosts` is the important one. The dashboard has no login of its own:
it only answers requests whose `Host` header (and `Origin`, when the browser
sends one) is covered by this list, and the add-on listens on every interface
because the published port is how you reach it. So this list *is* the access
control. Give it the address you type in the browser, separated by commas and
without a port:

- `homeassistant.local` — the default host name of Home Assistant OS;
- `192.168.1.50` — the IP address of your Home Assistant;
- `192.168.1.0/24` — the whole LAN, convenient and broader than needed.

The add-on re-applies both options each time it starts, so change them here
rather than in the web settings (the web panel shows and returns them as they
are).

## Files

- `/data` — settings, Blink session, logs, and the add-on options. Kept across
  updates and restarts.
- `/media/blink2video` — clips and assembled videos, browsable from
  **Media**. The first start pre-fills the clips folder with this path; a
  folder chosen in the web settings is kept. `/share` is mounted as well, for
  anyone who prefers a folder exposed by the Samba add-on.

## Updates

Every blink2video release publishes a new Docker image and bumps this add-on's
version to match. When Home Assistant offers an add-on update, install it: it
pulls the image of the same version. `test_addon_version.py` keeps
`config.yaml`, `build.yaml` and `runtime.VERSION` in sync, so a release cannot
ship an add-on pointing at another version.

## Troubleshooting

- **403 or a blank page.** The address in the browser is not covered by
  `trusted_hosts`. Add its host name, IP address or subnet and restart the
  add-on. The reason for the refusal (`Host received`, `Origin received`,
  client IP) is appended to `serve_erreurs.log` in the add-on's data folder.
- **Port 8765 already in use.** Another blink2video (Docker container or
  binary) is listening on the same host port. Stop it, or change the port in
  the add-on's **Network** section.
- **Clips do not appear in Media.** Check that the folder in the web settings
  is `/media/blink2video`, or a subfolder of `/media`.

## How it is built

`config.yaml` declares the add-on, `build.yaml` pins the application image
(`nico579dock/blink2video`, amd64 and aarch64), and `run.sh` adapts it to Home
Assistant: it reads `/data/options.json`, writes the time zone and trusted
hosts into the application settings, creates `/media/blink2video`, and drops
from root to the image's `blink2video` user before running
`python blink2video.py start`.

The same limitations as the application apply, in particular the absence of a
password on the dashboard: see the main
[README](https://github.com/nico579/blink2video#readme).
