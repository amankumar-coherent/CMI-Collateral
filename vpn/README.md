# Proton VPN guard

Google blocks by IP address. When many browsers search from one IP, Google shows "Sign in to continue", "Verifying your request", or a CAPTCHA, and searches stop. The guard moves the PC to a new Proton VPN server.

During a switch:
1. Every pipeline browser pauses on a `PAUSE` file and closes.
2. The guard clicks Disconnect in the Proton VPN app and connects to another country through Windows UI Automation. Proton VPN Plus without admin rights has no command-line client.
3. It checks that the public IP really changed.
4. It deletes `PAUSE`, and the browsers resume on fresh profiles.

The VPN covers the whole machine, so **only one guard may run per PC**. All projects running at the same time share one `VPN_DIR`, which holds `PAUSE`, `state.json` and `blocks.log`. Every Google AI Mode worker appends one line per block to `blocks.log`: `<epoch> <pid> <signin|verify|captcha|no_answer>`.

These are copies of the scripts from the two projects that run the guard. They are kept here for reference and run inside their own project. The block logging and the `PAUSE` check live in Coherent-Quadrant's `src/vendor_intel/scraping/google_ai_mode.py`.

## `coherent-quadrant/`: the Coherent-Quadrant version

| File | What it does |
|---|---|
| `scripts/vpn_guard.py` | Scores blocks over the last 10 minutes: sign-in 3, verify 2, no answer 1, CAPTCHA 0.5. It switches in three cases: the score reaches `VPN_SCORE_LIMIT` (30) after the cooldown; **1 browser** hits a sign-in wall, or **2 browsers** hit a sign-in or verify wall within 3 minutes; or `VPN_ROTATE_MIN` (20) minutes have passed on one server. If another `vpn_guard` is already running on the PC, it exits. |
| `scripts/vpn_switch.py` | Pause, disconnect, connect, IP check, resume. It picks an **unused country**: one whose IP was not seen in the last `VPN_RECENT_IP_HOURS` (24). `VPN_DIR` and `VPN_BROWSER_PATTERN` can be set in `.env`, so several projects can share one guard. |
| `RUN_MARKET_WITH_VPN.md` | How to run any market with the VPN switch: setup, Proton settings (kill switch OFF), and launching the guard. |
| `tests/test_vpn_hooks.py` | Tests for the block logging and `PAUSE` hooks in `google_ai_mode` (needs the Coherent-Quadrant `src`). |
| `scripts/setup_vpn_switch.ps1`, `scripts/vpn_switch_task.cmd` | The earlier **WireGuard** approach: a scheduled task with admin rights that moves WireGuard to the next config. It was replaced by the Proton app automation above. |

```
python scripts\vpn_switch.py --status
python scripts\vpn_switch.py --switch [--country US]
python scripts\vpn_switch.py --connect
python scripts\vpn_guard.py
```

## `distributor-intelligence/`: the guard that ran the CMI event check

This is the guard that was running on the PC during the CMI event-check runs, shared with the distributor-intelligence jobs. Launch it with:

```
conhost.exe --headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File <distributor-intelligence>\logs\run_vpn_guard.ps1
```

`logs/run_vpn_guard.ps1` sets `VPN_PAUSE_WAIT_SEC=60` and `VPN_COOLDOWN_MIN=8`, and writes to `logs\vpn_guard.log`.

`scripts/vpn_switch.py` contains the **low-load server choice** added on 2026-11-25. The user asked: "when you switch vpn then you think and switch to low server load".
- `country_loads()` reads the Proton app's own server cache, `%LOCALAPPDATA%\Proton\Proton VPN\Storage\Servers.*.bin`. It is a protobuf file, read by a small decoder (`_varint`, `_pb_fields`). In each record, field 3 is the server, with:
  - 5 = entry country;
  - 6 = exit country;
  - 12 = status (1 = online);
  - 14 = features (bit 1 Secure Core, bit 2 Tor; both skipped);
  - 15 = load %.

  The result is the average load of each country's online servers.
- `_low_load_country()` picks the lowest-load country among a rotation of 45. It skips the current country, countries already tried in this switch, and countries used in the last `VPN_REUSE_HOURS` (2). Recent use is taken from `state.json` and the `SWITCHED:` lines of the log. Each choice is logged as `lowest-load choice: <country> <load>%`. In the first switches it chose South Africa at 16% and Slovenia at 17%.

`scripts/vpn_guard.py` here is the earlier guard. It switches when 3 browsers hit a sign-in wall within 3 minutes, or when the block score reaches the limit.

## Rules learned while running

- Restart the guard only when no `PAUSE` file exists, so you never restart in the middle of a switch.
- Proton's **kill switch must be OFF**. Otherwise a failed connect cuts the internet for everything.
- The workers wait for the internet (up to 30 minutes) instead of skipping a search, so a switch never loses work.
