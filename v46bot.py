"""Compatibilidad: si Railway sigue ejecutando `python -m v46bot`, esto arranca main.py."""
import asyncio

import main

if __name__ == "__main__":
    try:
        asyncio.run(main.main())
    except KeyboardInterrupt:
        pass
