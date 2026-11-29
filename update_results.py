"""Reads the MONLIVO demo account from the official Myfxbook API and rewrites results.json.

Needs MYFXBOOK_EMAIL and MYFXBOOK_PASSWORD in the environment (GitHub repository secrets).
Any doubt about the data raises an error and leaves the last good results.json in place.
Self-check: python3 update_results.py --test
"""
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ACCOUNT = 12319451
START = 25000
FILE = "results.json"

# Closed profit and end-of-day equity growth (%) as shown on Myfxbook. The API doesn't document how its
# daily fields are calculated, so each run picks the reading that reproduces these days, or stops.
KNOWN = {
    "2026-11-18": (103.36, 0.43), "2026-11-19": (913.23, 4.05), "2026-11-20": (285.38, 5.13),
    "2026-11-23": (466.84, -11.46), "2026-11-24": (3026.24, 19.69), "2026-11-25": (886.28, 22.73),
    "2026-11-26": (187.63, 23.44),
}


def api(method, **params):
    url = f"https://www.myfxbook.com/api/{method}.json?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(url, headers={"User-Agent": "results-feed/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.load(response)
    except Exception as error:
        # "from None": the address holds the login, so it must never reach the public log
        raise SystemExit(f"{method}: {type(error).__name__} {getattr(error, 'code', '')}") from None
    if data.get("error"):
        raise SystemExit(f"{method}: Myfxbook returned an error. Check the login and account.")
    return data


def number(value):
    return float(str(value).replace(",", ""))


def read_days(data):
    rows = []
    for item in data["dataDaily"]:
        rows += item if isinstance(item, list) else [item]
    rows = [(datetime.strptime(r["date"], "%m/%d/%Y").date().isoformat(), r) for r in rows]
    rows.sort(key=lambda row: row[0])

    balance, previous = {}, START
    profits = [{}, {}]   # the API's own figure, or the change in balance
    equities = [{}, {}]  # the API's own figure, or balance plus open trades
    for date, r in rows:
        balance[date] = number(r["balance"])
        profits[0][date] = number(r["profit"])
        profits[1][date] = balance[date] - previous
        equities[0][date] = number(r["growthEquity"])
        equities[1][date] = ((balance[date] + number(r["floatingPL"])) / START - 1) * 100
        previous = balance[date]

    def matching(options, index, tolerance):
        for option in options:
            if all(d in option and abs(option[d] - known[index]) <= tolerance for d, known in KNOWN.items()):
                return option
        raise SystemExit("Daily figures no longer match Myfxbook's own page. Nothing was changed.")

    profit = matching(profits, 0, 1)
    equity = matching(equities, 1, 0.3)
    return [
        {"date": d, "profit": round(profit[d], 2), "growth": round((balance[d] / START - 1) * 100, 2),
         "equity": round(equity[d], 2)}
        for d in balance
    ]


def count_trades(history, old):
    """Adds trades closed since the last run. The API has no totals and returns only the last 50 entries."""
    if old["missed"]:
        return
    entries = [(datetime.strptime(t["closeTime"], "%m/%d/%Y %H:%M"), t) for t in history if t.get("closeTime")]
    if not entries:
        raise SystemExit("Trade history came back empty. Nothing was changed.")
    cursor = datetime.fromisoformat(old["cursor"]["time"])
    if min(time for time, _ in entries) >= cursor:
        # Older trades may have dropped out of the 50, so stop counting rather than show a wrong win rate
        old["missed"] = True
        return
    trades = [(time, number(t["profit"]) > 0) for time, t in entries if t["action"] in ("Buy", "Sell")]

    def tally(test):
        wins = [win for time, win in trades if test(time)]
        return len(wins), sum(wins)

    for time in sorted({time for time, _ in trades if time >= cursor}):
        total, wins = tally(lambda t: t == time)
        seen, seen_wins = (old["cursor"]["trades"], old["cursor"]["wins"]) if time == cursor else (0, 0)
        if total <= seen:
            continue
        day = old["counts"].setdefault(time.date().isoformat(), [0, 0])
        day[0] += total - seen
        day[1] += wins - seen_wins
        old["cursor"] = {"time": time.isoformat(), "trades": total, "wins": wins}


def build(account, daily, history, old, now):
    if not account["demo"]:
        raise SystemExit("This is no longer a demo account, but the site says it is. Nothing was changed.")
    # shortcut: growth assumes one $25,000 deposit, use time-weighted returns if funds are added or withdrawn
    if number(account["deposits"]) != START or number(account["withdrawals"]) != 0:
        raise SystemExit("Deposits or withdrawals changed. Nothing was changed.")
    new = json.loads(json.dumps(old))
    new["days"] = read_days(daily)
    count_trades(history, new)
    for key in ("gain", "drawdown", "balance", "equity", "profit"):
        new[key] = number(account[key])
    new["checked"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    new["automatic"] = True
    return new


def main():
    with open(FILE) as file:
        old = json.load(file)
    login = api("login", email=os.environ["MYFXBOOK_EMAIL"], password=os.environ["MYFXBOOK_PASSWORD"])
    session = urllib.parse.unquote(login["session"])  # it can arrive already encoded
    try:
        accounts = api("get-my-accounts", session=session)["accounts"]
        account = next((a for a in accounts if int(a["id"]) == ACCOUNT), None)
        if account is None:
            raise SystemExit("The login works, but it doesn't own this Myfxbook account.")
        now = datetime.now(timezone.utc)
        daily = api("get-data-daily", session=session, id=ACCOUNT, start="2026-11-17", end=f"{now.year + 1}-01-01")
        history = api("get-history", session=session, id=ACCOUNT)["history"]
    finally:
        try:
            api("logout", session=session)
        except SystemExit:
            pass
    new = build(account, daily, history, old, now)
    with open(FILE + ".tmp", "w") as file:
        json.dump(new, file, indent=1)
    os.replace(FILE + ".tmp", FILE)
    print("Updated. Missed trades:", new["missed"])


def test():
    def stops(call):
        try:
            call()
        except SystemExit:
            return True
        return False

    def trade(time, profit, action="Buy"):
        return {"closeTime": time, "profit": profit, "action": action}

    def daily(profit_is_total=False):
        rows, balance = [], START
        for date, (profit, equity) in KNOWN.items():
            balance += profit
            rows.append([{"date": datetime.fromisoformat(date).strftime("%m/%d/%Y"), "balance": balance,
                          "profit": balance - START if profit_is_total else profit, "growthEquity": -99,
                          "floatingPL": START * (1 + equity / 100) - balance}])
        return {"dataDaily": rows}

    def fresh():
        return {"missed": False, "counts": {"2026-11-27": [36, 26]},
                "cursor": {"time": "2026-11-27T23:59:00", "trades": 0, "wins": 0}}

    for layout in (False, True):  # either meaning of the API's profit field gives the same days
        days = read_days(daily(layout))
        assert days[3]["profit"] == 466.84 and days[3]["equity"] == -11.46
    broken = daily()
    broken["dataDaily"][2][0]["balance"] += 500
    broken["dataDaily"][2][0]["profit"] += 500
    assert stops(lambda: read_days(broken))

    old_trade = trade("11/27/2026 20:00", 5)
    first = [old_trade, trade("11/30/2026 10:00", 5), trade("11/30/2026 10:05", -2), trade("11/30/2026 10:05", 0, "Deposit")]
    state = fresh()
    count_trades(first, state)
    count_trades(first, state)  # running twice must not count twice
    assert state["counts"] == {"2026-11-27": [36, 26], "2026-11-30": [2, 1]}
    count_trades(first + [trade("11/30/2026 10:05", 3), trade("12/01/2026 09:00", 1)], state)  # same minute, arrives late
    assert state["counts"]["2026-11-30"] == [3, 2] and state["counts"]["2026-12-01"] == [1, 1]

    gap = fresh()
    count_trades([trade("11/30/2026 10:00", 5)] * 50, gap)
    count_trades(first, gap)
    assert gap["missed"] and gap["counts"] == {"2026-11-27": [36, 26]}
    assert stops(lambda: count_trades([], fresh()))

    account = {"demo": True, "deposits": 25000, "withdrawals": 0, "gain": 1, "drawdown": 2, "balance": "31,001.48", "equity": 4, "profit": 5}
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert build(account, daily(), first, fresh(), now)["balance"] == 31001.48
    assert stops(lambda: build({**account, "demo": False}, daily(), first, fresh(), now))
    assert stops(lambda: build({**account, "deposits": 30000}, daily(), first, fresh(), now))
    print("All checks passed")


if __name__ == "__main__":
    test() if "--test" in sys.argv else main()
