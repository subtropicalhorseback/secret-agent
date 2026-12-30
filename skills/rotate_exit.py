import subprocess
import random
from datetime import datetime

APPROVED_CITIES = [
    "ashburn", "boston", "chicago", "denver",
    "los angeles", "new york", "san jose", "seattle", "washington dc"
]

# One rotation at a time, and a stamp of the last switch (3 Dec 2026): vpn_guard
# (every 5 min) used to catch the tunnel mid-switch, call it down, and start a
# second rotation of its own. It now leaves the check alone while this lock is
# held or the stamp is under SETTLE_SECS old.
LOCK_PATH = "/run/chip/rotate_exit.lock"
STAMP_PATH = "/run/chip/rotated_at"
SETTLE_SECS = 180


def rotating_now():
    """True while a rotation runs or settles. For vpn_guard."""
    import fcntl
    import os
    import time
    try:
        if time.time() - os.path.getmtime(STAMP_PATH) < SETTLE_SECS:
            return True
    except OSError:
        pass
    try:
        with open(LOCK_PATH, "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fh, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    except OSError:
        return False


def rotate_node():
    import fcntl
    import os
    try:
        os.makedirs(os.path.dirname(LOCK_PATH), exist_ok=True)
        lock = open(LOCK_PATH, "a")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] another rotation is running — skipping.")
        return
    except OSError:
        lock = None                       # no /run/chip: rotate unlocked, as before
    try:
        _rotate_node()
    finally:
        if lock:
            lock.close()


def _rotate_node():
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # Deliberate off-window (mullvad: off) — don't fight the operator.
    import os
    if os.path.exists("/run/chip/mullvad_off"):
        print(f"[{timestamp}] mullvad_off flag present — skipping rotation.")
        return
    # A scoped home-route lease is open (home_route.py). Re-pointing the exit
    # node would churn the routing table underneath a live browser session.
    # The flag carries its own expiry, so a stale one can't pause us forever.
    if os.path.exists("/run/chip/rotate_paused"):
        try:
            expiry = open("/run/chip/rotate_paused").read().strip()
        except Exception:
            expiry = ""
        if expiry and datetime.now().isoformat() > expiry:
            print(f"[{timestamp}] rotate_paused expired — ignoring stale flag.")
        else:
            print(f"[{timestamp}] rotate_paused (home-route lease) — skipping rotation.")
            return
    try:
        result = subprocess.check_output(["tailscale", "exit-node", "list"], text=True)
        valid_nodes = []
        for line in result.split("\n"):
            line_lower = line.lower()
            if "mullvad" in line_lower:
                if any(city in line_lower for city in APPROVED_CITIES):
                    parts = line.split()
                    if parts:
                        valid_nodes.append(parts[0])

        if not valid_nodes:
            print(f"[{timestamp}] ⚠️ No approved US Mullvad nodes detected online.")
            return

        # Exits that already failed in this outage (vpn_guard, 15 Dec 2026: one retry
        # landed on an exit that stayed dead for hours). All tried = any.
        avoid = [a.strip().lower() for a in os.getenv("CHIP_ROTATE_AVOID", "").split(",") if a.strip()]
        if avoid:
            fresh = [n for n in valid_nodes if not any(a in n.lower() for a in avoid)]
            if fresh:
                valid_nodes = fresh
            else:
                print(f"[{timestamp}] every approved exit was tried in this outage — picking from all.")

        target      = random.choice(valid_nodes)
        target_line = next(line for line in result.split("\n") if target in line)
        city_name   = " ".join(target_line.split()[3:5])

        print(f"[{timestamp}] 🔄 Shifting exit node to: {city_name} ({target})")

        # Use tailscale set instead of tailscale up — preserves all other flags
        subprocess.run([
            "sudo", "-n", "tailscale", "set",
            f"--exit-node={target}",
            "--exit-node-allow-lan-access"
        ], check=True)

        print(f"✅ Success. Outbound traffic now routed through {target}.")
        try:
            open(STAMP_PATH, "w").write(datetime.now().isoformat(timespec="seconds"))
        except OSError:
            pass

    except Exception as e:
        print(f"[{timestamp}] ❌ Rotation failed: {e}")

if __name__ == "__main__":
    rotate_node()
