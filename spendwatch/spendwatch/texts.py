"""Plain-text messages built from calculated numbers (no AI needed)."""

from __future__ import annotations

from datetime import date

from .money import Pots, SafeToSpend


def money(x: float) -> str:
    return f"-${-x:,.0f}" if x < 0 else f"${x:,.0f}"


def day(d: date) -> str:
    # Built by hand: "%-d" (no leading zero) works on Linux/Mac but not on Windows.
    return f"{d:%a} {d.day} {d:%b}"


def day_span(a: date, b: date) -> str:
    """"2–8 Dec", "28 Nov–3 Dec", or with years when they differ."""
    if a > b:
        a, b = b, a
    if a == b:
        return f"{a.day} {a:%b}"
    if (a.year, a.month) == (b.year, b.month):
        return f"{a.day}–{b.day} {b:%b}"
    if a.year == b.year:
        return f"{a.day} {a:%b}–{b.day} {b:%b}"
    return f"{a.day} {a:%b} {a.year}–{b.day} {b:%b} {b.year}"


def budget_lines(facts: dict) -> list[str]:
    out = []
    for b in facts["budgets"]:
        left = b["left"]
        span = "this week" if "week" in b["period"] else "this month"
        if left < 0:
            out.append(f"🔴 {b['name']}: {money(-left)} over budget {span}")
        else:
            out.append(f"• {b['name']}: {money(left)} left {span}")
    return out


def safe_text(sts: SafeToSpend, facts: dict) -> str:
    lines = []
    when = f"until {day(sts.next_payday)}" if sts.next_payday else "this week"
    if sts.amount is None:
        lines.append(f"🧮 Budgets left {when}:")
    elif sts.amount <= 0:
        lines.append(
            f"🔴 Nothing safe to spend {when}. Bills, savings and the buffer need {money(-sts.amount)} more "
            "than is in the everyday accounts."
        )
    else:
        lines.append(f"🟢 Safe to spend {when}: {money(sts.amount)} (about {money(sts.per_day)} a day)")
    if sts.amount is not None:
        held = [f"{b.name} {money(b.amount)} ({b.on.strftime('%a')})" for b in sts.bills]
        if sts.savings_due:
            held.append(f"savings {money(sts.savings_due)}")
        if sts.card_owing:
            held.append(f"credit card {money(sts.card_owing)}")
        if sts.buffer:
            held.append(f"buffer {money(sts.buffer)}")
        if held:
            lines.append("Already set aside: " + ", ".join(held) + ".")
    lines += budget_lines(facts)
    return "\n".join(lines)


def gold_line(facts: dict) -> str | None:
    g = facts["gold"]
    if not g["price_per_gram"]:
        return None
    change = g["price_change_this_month_percent"]
    ch = f", {change:+.1f}% this month" if change is not None else ""
    if g["grams_held"]:
        return f"🥇 Gold: {g['grams_held']:g} g held, worth {money(g['value_held'])} ({money(g['price_per_gram'])}/g{ch})"
    return f"🥇 Gold price: {money(g['price_per_gram'])} a gram{ch}"


def invest_text(p: Pots, facts: dict) -> str:
    lines = ["💰 Monthly money review"]
    if p.savings_balance is not None:
        goal_date = facts["savings"]["house_goal_date"]
        by = f" by {date.fromisoformat(goal_date):%b %Y}" if goal_date else ""
        lines.append(f"🏠 Savings: {money(p.savings_balance)}. House goal {money(p.house_goal)}{by}.")
        lines.append(f"Kept aside first: emergency fund {money(p.emergency)}, trips {money(p.trips)}.")
    lines.append(f"Saved this month: {money(p.saved_this_month)} of {money(p.monthly_target)}.")
    if p.free_to_invest > 0:
        parts = ", ".join(f"{k} {money(v)}" for k, v in p.split.items())
        lines.append(f"✅ Free to invest: {money(p.free_to_invest)}" + (f" → {parts}" if parts else "") + ".")
        price = facts["gold"]["price_per_gram"]
        gold_amt = next((v for k, v in p.split.items() if "gold" in k.lower()), 0)
        if price and gold_amt:
            lines.append(f"That's about {gold_amt / price:.1f} g of gold at today's price.")
    else:
        lines.append(f"⏸️ Free to invest: $0. {p.reason}")
    g = gold_line(facts)
    if g:
        lines.append(g)
    return "\n".join(lines)


def bills_text(facts: dict) -> str:
    rows = facts["bills_next_14_days"]
    if not rows:
        return "No bills set up in the config."
    return "📅 Bills in the next 14 days:\n" + "\n".join(
        f"• {day(date.fromisoformat(r['date']))}: {r['name']} {money(r['amount'])}" for r in rows
    )


def trips_text(facts: dict) -> str:
    if not facts["trips"]:
        return "No trips coming up."
    out = ["✈️ Trips:"]
    for t in facts["trips"]:
        start = date.fromisoformat(t["start"])
        line = f"• {t['name']} ({start.day} {start:%b}): spending money {money(t['spending_budget'])}"
        if t["spent_so_far"]:
            line += f", spent {money(t['spent_so_far'])}"
        if t["bookings_still_to_pay"]:
            line += f", bookings still to pay {money(t['bookings_still_to_pay'])}"
        out.append(line)
    return "\n".join(out)


HELP = """Commands:
/safe – how much is safe to spend until payday
/budget – what's left in each budget
/invest – savings pots and what's free to invest
/gold – gold price and what you hold
/bills – bills in the next 14 days
/trips – trip money
/ask <question> – ask anything about your money (e.g. /ask can we afford a $200 dinner on Saturday?)"""
