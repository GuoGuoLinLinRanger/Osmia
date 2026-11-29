"""A deterministic, OpenAI-compatible mock LLM for offline demos and rehearsals.

    python scripts/mock_llm.py --port 8099
    OSMIA_LLM_URL=http://127.0.0.1:8099/v1/chat/completions OSMIA_LLM_MODEL=mock-llm ...

It recognises each prompt Osmia sends (trade verdict, position review,
research proposals, journal, report, insights) and answers in the expected
format with simple, explainable rules. It is NOT a model and has no market
insight: it exists so every layer can be shown working without a GPU, an API
key, or network flakiness. The model name "mock-llm" shows on the dashboard,
so nobody mistakes its output for a real LLM.
"""
from __future__ import annotations

import argparse
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROPOSALS = [
    {"name": "majors-deep", "statement": "Dislocations against BTC/ETH revert more reliably when they are deep (z < -3).",
     "rationale": "Mock rule: combines the two training slices with the highest mean return.",
     "params": {"quotes": "majors", "z_entry": -3.0}},
    {"name": "fast-exit", "statement": "Most of the reversion happens early; exiting at z > -0.5 within 12h keeps it.",
     "rationale": "Mock rule: the training breakdown shows z_crossback exits beat max_hold exits.",
     "params": {"z_exit": -0.5, "max_hold_hours": 12}},
    {"name": "trend-filter", "statement": "Only buying dips while BTC's 24h trend is up avoids catching falling knives.",
     "rationale": "Mock rule: regime filters are the cheapest falsifiable idea to test next.",
     "params": {"btc_regime": "up", "z_entry": -2.5}},
    {"name": "long-baseline", "statement": "A 48h baseline with a 4h confirmation window filters out intraday noise.",
     "rationale": "Mock rule: longer windows reduce false dislocations.",
     "params": {"window_hours": 48, "recent_hours": 4}},
]


def answer(prompt: str) -> str:
    if "[OPEN POSITION REVIEW]" in prompt:
        z = re.search(r"Current Z: ([+-]?\d+\.\d+)", prompt)
        if z and float(z.group(1)) > 0:
            return "EXIT\nThe ratio has fully reverted; take the result.\nUrgency: 4"
        return "HOLD\nThe dislocation has not reverted yet and no news contradicts the thesis.\nUrgency: 2"

    if "research lead of an autonomous" in prompt:
        tested = prompt.split("Previously tested hypotheses:")[-1]
        n = int(re.search(r"Propose (\d+) NEW", prompt).group(1))
        fresh = [p for p in PROPOSALS if p["statement"] not in tested]
        return "```json\n" + json.dumps((fresh or PROPOSALS)[:n], indent=2) + "\n```"

    if "lab notebook" in prompt:
        return ("**What we tested** — the default strategy and this cycle's proposals, each against a "
                "random pair held over the same entry and exit times.\n\n"
                "**What the holdout says** — see the table: none of the differences is significant "
                "after false-discovery control.\n\n"
                "**What we learned** — on this short window the dislocation signal alone does not "
                "beat random pair choice after fees.\n\n"
                "**Next** — test fewer, more specific ideas, and wait for more data before re-testing.\n\n"
                "_(written by the offline mock LLM)_")

    if "JSON array of pair-level" in prompt:
        return "[]"

    if "pair trading bot's performance" in prompt:
        return ("Mock recap: activity was light; no pair shows a reliable edge yet. "
                "Keep sizes small until the research loop accepts a strategy.")

    if "most likely to revert upward" in prompt:
        m = re.search(r"^\s+(\S+/\S+): z=", prompt, re.M)
        return json.dumps({"pair": m.group(1) if m else None})

    m = re.search(r"\[rank 1\]\s+(\S+/\S+)", prompt)           # pair verdict
    if m:
        pair = m.group(1)
        z = float(re.search(r"\[rank 1\][^|]*\| z=([+-]?\d+\.\d+)", prompt).group(1))
        action = "accumulate" if z <= -2.5 else "watch"
        return (json.dumps({"action": action, "top_pair": pair, "rank": [pair],
                            "thesis": f"{pair.split('/')[0]} is {abs(z):.1f} robust SDs cheap vs "
                                      f"{pair.split('/')[1]}; mean reversion is likely.",
                            "risks": "Could be the start of a trend, not a dislocation."})
                + "\n\nMock verdict: rank 1 by z-score; accumulate only below z = -2.5.")

    m = re.search(r"\[rank 1\]\s+(\w+)/USDT", prompt)            # fiat verdict
    if m:
        return json.dumps({"action": "watch", "top_asset": m.group(1), "rank": [m.group(1)],
                           "thesis": "Cheap vs its own history, but no catalyst.", "risks": "Trend."})
    return "pass"


PROMPTS: list[tuple[str, str]] = []      # (prompt, reply) log, for the demo narration


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code: int, body: dict):
        out = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):  # /v1/models and /health reachability checks
        self._send(200, {"data": [{"id": "mock-llm"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        prompt = (body.get("messages") or [{}])[-1].get("content", "")
        reply = answer(prompt)
        PROMPTS.append((prompt, reply))
        self._send(200, {"choices": [{"message": {"role": "assistant", "content": reply}}],
                         "model": "mock-llm"})


def serve(port: int = 8099) -> ThreadingHTTPServer:
    """Start in a background thread (used by scripts/demo.py)."""
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8099)
    port = ap.parse_args().port
    print(f"mock LLM on http://127.0.0.1:{port}/v1/chat/completions (model: mock-llm)")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
