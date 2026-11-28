"""Conversation backends on the official ``openai`` SDK.

* Responses API - OpenAI's current models (the default when no base URL is set).
* Chat Completions - the widely supported format of OpenAI-compatible servers (Ollama, LM Studio, vLLM, ...).

Both expose: add_user, step -> (text, calls), add_results, trim.
"""
from openai import OpenAI

OLD = "[older output removed to save context]"

class Backend:
    def __init__(self, client, model, system, tools, effort=None):
        self.client, self.model, self.system, self.tools = client, model, system, tools
        self.effort = effort
        self.items = []

class ResponsesBackend(Backend):
    style = "responses"

    def add_user(self, text):
        self.items.append({"role": "user", "content": text})

    def step(self):
        kw = {}
        if self.effort:
            kw["reasoning"] = {"effort": self.effort}
        r = self.client.responses.create(model=self.model, instructions=self.system, input=self.items,
                                         tools=self.tools, store=False,
                                         include=["reasoning.encrypted_content"], **kw)
        if r.status == "failed":
            raise RuntimeError(r.error.message if r.error else "the model request failed")
        # stateless: keep the model's own items (including encrypted reasoning) and send them back
        self.items.extend(o.model_dump(mode="json", exclude_none=True) for o in r.output)
        calls = [(o.call_id, o.name, o.arguments) for o in r.output if o.type == "function_call"]
        return r.output_text, calls

    def add_results(self, results, images):
        for call_id, output in results:
            self.items.append({"type": "function_call_output", "call_id": call_id, "output": output})
        if images:
            self.items.append({"role": "user", "content": [{"type": "input_text", "text": "Screenshot result:"}] + [
                {"type": "input_image", "image_url": "data:image/jpeg;base64," + i} for i in images]})

    def trim(self, keep_outputs, keep_images):
        outputs = [i for i in self.items if i.get("type") == "function_call_output"]
        for i in outputs[:-keep_outputs]:
            if len(i["output"]) > 600:
                i["output"] = OLD
        _trim_images(self.items, keep_images, "input_text")

class ChatBackend(Backend):
    style = "chat"

    def add_user(self, text):
        self.items.append({"role": "user", "content": text})

    def step(self):
        kw = {"reasoning_effort": self.effort} if self.effort else {}
        r = self.client.chat.completions.create(
            model=self.model, tools=self.tools,
            messages=[{"role": "system", "content": self.system}] + self.items, **kw)
        if not r.choices:
            raise RuntimeError("the server returned no choices")
        m = r.choices[0].message
        calls = [(c.id, c.function.name, c.function.arguments) for c in (m.tool_calls or []) if c.type == "function"]
        msg = {"role": "assistant", "content": m.content or ""}
        if calls:
            msg["tool_calls"] = [{"id": i, "type": "function", "function": {"name": n, "arguments": a}}
                                 for i, n, a in calls]
        self.items.append(msg)
        return m.content or "", calls

    def add_results(self, results, images):
        for call_id, output in results:
            self.items.append({"role": "tool", "tool_call_id": call_id, "content": output})
        if images:
            self.items.append({"role": "user", "content": [{"type": "text", "text": "Screenshot result:"}] + [
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + i}} for i in images]})

    def trim(self, keep_outputs, keep_images):
        outputs = [i for i in self.items if i.get("role") == "tool"]
        for i in outputs[:-keep_outputs]:
            if len(i["content"]) > 600:
                i["content"] = OLD
        _trim_images(self.items, keep_images, "text")

def _trim_images(items, keep, text_type):
    with_images = [i for i in items if i.get("role") == "user" and isinstance(i.get("content"), list)]
    for i in with_images[:max(0, len(with_images) - keep)]:
        i["content"] = [{"type": text_type, "text": OLD}]

def make_backend(settings, system, tools_for):
    """settings: model, base_url, api_key, api ('auto'|'responses'|'chat'), reasoning_effort, timeout_s."""
    base_url = settings.get("base_url") or None
    api = settings.get("api") or "auto"
    if api == "auto":
        api = "chat" if base_url and "api.openai.com" not in base_url else "responses"
    key = settings.get("api_key") or None
    if key is None and base_url and "api.openai.com" not in base_url:
        key = "not-needed"          # local servers ignore it; never send the OpenAI env key to another host
    client = OpenAI(api_key=key, base_url=base_url, timeout=float(settings.get("timeout_s", 120)), max_retries=2)
    cls = ResponsesBackend if api == "responses" else ChatBackend
    return cls(client, settings["model"], system, tools_for(cls.style), settings.get("reasoning_effort") or None)
