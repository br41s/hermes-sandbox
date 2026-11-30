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

Every `phone_exec` asks through the plugin's `pre_tool_call` hook. Answer **"this session"**.

Never pick "always": it writes `plugin_rule:phone_exec` into `command_allowlist`, and from then on
any cron job that reads untrusted text (comments, web pages) could drive the phone unattended.
To revoke an "always", delete that line from `/opt/data/config.yaml`; the gateway re-reads the
allowlist on every check, so no restart is needed.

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
3. **After a phone reboot.** tcpip mode is lost. Plug the phone into a computer by USB, run
   `adb tcpip 5555`, unplug the cable, then reconnect from the pod (step 2).
4. **`unauthorized`.** Unlock the phone, tick "Always allow from this computer" and tap Allow.
   Confirm the phone's fingerprint matches the volume key:
   `cut -d' ' -f1 adbkey.pub | base64 -d | md5sum`.

## Samsung quirks

- **Auto Blocker** (Settings → Security and privacy) makes every adb service fail with
  `error: closed` while `adb devices` still reports `device`. Turn it off.
- Turning Auto Blocker off also switches USB debugging off and hides Developer options; show them
  again with Build number ×7 in About phone → Software information.
- The "USB charging only" notification is harmless for adb over TCP.
- Samsung requires a secure screen lock for an always-on VPN, so always-on Tailscale is not set.
  Instead, Tailscale's battery usage is set to **Unrestricted**.

## Known limits

- Twilio numbers cannot receive OTP codes (error 30038), so the phone has no SIM-backed accounts.
  A prepaid SIM is the fix.
- 4 GB of RAM: keep one agent session on the phone at a time.
