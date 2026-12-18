#!/usr/bin/env python3
"""
tingy_notify.py: send a short status ping from the Mac to the watch, through ntfy.sh.

Two ways to call it:
  1. As a Claude Code hook (in ~/.claude/settings.json): no arguments. Claude Code
     pipes JSON to stdin with "hook_event_name", "cwd" and, for Notification,
     "notification_type" and "message". We send only "<folder>: done" or
     "<folder>: needs you", never the message text, because ntfy can read
     everything that passes through it.
  2. From the shell:  tingy_notify.py "training done"

The topic (the secret) is in ~/.tingy_topic. It is never printed.
It ALWAYS exits 0 and gives up after 5 s, so it can never hold up Claude Code.
Standard library only, so it runs with the Mac's system python3.

Test:  echo '{"hook_event_name":"Stop","cwd":"'$PWD'"}' | python3 tingy_notify.py
"""
import json, os, sys, urllib.request

TOPIC_FILE = os.path.expanduser("~/.tingy_topic")


def text_for_hook(data):
    folder = os.path.basename((data.get("cwd") or "").rstrip("/")) or "claude"
    event = data.get("hook_event_name")
    if event == "Stop":
        return f"{folder}: done"
    if event == "Notification":
        return f"{folder}: needs you"
    return None


def send(text, title):
    with open(TOPIC_FILE) as f:
        topic = f.read().strip()
    req = urllib.request.Request(
        f"https://ntfy.sh/{topic}",
        data=text[:120].encode("utf-8"),
        headers={"Title": title},
        method="POST")
    urllib.request.urlopen(req, timeout=5).close()


def main():
    try:
        if len(sys.argv) > 1:
            text, title = " ".join(sys.argv[1:]), "Mac"
        else:
            text, title = text_for_hook(json.load(sys.stdin)), "Claude"
        if text:
            send(text, title)
    except Exception as e:
        # One short line to stderr, without the URL (it contains the topic).
        print(f"tingy: not sent ({type(e).__name__})", file=sys.stderr)


if __name__ == "__main__":
    main()
    sys.exit(0)
