"""Prints shell lines that apply a game's settings. If anything goes wrong it prints nothing, and the game starts as normal."""

import os
from pathlib import Path
import shlex
import sys

from profiles import Profile, Store, anti_cheat, app_id_from, launch_plan


def main(argv: list[str]) -> int:
    app_id = app_id_from(argv, dict(os.environ))
    entry = Store().read().get(app_id)
    if not entry:
        return 0
    game_dir = Path(entry["dir"])
    env, front = launch_plan(Profile.load(entry.get("profile")), str(entry.get("method", "")), argv, dict(os.environ),
                             anti_cheat(game_dir))
    lines = [f"export {k}={shlex.quote(v)}" for k, v in env.items()]
    if front:
        lines.append("set -- " + " ".join(map(shlex.quote, front)) + ' "$@"')
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
