"""A memdepot server that is not like ours: python odd_server.py HOME '{"protocol": [2, 2], "slow": "/a/file", "late": "/another", "idle": 5}'

protocol  oldest and newest it speaks          slow   its model gets into memory when this file is there
late      it begins when this file is there    idle   ends after so many seconds without a request
filling   the same, while vectors are missing    round  its housekeeping gets past the backup when this file is there"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from helpers import SlowModel, until  # noqa: E402

from memdepot import server, wire  # noqa: E402

if __name__ == "__main__":
    how = json.loads(sys.argv[2])
    if "late" in how:
        until(Path(how["late"]).exists)
    wire.PROTOCOL = tuple(how.get("protocol", wire.PROTOCOL))
    server.FILLING_SECONDS = how.get("filling", server.FILLING_SECONDS)
    if "round" in how:
        daily = server.daily
        server.daily = lambda home: (until(Path(how["round"]).exists), daily(home))
    model = SlowModel(Path(how["slow"])) if "slow" in how else None
    sys.exit(server.main(sys.argv[1], idle=how.get("idle", 60), models=lambda _: model))
