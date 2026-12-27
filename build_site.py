# -*- coding: utf-8 -*-
"""Собирает сайт статистики: site/index.html (данные внутри зашифрованы паролем).

Запуск:  python build_site.py            — собрать из site/posts.json и reports/*.json
         python build_site.py --export   — сначала выгрузить свежие посты из Telegram (export_posts.py)
Пароль берётся из файла site_password.txt рядом со скриптом."""
import base64
import hashlib
import json
import os
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import schedule
import stats as s
from rich_table import DISPLAY_NAMES

HERE = Path(__file__).resolve().parent
SITE = HERE / "site"
TEMPLATE = HERE / "site_template.html"
PASSWORD_FILE = HERE / "site_password.txt"
PBKDF2_ROUNDS = 250_000

# Порядок = цвет на графиках (проверенная палитра): синий, оранжевый, бирюзовый, янтарный
SITE_EDITORS = ["nire'loo", "Who is it?", "n1xkoo", "unreliable", "839"]
SLUGS = {"nire'loo": "nireloo", "Who is it?": "kirill", "n1xkoo": "n1xkoo", "unreliable": "kalash", "839": "839"}
ROLES = {e: "Редактор" for e in SITE_EDITORS}

# «О ком писали»: название -> регулярное выражение (без учёта регистра)
TOPICS = {
    "BetBoom": r"bet\s?boom|\bbb team\b",
    "Team Spirit": r"\bspirit\b|спирит",
    "PARIVISION": r"parivision",
    "1w Team": r"\b1w\b|1win",
    "Tundra": r"tundra",
    "Falcons": r"falcons",
    "Team Liquid": r"\bliquid\b",
    "Aurora": r"aurora",
    "Gaimin Gladiators": r"gaimin",
    "OG": r"\bog\b",
    "Valve": r"valve|вэлв|вальв",
    "Патч": r"патч|patch|обновлени",
    "Collapse": r"collapse|коллапс",
    "Yatoro": r"yatoro|ятор",
    "Satanic": r"satanic|сатаник",
    "Larl": r"\blarl\b|ларл",
    "Malr1ne": r"malr1ne|малрин",
    "RAMZES": r"ramzes|рамзес",
    "Nix": r"\bnix\b|никс",
    "Stariy_Bog": r"stariy_?bog|старый бог|старого бога|старому богу",
    "zxcursed": r"zxcursed|курсед",
    "Папич": r"папич",
    "Головач": r"головач",
    "Dendi": r"dendi|дэнди|денди",
    "TORONTOTOKYO": r"torontotokyo|торонто",
    "Meepo": r"meepo|мипо|мипар",
    "Читеры": r"читер|чит\b|софт",
}
TOPIC_RE = {k: re.compile(v, re.I) for k, v in TOPICS.items()}


def avatar(name):
    doc_id = s.EDITOR_EMOJI.get(name, (None,))[0]
    path = HERE / "emoji" / f"{doc_id}.webp"
    if not doc_id or not path.exists():
        return ""
    return "data:image/webp;base64," + base64.b64encode(path.read_bytes()).decode()


def shifts_of(posts):
    """Смены как в отчётах бота (stats.shift_list): по расписанию из таблицы. posts — все посты канала."""
    items = [(datetime.fromisoformat(p["date"]), p["authors"]) for p in posts]
    return [{"e": x["e"], "start": x["start"].isoformat(timespec="minutes"), "n": x["n"]}
            for x in s.shift_list(items) if x["e"] in SITE_EDITORS and (x["e"] != "839" or x["start"].date().isoformat() >= "2026-12-01")]


def remove_kirill_digests(data, digest_ids):
    """Исключить исправленные дайджесты, используя репосты из закрытого отчёта."""
    removed = [p for p in data["posts"] if p["link"].rstrip("/").rsplit("/", 1)[-1] in digest_ids]
    if not removed:
        return
    for row in data["table"]:
        owned = [p for p in removed if row["editor"] in s.split_authors(p["editor"])]
        if owned:
            row["posts"] -= len(owned)
            row["reposts"] -= sum(p["reposts"] for p in owned)
            row["coef"] = round(row["reposts"] / row["posts"], 2) if row["posts"] else 0
    data["posts"] = [p for p in data["posts"] if p not in removed]
    posts = data["posts"]
    data["week_coef"] = round(sum(p["reposts"] for p in posts) / len(posts), 2) if posts else 0
    print(f"Дайджесты Кирилла исключены из закрытого отчёта: {len(removed)}")


def merge_report_aliases(rows):
    """Combine legacy signatures before filtering the weekly ranking."""
    totals = {}
    for row in rows:
        key = s.CANON.get(s.norm(row["editor"]), row["editor"])
        if not row["posts"]:
            continue
        if key not in totals:
            totals[key] = dict(row, editor=key)
            continue
        total = totals[key]
        total["posts"] += row["posts"]
        total["reposts"] += row["reposts"]
        total["coef"] = round(total["reposts"] / total["posts"], 2)
    return list(totals.values())


def weekly_reports(all_posts):
    digest_ids = {str(p["id"]) for p in all_posts
                  if p["kind"] == "digest" and "Who is it?" in p["authors"]
                  and p["date"][:10] in {"2026-12-02", "2026-12-05"}}
    weeks = []
    d = s.FIRST_WEEK
    today = datetime.now(s.MSK).date()
    while d <= today:
        last = d + timedelta(days=6)
        f = s.REPORTS / f"{d:%Y-%m-%d}_{last:%Y-%m-%d}.json"
        w = {"start": d.isoformat(), "end": last.isoformat(), "official": None}
        if f.exists() and last < today:
            data = json.loads(f.read_text(encoding="utf-8"))
            if d.isoformat() == "2026-11-30":
                remove_kirill_digests(data, digest_ids)
            # Earlier reports already include manual corrections for overlapping aliases.
            if d >= date(2026, 12, 14):
                data["table"] = merge_report_aliases(data["table"])
            posts = data["posts"]
            w["official"] = {
                "source": data.get("source", "legacy"),
                "captured": data.get("captured"),
                "editors": {t["editor"]: {"coef": t["coef"], "posts": t["posts"], "reposts": t["reposts"]}
                            for t in data["table"] if t["editor"] in SITE_EDITORS and t["posts"] and (t["editor"] != "839" or last.isoformat() >= "2026-12-01")},
                "week_coef": data.get("week_coef") or (
                    round(sum(p["reposts"] for p in posts) / len(posts), 2) if posts else 0),
                "total": {"posts": len(posts), "fw": sum(p["reposts"] for p in posts)},
            }
            if data.get("additional_posts"):
                total = w["official"]["total"]
                for field in ("posts", "fw"):
                    total[field] += data["additional_posts"][field]
                w["official"]["week_coef"] = round(total["fw"] / total["posts"], 2)
        weeks.append(w)
        d += timedelta(days=7)
    return weeks


def payload():
    raw = json.loads((SITE / "posts.json").read_text(encoding="utf-8"))
    all_posts = raw["posts"]
    for post in all_posts:
        if post["date"][:10] < "2026-12-01":
            post["editors"] = [e for e in post["editors"] if e != "839"]
            post["authors"] = [e for e in post["authors"] if e != "839"]
    editor_posts = [p for p in all_posts if any(e in SITE_EDITORS for e in p["editors"])]
    for p in editor_posts:
        p["editors"] = [e for e in p["editors"] if e in SITE_EDITORS]
    posts = []
    for p in editor_posts:
        text = p["text"]
        posts.append({
            "reportDay": s.accounting_time(datetime.fromisoformat(p["date"]), p["editors"]).date().isoformat(),
            "id": p["id"], "d": p["date"][:16], "e": p["editors"], "k": p["kind"],
            "fw": p["fw"], "v": p["views"],
            "r": sum(p["reactions"].values()), "rx": p["reactions"],
            "m": p["media"], "len": p["length"], "t": p["title"],
            "tags": [k for k, rx in TOPIC_RE.items() if rx.search(text)],
        })
    return {
        "exported": raw["exported"],
        "channel": s.CHANNEL,
        "firstDay": s.FIRST_WEEK.isoformat(),
        "editors": [{"key": e, "slug": SLUGS[e], "name": DISPLAY_NAMES.get(e, e), "signature": e, "since": "2026-12-01" if e == "839" else None,
                     "role": ROLES[e], "avatar": avatar(e)} for e in SITE_EDITORS],
        "posts": posts,
        "shifts": shifts_of(all_posts),
        "weeks": weekly_reports(all_posts),
        # прошлые месяцы не нужны — только текущий (и следующий, если его уже внесли в таблицу)
        "schedule": {"shifts": schedule.SHIFTS,
                     "months": [m for m in schedule.load(datetime.now(s.MSK).date())
                                if m["month"] >= datetime.now(s.MSK).strftime("%Y-%m")]},
        "rules": {"shiftMin": s.SHIFT_MIN_POSTS, "shiftGapH": s.SHIFT_MAX_GAP.seconds // 3600},
    }


USERS_FILE = HERE / "site_users.json"


def site_users():
    """Кто может открыть сайт: {имя: {"password": ..., "owner": bool}}.
    Секрет SITE_USERS (JSON) или site_users.json; если их нет — один общий пароль владельца, как раньше."""
    raw = os.environ.get("SITE_USERS")
    if not raw and USERS_FILE.exists():
        raw = USERS_FILE.read_text(encoding="utf-8")
    if raw:
        users = json.loads(raw)
    else:
        pw = os.environ.get("SITE_PASSWORD") or PASSWORD_FILE.read_text(encoding="utf-8").strip()
        users = {"Владелец": {"password": pw, "owner": True}}
    editor_password = os.environ.get("SITE_PASSWORD_839")
    if editor_password:
        users["839"] = {"password": editor_password, "owner": False}
    pws = [u["password"] for u in users.values()]
    assert len(pws) == len(set(pws)), "пароли пользователей должны быть разными"
    return users


def encrypt(data, users):
    """Данные шифруются одним случайным ключом, а этот ключ — отдельно паролем каждого пользователя.
    По тому, чей пароль подошёл, страница понимает, кто вошёл."""
    b64 = lambda b: base64.b64encode(b).decode()
    data_key, iv, salt = os.urandom(32), os.urandom(12), os.urandom(16)
    ct = AESGCM(data_key).encrypt(iv, json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), None)
    keys = []
    for name, u in users.items():
        kek = hashlib.pbkdf2_hmac("sha256", u["password"].encode("utf-8"), salt, PBKDF2_ROUNDS, dklen=32)
        kiv = os.urandom(12)
        entry = json.dumps({"k": b64(data_key), "u": name, "o": bool(u.get("owner"))}, ensure_ascii=False)
        keys.append({"iv": b64(kiv), "w": b64(AESGCM(kek).encrypt(kiv, entry.encode("utf-8"), None))})
    keys.sort(key=lambda k: k["w"])   # порядок не выдаёт, кто есть кто
    return {"v": 2, "salt": b64(salt), "rounds": PBKDF2_ROUNDS, "iv": b64(iv), "data": b64(ct), "keys": keys}


def notify_config():
    """Бот для уведомлений «кто зашёл»: секреты TG_NOTIFY_TOKEN / TG_NOTIFY_CHAT или config_local.json."""
    token = os.environ.get("TG_NOTIFY_TOKEN") or s.CONFIG.get("notify_token")
    chat = os.environ.get("TG_NOTIFY_CHAT") or s.CONFIG.get("notify_chat")
    return {"token": token, "chat": str(chat)} if token and chat else None


def main():
    if "--export" in sys.argv:
        import export_posts
        export_posts.main()
    users = site_users()
    data = payload()
    data["notify"] = notify_config()          # внутри шифра: без пароля его не видно
    box = encrypt(data, users)
    html = TEMPLATE.read_text(encoding="utf-8").replace("/*__VAULT__*/null", json.dumps(box))
    # логотип не секретный — он нужен уже на экране пароля, поэтому лежит вне шифра
    brand = HERE / "brand"
    for token, name, mime in (("__FACE__", "face.webp", "image/webp"), ("__MASK__", "face_mask.png", "image/png"),
                              ("__LOGO__", "logo_small.webp", "image/webp")):
        uri = f"data:{mime};base64," + base64.b64encode((brand / name).read_bytes()).decode()
        html = html.replace(token, uri)
    SITE.mkdir(exist_ok=True)
    # preview.html — тело страницы для черновика на claude.ai (там своя обёртка);
    # index.html — полноценный документ для хостинга.
    (SITE / "preview.html").write_text(html, encoding="utf-8")
    head_end = html.index("</style>") + len("</style>")
    page = ('<!doctype html>\n<html lang="ru">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n'
            + html[:head_end] + "\n</head>\n<body>\n" + html[head_end:] + "\n</body>\n</html>\n")
    (SITE / "index.html").write_text(page, encoding="utf-8")
    n = sum(1 for p in data["posts"] if p["k"] == "post")
    print(f"Сайт собран: {SITE / 'index.html'} — {n} учтённых постов, {len(data['shifts'])} смен, "
          f"{sum(1 for w in data['weeks'] if w['official'])} недель с отчётами, {len(html) // 1024} КБ, "
          f"паролей: {len(users)}, уведомления: {'да' if data['notify'] else 'нет'}")


if __name__ == "__main__":
    main()
