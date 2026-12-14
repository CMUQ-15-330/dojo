#!/usr/bin/env python3

import argparse
import collections
import datetime
import gzip
import json
import pathlib


def load_cast(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as f:
        header = json.loads(f.readline())
        events = []
        try:
            for line in f:
                events.append(json.loads(line))
        except (json.JSONDecodeError, EOFError):
            pass
    return header, events


def summarize_user(user_dir, big_input, burst_gap):
    sessions = sorted([*user_dir.glob("*.cast"), *user_dir.glob("*.cast.gz")])
    stats = collections.Counter()
    user_agents = collections.Counter()
    client_ips = collections.Counter()
    largest_inputs = []
    first_start = last_end = None

    for path in sessions:
        header, events = load_cast(path)
        env = header.get("env", {})
        user_agents[env.get("USER_AGENT", "")] += 1
        client_ips[env.get("CLIENT_IP", "")] += 1
        start = header.get("timestamp", 0)
        duration = events[-1][0] if events else 0
        first_start = start if first_start is None else min(first_start, start)
        last_end = max(last_end or 0, start + duration)
        stats["sessions"] += 1
        stats["seconds"] += duration

        # Pastes and injected text can arrive one character per frame, faster than any human types
        bursts = []
        last_input = None
        for timestamp, kind, data in events:
            if kind != "i":
                continue
            stats["input_events"] += 1
            stats["input_chars"] += len(data)
            if bursts and timestamp - last_input < burst_gap:
                stats["fast_input_chars"] += len(data)
                bursts[-1][1].append(data)
            else:
                bursts.append((timestamp, [data]))
            last_input = timestamp

        for timestamp, parts in bursts:
            data = "".join(parts)
            if len(data) >= big_input:
                stats["big_inputs"] += 1
                largest_inputs.append((len(data), path.name, timestamp, data))

    largest_inputs.sort(reverse=True)
    return {
        "sessions": stats["sessions"],
        "active_minutes": round(stats["seconds"] / 60, 1),
        "first_session": datetime.datetime.fromtimestamp(first_start, datetime.timezone.utc).isoformat() if first_start else None,
        "last_activity": datetime.datetime.fromtimestamp(last_end, datetime.timezone.utc).isoformat() if last_end else None,
        "input_chars": stats["input_chars"],
        "input_events": stats["input_events"],
        "chars_per_input_event": round(stats["input_chars"] / stats["input_events"], 2) if stats["input_events"] else 0,
        "fast_input_share": round(stats["fast_input_chars"] / stats["input_chars"], 3) if stats["input_chars"] else 0,
        "big_inputs": stats["big_inputs"],
        "largest_inputs": [
            {"chars": n, "session": name, "t": t, "preview": data[:120]}
            for n, name, t, data in largest_inputs[:5]
        ],
        "user_agents": dict(user_agents),
        "client_ips": dict(client_ips),
    }


def main():
    parser = argparse.ArgumentParser(description="Summarize termlog session recordings per user.")
    parser.add_argument("log_dir", nargs="?", default="/data/termlogs")
    parser.add_argument("--user", help="Only summarize this user id")
    parser.add_argument("--big-input", type=int, default=200,
                        help="Input bursts at least this long count as pastes/injected text")
    parser.add_argument("--burst-gap", type=float, default=0.01,
                        help="Input frames less than this many seconds apart are joined into one burst")
    parser.add_argument("--json", action="store_true", help="Print JSON instead of a table")
    args = parser.parse_args()

    log_dir = pathlib.Path(args.log_dir)
    user_dirs = [log_dir / f"user_{args.user}"] if args.user else sorted(log_dir.glob("user_*"))
    report = {d.name: summarize_user(d, args.big_input, args.burst_gap) for d in user_dirs if d.is_dir()}

    if args.json:
        print(json.dumps(report, indent=2))
        return

    print(f"{'user':<12}{'sessions':>9}{'minutes':>9}{'chars':>9}{'chars/ev':>10}{'fast%':>7}{'pastes':>8}  user agents")
    for user, s in report.items():
        agents = "; ".join(ua[:60] for ua in s["user_agents"])
        print(f"{user:<12}{s['sessions']:>9}{s['active_minutes']:>9}{s['input_chars']:>9}"
              f"{s['chars_per_input_event']:>10}{s['fast_input_share']:>7.0%}{s['big_inputs']:>8}  {agents}")
        for big in s["largest_inputs"]:
            preview = big["preview"].replace("\n", "\\n").replace("\r", "\\r")
            print(f"    {big['chars']:>6} chars @ {big['t']:.1f}s in {big['session']}: {preview}")


if __name__ == "__main__":
    main()
