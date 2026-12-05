"""The standing service: the coordinator's passes plus its companion processes,
and the macOS LaunchAgent that keeps it running (start at login, restart after a crash).

Companions are separate processes on purpose. The reviewer stays an
independent judge with its own lock and state; the coordinator only reads the
verdict it leaves on GitHub.
"""

import importlib.util
import os
import plistlib
import subprocess
import sys
import threading

LABEL_PREFIX = "x.government.factory."
# Copied from the installing shell into the service. Names only from this list: no token ever goes into the plist.
ENV_COPY = ("PATH", "LANG", "LC_ALL", "AWS_CA_BUNDLE", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
            "XDG_STATE_HOME", "FACTORY_RUNNER_STATE", "FACTORY_RESILIENCE_STATE",
            "GOV_OUTPUT_UI_BROWSER")  # the browser runner/gov_output_ui.py operates a generated screen with (a path)


class Sidecar(threading.Thread):
    """Runs one companion command again and again: `pause` seconds after each exit."""

    def __init__(self, name, argv, pause, env=None, cwd=None, log=print, available=lambda: True):
        super().__init__(name=name, daemon=True)
        self.argv, self.pause, self.env, self.cwd, self.log, self.available = argv, pause, env, cwd, log, available
        self.stopping = threading.Event()
        self.proc = None
        self.runs = 0
        self.last = None

    def run(self):
        while not self.stopping.is_set():
            if self.available():
                try:
                    self.proc = subprocess.Popen(self.argv, cwd=self.cwd, env=self.env, stdin=subprocess.DEVNULL)
                    code = self.proc.wait()
                except OSError as exc:
                    code = f"起動できません: {exc}"
                self.runs += 1
                if code != self.last and not self.stopping.is_set():  # say it when it changes, not every pass
                    self.log(f"{self.name}: 終了コード {code}（{self.pause} 秒後にまた起動します）")
                self.last = code
            self.stopping.wait(self.pause)

    def close(self):
        self.stopping.set()
        proc = self.proc
        if proc is not None and proc.poll() is None:
            proc.terminate()


def sidecars(args, root, log):
    """reviewer (Codex verdicts), resilience (incident recovery, when present), intake (the request form)."""
    py, out = sys.executable, []
    dry = ["--dry-run"] if args.dry_run else []  # a dry run of the service must not write through a companion either
    if not args.no_reviewer:
        out.append(Sidecar("reviewer", [py, "-m", "reviewer", "once", "--repo", args.repo, "--login", args.login,
                                        "--base", args.base, "--codex-bin", args.codex_bin, *dry],
                           args.interval, cwd=root, log=log))
    if not args.no_resilience:
        out.append(Sidecar("resilience", [py, "-m", "resilience", "once", "--repo", args.repo, "--login", args.login,
                                          *dry], args.interval,
                           cwd=root, log=log, available=lambda: importlib.util.find_spec("resilience") is not None))
    if not args.no_intake:
        env = dict(os.environ, INTAKE_GITHUB_REPO=args.repo, INTAKE_PORT=str(args.intake_port))
        env.pop("INTAKE_DRY_RUN", None)
        if args.dry_run:
            env["INTAKE_DRY_RUN"] = "1"  # the form writes the issue body to its outbox instead of GitHub
        out.append(Sidecar("intake", [py, "-m", "intake"], 30, env=env, cwd=root, log=log))
    return out


# --- macOS LaunchAgent -------------------------------------------------------
def label(repo):
    return LABEL_PREFIX + repo.replace("/", ".")


def plist_path(repo):
    return os.path.join(os.path.expanduser("~"), "Library", "LaunchAgents", label(repo) + ".plist")


def build_plist(repo, argv, root, log_path, environ):
    return plistlib.dumps({
        "Label": label(repo),
        "ProgramArguments": list(argv),
        "WorkingDirectory": root,
        "RunAtLoad": True,
        "KeepAlive": True,  # started again after any exit, including a crash
        "ThrottleInterval": 30,
        "ProcessType": "Background",
        "StandardOutPath": log_path,
        "StandardErrorPath": log_path,
        "EnvironmentVariables": {k: environ[k] for k in ENV_COPY if environ.get(k)},
    })


def _launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=60)


def install(repo, argv, root, log_path, environ=os.environ):
    path, domain = plist_path(repo), f"gui/{os.getuid()}"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(build_plist(repo, argv, root, log_path, environ))
    os.chmod(path, 0o600)
    _launchctl("bootout", f"{domain}/{label(repo)}")  # replace a previous installation; fails harmlessly if none
    proc = _launchctl("bootstrap", domain, path)
    if proc.returncode != 0:
        raise OSError(f"launchctl bootstrap に失敗しました: {proc.stderr.strip()[-300:]}")
    return path


def uninstall(repo):
    path = plist_path(repo)
    _launchctl("bootout", f"gui/{os.getuid()}/{label(repo)}")
    if os.path.exists(path):
        os.remove(path)
    return path


def launchd_state(repo):
    """`running (pid N)` / `installed, not running` / `not installed`."""
    if sys.platform != "darwin":
        return "launchd はこの OS にありません"
    proc = _launchctl("print", f"gui/{os.getuid()}/{label(repo)}")
    if proc.returncode != 0:
        return "未登録（python3 -m factory install で登録します）"
    pid = next((ln.split("=")[1].strip() for ln in proc.stdout.splitlines() if ln.strip().startswith("pid =")), "")
    return f"稼働中（pid {pid}）" if pid else "登録済み・停止中（launchd が再起動します）"
