#!/usr/bin/env python3
"""Pull everything the weekly roast needs from ESPN's public API (stdlib only).

Usage: python3 scripts/fetch_week.py [matchup_period] > week.json
Default period = currentMatchupPeriod - 1. Exits 2 (no JSON) if any game of the
week is UNDECIDED or scores look implausibly small: do NOT publish in that case.
"""
import json, sys, subprocess

BASE = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/fba/seasons/2027/segments/0/leagues/855206631"


def get(views, spid=None):
    url = BASE + "?" + "&".join("view=" + v for v in views)
    if spid:
        url += f"&scoringPeriodId={spid}"
    return json.loads(subprocess.check_output(["curl", "-s", url]))


def main():
    base = get(["mTeam", "mMatchupScore", "mSettings"])
    cur = base["status"]["currentMatchupPeriod"]
    wk = int(sys.argv[1]) if len(sys.argv) > 1 else cur - 1
    names = {t["id"]: t["name"].strip() for t in base["teams"]}
    games = [g for g in base["schedule"] if g["matchupPeriodId"] == wk]
    if not games or any(g.get("winner") not in ("HOME", "AWAY") for g in games):
        sys.exit(f"Matchup {wk}: games missing or UNDECIDED. Do not publish.")
    if any(g[s].get("totalPoints", 0) < 200 for g in games for s in ("home", "away")):
        sys.exit(f"Matchup {wk}: tiny scores. Do not publish.")

    # player totals: use a scoring period inside the week
    days = sorted(int(k) for k in games[0]["home"]["pointsByScoringPeriod"])
    box = get(["mBoxscore", "mMatchupScore", "mTeam"], days[-1])
    boxg = {(g["home"]["teamId"], g["away"]["teamId"]): g for g in box["schedule"] if g["matchupPeriodId"] == wk}

    def stars(side):
        ents = side.get("rosterForMatchupPeriod", {}).get("entries", [])
        pl = sorted(((e["playerPoolEntry"]["player"]["fullName"], e["playerPoolEntry"]["appliedStatTotal"]) for e in ents), key=lambda x: -x[1])
        return {"top": pl[:2], "all": pl}

    out = {"matchupPeriod": wk, "currentMatchupPeriod": cur, "scoringDays": days, "matchups": [], "scores": {}}
    for g in games:
        bg = boxg[(g["home"]["teamId"], g["away"]["teamId"])]
        w, l = ("home", "away") if g["winner"] == "HOME" else ("away", "home")
        sides = {}
        for s in (w, l):
            sides[s] = {"team": names[g[s]["teamId"]], "pts": g[s]["totalPoints"],
                        "byDay": g[s]["pointsByScoringPeriod"], **stars(bg[s])}
            out["scores"][names[g[s]["teamId"]]] = g[s]["totalPoints"]
        out["matchups"].append({"win": sides[w], "lose": sides[l], "margin": round(sides[w]["pts"] - sides[l]["pts"], 2)})

    # all-play (this week's scores only)
    sc = out["scores"]
    out["allPlay"] = {t: f"{sum(sc[t] > sc[o] for o in sc if o != t)}-{sum(sc[t] < sc[o] for o in sc if o != t)}" for t in sc}
    # biggest / lowest single day across all teams
    days_all = [(v, t, d) for m in out["matchups"] for s in m.values() if isinstance(s, dict) for t, d, v in [(s["team"], d, v) for d, v in s["byDay"].items()]]
    days_all.sort()
    out["lowestDay"], out["biggestDay"] = days_all[0], days_all[-1]
    # standings by season points for
    out["standings"] = sorted(({"team": names[t["id"]], "rec": f'{t["record"]["overall"]["wins"]}-{t["record"]["overall"]["losses"]}',
                                "pf": t["record"]["overall"]["pointsFor"]} for t in base["teams"]), key=lambda x: -x["pf"])
    # live (new, in-progress) week
    live = [g for g in base["schedule"] if g["matchupPeriodId"] == cur]
    out["live"] = [[names[g["home"]["teamId"]], g["home"].get("totalPoints", 0), g["away"].get("totalPoints", 0), names[g["away"]["teamId"]]] for g in live]
    out["liveScoringPeriod"] = base["scoringPeriodId"]

    # standings also ordered by record then points for (use this for power rankings)
    def _wl(r):
        w, l = map(int, r["rec"].split("-"))
        return (-(w / max(w + l, 1)), -r["pf"])
    out["standingsByRecord"] = sorted(out["standings"], key=_wl)

    # ---- waiver/FA moves and trades during the week, plus a CURRENT injury snapshot ----
    import datetime
    def _names(ids):
        ids = sorted(set(ids)); res = {}
        for i in range(0, len(ids), 40):
            flt = json.dumps({"players": {"filterIds": {"value": ids[i:i+40]}, "filterStatuses": {"value": ["FREEAGENT", "WAIVERS", "ONTEAM"]}, "limit": 60, "sortPercOwned": {"sortPriority": 1, "sortAsc": False}}})
            j = json.loads(subprocess.check_output(["curl", "-s", "-H", "X-Fantasy-Filter: " + flt, BASE + "?view=kona_player_info&scoringPeriodId=" + str(days[-1])]))
            for pl in j.get("players", []):
                res[pl["player"]["id"]] = pl["player"]["fullName"]
        return res
    tx = {}
    for sp in days:
        for x in get(["mTransactions2"], sp).get("transactions", []):
            if x["type"] not in ("ROSTER", "FUTURE_ROSTER"):
                tx[x["id"]] = x
    wk_ids = [i["playerId"] for x in tx.values() for i in x.get("items", [])]
    nm = _names(wk_ids)
    moves, trades = [], []
    for x in sorted(tx.values(), key=lambda x: x["proposedDate"]):
        when = datetime.datetime.fromtimestamp(x["proposedDate"] / 1000, datetime.timezone.utc).strftime("%b %d %H:%M UTC")
        team = names.get(x.get("teamId"), "?")
        items = [(i["type"], nm.get(i["playerId"], str(i["playerId"])), names.get(i["fromTeamId"]), names.get(i["toTeamId"])) for i in x.get("items", [])]
        if x["type"].startswith("TRADE"):
            trades.append({"when": when, "team": team, "type": x["type"], "items": items})
        else:
            moves.append({"when": when, "team": team, "type": x["type"], "adds": [i[1] for i in items if i[0] == "ADD"], "drops": [i[1] for i in items if i[0] == "DROP"]})
    out["moves"] = moves
    out["trades"] = trades  # TRADE_ACCEPT/DECLINE events; proposals themselves are often not exposed, so be careful describing details
    # points scored this week by each player (to say if a moved/injured player mattered)
    wkpts = {}
    for m in out["matchups"]:
        for s in (m["win"], m["lose"]):
            for pn, v in s["all"]:
                wkpts[(s["team"], pn)] = v
    ros = get(["mRoster"], days[-1])
    inj = []
    for t in ros["teams"]:
        for e in t["roster"]["entries"]:
            pl = e["playerPoolEntry"]["player"]
            if pl.get("injuryStatus") not in ("ACTIVE", "NORMAL", None):
                inj.append({"team": names[t["id"]], "player": pl["fullName"], "status": pl["injuryStatus"],
                            "lineupSlot": e["lineupSlotId"], "weekPts": wkpts.get((names[t["id"]], pl["fullName"]))})
    out["injuriesNow"] = inj  # snapshot at run time (after the week), NOT status during the week; lineupSlot 12/13 = bench/IR
    json.dump(out, sys.stdout, indent=1)


main()
