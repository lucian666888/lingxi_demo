"""从项目根目录启动：python run.py"""
from __future__ import annotations

import os
import sys


def main() -> None:
    root = os.path.dirname(os.path.abspath(__file__))
    if root not in sys.path:
        sys.path.insert(0, root)
    os.chdir(root)

    try:
        from dotenv import load_dotenv

        load_dotenv(os.path.join(root, ".env"))
    except ImportError:
        pass

    import uvicorn

    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8765"))
    reload = os.environ.get("RELOAD", "").lower() in ("1", "true", "yes")
    uvicorn.run("app.main:app", host=host, port=port, reload=reload)


if __name__ == "__main__":
    main()
