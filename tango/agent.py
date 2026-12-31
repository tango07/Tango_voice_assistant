"""Claude tool-use loop. The client is injected so tests can fake it."""
from __future__ import annotations

import base64
from datetime import datetime
from typing import Callable

from .config import SYSTEM_PROMPT, Config
from .tools import Tool


def _is_user_text(m: dict) -> bool:
    return m["role"] == "user" and isinstance(m["content"], str)


class Agent:
    def __init__(self, client, tools: list[Tool], confirm: Callable[[str], bool], cfg: Config | None = None):
        self.client = client
        self.cfg = cfg or Config()
        self.tools = {t.name: t for t in tools}
        self.confirm = confirm
        self.messages: list[dict] = []

    # -- history -------------------------------------------------------
    def _trim(self) -> None:
        """Keep the last N messages, cutting only at a plain user turn so
        tool_use / tool_result pairs are never split."""
        limit = self.cfg.history_messages
        if len(self.messages) <= limit:
            return
        for i in range(len(self.messages) - limit, len(self.messages)):
            if _is_user_text(self.messages[i]):
                self.messages = self.messages[i:]
                return

    # -- tools ---------------------------------------------------------
    def _call_tool(self, name: str, args: dict) -> str:
        tool = self.tools.get(name)
        if not tool:
            return f"error: unknown tool {name}"
        if tool.confirm:
            prompt = tool.confirm(args)
            if prompt == "BLOCK":
                return "error: that command is blocked for safety and was not run"
            if prompt and not self.confirm(prompt):
                return "The user declined; nothing was done."
        try:
            out = tool.fn(**args)
            if isinstance(out, dict):  # tool returned an image: attach it for Claude to look at
                return self._image_result(out)
            return str(out)
        except TypeError as e:
            return f"error: bad arguments: {e}"
        except Exception as e:  # noqa: BLE001
            return f"error: {e}"

    @staticmethod
    def _image_result(out: dict):
        path = out.get("image")
        if not path:
            return out.get("text", "error: no image")
        with open(path, "rb") as f:  # the file stays on disk in screenshots/ until pruned
            data = base64.standard_b64encode(f.read()).decode()
        return [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}},
            {"type": "text", "text": out.get("text", "")},
        ]

    def _strip_images(self) -> None:
        """Screenshots are large; once the turn is done keep only a text placeholder in history."""
        for m in self.messages:
            if m["role"] == "user" and isinstance(m["content"], list):
                for r in m["content"]:
                    c = r.get("content") if isinstance(r, dict) else None
                    if isinstance(c, list) and any(b.get("type") == "image" for b in c):
                        r["content"] = "[screenshot omitted from history]"

    # -- main entry ----------------------------------------------------
    def _complete(self, system: str, schemas: list, on_text):
        """One model call. With on_text, the reply is streamed and on_text(delta) gets each piece as it arrives
        (and "\\n" when the round ends) so it can be spoken before the model has finished."""
        kw = dict(model=self.cfg.model, max_tokens=self.cfg.max_tokens, system=system, tools=schemas,
                  messages=self.messages)
        stream = getattr(self.client.messages, "stream", None)
        if on_text and stream:
            with stream(**kw) as s:
                for delta in s.text_stream:
                    on_text(delta)
                resp = s.get_final_message()
            on_text("\n")
            return resp
        resp = self.client.messages.create(**kw)
        if on_text:
            text = "".join(b.text for b in resp.content if b.type == "text").strip()
            if text:
                on_text(text + "\n")
        return resp

    def ask(self, text: str, on_text=None, on_tool=None, should_stop=None) -> str:
        """Answer one request. on_text(delta): streamed reply text. on_tool(names): about to run these tools.
        should_stop(): True if the user has cut Tango off, so no further rounds are started."""
        mark = len(self.messages)
        self.messages.append({"role": "user", "content": text})
        system = SYSTEM_PROMPT.format(user=self.cfg.user_name, now=datetime.now().strftime("%A %d %B %Y %H:%M"))
        schemas = [t.schema() for t in self.tools.values()]
        reply = ""
        try:
            for _ in range(self.cfg.max_tool_rounds):
                resp = self._complete(system, schemas, on_text)
                self.messages.append({"role": "assistant", "content": resp.content})
                reply = "".join(b.text for b in resp.content if b.type == "text").strip() or reply
                uses = [b for b in resp.content if b.type == "tool_use"]
                if resp.stop_reason != "tool_use" or not uses:
                    break
                if on_tool:
                    on_tool([u.name for u in uses])
                results = [
                    {"type": "tool_result", "tool_use_id": u.id, "content": self._call_tool(u.name, dict(u.input))}
                    for u in uses
                ]
                self.messages.append({"role": "user", "content": results})
                if should_stop and should_stop():
                    break
            else:
                reply = reply or "I ran out of steps before finishing that."
        except BaseException:
            del self.messages[mark:]   # never leave a half-finished turn (dangling tool_use) in the history
            raise
        self._strip_images()
        self._trim()
        return reply or "Done."
