"""Watches IB Gateway's own launcher.log for restarts (its daily auto-restart, or an
IB-server-triggered one like the unscheduled one seen on 2026-11-30), and raises an
ALERT into cycle.log if one happens while we're managing positions or looking for entries --
the phases where a restart could delay stop management or entries by a cycle."""
import json
import os
from pathlib import Path

from src.config import STATE_DIR

GATEWAY_LOG = Path.home() / "Jts" / "launcher.log"
CURSOR_FILE = STATE_DIR / "gateway_watch.json"
RESTART_MARKER = "IB GATEWAY RESTART"
WATCHED_PHASES = ("manage_only", "entries_allowed")


def _load_offset():
    try:
        with open(CURSOR_FILE) as f:
            return json.load(f).get("offset", 0)
    except FileNotFoundError:
        return 0


def _save_offset(offset):
    CURSOR_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CURSOR_FILE.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump({"offset": offset}, f)
    os.replace(tmp, CURSOR_FILE)


def check_restart(phase, log):
    """Advances the read cursor every call (so a restart outside the watched phases is
    consumed quietly and never causes a stale alert later), but only logs when `phase`
    is one of WATCHED_PHASES."""
    if not GATEWAY_LOG.exists():
        return
    size = GATEWAY_LOG.stat().st_size
    offset = _load_offset()
    if offset > size:
        offset = 0  # launcher.log rotated/truncated (e.g. at the day boundary)

    new_lines = []
    if size > offset:
        with open(GATEWAY_LOG, errors="replace") as f:
            f.seek(offset)
            new_lines = f.read().splitlines()
    _save_offset(size)

    restarts = sum(1 for line in new_lines if RESTART_MARKER in line)
    if restarts and phase in WATCHED_PHASES:
        from src import state  # local import: avoids a hard dependency for callers that don't need it
        positions = list(state.load_positions())
        log(f"ALERT: IB Gateway restarted during {phase} "
            f"({restarts}x since last check; open positions: {positions or 'none'})")
