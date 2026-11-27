#!/usr/bin/env python3
"""Proton VPN server switching by driving the Proton VPN app's own window
(user 2026-11-16: Proton VPN Plus, no admin rights -> no WireGuard CLI, so
the app is controlled through Windows UI Automation).

When Google blocks the pipeline's IP, switch() does, in this order (user:
"when you click Disconnect, first stop all browsers, then after connect
resume"):
  1. pause: create data/vpn/PAUSE. google_ai_mode.ask() sees it before its
     next query, CLOSES its browser and waits;
  2. wait until every pipeline browser has closed (max PAUSE_WAIT_SEC, then
     the leftovers are closed);
  3. click Disconnect in Proton VPN and wait for "Unprotected";
  4. connect to the next country in the rotation (search box + that
     country's Connect button), wait for the protected state;
  5. check the new public IP really changed and the internet works;
  6. resume: delete PAUSE -> every worker opens a fresh browser and goes on.

Automation ids (Proton VPN 5.1.9): ConnectionCardConnectButton (when off),
ConnectionCardDisconnectButton (when on), ProtectionTitle ("Protected" /
"Unprotected"), SearchTextBox, Connect_to_<code> (UK, not GB).

Usage:
    python scripts/vpn_switch.py --status
    python scripts/vpn_switch.py --switch [--country US]
    python scripts/vpn_switch.py --connect        # connect if not connected
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VPN_DIR = ROOT / "data" / "vpn"
PAUSE_FILE = VPN_DIR / "PAUSE"
STATE_FILE = VPN_DIR / "state.json"
LOG_FILE = ROOT / "logs" / "vpn_switch.log"
LAUNCHER = r"C:\Program Files\Proton\VPN\ProtonVPN.Launcher.exe"

# Rotation: countries with many Proton servers and normal Google service.
ROTATION: tuple[tuple[str, str], ...] = (
    ("US", "United States"), ("NL", "Netherlands"), ("DE", "Germany"),
    ("UK", "United Kingdom"), ("CA", "Canada"), ("SE", "Sweden"),
    ("CH", "Switzerland"), ("FR", "France"), ("SG", "Singapore"),
    ("JP", "Japan"), ("AU", "Australia"), ("ES", "Spain"),
    ("IT", "Italy"), ("BE", "Belgium"), ("AT", "Austria"),
    ("DK", "Denmark"), ("NO", "Norway"), ("PL", "Poland"),
    # 2026-11-25: more countries (same list Coherent-Quadrant's guard used) so a low-load one is
    # usually free. A name Proton's search does not find just fails the connect; the next is tried.
    ("IE", "Ireland"), ("FI", "Finland"), ("PT", "Portugal"), ("CZ", "Czechia"),
    ("RO", "Romania"), ("HU", "Hungary"), ("IS", "Iceland"), ("LU", "Luxembourg"),
    ("NZ", "New Zealand"), ("HK", "Hong Kong"), ("KR", "South Korea"), ("TW", "Taiwan"),
    ("MX", "Mexico"), ("BR", "Brazil"), ("IL", "Israel"), ("EE", "Estonia"),
    ("LV", "Latvia"), ("LT", "Lithuania"), ("SK", "Slovakia"), ("SI", "Slovenia"),
    ("BG", "Bulgaria"), ("GR", "Greece"), ("HR", "Croatia"), ("RS", "Serbia"),
    ("ZA", "South Africa"), ("AR", "Argentina"), ("CL", "Chile"),
)
# user 2026-11-25: "when you switch vpn ... switch to low server load". Each switch goes to the
# rotation country with the LOWEST average load (Proton app's own server list, refreshed by the
# app), among countries not used in the last REUSE_HOURS (Google remembers a flagged IP).
# Proton's country Connect button then picks that country's best (load-aware) server.
REUSE_HOURS = float(os.environ.get("VPN_REUSE_HOURS") or 2)
PROTON_SERVERS = Path(os.environ.get("LOCALAPPDATA", "")) / "Proton" / "Proton VPN" / "Storage"
PAUSE_WAIT_SEC = int(os.environ.get("VPN_PAUSE_WAIT_SEC") or 180)
# Browser profiles of the pipeline (closed during a switch). Never the
# user's own Chrome, never Coherent-Quadrant.
BROWSER_PATTERN = r"_profile_|ai_mode_pverify|ai_mode_status"


def log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    LOG_FILE.parent.mkdir(exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def public_ip(timeout: float = 10.0) -> str:
    for url in ("https://api.ipify.org", "https://ifconfig.me/ip"):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                return r.read().decode().strip()
        except Exception:
            continue
    return ""


def _window():
    from pywinauto import Desktop
    desk = Desktop(backend="uia")
    try:
        w = desk.window(title="Proton VPN")
        w.wait("exists", timeout=5)
        return w
    except Exception:
        subprocess.Popen([LAUNCHER])
        w = desk.window(title="Proton VPN")
        w.wait("exists", timeout=60)
        return w


def _by_id(w, aid: str):
    return w.child_window(auto_id=aid)


def status() -> dict:
    """Proton 5.1.9: connected screen = ProtectionTitle "Protected" and a
    ConnectionCardDisconnectButton; disconnected = "Unprotected" and
    ConnectionCardConnectButton; anything else (Connecting...) = not yet."""
    w = _window()
    try:
        title = _by_id(w, "ProtectionTitle").window_text().strip()
    except Exception:
        title = ""
    return {"protection": title, "connected": title.lower() == "protected"}


def _wait(cond, timeout: float, what: str) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            if cond():
                return True
        except Exception:
            pass
        time.sleep(2)
    log(f"timeout waiting for: {what}")
    return False


def disconnect() -> bool:
    w = _window()
    if status()["protection"].lower() == "unprotected":
        return True
    # 2026-11-18: after a slow connect Proton can sit in "Connecting..." with no
    # Disconnect button (ElementNotFoundError aborted the whole switch and left
    # the browsers on a blocked IP). Try the Disconnect / Cancel buttons; if
    # neither exists, carry on - connecting to a new country still works.
    for auto_id in ("ConnectionCardDisconnectButton", "ConnectionCardCancelButton"):
        try:
            btn = _by_id(w, auto_id)
            if not btn.exists():
                continue
            log(f"clicking {auto_id}")
            btn.invoke()
            return _wait(lambda: status()["protection"].lower() == "unprotected", 60, "Unprotected")
        except Exception:  # noqa: BLE001
            continue
    for b in w.descendants(control_type="Button"):
        try:
            label = (b.window_text() or "").lower()
        except Exception:  # noqa: BLE001
            continue
        if label in ("disconnect", "cancel", "cancel connection"):
            log(f"clicking '{label}' button")
            b.invoke()
            return _wait(lambda: status()["protection"].lower() == "unprotected", 60, "Unprotected")
    log(f"no Disconnect/Cancel button (state '{status()['protection']}') - connecting directly")
    return False


def connect(iso: str, name: str) -> bool:
    w = _window()
    box = _by_id(w, "SearchTextBox")
    box.set_focus()
    box.set_edit_text(name)
    time.sleep(2)
    btn = _by_id(w, f"Connect_to_{iso}")
    if not _wait(lambda: btn.exists(), 15, f"Connect_to_{iso}"):
        return False
    log(f"connecting to {name} ({iso})")
    btn.invoke()
    # 180 s (was 120): on 2026-11-18 three connects timed out at 120 s but
    # Proton finished connecting shortly after.
    ok = _wait(lambda: status()["connected"], 180, f"connected to {name}")
    try:
        box.set_edit_text("")
    except Exception:
        pass
    return ok


def _varint(b: bytes, i: int) -> tuple[int, int]:
    r = s = 0
    while True:
        x = b[i]
        i += 1
        r |= (x & 0x7F) << s
        s += 7
        if x < 128:
            return r, i


def _pb_fields(b: bytes) -> list[tuple[int, object]]:
    """Minimal protobuf wire decoder (the Proton app's Servers.*.bin cache)."""
    i, out = 0, []
    while i < len(b):
        k, i = _varint(b, i)
        f, t = k >> 3, k & 7
        if t == 0:
            v, i = _varint(b, i)
        elif t == 1:
            v, i = b[i:i + 8], i + 8
        elif t == 5:
            v, i = b[i:i + 4], i + 4
        elif t == 2:
            n, i = _varint(b, i)
            v, i = b[i:i + n], i + n
        else:
            raise ValueError(f"wire type {t}")
        out.append((f, v))
    return out


def country_loads() -> dict[str, float]:
    """Average load (0-100) of each country's normal online servers, from the Proton app's
    server cache. Server record: 5 entry country, 6 exit country, 12 status (1 online),
    14 features (bit 1 Secure Core, 2 Tor), 15 load. Empty dict if the cache can't be read."""
    try:
        f = max(PROTON_SERVERS.glob("Servers.*.bin"), key=lambda p: p.stat().st_mtime)
        loads: dict[str, list[int]] = {}
        for fn, rec in _pb_fields(f.read_bytes()):
            if fn != 3 or not isinstance(rec, bytes):
                continue
            d = {k: v for k, v in _pb_fields(rec) if k in (5, 6, 12, 14, 15)}
            if d.get(5) != d.get(6) or d.get(12) != 1 or int(d.get(14) or 0) & 3 or 15 not in d:
                continue
            loads.setdefault(d[6].decode(), []).append(int(d[15]))
        return {c: sum(v) / len(v) for c, v in loads.items() if v}
    except Exception as exc:  # noqa: BLE001
        log(f"server loads unreadable ({type(exc).__name__}: {exc}) - least recently used country")
        return {}


def _low_load_country(st: dict, tried: set[str]) -> tuple[str, str]:
    """Rotation country with the lowest load, skipping the current one, ones tried in this
    switch and ones used in the last REUSE_HOURS (if that leaves fewer than 3, the least
    recently used half). Without load data: the least recently used country."""
    used = dict(st.get("used", {}))
    # switches made before "used" was kept: "[2026-11-25 19:15:22] SWITCHED: a -> b (Germany), ..."
    by_name = {n: i for i, n in ROTATION}
    try:
        for line in LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-3000:]:
            if "SWITCHED:" not in line or "), switch" not in line:
                continue
            name = line.rsplit("(", 1)[-1].split(")", 1)[0]
            iso = by_name.get(name)
            if iso:
                t = time.mktime(time.strptime(line[1:20], "%Y-%m-%d %H:%M:%S"))
                used[iso] = max(used.get(iso, 0.0), t)
    except (OSError, ValueError):
        pass
    cur = st.get("country", "")
    pool = [c for c in ROTATION if c[0] not in tried and c[1] != cur] or list(ROTATION)
    fresh = [c for c in pool if time.time() - used.get(c[0], 0.0) > REUSE_HOURS * 3600]
    if len(fresh) < 3:
        fresh = sorted(pool, key=lambda c: used.get(c[0], 0.0))[:max(3, len(pool) // 2)]
    loads = country_loads()
    if not loads:
        return min(fresh, key=lambda c: used.get(c[0], 0.0))
    best = min(fresh, key=lambda c: (loads.get(c[0], 101.0), used.get(c[0], 0.0)))
    top = sorted((loads.get(i, 101.0), i) for i, _ in fresh)[:5]
    log(f"lowest-load choice: {best[1]} ({loads.get(best[0], 0):.0f}% load); next best "
        + ", ".join(f"{i} {l:.0f}%" for l, i in top[1:]))
    return best


def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"next": 0, "switches": 0}


def _save_state(st: dict) -> None:
    VPN_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def _pipeline_browsers() -> int:
    ps = ("(Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | Where-Object { "
          f"$_.CommandLine -match '{BROWSER_PATTERN}' -and $_.CommandLine -notmatch 'Coherent' "
          "}).Count")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                             text=True, timeout=60).stdout.strip()
        return int(out or 0)
    except Exception:
        return -1


def _close_pipeline_browsers() -> None:
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | Where-Object { "
          f"$_.CommandLine -match '{BROWSER_PATTERN}' -and $_.CommandLine -notmatch 'Coherent' "
          "} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
    # 2026-11-20: with 20 browsers + a status check the PC was so loaded that
    # this WMI query took >120 s; the TimeoutExpired aborted the whole switch
    # and left every browser on the blocked IP. Wait longer, and if it still
    # times out carry on: Proton reconnecting cuts the old sessions anyway.
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=300)
    except subprocess.TimeoutExpired:
        log("closing pipeline browsers timed out (PC busy) - switching anyway")


def pause(reason: str) -> None:
    VPN_DIR.mkdir(parents=True, exist_ok=True)
    PAUSE_FILE.write_text(f"{time.strftime('%H:%M:%S')} {reason}", encoding="utf-8")
    log(f"PAUSE set ({reason}) - waiting for pipeline browsers to close")
    end = time.time() + PAUSE_WAIT_SEC
    while time.time() < end:
        n = _pipeline_browsers()
        if n == 0:
            log("all pipeline browsers closed")
            return
        time.sleep(5)
    log(f"{_pipeline_browsers()} browser(s) still open after {PAUSE_WAIT_SEC}s - closing them")
    _close_pipeline_browsers()
    time.sleep(5)


def resume() -> None:
    try:
        PAUSE_FILE.unlink()
    except FileNotFoundError:
        pass
    log("PAUSE removed - browsers reopen and the pipeline resumes")


def switch(reason: str = "manual", country: str | None = None) -> bool:
    """Pause -> disconnect -> connect next country -> verify IP -> resume.
    The pause is ALWAYS lifted at the end, even if the switch failed, so a
    UI hiccup can never freeze the pipeline."""
    st = _load_state()
    old_ip = public_ip()
    pause(reason)
    ok = False
    tried: set[str] = set()
    try:
        if not disconnect():
            log("disconnect did not complete")
        for attempt in range(3):
            if country:
                iso, name = next(((i, n) for i, n in ROTATION if i == country.upper()),
                                 (country.upper(), country))
            else:
                iso, name = _low_load_country(st, tried)
            tried.add(iso)
            # a country tried (connected or failed) counts as used, so the next switch skips it
            st.setdefault("used", {})[iso] = time.time()
            if connect(iso, name):
                new_ip = ""
                end = time.time() + 60   # the tunnel needs a moment to carry traffic
                while time.time() < end:
                    new_ip = public_ip(timeout=8)
                    if new_ip and new_ip != old_ip:
                        break
                    time.sleep(4)
                if new_ip and new_ip != old_ip:
                    st["switches"] = st.get("switches", 0) + 1
                    st["last_switch"] = time.time()
                    st["country"] = name
                    st["ip"] = new_ip
                    log(f"SWITCHED: {old_ip or '?'} -> {new_ip} ({name}), switch #{st['switches']}")
                    ok = True
                    break
                log(f"connected to {name} but IP check failed (old {old_ip}, new {new_ip or 'none'})")
            country = None
        _save_state(st)
    except Exception as exc:  # noqa: BLE001
        log(f"switch error: {type(exc).__name__}: {exc}")
    finally:
        resume()
    return ok


def ensure_connected() -> bool:
    if status()["connected"]:
        return True
    st = _load_state()
    iso, name = ROTATION[st["next"] % len(ROTATION)]
    st["next"] = (st["next"] + 1) % len(ROTATION)
    _save_state(st)
    return connect(iso, name)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--switch", action="store_true")
    ap.add_argument("--connect", action="store_true")
    ap.add_argument("--country", default=None)
    args = ap.parse_args()
    if args.status:
        print(status(), "ip:", public_ip())
    elif args.switch:
        print("ok" if switch("manual", args.country) else "FAILED")
    elif args.connect:
        print("ok" if ensure_connected() else "FAILED", public_ip())


if __name__ == "__main__":
    main()
