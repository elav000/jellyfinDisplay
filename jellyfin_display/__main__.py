import argparse

import uvicorn

from .app import make_app


def main():
    parser = argparse.ArgumentParser(description="Jellyfin now-playing display")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Show sample devices without a Jellyfin server.",
    )
    parser.add_argument("--port", type=int, default=8765)
    options = parser.parse_args()
    uvicorn.run(
        make_app(options.demo),
        host="127.0.0.1",
        port=options.port,
        proxy_headers=False,
        access_log=False,
        ws="websockets-sansio",
        ws_max_size=4096,
    )


if __name__ == "__main__":
    main()
