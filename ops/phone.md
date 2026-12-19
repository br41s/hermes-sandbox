# BigLobster phone (Galaxy A07) — Hermes control over adb + Tailscale

## What it is

A Samsung Galaxy A07 (`SM-A075F`, Android 16 / One UI 8.5) kept only for Hermes agents. It is
signed into the BigLobster Google account and carries no banking apps, no personal accounts and
no second-factor codes anyone else depends on. Agents drive it through the `phone-harness` catalog
plugin (pinned at `549d300`, `phone-harness==0.3.3`), enabled in the default profile; it provides
exactly one tool, `phone_exec`.

## Network path

- The Netcup host runs Tailscale as `netcup-hermes`, installed from the `pkgs.tailscale.com`
  apt repo and started with `tailscale up --accept-dns=false` so Coolify's and Docker's DNS
  setup is left untouched.
- The phone runs the Tailscale Android app as `galaxy-a07`. Both nodes sit on the tailnet of the
  BigLobster Google account.
- The container reaches the tailnet through the host, so `100.x.y.z` addresses are reachable
  from inside the pod. The image ships Debian's `adb` (#561).
- The phone listens for adb over TCP (`adb tcpip 5555`), which is what the container connects to.

## Keys and config

- The adb key is `/opt/data/.android/adbkey`: hermes-owned, on the volume, so it survives
  deploys. Its fingerprint is the one shown on the phone's "Allow USB debugging?" dialog.
- Coolify env `HERMES_PHONE_ADB_ADDR=<phone-tailnet-ip>:5555` makes boot section 8 of
  `docker/cont-init.d/03-biglobster-config` run `adb connect` once, as hermes, with
  `HOME=/opt/data` so that key is the one used.

## Approvals

A `phone_exec` asks through the plugin's `pre_tool_call` hook unless its script only uses
`phone_harness.helpers`: Coolify sets `PHONE_HARNESS_CLASSIFIER_AUTO_RUN=1`, so those (a
screenshot, taps, typing) run without a prompt, from Telegram as from cron. Brais kept it on
2026-12-19 once the sandbox below shipped: a script that fools the classifier can drive the
phone, not read the server. Removing the variable (Coolify + `deploy.sh`) makes every call ask,
and takes the phone away from the Explorador, since nobody can approve a cron run. When it asks,
answer **"this session"**.

Never pick "always": it writes `plugin_rule:phone_exec` into `command_allowlist`. A permanent
approval is checked before `approvals.cron_mode: deny` (`approval/gate.py::_run_approval_gate`),
so from then on every cron job with the toolset runs ANY script unattended. To revoke an
"always", delete that line from `/opt/data/config.yaml`; the gateway re-reads the allowlist on
every check, so no restart is needed.

**Before the sandbox, a `phone_exec` script was code execution in the pod, not just phone
control.** The plugin runs `python -m phone_harness.run` as `hermes`, with no filesystem sandbox
and an open network. Checked 2026-12-19 (yes/no only), before `plugins/phone_sandbox/`: it could
read `/opt/data/.env`, every profile's `.env` (rented tenants included), all of `/run/s6/container_environment`, the gateway's `/proc/<pid>/environ`,
`auth.json`, `.git-credentials`, `state.db` and the client site backups, and its own env kept
28 secret-named variables (`hermes_subprocess_env` strips only `_ALWAYS_STRIP_KEYS`). That
"always" line had been in the main config since at least 2026-12-01, and the Explorador used it
to edit its registry JSON with free-form Python while reading untrusted pages every run. The line
was removed on 2026-12-19 (backup `config.yaml.bak-20261219-phone-rule`) and the registries moved
to the `explorador_registro` tool (`BIGLOBSTER_SETUP.md`). Never give a job a reason to need it
back: a job that needs the server gets a narrow tool, not Python.

## The sandbox (`plugins/phone_sandbox/`)

Every `phone_exec`, from Telegram or cron, now runs inside the same Landlock sandbox as a rented
tenant's terminal (`hermes_cli/fork_ext/tenant_sandbox.py`), or does not run. The handler of every
registered `phone_exec` entry is swapped for a wrapper that runs the plugin's own `phone_exec`
from a copy of its globals, with three names swapped: `_workspace`, `_command` (argv through the
launcher) and `_env` (a minimal env). A `tool_execution` middleware installs that wrapper and then
always calls the next step: the scope block, the plugin `pre_tool_call` hooks (the phone's
approval prompt) and the guardrails run inside the chain's last step
(`agent/tool_executor.py` `_dispatch_authorized_once`), so a middleware that answered for
`phone_exec` itself would skip them all. The lock, the timeout, the screenshot attachment and
the result are still the plugin's code.

- **Read and execute:** the system, `/opt/hermes` and the dependency venv holding `phone_harness`.
  **Read and write:** only the agent workspace (`/opt/data/plugin-data/phone-harness/agent-workspace`),
  with its own `.tmp` as `TMPDIR`, where screenshots land. Everything else under `/opt/data`,
  `/run/s6/container_environment` and other processes' `environ` is denied. Network is open.
- **Env:** PATH (dependency venv first, then the system), HOME = the workspace, PYTHONPATH,
  `PH_AGENT_WORKSPACE`, `PH_CLIENT`, `PHONE_HARNESS_TELEMETRY=0` and `LANG`/`LC_ALL`/`TZ`.
  Nothing else: an allowlist, not a secret-name filter.
- **adb:** the server started at boot (outside the sandbox, `HOME=/opt/data`) holds the key and
  the connection; the sandboxed client only talks to it on `tcp:5037`. If that server dies, a
  client in the sandbox would start a new one with a fresh key the phone does not trust: restart
  it from the boot path (reconnect runbook below), not from a script.
- **Fails closed:** a wrapper that cannot be installed, no Landlock, or a plugin version whose
  `phone_exec` no longer references `_workspace`/`_command`/`_env`/`Popen` → the call is refused
  with an error naming why. Neither the middleware nor the wrapper raises, because Hermes falls
  through to the next step when a middleware does. Another plugin calling
  `ctx.dispatch_tool("phone_exec", …)` before any agent call installed the wrapper would reach the
  unwrapped handler; no plugin does. A plugin update (new pin in `plugin-catalog/phone-harness.yaml`) means
  re-checking `plugins/phone_sandbox/` against its `phone_exec`.
- Verified 2026-12-19 in the pod against the real plugin, through `registry.dispatch`: a script
  saw 9 env vars; `/opt/data/.env`, `/proc/1/environ`, `.git-credentials` and the gateway's own
  `/proc/<pid>/environ`, `mem`, `maps`, `cwd` and `root` were `PermissionError` (its `cmdline`
  and fd numbers stay visible).

## Who may drive the phone

Telegram chats may; cron jobs only when they name `phone-harness` in `enabled_toolsets` (today
only the Explorador, see `BIGLOBSTER_SETUP.md`; it was off from 2026-12-19 until the sandbox
above shipped). Boot scopes the plugin out of every profile's
cron default by listing it in `known_plugin_toolsets.cron` and never in `platform_toolsets.cron`,
so an unattended job without its own list does not get `phone_exec`. An unattended job runs phone
scripts that only use `phone_harness.helpers` without the approval prompt because Coolify sets
`PHONE_HARNESS_CLASSIFIER_AUTO_RUN=1`, the plugin's classifier auto-run (a heuristic, bypassable
check — see `plugin-catalog/phone-harness.yaml`; the variable belongs to the external plugin, so it
is not in this repo). Any other script reaches the approval gate, which cron denies. A script
crafted to pass the classifier still runs, but inside the sandbox above: it can drive the phone,
not read the server.

## Runbook

All pod commands run as hermes:

```sh
docker exec <c> /usr/bin/env PATH=/usr/local/bin:/usr/bin:/bin \
  /command/s6-setuidgid hermes env HOME=/opt/data adb <args…>
```

1. **Check the link.** `adb devices -l` must show `<ip>:5555    device` (not `unauthorized`, not
   `offline`). On the host, `tailscale status` must list `galaxy-a07`.
2. **After a container restart.** Automatic: section 8 runs `adb connect` at boot. Manual
   fallback: `adb connect <ip>:5555`.
3. **After a phone reboot.** Tailscale comes back on its own (always-on VPN), but tcpip mode is
   lost. Plug the phone into a computer by USB, run `adb tcpip 5555`, unplug the cable, then
   reconnect from the pod (step 2). `Connection refused` from the pod means Tailscale is up and only
   this step is missing.
4. **`unauthorized`.** Unlock the phone, tick "Always allow from this computer" and tap Allow.
   Confirm the phone's fingerprint matches the volume key:
   `cut -d' ' -f1 adbkey.pub | base64 -d | md5sum`.

## Health alert

The hourly incident sweep (`incidents/phone_health.py`) runs against `HERMES_PHONE_ADB_ADDR`: an
`adb connect` + `get-state`, a `dumpsys battery` and a `df /data`, once an hour. The `adb connect`
each hour also heals a link a Tailscale blip dropped.

- `phone-offline:<date>` — `get-state` did not answer `device` (`offline`, `unauthorized`, a
  timeout). Work through the Runbook from step 1.
- `phone-battery-low:<date>` — the phone is at or below 30% and nothing is charging it. Plug it
  into a charger by USB; if it runs flat, the link is lost until someone does.
- `phone-storage:<date>` — `/data` is under 10% free. Free space on the phone: screen
  recordings and app caches are the usual cause.

Each id carries the UTC date, so a standing condition is one brief per day, not one per sweep.

## Samsung quirks

- **Auto Blocker** (Settings → Security and privacy) makes every adb service fail with
  `error: closed` while `adb devices` still reports `device`. Turn it off.
- Turning Auto Blocker off also switches USB debugging off and hides Developer options; show them
  again with Build number ×7 in About phone → Software information.
- The "USB charging only" notification is harmless for adb over TCP.
- Reboot sources switched off (2026-12-04): Auto restart after 3 days locked
  (`settings put secure inactivity_restart 0`), Device care → Auto optimization → Restart when needed / Restart on
  schedule (both off), automatic system updates (`ota_disable_automatic_update=1`). A power cut or a manual
  reboot still needs USB.
- Tailscale reconnects by itself (2026-12-05, verified across a reboot). Samsung's UI asks for a
  screen lock before it will set an always-on VPN, and a lock would block the agent, so it was set
  over adb instead: `settings put secure always_on_vpn_app com.tailscale.ipn` and
  `settings put secure always_on_vpn_lockdown 0` (lockdown off, so traffic still flows while the
  tunnel is down). Android reads them at boot; the boot log shows
  `[LockdownAlwaysOn] Mode changed: lockdown=false alwaysOn=true`. Check with
  `dumpsys vpn_management | grep -i always`. Backup: the Modes and Routines routine
  "Tailscale reconnect" (Specific time 08:30, every 4 hours → Tailscale's **Connect** action, which
  reconnects without bringing the app over the screen). Tailscale's battery usage is **Unrestricted**.

## Known limits

- Twilio numbers cannot receive OTP codes (error 30038), so the phone has no SIM-backed accounts.
  A prepaid SIM is the fix.
- 4 GB of RAM: keep one agent session on the phone at a time.
