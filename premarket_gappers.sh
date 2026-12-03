#!/usr/bin/env bash
# Premarket gappers scanner.
#
# Shells out to the `claude` CLI in headless mode (claude -p) for the two
# steps that need an LLM-driven WebFetch: scraping Yahoo Finance's gainers
# page, and summarizing each candidate's news catalyst from Benzinga.
# Requires the `claude` CLI to be logged in (run `claude` once and /login,
# or export ANTHROPIC_API_KEY) -- otherwise every claude -p call fails and
# the script writes an empty gappers list rather than crashing.
#
# Usage: ./premarket_gappers.sh
# Expected runtime: 60-90s. Do not run more than once in a row unless asked --
# each run fires up to 11 separate claude -p calls (1 gainers scan + up to
# 10 catalyst lookups).
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v claude >/dev/null 2>&1; then
    echo "claude CLI not found on PATH" >&2
    exit 1
fi

python3 - <<'PYEOF'
import datetime
import json
import shutil
import subprocess

CLAUDE = shutil.which("claude") or "claude"


def run_claude(prompt, schema, timeout):
    cmd = [
        CLAUDE, "-p",
        "--output-format", "json",
        "--json-schema", json.dumps(schema),
        "--allowedTools", "WebFetch",
        prompt,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None
    if proc.returncode != 0:
        return None
    try:
        outer = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    if outer.get("is_error"):
        return None
    result = outer.get("result")
    if isinstance(result, dict):
        return result
    try:
        return json.loads(result)
    except (json.JSONDecodeError, TypeError):
        return None


GAINERS_SCHEMA = {
    "type": "object",
    "properties": {
        "gappers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string"},
                    "price": {"type": "number"},
                    "gap_pct": {"type": "number"},
                    "premarket_volume": {"type": "number"},
                },
                "required": ["symbol", "price", "gap_pct", "premarket_volume"],
            },
        }
    },
    "required": ["gappers"],
}

GAINERS_PROMPT = (
    "Use WebFetch on https://finance.yahoo.com/markets/stocks/gainers/ . "
    "Parse out every row's ticker symbol, price, percent change (gap_pct, as "
    "a plain number like 7.5, not \"7.5%\"), and volume (premarket_volume). "
    "Return strictly the data as JSON matching the schema -- no commentary."
)

CATALYST_SCHEMA = {
    "type": "object",
    "properties": {
        "catalyst": {"type": ["string", "null"]},
        "headlines": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["catalyst", "headlines"],
}


def catalyst_prompt(ticker):
    inner = (
        f"What recent news or catalyst is driving {ticker} stock today? "
        f"Return a one-sentence summary, then up to 2 recent headlines "
        f"verbatim. Just the data -- no commentary."
    )
    return (
        f"Use WebFetch on https://www.benzinga.com/quote/{ticker} with this "
        f"exact prompt: \"{inner}\" Return the result as JSON matching the "
        f"schema (catalyst = the one-sentence summary, or null if nothing "
        f"usable came back; headlines = the verbatim headlines, or [])."
    )


def main():
    today = datetime.date.today().isoformat()
    out_path = f"./premarket_gappers_{today}.json"

    raw = run_claude(GAINERS_PROMPT, GAINERS_SCHEMA, timeout=90)
    if raw is None:
        print("WARNING: Yahoo gainers fetch failed (claude -p call errored "
              "or returned unparseable output)", file=__import__("sys").stderr)
    rows = raw.get("gappers", []) if raw else []

    filtered = [
        r for r in rows
        if isinstance(r.get("gap_pct"), (int, float)) and r["gap_pct"] > 5
        and isinstance(r.get("price"), (int, float)) and r["price"] > 3
        and isinstance(r.get("premarket_volume"), (int, float))
        and r["premarket_volume"] > 50000
    ]
    filtered.sort(key=lambda r: r["gap_pct"], reverse=True)
    top = filtered[:10]

    gappers_out = []
    for i, r in enumerate(top, start=1):
        sym = r["symbol"]
        cat = run_claude(catalyst_prompt(sym), CATALYST_SCHEMA, timeout=60)
        catalyst = cat.get("catalyst") if cat else None
        headlines = cat.get("headlines", []) if cat else []
        gappers_out.append({
            "rank": i,
            "symbol": sym,
            "price": r["price"],
            "gap_pct": r["gap_pct"],
            "premarket_volume": r["premarket_volume"],
            "catalyst": catalyst,
            "headlines": headlines,
        })

    result = {
        "scanned_at": datetime.datetime.now().astimezone().isoformat(),
        "gappers": gappers_out,
    }
    with open(out_path, "w") as f:
        json.dump(result, f, indent=2)

    if gappers_out:
        top3 = gappers_out[:3]
        parts = [
            f"{g['symbol']} ({g['gap_pct']}%) -- {g['catalyst'] or 'no catalyst found'}"
            for g in top3
        ]
        print(f"Premarket Gappers: {len(gappers_out)} names. Top: " + ", ".join(parts))
    else:
        print("Premarket Gappers: 0 names passed the filters.")


if __name__ == "__main__":
    main()
PYEOF
