"""Start Job Finder and show it in its own browser, the one where 'fill' opens the applications (in tabs beside it).

usage: python -m jobfinder.launch [--port 8501]
The app runs on this computer only (127.0.0.1); the browser's control port too (JOBFINDER_BROWSER_PORT, 9333)."""
import argparse
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8501)
    a = ap.parse_args()
    url = f"http://localhost:{a.port}"
    env = {**os.environ, "JOBFINDER_APP_URL": url}
    app = subprocess.Popen([sys.executable, "-m", "streamlit", "run", str(ROOT / "app.py"), "--server.address", "127.0.0.1",
                            "--server.port", str(a.port), "--server.headless", "true"], cwd=ROOT, env=env)
    for _ in range(120):  # the app answers
        try:
            urllib.request.urlopen(url, timeout=1)
            break
        except Exception:
            time.sleep(0.5)
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import start_app_browser, stop_app_browser
    with sync_playwright() as pw:
        exe = pw.chromium.executable_path
    if not start_app_browser(exe, url):
        print("The browser did not start; open", url, "yourself.")
    print(f"Job Finder: {url} (its browser is open; close this terminal or press Ctrl+C to stop the app)")

    def stop(*_):  # the terminal closed, or `kill`: stopped like Ctrl+C
        raise KeyboardInterrupt
    for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if sig is not None:
            signal.signal(sig, stop)
    try:
        app.wait()
    except KeyboardInterrupt:  # the app stops itself (jobfinder/shutdown.py): its scan kept to resume, its processes ended
        app.terminate()
        try:
            app.wait(30)
        except subprocess.TimeoutExpired:
            app.kill()
    finally:
        stop_app_browser()  # in case the app could not close it


if __name__ == "__main__":
    main()
