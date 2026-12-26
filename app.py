"""Vocabulary Video Maker - desktop app. Run: python app.py"""
import asyncio, json, os, re, shutil, subprocess, sys, tempfile, threading, uuid, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen

HOST, PORT = "127.0.0.1", 5050   # keep fixed: your saved settings belong to this address
URL = f"http://{HOST}:{PORT}/"
BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))

async def speak(text, voice):
    import edge_tts
    audio = bytearray()
    async for chunk in edge_tts.Communicate(text, voice).stream():
        if chunk["type"] == "audio":
            audio += chunk.get("data", b"")
    return bytes(audio)

DATA = Path.home() / ".vocab_video_maker_data.json"

def load_data():
    d = {"scripts": [], "fontDir": "", "saveDir": str(Path.home() / "Videos" / "VocabVideos")}
    try:
        d.update(json.loads(DATA.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return d

def font_files():
    folder = load_data()["fontDir"]
    if not folder or not Path(folder).is_dir():
        return {}
    return {f.name: f for f in Path(folder).iterdir() if f.suffix.lower() in (".ttf", ".otf")}

def pick_folder():
    """Runs in its own process, because Tk must own the main thread."""
    cmd = [sys.executable] + ([] if getattr(sys, "frozen", False) else [__file__]) + ["--pick"]
    out = subprocess.run(cmd, capture_output=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return out.stdout.decode("utf-8", "replace").strip()

JOBS = {}

def ffmpeg_exe():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError):
        exe = shutil.which("ffmpeg")
        if not exe:
            raise RuntimeError("FFmpeg missing. Run: python -m pip install imageio-ffmpeg")
        return exe

def output_path(name):
    folder = Path(load_data()["saveDir"]).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", name).strip(" .")[:70] or "vocabulary"
    path, n = folder / f"{name}.mp4", 1
    while path.exists():
        n += 1
        path = folder / f"{name} ({n}).mp4"
    return path

def start_export(fps, crf, audio):
    exe = ffmpeg_exe()
    work = Path(tempfile.mkdtemp(prefix="vocab_"))
    (work / "audio.wav").write_bytes(audio)
    cmd = [exe, "-y", "-f", "image2pipe", "-framerate", str(int(fps)), "-c:v", "mjpeg", "-i", "-",
           "-i", str(work / "audio.wav"), "-vf", "scale=out_range=tv,format=yuv420p",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", str(int(crf)),
           "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", str(work / "out.mp4")]
    with open(work / "log.txt", "wb") as log:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=log, stderr=log)
    key = uuid.uuid4().hex
    JOBS[key] = (proc, work)
    return key

def finish_export(key, name):
    proc, work = JOBS[key]
    proc.stdin.close()
    if proc.wait(timeout=600) != 0:
        print((work / "log.txt").read_text(errors="replace")[-2000:])
        raise RuntimeError("FFmpeg failed. See the terminal.")
    path = output_path(name)
    shutil.move(str(work / "out.mp4"), str(path))
    cancel_export(key)
    return str(path)

def cancel_export(key):
    proc, work = JOBS.pop(key, (None, None))
    if proc:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        shutil.rmtree(work, ignore_errors=True)

class Handler(BaseHTTPRequestHandler):
    def send_json(self, value, code=200):
        self.reply(code, "application/json", json.dumps(value).encode())

    def do_POST(self):
        if (self.headers.get("Host") not in (f"{HOST}:{PORT}", f"localhost:{PORT}")
                or self.headers.get("X-App") != "1"):
            return self.send_json({"error": "Forbidden"}, 403)
        u = urlparse(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        try:
            if u.path == "/data":
                DATA.write_text(json.dumps(json.loads(body), ensure_ascii=False), encoding="utf-8")
                return self.send_json({})
            if u.path == "/pick":
                return self.send_json({"path": pick_folder()})
            if u.path.startswith("/export/"):
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                step = u.path.rsplit("/", 1)[1]
                if step == "start":
                    return self.send_json({"id": start_export(q["fps"], q["crf"], body)})
                if step == "frames":
                    JOBS[q["id"]][0].stdin.write(body)
                    return self.send_json({})
                if step == "finish":
                    return self.send_json({"path": finish_export(q["id"], q["name"])})
                cancel_export(q["id"])
                return self.send_json({})
        except Exception as e:
            return self.send_json({"error": str(e)}, 500)
        self.send_json({"error": "Not found"}, 404)

    def reply(self, code, kind, body):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-App", "vocab-video")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Host") not in (f"{HOST}:{PORT}", f"localhost:{PORT}"):
            return self.reply(403, "text/plain", b"Forbidden")
        u = urlparse(self.path)
        if u.path == "/":
            return self.reply(200, "text/html; charset=utf-8", (BASE / "index.html").read_bytes())
        if u.path == "/data":
            return self.send_json(load_data())
        if u.path == "/fonts":
            return self.send_json({"fonts": sorted(font_files())})
        if u.path == "/font":
            f = font_files().get(parse_qs(u.query).get("name", [""])[0])
            if f:
                return self.reply(200, "font/ttf", f.read_bytes())
        if u.path == "/tts":
            q = parse_qs(u.query)
            try:
                data = asyncio.run(speak(q["text"][0][:300], q["voice"][0]))
                return self.reply(200, "audio/mpeg", data)
            except Exception as e:
                print("Edge TTS error:", e)
                return self.reply(502, "text/plain", b"Edge TTS failed")
        self.reply(404, "text/plain", b"Not found")

    def log_message(self, *args):
        pass

def find_browser():
    """Chrome or Edge: needed for video export."""
    for name in ("google-chrome", "chrome", "msedge", "microsoft-edge", "chromium", "chromium-browser"):
        if shutil.which(name):
            return shutil.which(name)
    roots = [os.environ.get(v) for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    paths = [Path(r) / p for r in roots if r for p in
             ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe")]
    paths += [Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
              Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")]
    return next((str(p) for p in paths if p.exists()), None)

def open_window():
    exe = find_browser()
    if not exe:
        print("Chrome/Edge not found. Opening your default browser:", URL)
        webbrowser.open(URL)
        return None
    profile = Path.home() / ".vocab_video_maker"
    return subprocess.Popen([exe, f"--app={URL}", f"--user-data-dir={profile}",
                             "--window-size=1200,860", "--no-first-run",
                             "--no-default-browser-check",
                             "--autoplay-policy=no-user-gesture-required"])

def main():
    try:
        server = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        try:
            ours = urlopen(URL, timeout=3).headers.get("X-App") == "vocab-video"
        except Exception:
            ours = False
        if ours:
            open_window()
        else:
            print(f"Port {PORT} is used by another program (old TTS helper?). Close it and try again.")
        return
    threading.Thread(target=server.serve_forever, daemon=True).start()
    window = open_window()
    print("Running. Close the app window (or press Ctrl+C) to quit.")
    try:
        if window:
            window.wait()
        else:
            threading.Event().wait()
    except KeyboardInterrupt:
        pass
    server.shutdown()

if __name__ == "__main__":
    if "--pick" in sys.argv:
        from tkinter import Tk, filedialog
        root = Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        print(filedialog.askdirectory() or "")
    else:
        main()
