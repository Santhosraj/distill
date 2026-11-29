"""SessionEnd hook: hand the finished Claude Code session to the distill curator.

The curator reads it on its next sleep, looking for what the session revealed -- corrections
a person made, procedures that worked after failures, where data actually lives. The raw
transcript is never served to anyone, and whatever it yields waits for a reviewer.

Settings come from the plugin's options (`claude plugin configure distill@distill`), which
Claude Code passes as CLAUDE_PLUGIN_OPTION_* variables; DISTILL_* variables of the same
names work too, for running it by hand:
  URL            the factory (default http://127.0.0.1:8780)
  KEY            your key
  SEND_SESSIONS  false/0 to send nothing
  TRACE_DIRS     only send sessions started under these folders (';' on Windows, ':'
                 elsewhere); empty = all sessions

Standard library only, so it runs with any Python 3.9+. It never blocks or fails the
session: every error is swallowed after a line on stderr.
"""

import json
import os
import sys
import urllib.request
from pathlib import Path

MAX_BYTES = 3_000_000


def setting(name: str, default: str = "") -> str:
    for var in (f"CLAUDE_PLUGIN_OPTION_{name}", f"DISTILL_{name}"):
        value = os.environ.get(var)
        if value is not None and value != "":
            return value
    return default


def under(cwd: str, dirs: str) -> bool:
    here = os.path.normcase(os.path.abspath(cwd))
    for d in dirs.split(os.pathsep):
        d = d.strip()
        if d and (here + os.sep).startswith(os.path.normcase(os.path.abspath(d)) + os.sep):
            return True
    return False


def main() -> None:
    if setting("SEND_SESSIONS", "true").strip().lower() in ("0", "false", "no", "off"):
        return
    event = json.load(sys.stdin)
    path = event.get("transcript_path")
    dirs = setting("TRACE_DIRS")
    if not path or (dirs and not under(event.get("cwd") or "", dirs)):
        return
    p = Path(path)
    if not p.is_file():
        return
    data = p.read_bytes()[:MAX_BYTES].decode("utf-8", errors="replace")
    url = setting("URL", "http://127.0.0.1:8780").rstrip("/") + "/api/traces"
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"the factory URL must be http(s), not {url!r}")
    body = json.dumps({"session_id": event.get("session_id") or p.stem, "transcript": data,
                       "format": "claude_code"}).encode()
    req = urllib.request.Request(url, data=body, method="POST",  # noqa: S310 -- http(s) only
                                 headers={"Content-Type": "application/json"})
    key = setting("KEY")
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 -- configured server
        print(f"distill: session sent ({r.status})", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # never break the user's session over this
        print(f"distill: could not send the session: {e}", file=sys.stderr)
