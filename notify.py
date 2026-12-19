"""Telegram: cola de envío con límite de ritmo y comandos."""
import asyncio
import logging

import aiohttp

log = logging.getLogger("notify")


class Notifier:
    def __init__(self, cfg, session):
        self.cfg = cfg
        self.s = session
        self.token = cfg.tg_token
        self.chat = cfg.tg_chat
        self.q = asyncio.Queue(maxsize=3000)

    def send(self, text, chat=None):
        chat = chat or self.chat
        if not self.token or not chat:
            log.info("[Telegram desactivado] %s", text.replace("\n", " | ")[:300])
            return
        try:
            self.q.put_nowait((chat, text))
        except asyncio.QueueFull:
            log.warning("Cola de Telegram llena, mensaje descartado")

    async def _post(self, chat, text):
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        for _ in range(4):
            try:
                async with self.s.post(url, json={"chat_id": chat, "text": text,
                                                  "disable_web_page_preview": True},
                                       timeout=aiohttp.ClientTimeout(total=20)) as r:
                    if r.status == 429:
                        j = await r.json(content_type=None)
                        await asyncio.sleep(int(j.get("parameters", {}).get("retry_after", 5)) + 1)
                        continue
                    if r.status >= 400:
                        log.warning("Telegram HTTP %s: %s", r.status, (await r.text())[:200])
                    return
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                log.warning("Telegram error: %s", e)
                await asyncio.sleep(2)

    async def run_sender(self):
        while True:
            chat, text = await self.q.get()
            for i in range(0, len(text), 3900):
                await self._post(chat, text[i:i + 3900])
            await asyncio.sleep(1.1)

    async def run_commands(self, handler):
        if not self.token:
            return
        offset = 0
        url = f"https://api.telegram.org/bot{self.token}/getUpdates"
        while True:
            try:
                async with self.s.get(url, params={"timeout": 25, "offset": offset},
                                      timeout=aiohttp.ClientTimeout(total=40)) as r:
                    j = await r.json(content_type=None)
                for u in j.get("result", []):
                    offset = u["update_id"] + 1
                    m = u.get("message") or u.get("channel_post") or {}
                    text = (m.get("text") or "").strip()
                    chat = str((m.get("chat") or {}).get("id", ""))
                    if not text.startswith("/") or not chat:
                        continue
                    try:
                        reply = await handler(chat, text)
                    except Exception as e:  # noqa
                        log.exception("comando falló")
                        reply = f"Error: {e}"
                    if reply:
                        self.send(reply, chat)
            except (aiohttp.ClientError, asyncio.TimeoutError):
                await asyncio.sleep(3)
            except Exception:
                log.exception("getUpdates")
                await asyncio.sleep(5)
