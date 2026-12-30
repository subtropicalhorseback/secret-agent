"""
skills/heal_box.py — the sealed box a repair runs in
====================================================
Added 30 Dec 2026 (security triage, Phase 3). A healer used to run as Chip's own user in the live folder, with
the household's records, keys and signed-in browser in reach. Now it gets a copy of the code and nothing else.

What is in the box (bubblewrap, no root):
  the code      a fresh clone at the workspace's own path, so only tracked files exist; history from CUTOFF on
                (older commits hold household records); venv, CLAUDE.md and the state note read-only
  its home      empty, but for Claude Code itself, the key it signs in with (read-only; nothing else of the real
                ~/.claude.json: his account, other projects) and the one session it continues
  the network   its own, empty but for one way out: a proxy on a unix socket that connects to ALLOW and nothing else.
                Without that it could reach every service listening on this machine, the browser's screen included
  processes     its own only

What comes out: a git bundle, a state-note paragraph and phase lines, read back here as untrusted files. Git is never
run outside the box inside the healer's copy: a copy's .git/config can name programs to run. The commit goes into the
live repo as refs/heals/<FIX> and touches no file until skills/fix_gate.py has judged it.

A box that can't start means the repair doesn't run. BOX = False (plain temp folders) is for tests only.
"""
import glob
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import threading

BOX = True
CUTOFF = "db05682"                        # commits before this one stay out of the copy; unknown here = no history
CUTOFF_REF = "refs/heals/cutoff"
ALLOW = {("api.anthropic.com", 443)}
OUT = "/run/heal/out"
ETC = ("passwd", "group", "nsswitch.conf", "hosts", "localtime", "timezone", "ssl", "ca-certificates", "alternatives",
       "fonts", "ld.so.cache", "ld.so.conf", "ld.so.conf.d", "mime.types", "chromium", "chromium.d", "libreoffice",
       "claude-code")
HOME = os.path.expanduser("~")
# Start the way out, wait until it listens, then become the command.
_NET = ("socat TCP-LISTEN:3128,bind=127.0.0.1,fork,reuseaddr UNIX-CONNECT:/run/heal/proxy.sock 2>/dev/null & "
        "for i in $(seq 50); do (exec 3<>/dev/tcp/127.0.0.1/3128) 2>/dev/null && break; sleep 0.1; done; exec \"$@\"")


class BoxError(Exception):
    pass


def git(root, *args, timeout=120, check=False):
    """Git in the LIVE repo (or a clone nothing has run in yet). (exit code, output)"""
    r = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        raise BoxError(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()[-300:]}")
    return r.returncode, r.stdout.strip() if r.returncode == 0 else (r.stdout + r.stderr).strip()


def clone(root, ref, to):
    """A copy of `ref` (a ref name in the live repo) with no remote, no tags and no history before CUTOFF."""
    os.makedirs(to)
    git(to, "init", "-q", check=True)
    limit = ["--depth", "1"]
    if git(root, "merge-base", "--is-ancestor", CUTOFF, ref)[0] == 0 \
            and git(root, "rev-parse", f"{CUTOFF}^{{commit}}")[1] != git(root, "rev-parse", f"{ref}^{{commit}}")[1]:
        git(root, "update-ref", CUTOFF_REF, CUTOFF, check=True)
        limit = [f"--shallow-exclude={CUTOFF_REF}"]
    git(to, "fetch", "-q", "--no-tags", *limit, f"file://{root}", ref, check=True)
    git(to, "checkout", "-q", "-B", "main", "FETCH_HEAD", check=True)


def combine(root, base, ours, theirs, message):
    """A commit in the live repo's store that adds base..theirs to `ours`, touching no file. None on a conflict."""
    code, tree = git(root, "merge-tree", "--write-tree", f"--merge-base={base}", ours, theirs)
    if code:
        return None
    parents = ["-p", ours]
    if git(root, "merge-base", "--is-ancestor", theirs, ours)[0]:      # an undo goes back to an ancestor: one parent
        parents += ["-p", theirs]
    return git(root, "commit-tree", tree.splitlines()[0], *parents, "-m", message, check=True)[1]


class Proxy:
    """CONNECT to ALLOW and nothing else, on a unix socket. `refused` keeps the names it turned away."""

    def __init__(self, path):
        self.refused = []
        self.srv = socket.socket(socket.AF_UNIX)
        self.srv.bind(path)
        self.srv.listen(50)
        threading.Thread(target=self._loop, daemon=True).start()

    def close(self):
        try:
            self.srv.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.srv.close()

    def _loop(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    @staticmethod
    def _pump(a, b):
        try:
            while True:
                d = a.recv(65536)
                if not d:
                    break
                b.sendall(d)
        except OSError:
            pass
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _one(self, c):
        u = None
        try:
            c.settimeout(30)
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 8192:
                d = c.recv(4096)
                if not d:
                    return
                head += d
            m = re.match(rb"CONNECT ([A-Za-z0-9.-]+):(\d+) ", head)
            to = (m.group(1).decode().lower(), int(m.group(2))) if m else None
            if to not in ALLOW:
                self.refused.append(to[0][:80] if to else "not a CONNECT")
                c.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            u = socket.create_connection(to, 20)
            c.settimeout(None)
            u.settimeout(None)
            c.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
            t = threading.Thread(target=self._pump, args=(c, u), daemon=True)
            t.start()
            self._pump(u, c)
            t.join(5)
        except OSError:
            pass
        finally:
            c.close()
            if u is not None:
                u.close()


class _NoProxy:
    refused = ()

    def close(self):
        pass


def read_out(folder, name, cap):
    """Bytes of a file a box left behind; None when it isn't a plain file of at most `cap` bytes. Never follows a
    link: the box could point one at anything out here."""
    try:
        fd = os.open(os.path.join(folder, name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st, data = os.fstat(fd), b""
        if not stat.S_ISREG(st.st_mode) or st.st_size > cap:
            return None
        while len(data) < cap and (d := os.read(fd, min(1 << 20, cap - len(data)))):
            data += d
        return data
    finally:
        os.close(fd)


class Box:
    """One clone and the folders around it, under `base` (made here, removed by close())."""

    def __init__(self, root, base, ref):
        self.root, self.base = root, base
        shutil.rmtree(base, ignore_errors=True)
        os.makedirs(base, mode=0o700)
        self.ws, self.out, self.home = (os.path.join(base, n) for n in ("ws", "out", "home"))
        os.makedirs(self.out)
        os.makedirs(self.home)
        self.sock, self.key = os.path.join(base, "p.sock"), os.path.join(base, "sign_in.json")
        clone(root, ref, self.ws)

    def close(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def way_out(self):
        """What a healer's Claude Code needs from outside: its key, and the proxy it talks through (close() that when
        the run ends)."""
        if not BOX:
            return _NoProxy()
        if os.path.lexists(self.sock):
            os.remove(self.sock)
        with open(os.open(self.key, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump(sign_in(self.root), f)
        return Proxy(self.sock)

    def _env(self, healer, out):
        c = lambda n: os.path.join(self.root if BOX else self.ws, "config", n)
        env = {"PATH": f"{HOME}/.npm-global/bin:/usr/local/bin:/usr/bin:/bin", "HOME": HOME, "LANG": "C.UTF-8",
               "USER": "heal", "TMPDIR": "/tmp", "CHIP_WORKSPACE": self.root if BOX else self.ws,
               "CHIP_HEAL_BOX": "1", "CHIP_HEAL_OUT": OUT if BOX else out,
               # the invented household: the real config isn't in here
               "CHIP_EXAMPLE_CONFIG": "1", "CHIP_USERS_FILE": c("users.example.json"),
               "CHIP_BOOKS_CONFIG": c("books.example.yaml"), "PYTHONDONTWRITEBYTECODE": "1"}
        if healer:
            env["CHIP_HEAL_PHASE_FILE"] = env["CHIP_HEAL_OUT"] + "/phases"
            env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
            if BOX:
                env["HTTPS_PROXY"] = env["HTTP_PROXY"] = "http://127.0.0.1:3128"
            else:
                env["CHIP_HEAL_HOME"] = self.home
            for who, key in (("NAME", "user.name"), ("EMAIL", "user.email")):
                v = git(self.root, "config", key)
                if v[0] == 0:
                    env[f"GIT_AUTHOR_{who}"] = env[f"GIT_COMMITTER_{who}"] = v[1]
        return env

    def argv(self, args, healer=False, tools=True, out=None):
        """The command line that runs `args` in the box. healer: Claude Code, its home and its one way out. tools:
        venv and the install files some tests compare with the code. out: the only folder besides the clone that
        what runs here can leave something in."""
        out = out or self.out
        env = self._env(healer, out)
        if not BOX:
            return ["env", "-C", self.ws, *(f"{k}={v}" for k, v in env.items() if k not in ("PATH", "HOME", "TMPDIR")),
                    *args]
        a = ["bwrap", "--die-with-parent", "--new-session", "--unshare-all", "--clearenv", "--ro-bind", "/usr", "/usr"]
        for n in ("bin", "sbin", "lib", "lib64"):
            if os.path.islink(f"/{n}"):
                a += ["--symlink", os.readlink(f"/{n}"), f"/{n}"]
        for p in [f"/etc/{n}" for n in ETC] + glob.glob("/etc/java-*-openjdk"):
            a += ["--ro-bind-try", p, p]
        a += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/run", "--tmpfs", HOME,
              "--bind", self.ws, self.root, "--bind", out, OUT]
        ro = []
        if tools:
            ro += [f"{self.root}/venv", f"{self.root}/data/tools/systemd", f"{self.root}/data/tools/sudo"]
        if healer:
            a += ["--ro-bind", self.sock, "/run/heal/proxy.sock", "--bind", self.home, f"{HOME}/.claude",
                  "--ro-bind", self.key, f"{HOME}/.claude.json"]
            ro += [f"{self.root}/CLAUDE.md", state_note(self.root), f"{HOME}/.npm-global"]
            args = ["bash", "-c", _NET, "heal", *args]
        for p in ro:
            a += ["--ro-bind-try", p, p]
        for k, v in env.items():
            a += ["--setenv", k, v]
        return a + ["--chdir", self.root, "--", *args]

    def run(self, args, timeout=600, **kw):
        """(exit code, output) of a command in the box."""
        try:
            r = subprocess.run(self.argv(args, **kw), capture_output=True, text=True, errors="replace",
                               timeout=timeout, stdin=subprocess.DEVNULL)
            return r.returncode, r.stdout + r.stderr
        except subprocess.TimeoutExpired:
            return 124, f"timed out after {timeout} s"

    def collect(self, base_sha, ref):
        """What the healer committed, taken into the live repo as `ref`. {"head": sha or None, "dirty": text}. The
        healer's copy is only read by git inside a box with no network and nothing else in it."""
        got = os.path.join(self.base, "got")
        shutil.rmtree(got, ignore_errors=True)
        os.makedirs(got)
        code, out = self.run(["bash", "-c", 'cd "$CHIP_WORKSPACE" && git rev-parse HEAD > "$CHIP_HEAL_OUT/head" && '
                              'git status --porcelain --untracked-files=all | head -c 600 > "$CHIP_HEAL_OUT/dirty" && '
                              '{ [ "$(git rev-parse HEAD)" = "$0" ] || '
                              'git bundle create -q "$CHIP_HEAL_OUT/heal.bundle" "$0..HEAD"; }', base_sha],
                             timeout=180, tools=False, out=got)
        if code:
            raise BoxError(f"could not read the healer's commit: {out.strip()[-200:]}")
        head = (read_out(got, "head", 100) or b"").decode(errors="replace").strip()
        dirty = (read_out(got, "dirty", 2000) or b"").decode(errors="replace").strip()
        if head == base_sha:
            return {"head": None, "dirty": dirty}
        data = read_out(got, "heal.bundle", 64 * 1024 * 1024)
        if not data:
            raise BoxError("the healer's commit didn't come out as a plain file under 64 MB")
        mine = os.path.join(self.base, "in.bundle")
        with open(mine, "wb") as f:
            f.write(data)
        git(self.root, "-c", "fetch.fsckObjects=true", "fetch", "-q", "--no-tags", "--no-write-fetch-head", mine,
            f"+HEAD:{ref}", check=True)
        return {"head": git(self.root, "rev-parse", ref, check=True)[1], "dirty": dirty}


def sign_in(root):
    """The part of ~/.claude.json a healer gets. With no key in there Claude Code says it isn't signed in."""
    try:
        with open(f"{HOME}/.claude.json") as f:
            key = json.load(f).get("primaryApiKey")
    except (OSError, ValueError):
        key = None
    return dict({"primaryApiKey": key} if key else {}, hasCompletedOnboarding=True,
                projects={root: {"hasTrustDialogAccepted": True}})


def state_note(root):
    """Claude Code keeps per-project notes under the workspace path with every other character than a letter or a digit
    as '-'."""
    return f"{HOME}/.claude/projects/{slug(root)}/memory/chip_current_state.md"


def slug(root):
    return re.sub(r"[^A-Za-z0-9]", "-", root)


def self_test():
    """(ok, detail): does a box start on this machine, with no way out and none of the disk in it?"""
    try:
        r = subprocess.run(["bwrap", "--die-with-parent", "--unshare-all", "--clearenv", "--ro-bind", "/usr", "/usr",
                            "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib", "--proc", "/proc", "--dev",
                            "/dev", "cat", "/proc/net/dev"],
                           capture_output=True, text=True, timeout=20)
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"
    if r.returncode:
        return False, (r.stderr or r.stdout).strip()[:200]
    nets = re.findall(r"^\s*(\w+):", r.stdout, re.M)
    if nets != ["lo"]:
        return False, f"its network isn't its own: {nets}"
    missing = [b for b in ("socat", "git") if not shutil.which(b)]
    return (not missing), (f"missing: {', '.join(missing)}" if missing else "starts, with its own network and processes")
