#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抖音影视榜 · 剧集实时榜热度抓取（和主题播放量一起监控）。

数据来源（抖音 App 内「抖音影视榜 → 剧集」同一套接口，免签名、免登录）：
    GET https://api.amemv.com/web/api/ent/billboard/info/
        chart_key=entertainment_teleplay_v2
        billboard_type=2   # 2=实时榜（小时级） 1=日榜 0=周榜
        version=0          # 0=当前版本；也可填历史版本号
        count=50           # 实测返回全部在榜剧集（约 39 条）

接口里每个条目的 `score` 就是 App 榜单上显示的「热度」原始值（整数）：
    6.5亿    -> 645526203
    2430.4万 -> 24304027
`item_info.nickname` 是剧名，`item_info.rank` 是名次，`active_time` 是榜单版本时间。
实时榜每小时一个版本（每版统计上一小时），历史版本接口：
    GET https://api.amemv.com/web/api/ent/billboard/version/
        chart_key=entertainment_teleplay_v2&billboard_type=2&count=1000
可回查约 1000 个小时版本；`--backfill-since` 可把指定时间后的历史版本补进本地。

产物：douyin_rank.json.gz，按主题 ch_id 存快照：
    [版本时间(active_time), 热度, 名次, 来源标记(1=云端/0=本机), 版本时间(active_time)]
版本时间与具体版本一一对应，不随抓取时刻漂移；同一版本只保留一条。
与 history.json.gz 一样只保留最近 15 天；全量归档与合并由 tools/ 脚本处理。
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

import common
import monitor

BASE = monitor.BASE
TOPICS_FILE = monitor.TOPICS_FILE
RANK_FILE = os.path.join(BASE, "douyin_rank.json.gz")

BILLBOARD_API = "https://api.amemv.com/web/api/ent/billboard/info/"
VERSION_API = "https://api.amemv.com/web/api/ent/billboard/version/"
CHART_TELEPLAY = "entertainment_teleplay_v2"
BILLBOARD_REALTIME = 2
COUNT = 50
KEEP_DAYS = monitor.KEEP_DAYS
CLOUD_RUN = monitor.CLOUD_RUN
CST = timezone(timedelta(hours=8))


def _norm_name(value):
    """剧名对齐用：去掉空白，避免接口与名单差一个空格就匹配不上。"""
    return re.sub(r"\s+", "", str(value or "")).strip()


def _api_json(base_url, params):
    query = urllib.parse.urlencode(params)
    raw = monitor._get(base_url + "?" + query, monitor.COOKIE or None,
                       timeout=20, tries=2,
                       extra={"Accept": "application/json"})
    data = json.loads(raw)
    code = data.get("status_code")
    if code not in (0, None):
        raise RuntimeError("影视榜接口返回 status_code=%s" % code)
    return data


def fetch_billboard(chart_key=CHART_TELEPLAY, billboard_type=BILLBOARD_REALTIME,
                    count=COUNT, version=0):
    """拉一次影视榜；返回 {active_time, items:[{name, score, rank}]}。失败抛异常。"""
    data = _api_json(BILLBOARD_API, {
        "chart_key": chart_key,
        "count": str(count),
        "version": str(version),
        "billboard_type": billboard_type,
    })
    active_time = int(data.get("active_time") or 0)
    items = []
    for pos, entry in enumerate(data.get("data") or [], 1):
        info = entry.get("item_info") or {}
        name = str(info.get("nickname") or info.get("name") or "").strip()
        score = entry.get("score")
        if isinstance(score, str):
            score = score.strip()
            score = float(score) if score else None
        if not name or score is None:
            continue
        rank = info.get("rank")
        try:
            rank = int(rank)
        except (TypeError, ValueError):
            rank = pos
        items.append({"name": name, "score": int(round(float(score))), "rank": rank})
    return {"active_time": active_time, "items": items}


def fetch_versions(chart_key=CHART_TELEPLAY, billboard_type=BILLBOARD_REALTIME,
                   count=1000):
    """拉历史版本列表，按 active_time 升序返回。"""
    data = _api_json(VERSION_API, {
        "chart_key": chart_key,
        "billboard_type": billboard_type,
        "count": str(count),
    })
    rows = data.get("data") or []
    return sorted(rows, key=lambda x: int(x.get("active_time") or 0))


def normalize_history(history):
    """把旧格式（抓取时刻为第 1 列）统一到版本时间，并按版本时间去重排序。"""
    for ch in list(history):
        merged = {}
        for s in history.get(ch) or []:
            if not isinstance(s, (list, tuple)) or len(s) < 2 or s[1] is None:
                continue
            active = int(s[4]) if len(s) > 4 and s[4] else int(s[0])
            merged[active] = [
                active, int(s[1]),
                int(s[2]) if len(s) > 2 and s[2] is not None else None,
                s[3] if len(s) > 3 and s[3] is not None else 1,
                active,
            ]
        if merged:
            history[ch] = [merged[t] for t in sorted(merged)]
        else:
            history.pop(ch, None)
    return history


def _topic_names(topics):
    """ch_id -> 规范剧名；用于把榜单条目对应回监控主题。"""
    out = {}
    for t in topics or []:
        ch = str(t.get("ch_id") or "").strip()
        name = _norm_name(t.get("name"))
        if ch and name:
            out[ch] = name
    return out


def apply_board(history, topics, board, now=None, cloud=CLOUD_RUN):
    """把一次榜单结果并入 history（按版本时间去重）；返回命中的 ch_id 列表。"""
    if now is None:
        now = time.time()
    names = _topic_names(topics)
    by_name = {}
    for item in board.get("items") or []:
        by_name.setdefault(_norm_name(item.get("name")), item)
    active_time = int(board.get("active_time") or 0)
    if active_time <= 0:
        active_time = int(now)
    mark = 1 if cloud else 0
    matched = []
    for ch, name in names.items():
        item = by_name.get(name)
        if not item:
            continue
        snaps = normalize_history({ch: history.get(ch) or []}).get(ch, [])
        if snaps and snaps[-1][0] == active_time:
            # 同一版本（如云端同小时重试）：保留已有那条，不重复写
            history[ch] = snaps
            matched.append(ch)
            continue
        snaps.append([active_time, item["score"], item["rank"], mark, active_time])
        snaps.sort(key=lambda x: x[0])
        history[ch] = snaps
        matched.append(ch)
    return matched


def prune(history, topics, now, keep_days=KEEP_DAYS):
    """与 monitor.prune_history 一样：只裁当前名单里的键，名单为空时不裁保护历史。"""
    live = {str(t.get("ch_id")).strip() for t in topics or [] if t.get("ch_id")}
    if not live:
        return history
    cutoff = now - keep_days * monitor.DAY
    for ch in list(history):
        if ch not in live:
            history.pop(ch)
            continue
        snaps = [s for s in (history[ch] or [])
                 if isinstance(s, (list, tuple)) and s and s[0] >= cutoff]
        if snaps:
            history[ch] = snaps
        else:
            history.pop(ch)
    return history


def load_rank_history():
    return common.load_history(RANK_FILE)


def save_rank_history(history):
    common.save_history(RANK_FILE, history)


def _print_summary(history, topics, matched, title):
    by_ch = {str(t.get("ch_id")): t.get("name") for t in topics}
    print("%s：命中监控主题 %d 条" % (title, len(matched)))
    for ch in matched[:60]:
        snaps = history.get(ch) or []
        if snaps:
            s = snaps[-1]
            print("  %-12s %12d  TOP%-2s  active=%s"
                  % (by_ch.get(ch) or ch, s[1], s[2],
                     time.strftime("%m-%d %H:%M", time.localtime(s[0]))))


def update(now=None):
    """抓取一轮实时榜并落盘；返回进程退出码（0 成功，1 接口失败）。"""
    now = int(now if now is not None else time.time())
    topics = common.load_json(TOPICS_FILE, []) or []
    history = load_rank_history()
    normalize_history(history)
    try:
        board = fetch_billboard()
    except Exception as e:                            # noqa: BLE001
        print("!! 抖音影视榜抓取失败：%s" % str(e)[:200])
        return 1
    matched = apply_board(history, topics, board, now=now)
    prune(history, topics, now)
    save_rank_history(history)
    print("抖音影视榜实时榜 %s：返回 %d 条，active=%s"
          % (time.strftime("%Y-%m-%d %H:%M", time.localtime(now)),
             len(board.get("items") or []),
             time.strftime("%m-%d %H:%M",
                           time.localtime(int(board.get("active_time") or 0)))))
    _print_summary(history, topics, matched, "本轮实时榜")
    if not matched:
        print("  （本轮没有匹配到监控名单中的剧集；保留已有历史，仅更新榜单接口）")
    return 0


def parse_since(text):
    """解析北京时间起点：YYYY-MM-DD[ HH:MM] 或 MM-DD[ HH:MM]。"""
    text = str(text or "").strip()
    now = datetime.now(CST)
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d", "%m-%d %H:%M", "%m-%d"):
        try:
            dt = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if fmt.startswith("%m"):
            dt = dt.replace(year=now.year)
        return int(dt.replace(tzinfo=CST).timestamp())
    raise ValueError("无法解析补历史起点：%r（示例：2026-12-28 00:00）" % text)


def backfill(since_text, max_versions=300):
    """把 since_text（北京时间）之后的实时榜历史版本按版本时间补进本地。"""
    since_ts = parse_since(since_text)
    topics = common.load_json(TOPICS_FILE, []) or []
    history = load_rank_history()
    normalize_history(history)
    versions = fetch_versions()
    chosen = [v for v in versions
              if int(v.get("active_time") or 0) >= since_ts][:max_versions]
    if not chosen:
        print("影视榜历史：%s 之后没有可用版本" % since_text)
        return 1
    print("影视榜历史补录：%s 起共 %d 个版本（%s ~ %s）"
          % (since_text, len(chosen),
             time.strftime("%m-%d %H:%M",
                           time.localtime(int(chosen[0]["active_time"]))),
             time.strftime("%m-%d %H:%M",
                           time.localtime(int(chosen[-1]["active_time"])))))
    last_matched = []
    for idx, v in enumerate(chosen, 1):
        ver = v.get("version")
        try:
            board = fetch_billboard(version=ver)
            board["active_time"] = int(board.get("active_time") or v.get("active_time") or 0)
            if int(v.get("active_time") or 0):
                board["active_time"] = int(v["active_time"])
            last_matched = apply_board(history, topics, board,
                                       now=board["active_time"])
        except Exception as e:                        # noqa: BLE001
            print("  !! 版本 %s 抓取失败：%s" % (ver, str(e)[:120]))
            continue
        if idx % 12 == 0:
            print("  已补 %d/%d" % (idx, len(chosen)))
            sys.stdout.flush()
        time.sleep(0.15)
    prune(history, topics, int(time.time()))
    save_rank_history(history)
    _print_summary(history, topics, last_matched, "补录完成")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill-since", default=None,
                    help="补历史起点（北京时间，如 2026-12-28 00:00）")
    args = ap.parse_args()
    if args.backfill_since:
        sys.exit(backfill(args.backfill_since))
    sys.exit(update())
