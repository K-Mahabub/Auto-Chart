"""A scripted stand-in for the OpenAI client."""
import json
from types import SimpleNamespace as NS


def tool_call(name, args, id="call_1"):
    return NS(id=id, type="function", function=NS(name=name, arguments=json.dumps(args)))


def reply(text, action="replay"):
    return NS(content=json.dumps({"text": text, "action": action}), tool_calls=None)


def calls(*tcs):
    return NS(content="", tool_calls=list(tcs))


class FakeOpenAI:
    """Each call to chat.completions.create pops the next scripted message."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []
        self.chat = NS(completions=NS(create=self._create))

    def _create(self, **kw):
        self.requests.append(kw)
        return NS(choices=[NS(message=self.script.pop(0))])
