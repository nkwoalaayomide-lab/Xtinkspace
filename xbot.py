#!/usr/bin/env python3
"""Xtinkspace: one file that sets up everything on your cloud machine.

  python3 xbot.py

First run asks for your Groq key, a PIN and a desktop password, then:
  - starts the cloud desktop (Docker)
  - starts Xbot (the assistant) and the laptop size switch
  - serves the launcher page on port 8081
Secrets are saved only on the machine in config.json. Never commit that file.
Standard library only, nothing to pip install.
"""
import getpass, hmac, json, os, re, shlex, subprocess, sys, threading, time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
LAUNCHER = os.path.join(HERE, "launcher.html")
CONTAINER = "selkies"
IMAGE = "ghcr.io/selkies-project/selkies/desktop:2.0.0-debiantrixie"
PORT = 8081
MODEL = "llama-3.3-70b-versatile"
DEFAULT_DESKTOP_URL = "https://8080-agrhvgafzmry75e6ncfdyy355m.instabox.tech"
TIERS = {"standard": ("2", "3g"), "pro": ("4", "6g")}
CFG = {}

SYSTEM = """You are Xbot, the assistant of Xtinkspace, a Linux desktop in the cloud.
Reply ONLY with JSON: {"say": "short friendly reply", "actions": [ ... ]}
Action types:
{"type":"open_app","app":"browser|terminal|files|<command name>"}
{"type":"open_url","url":"https://..."}
{"type":"type","text":"..."}
{"type":"key","key":"ctrl+t"}   (xdotool key names)
{"type":"wait","sec":2}
{"type":"shell","cmd":"..."}
Use at most 8 actions. Use an empty list if no action is needed.
After opening an app, add a wait of 2 seconds before typing or pressing keys."""

APPS = {
    "browser": "$(command -v firefox-esr || command -v firefox || command -v chromium || command -v chromium-browser)",
    "terminal": "$(command -v xfce4-terminal || command -v xterm)",
    "files": "$(command -v thunar || command -v pcmanfm || command -v nautilus)",
}


# ---------- first-run setup ----------
def load_config(interactive):
    global CFG
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH) as f:
            CFG = json.load(f)
    if not CFG.get("groq_key") or not CFG.get("pin"):
        if not interactive:
            raise SystemExit("Run python3 xbot.py in the terminal once to set up.")
        print("\nFirst-time setup (saved only on this machine)\n")
        if not CFG.get("groq_key"):
            CFG["groq_key"] = getpass.getpass("Paste your Groq key (hidden as you type): ").strip()
        if not CFG.get("pin"):
            CFG["pin"] = input("Choose a PIN for your launcher: ").strip()
        CFG.setdefault("desktop_url", DEFAULT_DESKTOP_URL)
        with open(CONFIG_PATH, "w") as f:
            json.dump(CFG, f)
        os.chmod(CONFIG_PATH, 0o600)
    CFG.setdefault("desktop_url", DEFAULT_DESKTOP_URL)
    # keep secrets out of git
    gi = os.path.join(HERE, ".gitignore")
    if not os.path.exists(gi):
        with open(gi, "w") as f:
            f.write("config.json\nxbot.log\n")


def ensure_desktop():
    r = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", CONTAINER],
                       capture_output=True, text=True)
    if r.returncode == 0:
        if r.stdout.strip() != "true":
            subprocess.run(["docker", "start", CONTAINER])
        print("Desktop container is ready.")
        return
    pw = getpass.getpass("Choose a password for your desktop login: ").strip()
    print("Starting the cloud desktop (the first download takes a few minutes)...")
    subprocess.run(["docker", "run", "-d", "--name", CONTAINER, "--restart", "unless-stopped",
                    "--shm-size=2g", "-p", "8080:8080", "-e", "PASSWD=" + pw,
                    "-e", "SELKIES_ENABLE_HTTPS=false",
                    "-e", "SELKIES_ALLOWED_ORIGINS=" + CFG["desktop_url"], IMAGE], check=True)


def is_running():
    try:
        urllib.request.urlopen("http://127.0.0.1:%d/ping" % PORT, timeout=2)
        return True
    except Exception:
        return False


# ---------- desktop control ----------
def dexec(cmd, user="ubuntu", detach=False, display=None, timeout=20):
    args = ["docker", "exec"]
    if detach:
        args.append("-d")
    args += ["-u", user]
    if display:
        args += ["-e", "DISPLAY=" + display]
    args += [CONTAINER, "bash", "-lc", cmd]
    r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    return (r.stdout + r.stderr).strip()


def get_display():
    m = re.search(r"X(\d+)", dexec("ls /tmp/.X11-unix", user="root"))
    return ":" + m.group(1) if m else ":20"


def set_tier(name):
    cpus, mem = TIERS[name]
    r = subprocess.run(["docker", "update", "--cpus", cpus, "--memory", mem,
                        "--memory-swap", mem, CONTAINER], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "docker update failed")


def current_tier():
    try:
        r = subprocess.run(["docker", "inspect", "-f", "{{.HostConfig.NanoCpus}}", CONTAINER],
                           capture_output=True, text=True)
        return "pro" if int(r.stdout.strip()) / 1e9 >= 4 else "standard"
    except Exception:
        return "unknown"


STATE = {"ready": False}


def setup():
    try:
        dexec("command -v xdotool >/dev/null || (apt-get update -qq && apt-get install -y -qq xdotool)",
              user="root", timeout=300)
        set_tier("standard")
        STATE["ready"] = True
        print("Xbot ready", flush=True)
    except Exception as e:
        print("setup error:", e, flush=True)


def run_action(a, display):
    t = a.get("type")
    if t == "open_app":
        app = str(a.get("app", "")).strip()
        dexec("nohup " + (APPS.get(app.lower()) or shlex.quote(app)) + " >/dev/null 2>&1 &",
              detach=True, display=display)
    elif t == "open_url":
        url = str(a.get("url", ""))
        if url.startswith(("http://", "https://")):
            dexec("nohup " + APPS["browser"] + " " + shlex.quote(url) + " >/dev/null 2>&1 &",
                  detach=True, display=display)
    elif t == "type":
        dexec("xdotool type --delay 40 -- " + shlex.quote(str(a.get("text", ""))), display=display)
    elif t == "key":
        dexec("xdotool key " + shlex.quote(str(a.get("key", ""))), display=display)
    elif t == "wait":
        time.sleep(min(float(a.get("sec", 1)), 5))
    elif t == "shell":
        dexec(str(a.get("cmd", "")), display=display, timeout=15)


def ask(text):
    body = json.dumps({
        "model": MODEL,
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}],
        "response_format": {"type": "json_object"},
        "temperature": 0.2,
    }).encode()
    req = urllib.request.Request(
        "https://api.groq.com/openai/v1/chat/completions", data=body,
        headers={"Authorization": "Bearer " + CFG["groq_key"], "Content-Type": "application/json",
                 "User-Agent": "xtinkspace/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.load(resp)
    plan = json.loads(data["choices"][0]["message"]["content"])
    display = get_display()
    done = []
    for a in (plan.get("actions") or [])[:8]:
        try:
            run_action(a, display)
            done.append(a.get("type"))
        except Exception as e:
            done.append("error: " + str(e))
            break
    return {"say": plan.get("say", "Done."), "did": done}


# ---------- web server ----------
class H(BaseHTTPRequestHandler):
    def _send(self, code, obj=None, raw=None, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if raw is not None:
            self.wfile.write(raw)
        elif obj is not None:
            self.wfile.write(json.dumps(obj).encode())

    def _authed(self):
        got = self.headers.get("X-Token", "")
        return hmac.compare_digest(got.encode(), CFG["pin"].encode())

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            with open(LAUNCHER, "rb") as f:
                return self._send(200, raw=f.read(), ctype="text/html; charset=utf-8")
        if path == "/ping":
            return self._send(200, {"ok": True})
        if path == "/config":
            return self._send(200, {"desktop": CFG["desktop_url"]})
        if path == "/status":
            if not self._authed():
                return self._send(401, {"error": "Wrong PIN."})
            return self._send(200, {"ok": True, "ready": STATE["ready"], "tier": current_tier()})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._authed():
            return self._send(401, {"error": "Wrong PIN."})
        try:
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(n) or b"{}")
            path = self.path.split("?")[0]
            if path == "/tier":
                name = body.get("tier")
                if name not in TIERS:
                    return self._send(400, {"error": "unknown tier"})
                set_tier(name)
                return self._send(200, {"tier": name})
            if path == "/ask":
                return self._send(200, ask(str(body.get("text", ""))))
            self._send(404, {"error": "not found"})
        except Exception as e:
            self._send(500, {"error": str(e)})

    def log_message(self, *a):
        pass


def main():
    child = os.environ.get("XBOT_CHILD") == "1"
    load_config(interactive=not child)
    if not child:
        if is_running():
            print("Xtinkspace is already running.")
        else:
            ensure_desktop()
            log = open(os.path.join(HERE, "xbot.log"), "a")
            subprocess.Popen([sys.executable, os.path.abspath(__file__)],
                             env={**os.environ, "XBOT_CHILD": "1"}, stdout=log, stderr=log,
                             stdin=subprocess.DEVNULL, start_new_session=True)
            print("\nXtinkspace is starting. Give it about a minute.")
        print("Open this link on any device:\n  " + CFG["desktop_url"].replace("8080-", "8081-"))
        print("(Port 8081 must be published in the InstaBox dashboard.)")
        return
    threading.Thread(target=setup, daemon=True).start()
    print("Serving on port", PORT, flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()


if __name__ == "__main__":
    main()
