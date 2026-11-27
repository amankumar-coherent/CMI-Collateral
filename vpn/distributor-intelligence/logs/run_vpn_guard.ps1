Set-Location "C:\Users\aman.kumar\distributor-intelligence"
$env:PYTHONIOENCODING = "utf-8"
$env:VPN_PAUSE_WAIT_SEC = "60"
$env:VPN_COOLDOWN_MIN = "8"
# Proton VPN guard (user 2026-11-16): watches Google blocks from every pipeline
# browser (data\vpn\blocks.log) and, when they pile up, pauses the pipeline
# (browsers close), clicks Disconnect in Proton VPN, connects the next country,
# verifies the new IP and resumes. Proton settings that made it work: Kill
# switch OFF (a failed connect must not cut the internet).
# Launch: conhost.exe --headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File <this file>
& .venv\Scripts\python.exe -u scripts\vpn_guard.py 2>&1 | Out-File -Encoding utf8 -Append "logs\vpn_guard.log"
