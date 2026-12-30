"""vpn_guard.check_dns_relay — Pi-hole's encrypted upstream and its fail-safe.

Standalone, no pytest. Docker is a fake: no container is touched, nothing is
sent. Exits non-zero on failure.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import vpn_guard  # noqa: E402

vpn_guard.log = lambda msg: None
FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {detail}")


class FakeDocker:
    def __init__(self, relay_up=True, fixed_by_restart=True, upstream="[ 127.0.0.1#5053 ]", deployed=True):
        self.relay_up, self.fixed_by_restart = relay_up, fixed_by_restart
        self.upstream, self.deployed, self.calls = upstream, deployed, []

    def __call__(self, args, timeout=20):
        self.calls.append(args)
        if args[0] == "inspect":
            return (0, "true\n") if self.deployed else (1, "Error: No such object: dns-relay")
        if args[0] == "restart":
            self.relay_up = self.relay_up or self.fixed_by_restart
            return 0, "dns-relay"
        if "dig" in args:
            return (0, ";; ->>HEADER<<- status: NOERROR") if self.relay_up else (9, ";; connection timed out")
        if args[-1] == "dns.upstreams":
            return 0, self.upstream
        if "dns.upstreams" in args:
            self.upstream = "[ " + args[-1].strip("[]").replace('"', "") + " ]"
            return 0, self.upstream
        return 0, ""


import tempfile  # noqa: E402


def run(d, need=1, state=None):
    told = []
    r = vpn_guard.check_dns_relay(run=d, wait=lambda s: None, tell=lambda text, **k: told.append((text, k)),
                                  need=need, state_dir=state or tempfile.mkdtemp(prefix="relay_"))
    return r, told


d = FakeDocker()
r, told = run(d)
check("a healthy relay is left alone", r == "ok" and not told and not any(c[0] == "restart" for c in d.calls), d.calls)

d = FakeDocker(relay_up=False)
r, told = run(d)
check("a stranded relay is restarted, quietly", r == "restarted" and ["restart", "dns-relay"] in d.calls
      and not told and "5053" in d.upstream, (r, d.calls))

d = FakeDocker(relay_up=False, fixed_by_restart=False)
r, told = run(d)
check("a relay a restart can't fix: Pi-hole fails over to plain DNS and the admin hears, urgently",
      r == "failover" and "8.8.8.8" in d.upstream and told and told[0][1].get("urgent") is True, (r, d.upstream, told))

d = FakeDocker(relay_up=True, upstream="[ 8.8.8.8, 8.8.4.4 ]")
r, told = run(d)
check("once the relay is healthy again, Pi-hole goes back to it and says so",
      r == "restored" and "5053" in d.upstream and told, (r, d.upstream))

d = FakeDocker(relay_up=False, fixed_by_restart=False, upstream="[ 8.8.8.8, 8.8.4.4 ]")
r, told = run(d)
check("already failed over and still down: no repeat alert every 5 minutes", r == "failover" and not told, told)

d = FakeDocker(deployed=False)
r, told = run(d)
check("a box without the relay is skipped", r == "skipped" and len(d.calls) == 1, d.calls)

ST = tempfile.mkdtemp(prefix="relay_state_")
d = FakeDocker(relay_up=False)
r1, t1 = run(d, need=2, state=ST)
check("one miss (an exit rotation) does nothing but wait", r1 == "miss" and not t1
      and not any(c[0] == "restart" for c in d.calls), (r1, d.calls))
r2, t2 = run(d, need=2, state=ST)
check("a second miss in a row restarts the relay", r2 == "restarted" and ["restart", "dns-relay"] in d.calls, r2)
d = FakeDocker(relay_up=True)
run(d, need=2, state=ST)
check("a good check clears the miss count", not os.path.exists(os.path.join(ST, "dns_relay_miss")))
ST2 = tempfile.mkdtemp(prefix="relay_state_")
d = FakeDocker(relay_up=False, fixed_by_restart=False)
run(d, need=1, state=ST2)
d.relay_up = True
r, told = run(d, need=1, state=ST2)
check("an urgent failover alert gets an urgent all-clear", r == "restored" and told
      and told[0][1].get("urgent") is True, told)
d = FakeDocker(relay_up=True, upstream="[ 8.8.8.8, 8.8.4.4 ]")
r, told = run(d, need=1)
check("a quiet recovery (no alert was sent) stays routine", r == "restored" and told[0][1].get("urgent") is False,
      told)

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
