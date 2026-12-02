"""Start the Leo server:  python run_server.py"""

from __future__ import annotations

import logging
import socket

import uvicorn

from saathi.config import load_config
from saathi.main import create_app


def lan_ip() -> str:
    # Finds the laptop's Wi-Fi/LAN address (no data is actually sent)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config()
    print("=" * 60)
    print(" Leo server")
    print(f"  Groq key   : {'OK' if cfg.groq_api_key else 'MISSING (set GROQ_API_KEY in .env)'}")
    print(f"  Groq model : {cfg.groq_model}")
    print(f"  Sarvam key : {'OK' if cfg.sarvam_api_key else 'missing -> voice off, text commands only'}")
    print(f"  Token      : {'set' if cfg.token else 'NOT SET (anyone on your Wi-Fi can connect!)'}")
    print()
    print(" In the phone app, use this server URL:")
    print(f"    ws://{lan_ip()}:{cfg.port}/ws")
    print("=" * 60)
    uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port, log_level="info")


if __name__ == "__main__":
    main()
