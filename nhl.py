"""Hlídá přepsané a zmizelé góly v NHL. Spouští ho GitHub Actions."""
import json, os, time, urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

API = "https://api-web.nhle.com/v1"
STATE = "stav.json"


def get(path):
    req = urllib.request.Request(API + path, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def phone(title, message):
    url = f'https://api.telegram.org/bot{os.environ["TG_TOKEN"]}/sendMessage'
    body = json.dumps({"chat_id": os.environ["TG_CHAT"], "text": f"{title}\n{message}"}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=20)


def read_goals(data):
    names = {p["playerId"]: f'{p["firstName"]["default"]} {p["lastName"]["default"]}' for p in data.get("rosterSpots", [])}
    name = lambda i: names.get(i, f"hráč {i}")
    goals = {}
    for p in data.get("plays", []):
        per = p.get("periodDescriptor", {})
        if p.get("typeDescKey") != "goal" or per.get("periodType") == "SO":
            continue
        d = p.get("details", {})
        assists = [name(d[k]) for k in ("assist1PlayerId", "assist2PlayerId") if d.get(k)]
        goals[str(p["eventId"])] = {
            "when": f'{per.get("number")}. třetina {p.get("timeInPeriod")}',
            "text": f'{name(d.get("scoringPlayerId"))} (asistence: {", ".join(assists) or "bez asistence"})',
        }
    return goals


def compare(match, saved, new):
    old, missing = saved["goals"], saved["missing"]
    result, used = dict(new), set()
    for eid, g in old.items():
        nid = eid if eid in new else next((k for k in new if k not in old and k not in used and new[k]["when"] == g["when"]), None)
        if nid:
            used.add(nid)
            missing.pop(eid, None)
            if new[nid]["text"] != g["text"]:
                phone(f"Změna u gólu: {match}", f'{g["when"]}\nBylo: {g["text"]}\nNově: {new[nid]["text"]}')
        else:
            missing[eid] = missing.get(eid, 0) + 1
            if missing[eid] < 3:  # může to být jen výpadek dat
                result[eid] = g
            else:
                phone(f"Gól zmizel: {match}", f'{g["when"]}: {g["text"]}')
                missing.pop(eid)
    for eid, g in new.items():
        if eid not in old and eid not in used:
            phone(f"GÓL: {match}", f'{g["when"]}: {g["text"]}')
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
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        phone("NHL hlídač", "Test: hlídač běží.")
    end = time.time() + 340 * 60
    last_active = 0
    while time.time() < end:
        try:
            if check():
                last_active = time.time()
        except Exception as e:
            print("Chyba:", e)
        if time.time() - last_active > 30 * 60:  # nehraje se: skončit
            break
        time.sleep(60)


if __name__ == "__main__":
    main()
