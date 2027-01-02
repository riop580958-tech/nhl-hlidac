"""Hlídá přepsané a zmizelé góly v NHL. Spouští ho GitHub Actions."""
import json, os, time, urllib.error, urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

API = "https://api-web.nhle.com/v1"
STATE = "stav.json"


def get(path):
    req = urllib.request.Request(API + path, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


CHAT = {}


def phone(title, message):
    url = f'https://api.telegram.org/bot{os.environ["TG_TOKEN"]}/sendMessage'
    for _ in range(5):
        chat = CHAT.get("id") or os.environ["TG_CHAT"].strip()
        body = json.dumps({"chat_id": chat, "text": f"{title}\n{message}"}).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=20)
            return
        except urllib.error.HTTPError as e:
            info = json.load(e)
            extra = info.get("parameters", {})
            if "migrate_to_chat_id" in extra:  # skupina dostala nové číslo
                CHAT["id"] = extra["migrate_to_chat_id"]
                print("Nastav v GitHubu TG_CHAT na:", CHAT["id"])
            elif "retry_after" in extra:  # moc zpráv najednou: počkat
                time.sleep(extra["retry_after"] + 1)
            else:
                raise RuntimeError(f'Telegram: {info.get("description")}')
    raise RuntimeError("Telegram: zprávu se nepodařilo odeslat")


def read_goals(data):
    names = {p["playerId"]: f'{p["firstName"]["default"]} {p["lastName"]["default"]}' for p in data.get("rosterSpots", [])}
    name = lambda i: names.get(i, f"hráč {i}")
    teams = {data[k]["id"]: data[k]["abbrev"] for k in ("awayTeam", "homeTeam") if k in data}
    goals = {}
    for p in data.get("plays", []):
        per = p.get("periodDescriptor", {})
        if p.get("typeDescKey") != "goal" or per.get("periodType") == "SO":
            continue
        d = p.get("details", {})
        minutes, seconds = p.get("timeInPeriod", "0:00").split(":")
        goals[str(p["eventId"])] = {
            "when": f'{per.get("number")}. třetina {p.get("timeInPeriod")}',
            "clock": f'{(per.get("number", 1) - 1) * 20 + int(minutes):02d}:{seconds}',
            "team": teams.get(d.get("eventOwnerTeamId"), ""),
            "score": f'{d.get("awayScore", "?")}:{d.get("homeScore", "?")}',
            "scorer": name(d.get("scoringPlayerId")),
            "assists": ", ".join(name(d[k]) for k in ("assist1PlayerId", "assist2PlayerId") if d.get(k)) or "bez asistence",
        }
    return goals


def people(g):
    if "scorer" in g:
        return g["scorer"], g["assists"]
    scorer, _, rest = g["text"].partition(" (asistence: ")  # starší uložený stav
    return scorer, rest.removesuffix(")")


def send(label, match, g, lines):
    away, home = match.split(" @ ")
    head = f'{label} NHL {away} {g.get("score", "-")} {home}'
    phone(head, f'{g.get("clock", g["when"])} {g.get("team", "")}\n' + "\n".join(lines))


def compare(match, saved, new):
    old, missing = saved["goals"], saved["missing"]
    result, used = dict(new), set()
    for eid, g in old.items():
        nid = eid if eid in new else next((k for k in new if k not in old and k not in used and new[k]["when"] == g["when"]), None)
        if nid:
            used.add(nid)
            missing.pop(eid, None)
            (scorer, assists), (new_scorer, new_assists) = people(g), people(new[nid])
            lines = []
            if scorer != new_scorer:
                lines.append(f"Střelec: {scorer} → {new_scorer}")
            if assists != new_assists:
                lines.append(f"Asistence: {assists} → {new_assists}")
            if lines:
                send("❗❗ ZMĚNA", match, new[nid], lines)
        else:
            missing[eid] = missing.get(eid, 0) + 1
            if missing[eid] < 3:  # může to být jen výpadek dat
                result[eid] = g
            else:
                scorer, assists = people(g)
                send("❗❗ GÓL ZRUŠEN", match, g, [f"Střelec: {scorer}", f"Asistence: {assists}"])
                missing.pop(eid)
    for eid, g in new.items():
        if eid not in old and eid not in used:
            send("🚨 GÓL", match, g, [f'Střelec: {g["scorer"]}', f'Asistence: {g["assists"]}'])
    return {"goals": result, "missing": missing}


def check():
    try:
        with open(STATE, encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        state = {}
    # hrací den se počítá podle New Yorku; bereme dnešek i včerejšek
    today = datetime.now(ZoneInfo("America/New_York")).date()
    current, live, active = {}, set(), False
    for day in (today - timedelta(days=1), today):
        for g in get(f"/score/{day}").get("games", []):
            st = g.get("gameState")
            if st in {"LIVE", "CRIT", "PRE"}:
                active = True
            elif st == "FUT" and g.get("startTimeUTC"):
                start = datetime.fromisoformat(g["startTimeUTC"].replace("Z", "+00:00"))
                if -3600 < (start - datetime.now(start.tzinfo)).total_seconds() < 900:
                    active = True
            if st in {"LIVE", "CRIT"}:
                live.add(str(g["id"]))
            if st in {"LIVE", "CRIT", "FINAL", "OFF"}:
                current[str(g["id"])] = f'{g["awayTeam"]["abbrev"]} @ {g["homeTeam"]["abbrev"]}'
    new_state, failed = {}, 0
    for gid, match in current.items():
        saved = state.get(gid)
        try:
            goals = read_goals(get(f"/gamecenter/{gid}/play-by-play"))
            if not saved and gid in live and state:
                saved = {"goals": {}, "missing": {}}
            new_state[gid] = compare(match, saved, goals) if saved else {"goals": goals, "missing": {}}
        except Exception as e:
            print(match, e)
            failed += 1
            if saved:
                new_state[gid] = saved
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(new_state, f, ensure_ascii=False, sort_keys=True)
    print(f"Sleduji zápasů: {len(current)}, chyb: {failed}")
    return active


def main():
    end = time.time() + 340 * 60
    last_active = 0
    while time.time() < end:
        if 9 <= datetime.now(ZoneInfo("Europe/Prague")).hour < 15:  # přes den nehlídat
            check()
            break
        try:
            if check():
                last_active = time.time()
        except Exception as e:
            print("Chyba:", e)
        # ruční spuštění běží celou dobu, plánované skončí, když se nehraje
        manual = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        if not manual and time.time() - last_active > 30 * 60:
            break
        time.sleep(60)


if __name__ == "__main__":
    main()
