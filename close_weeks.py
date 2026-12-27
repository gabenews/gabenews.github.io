"""Close complete Moscow weeks from the same Telegram export used by the site."""
import base64
import hashlib
import json
import os
from datetime import date, datetime, timedelta

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import stats as s
import sync_data

ARCHIVE = s.HERE / "data" / "weekly"
FIRST = date(2026, 11, 30)
RECOVERED = date(2026, 12, 7)
CLOUD_ONLY = date(2026, 12, 28)
WEEK = timedelta(days=7)


def cipher(salt):
    key = hashlib.pbkdf2_hmac("sha256", sync_data.key(), salt, sync_data.ROUNDS, 32)
    return AESGCM(key)


def decrypt(raw, name):
    return cipher(raw[:16]).decrypt(raw[16:28], raw[28:], name.encode())


def save_snapshot(path, raw):
    salt, nonce = os.urandom(16), os.urandom(12)
    blob = salt + nonce + cipher(salt).encrypt(nonce, raw, path.name.encode())
    if decrypt(blob, path.name) != raw:
        raise ValueError("Weekly archive verification failed")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as target:
        target.write(blob)


def make_week(start, posts, report, exported):
    end = start + WEEK
    original = {}
    if start == RECOVERED:
        # 95 records from the local report, plus the 14 verified Dec 10 posts.
        source = s.HERE / "data" / "2026-12-07.partial"
        original = json.loads(decrypt(base64.b64decode(source.read_bytes()), source.name))
    items, counted, totals = [], [], {}
    skipped = {"реклама": 0, "дайджесты": 0, "исключённые авторы": 0}
    reasons = {"ad": "реклама", "digest": "дайджесты", "excluded": "исключённые авторы"}
    seen = set()
    for p in posts:
        timestamp = datetime.fromisoformat(p["date"])
        day = s.accounting_time(timestamp, p["authors"]).date()
        if not start <= day < end:
            continue
        pid = str(p["id"])
        if pid in seen:
            raise ValueError(f"Duplicate post in {start}")
        seen.add(pid)
        author, fw = original.get(pid, (None, p["fw"]))
        authors = s.split_authors(author) if author else p["authors"]
        signature = " + ".join(authors)
        items.append({"date": timestamp, "author": signature})
        if p["kind"] != "post":
            skipped[reasons[p["kind"]]] += 1
            continue
        for editor in authors:
            if s.norm(editor) in s.EXCLUDED_NORM or (editor == "839" and day < date(2026, 12, 1)):
                continue
            row = totals.setdefault(editor, [0, 0])
            row[0] += 1
            row[1] += fw
        counted.append(dict(p, date=timestamp, author=signature, fw=fw))
    if not counted or original.keys() - {str(p["id"]) for p in counted}:
        raise ValueError(f"Incomplete weekly export for {start}")
    period = f"{start:%d.%m} – {end - timedelta(days=1):%d.%m.%Y}"
    s.save_json(report, period, s.build_rows(totals), skipped, counted, s.count_shifts(items))
    data = json.loads(report.read_text(encoding="utf-8"))
    data["captured"] = exported
    data["source"] = {FIRST: "reconstructed", RECOVERED: "corrected"}.get(start, "automatic")
    report.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print(f"Closed {start}: {len(counted)} posts, {len(original)} restored counters")


def main():
    raw = json.loads((s.HERE / "site" / "posts.json").read_text(encoding="utf-8"))
    exported = datetime.fromisoformat(raw["exported"]).astimezone(s.MSK)
    s.REPORTS.mkdir(exist_ok=True)
    start = FIRST
    while start + WEEK <= (exported - timedelta(minutes=1)).date():
        last = start + timedelta(days=6)
        report = s.REPORTS / f"{start}_{last}.json"
        archive = ARCHIVE / f"{start}.enc"
        if archive.exists():
            report.write_bytes(decrypt(archive.read_bytes(), archive.name))
            print(f"Loaded frozen week {start}")
        # A legacy PC upload must never preempt a new cloud snapshot.
        elif start >= CLOUD_ONLY or not report.exists():
            make_week(start, raw["posts"], report, raw["exported"])
            save_snapshot(archive, report.read_bytes())
        start += WEEK


if __name__ == "__main__":
    main()
