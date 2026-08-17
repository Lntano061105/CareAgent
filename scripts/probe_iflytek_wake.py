from __future__ import annotations

import json
from pathlib import Path

from smartcare_agent.config import load_settings
from smartcare_agent.iflytek_wake import IflytekMscEngine


def main() -> int:
    settings = load_settings()
    engine = IflytekMscEngine(
        settings.iflytek_app_id,
        Path(settings.iflytek_msc_library),
        Path(settings.iflytek_wake_resource),
        threshold=settings.iflytek_wake_threshold,
    )
    try:
        engine.open()
        engine.begin()
        engine.end("probe complete")
    except Exception as exc:
        print(json.dumps({
            "ok": False,
            "backend": "iflytek_msc_local",
            "stage": "library_login_and_session",
            "error": f"{type(exc).__name__}: {exc}",
        }, ensure_ascii=False))
        return 1
    finally:
        engine.close()
    print(json.dumps({
        "ok": True,
        "backend": "iflytek_msc_local",
        "stage": "library_login_and_session",
        "credentials_exposed": False,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
