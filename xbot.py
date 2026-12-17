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
import getpass, hmac, http.client, json, os, re, select, shlex, socket, subprocess, sys, threading, time
import urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
LAUNCHER = os.path.join(HERE, "launcher.html")
CONTAINER = "selkies"
IMAGE = "ghcr.io/selkies-project/selkies/desktop:2.0.0-debiantrixie"
PORT = 8081
UP_HOST, UP_PORT = "127.0.0.1", int(os.environ.get("XBOT_UP_PORT", "8080"))
MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]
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


DESKTOP_W, DESKTOP_H = 1280, 720   # the cloud laptop is always a landscape screen


def container_env():
    r = subprocess.run(["docker", "inspect", "-f", "{{range .Config.Env}}{{println .}}{{end}}", CONTAINER],
                       capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def run_desktop(pw):
    subprocess.run(["docker", "run", "-d", "--name", CONTAINER, "--restart", "unless-stopped",
                    "--shm-size=2g", "-p", "8080:8080", "-e", "PASSWD=" + pw,
                    "-e", "SELKIES_ENABLE_HTTPS=false",
                    "-e", "SELKIES_ALLOWED_ORIGINS=" + CFG["desktop_url"],
                    "-e", "SELKIES_MANUAL_WIDTH=%d" % DESKTOP_W,
                    "-e", "SELKIES_MANUAL_HEIGHT=%d" % DESKTOP_H, IMAGE], check=True)


def ensure_desktop():
    env = container_env()
    if env is not None and "SELKIES_MANUAL_WIDTH=" in env:
        r = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", CONTAINER],
                           capture_output=True, text=True)
        if r.stdout.strip() != "true":
            subprocess.run(["docker", "start", CONTAINER])
        print("Desktop container is ready.")
        return
    if env is not None:   # older desktop: rebuild it as a fixed landscape screen, keeping the same password
        m = re.search(r"^PASSWD=(.*)$", env, re.M)
        pw = m.group(1) if m else getpass.getpass("Choose a password for your desktop login: ").strip()
        print("Upgrading your desktop to a landscape laptop screen...")
        subprocess.run(["docker", "rm", "-f", CONTAINER])
        run_desktop(pw)
        return
    pw = getpass.getpass("Choose a password for your desktop login: ").strip()
    print("Starting the cloud desktop (the first download takes a few minutes)...")
    run_desktop(pw)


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



class Pointer:
    """Moves, clicks and scrolls the cloud desktop's mouse (one long-lived shell, so it is fast)."""

    def __init__(self):
        self.p = None
        self.w, self.h = DESKTOP_W, DESKTOP_H
        self.lock = threading.Lock()

    def _ensure(self):
        if self.p and self.p.poll() is None:
            return
        self.p = subprocess.Popen(
            ["docker", "exec", "-i", "-u", "ubuntu", "-e", "DISPLAY=" + get_display(), CONTAINER, "bash"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.p.stdin.write("xdotool getdisplaygeometry 2>/dev/null || echo 1280 720\n")
        self.p.stdin.flush()
        try:
            w, h = self.p.stdout.readline().split()
            self.w, self.h = int(w), int(h)
        except Exception:
            pass

    def _write(self, cmd):
        self._ensure()
        self.p.stdin.write(cmd + "\n")
        self.p.stdin.flush()

    def do(self, a):
        act = a.get("a")
        x = min(max(float(a.get("x", 0.5)), 0.0), 1.0)
        y = min(max(float(a.get("y", 0.5)), 0.0), 1.0)
        with self.lock:
            px, py = int(x * (self.w - 1)), int(y * (self.h - 1))
            if act == "move":
                cmd = "xdotool mousemove %d %d" % (px, py)
            elif act == "click":
                btn = 3 if int(a.get("b", 1)) == 3 else 1
                rep = 2 if a.get("d") else 1
                cmd = "xdotool mousemove %d %d click --repeat %d --delay 90 %d" % (px, py, rep, btn)
            elif act == "scroll":
                n = max(-12, min(12, int(a.get("n", 0))))
                if n == 0:
                    return
                cmd = "xdotool mousemove %d %d click --repeat %d --delay 15 %d" % (
                    px, py, abs(n), 5 if n > 0 else 4)   # n > 0 scrolls down
            else:
                raise ValueError("unknown pointer action")
            try:
                self._write(cmd)
            except (BrokenPipeError, OSError):
                self.p = None
                self._write(cmd)


POINTER = Pointer()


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


class GroqError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


def groq_chat(model, text):
    payload = {"model": model, "temperature": 0.2,
               "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}]}
    if "gpt-oss" in model:
        payload["reasoning_effort"] = "low"
    req = urllib.request.Request(
        "https://api.groq.com/openai/v1/chat/completions", data=json.dumps(payload).encode(),
        headers={"Authorization": "Bearer " + CFG["groq_key"], "Content-Type": "application/json",
                 "User-Agent": "xtinkspace/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "ignore")
        try:
            msg = json.loads(raw)["error"]["message"]
        except Exception:
            msg = raw[:200]
        raise GroqError(e.code, msg)


def parse_plan(txt):
    m = re.search(r"\{.*\}", txt or "", re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except ValueError:
            pass
    return {"say": (txt or "Done.").strip()[:300], "actions": []}


def ask(text):
    data, last = None, None
    for model in MODELS:
        try:
            data = groq_chat(model, text)
            break
        except GroqError as e:
            last = e
            if e.code not in (400, 404):
                break
    if data is None:
        raise RuntimeError("Groq error %s: %s" % (last.code, last))
    plan = parse_plan(data["choices"][0]["message"].get("content"))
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
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
       "trailers", "transfer-encoding", "upgrade", "content-length"}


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

    # ----- desktop passthrough: /desk/ and any other path shows the cloud desktop -----
    def _up_path(self):
        p = self.path
        if p == "/desk":
            return "/"
        if p.startswith("/desk/"):
            return p[5:]
        return p

    def _proxy(self):
        path = self._up_path()
        host = urllib.parse.urlparse(CFG["desktop_url"]).netloc
        if self.headers.get("Upgrade", "").lower() == "websocket":
            return self._proxy_ws(path, host)
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else None
        hdrs = {k: v for k, v in self.headers.items()
                if k.lower() not in HOP | {"host", "origin", "accept-encoding", "referer"}}
        hdrs["Host"] = host
        if self.headers.get("Origin"):
            hdrs["Origin"] = CFG["desktop_url"]
        try:
            c = http.client.HTTPConnection(UP_HOST, UP_PORT, timeout=60)
            c.request(self.command, path, body=body, headers=hdrs)
            r = c.getresponse()
        except Exception as e:
            return self._send(502, {"error": "Desktop is not reachable: " + str(e)})
        self.send_response(r.status)
        for k, v in r.getheaders():
            kl = k.lower()
            if kl in HOP or kl == "x-frame-options":
                continue
            if kl == "content-security-policy":
                v = re.sub(r"frame-ancestors[^;]*;?", "", v).strip()
                if not v:
                    continue
            if kl == "location" and v == "/":
                v = "/desk/"
            self.send_header(k, v)
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            while True:
                chunk = r.read(8192)
                if not chunk:
                    break
                self.wfile.write(chunk)
        c.close()
        self.close_connection = True

    def _proxy_ws(self, path, host):
        try:
            up = socket.create_connection((UP_HOST, UP_PORT), timeout=10)
        except Exception as e:
            return self._send(502, {"error": "Desktop is not reachable: " + str(e)})
        lines = ["%s %s HTTP/1.1" % (self.command, path)]
        for k, v in self.headers.items():
            if k.lower() not in ("host", "origin"):
                lines.append("%s: %s" % (k, v))
        lines += ["Host: " + host, "Origin: " + CFG["desktop_url"]]
        up.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        up.settimeout(None)
        client = self.connection
        client.settimeout(None)
        socks = [client, up]
        try:
            while True:
                ready, _, _ = select.select(socks, [], [], 60)
                if not ready:
                    continue
                for s_ in ready:
                    data = s_.recv(65536)
                    if not data:
                        raise EOFError
                    (up if s_ is client else client).sendall(data)
        except Exception:
            pass
        finally:
            up.close()
            self.close_connection = True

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
        self._proxy()

    def do_POST(self):
        path = self.path.split("?")[0]
        if path not in ("/tier", "/ask", "/pointer"):
            return self._proxy()
        if not self._authed():
            return self._send(401, {"error": "Wrong PIN."})
        try:
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(n) or b"{}")
            if path == "/pointer":
                POINTER.do(body)
                return self._send(200, {"ok": True})
            if path == "/tier":
                name = body.get("tier")
                if name not in TIERS:
                    return self._send(400, {"error": "unknown tier"})
                set_tier(name)
                return self._send(200, {"tier": name})
            return self._send(200, ask(str(body.get("text", ""))))
        except Exception as e:
            self._send(500, {"error": str(e)})

    do_HEAD = do_PUT = do_DELETE = do_OPTIONS = do_PATCH = _proxy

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
  
