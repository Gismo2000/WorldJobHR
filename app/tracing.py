"""Count usage without retaining prompts or responses."""

from app.store import conn


def log_step(request_id, step, model, usage, tool_calls, duration_ms):
    rates = (
        conn.execute("SELECT routing->'rates' AS prices FROM personal WHERE id=1").fetchone()[
            "prices"
        ]
        or {}
    )
    incoming = usage.get("input_tokens") or 0
    outgoing = usage.get("output_tokens") or 0
    cached = (usage.get("input_token_details") or {}).get("cache_read", 0)
    rate_in, rate_out = rates.get(model, (0, 0))
    amount = (incoming * rate_in + outgoing * rate_out) * 1e-6
    conn.execute(
        """INSERT INTO traces(model,request_id,step,duration_ms,tool_calls,input_tokens,output_tokens,cache_read,priced,cost_usd)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            model,
            request_id,
            step,
            duration_ms,
            ",".join(tool_calls),
            incoming,
            outgoing,
            cached,
            model in rates,
            amount,
        ),
    )


def spent_today():
    return float(
        conn.execute(
            "SELECT COALESCE(SUM(cost_usd),0) AS spent FROM traces WHERE created_at >= CURRENT_DATE AND priced"
        ).fetchone()["spent"]
    )
