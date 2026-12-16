"""Fault injection for the model layer.

Run from code/:  python tests/test_resilience.py

Nothing here touches the network. A scripted stand-in replaces the provider
client so each failure mode can be driven deliberately: malformed replies, replies
that miss the schema, rate limits, hard server errors, and a provider that never
works at all.

The property these tests exist to protect: a model failure may cost us an opinion,
but it must never cost us a correct decision, and it must never turn into a
payment.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CODE_DIR))
os.environ.setdefault("DATA_DIR", str(CODE_DIR.parent))
os.environ.setdefault("GROQ_API_KEY", "test-key-not-used")

from app.llm import LLM  # noqa: E402
from app.schemas import FindingsReview  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    (PASSED if condition else FAILED).append(name)
    print(f"  [{'PASS' if condition else 'FAIL'}] {name}" + (f"  -- {detail}" if detail else ""))


# -- the stand-in provider ---------------------------------------------------
class Reply:
    def __init__(self, content: str) -> None:
        self.choices = [type("C", (), {"message": type("M", (), {"content": content})()})()]
        self.usage = type("U", (), {"prompt_tokens": 100, "completion_tokens": 20})()


class StatusError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"simulated HTTP {status_code}")
        self.status_code = status_code


class ScriptedClient:
    """Returns, or raises, whatever the script says, in order."""

    def __init__(self, script: list) -> None:
        self.script = list(script)
        self.seen = 0

    @property
    def chat(self):
        return self

    @property
    def completions(self):
        return self

    def create(self, **_kwargs):
        self.seen += 1
        item = self.script.pop(0) if self.script else self.script_tail
        if isinstance(item, Exception):
            raise item
        return Reply(item)

    script_tail = "not json at all"


def make_llm(script: list) -> LLM:
    llm = LLM(use_cache=False)
    llm._client = ScriptedClient(script)
    return llm


GOOD = json.dumps({"agrees": True, "concerns": [], "notes": "fine"})
WRONG_SHAPE = json.dumps({"agrees": "yes please", "notes": 5})


def ask(llm: LLM):
    return llm.structured(agent="test", model="fake-model", system="sys", user="usr",
                          schema_model=FindingsReview, max_tokens=50)


print("\n1. A reply that is not JSON at all")
llm = make_llm(["definitely not json", "still not json", "nope"])
out = ask(llm)
check("gives up and returns None", out is None)
check("tried exactly 3 times", llm._client.seen == 3, f"saw {llm._client.seen}")
check("logged every attempt", len(llm.calls) == 3, f"logged {len(llm.calls)}")
check("each attempt recorded as a validation failure",
      all(not c.ok and "ValidationError" in c.error for c in llm.calls))

print("\n2. Valid JSON, wrong shape, then corrected")
llm = make_llm([WRONG_SHAPE, GOOD])
out = ask(llm)
check("recovers on the second attempt", out is not None and out.agrees is True)
check("first attempt logged as failed", llm.calls[0].ok is False)
check("second attempt logged as ok", llm.calls[1].ok is True)
check("attempt numbers are 1 then 2", [c.attempt for c in llm.calls] == [1, 2],
      str([c.attempt for c in llm.calls]))

print("\n3. The validation error is fed back to the model")
captured: list[list[dict]] = []
llm = make_llm([WRONG_SHAPE, GOOD])
original = llm._client.create
def spy(**kwargs):
    # Snapshot the list: the retry loop appends to the same object, so holding a
    # reference would show every call the final state.
    captured.append(list(kwargs.get("messages", [])))
    return original(**kwargs)
llm._client.create = spy
ask(llm)
check("second call carries more turns than the first",
      len(captured) == 2 and len(captured[1]) > len(captured[0]),
      f"{[len(c) for c in captured]} turns")
check("second call quotes the schema complaint",
      len(captured) == 2 and any("did not match the required schema" in m.get("content", "")
                                 for m in captured[1]))

print("\n4. Rate limited twice, then succeeds")
llm = make_llm([StatusError(429), StatusError(429), GOOD])
out = ask(llm)
check("succeeds after backing off", out is not None and out.agrees is True)
check("both rate-limited attempts are in the log", len(llm.calls) == 3,
      f"logged {len(llm.calls)}")
check("retry counter advances 0,1 then succeeds on 2",
      [c.retry for c in llm.calls] == [0, 1, 2], str([c.retry for c in llm.calls]))

print("\n5. A hard server error that never clears")
llm = make_llm([StatusError(500)] * 8)
out = ask(llm)
check("returns None rather than raising", out is None)
check("stops after the retry budget", llm._client.seen <= 4, f"saw {llm._client.seen}")

print("\n6. An error the policy says not to retry")
llm = make_llm([StatusError(401)] * 4)
out = ask(llm)
check("gives up immediately on 401", llm._client.seen == 1, f"saw {llm._client.seen}")
check("returns None", out is None)

print("\n7. Strict schema mode fails to generate, so we drop to plain JSON mode")


class GenerationFailure(Exception):
    def __init__(self) -> None:
        super().__init__("Error code: 400 - Failed to generate JSON. Please adjust your prompt.")
        self.status_code = 400


formats: list[str] = []
llm = make_llm([GenerationFailure(), GOOD])
inner = llm._client.create
def record_format(**kwargs):
    formats.append(kwargs.get("response_format", {}).get("type", "?"))
    return inner(**kwargs)
llm._client.create = record_format
out = ask(llm)
check("recovers after the downgrade", out is not None and out.agrees is True)
check("first call used strict json_schema, second used json_object",
      formats == ["json_schema", "json_object"], str(formats))
check("a 400 generation failure is not retried identically", llm._client.seen == 2,
      f"saw {llm._client.seen}")
check("the schema is restated in the prompt after downgrading",
      any("matching this schema exactly" in m.get("content", "")
          for m in [{"content": llm.calls[-1].system}]))

print("\n8. No provider configured at all")
llm = LLM(use_cache=False)
llm._client = None
check("reports itself unavailable", llm.available is False)
check("structured() returns None without calling anything", ask(llm) is None)

print("\n" + "=" * 70)
print(f"  {len(PASSED)} passed, {len(FAILED)} failed")
if FAILED:
    for name in FAILED:
        print(f"    failed: {name}")
print("=" * 70)
sys.exit(1 if FAILED else 0)
