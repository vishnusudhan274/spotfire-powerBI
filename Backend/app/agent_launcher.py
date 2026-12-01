import os
import shutil
import subprocess
import sys
from pathlib import Path

AGENT_DIR = Path(os.getenv(
    "ASSUREBI_AGENT_DIR",
    Path(__file__).resolve().parent / "desktop" / "agent_src",
))
SERVER_URL = os.getenv("ASSUREBI_SERVER_URL", "http://127.0.0.1:8100")
POLL_SEC = os.getenv("ASSUREBI_POLL_SEC", "5")

_CHECK = ("(Get-CimInstance Win32_Process -Filter \"Name='powershell.exe'\" | "
          "Where-Object { $_.CommandLine -like '*watch_assurebi[.]ps1*' } | Measure-Object).Count")


def _log(text: str) -> None:
    try:
        d = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "AssureBI"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "watcher_launch.log", "a", encoding="utf-8") as f:
            f.write(text.rstrip() + "\n")
    except Exception:  # noqa: BLE001
        pass


def watcher_running(ps: str) -> bool:
    try:
        out = subprocess.run([ps, "-NoProfile", "-Command", _CHECK], capture_output=True, text=True,
                             timeout=30, creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip()
        return out.isdigit() and int(out) > 0
    except Exception:  # noqa: BLE001
        return False


def ensure_watcher() -> dict:
    if sys.platform != "win32":
        return {"started": False, "reason": "The Desktop watcher only runs on Windows."}
    ps = shutil.which("powershell") or shutil.which("pwsh")
    if not ps:
        return {"started": False, "reason": "PowerShell was not found."}
    installer = AGENT_DIR / "install_assurebi_watcher.ps1"
    if not installer.is_file():
        return {"started": False, "reason": f"Installer script not found: {installer}"}
    if watcher_running(ps):
        return {"started": False, "running": True}
    try:
        r = subprocess.run(
            [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(installer),
             "-Server", SERVER_URL, "-PollSec", POLL_SEC],
            capture_output=True, text=True, timeout=90, creationflags=subprocess.CREATE_NO_WINDOW)
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        _log(f"installer exit {r.returncode}: {out}")
        if r.returncode != 0:
            return {"started": False, "reason": out[-500:] or f"installer exited with {r.returncode}"}
        return {"started": True, "via": "scheduled task"}
    except Exception as exc:  # noqa: BLE001
        _log(f"launch failed: {exc}")
        return {"started": False, "reason": str(exc)}