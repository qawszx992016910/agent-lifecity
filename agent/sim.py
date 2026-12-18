"""TEST-ONLY helper for single-person testing: manage simulated players on the demo server.

  python -m agent.sim preset            # Bot_A / Bot_B / Bot_C with normal catch rates
  python -m agent.sim add Bot_D 30 hawaii
  python -m agent.sim rate Bot_A 1.5    # catches per minute (0 = stop)
  python -m agent.sim catch Bot_A 5 [fish_id]
  python -m agent.sim cheat Bot_C       # very high catch rate -> anomaly test
  python -m agent.sim fill Bot_B        # full inventory -> inventory_full test
  python -m agent.sim list | clear | remove Bot_A

Works only when the demo server has allow-debug: true. The agent itself can never call these.
"""
from __future__ import annotations

import json
import sys

from .config import SETTINGS
from .rcon import BridgeClient


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    b = BridgeClient(SETTINGS.rcon_host, SETTINGS.rcon_port, SETTINGS.rcon_password, allow_debug=True)
    args = sys.argv[1:] or ["list"]
    cmd = args[0]

    def run(*a: str) -> None:
        print(" ".join(a), "->", json.dumps(b.call("debug", "fake", *a).as_dict(), ensure_ascii=False))

    if cmd == "preset":
        for name, level, zone, rate in [("Bot_A", "30", "hawaii", "1.0"), ("Bot_B", "20", "mangrove", "0.6"),
                                        ("Bot_C", "45", "dig", "0.8")]:
            run("add", name, level, zone)
            run("rate", name, rate)
    elif cmd == "cheat":
        run("rate", args[1], "8")
    else:
        run(*args)


if __name__ == "__main__":
    main()
