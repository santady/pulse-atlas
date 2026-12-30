#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抖音影视榜 · 剧集实时榜热度抓取（和主题播放量一起监控）。

数据来源（抖音 App 内「抖音影视榜 → 剧集」同一套接口，免签名、免登录）：
    GET https://api.amemv.com/web/api/ent/billboard/info/
        chart_key=entertainment_teleplay_v2
        billboard_type=2   # 2=实时榜（小时级） 1=日榜 0=周榜
        version=0          # 当前榜
        count=50           # 实测返回全部在榜剧集（约 39 条）

接口里每个条目的 `score` 就是 App 榜单上显示的「热度」原始值（整数）：
    6.5亿    -> 645526203
    2430.4万 -> 24304027
`item_info.nickname` 是剧名，`item_info.rank` 是名次，`active_time` 是榜单数据时间。

产物：douyin_rank.json.gz，按主题 ch_id 存快照：
    [抓取时间, 热度, 名次, 来源标记(1=云端/0=本机), 榜单数据时间]
与 history.json.gz 一样只保留最近 15 天；全量归档与合并由 tools/ 脚本处理。
"""
import json
import os
import re
import sys
import time
import urllib.parse

import common
import monitor

BASE = monitor.BASE
TOPICS_FILE = monitor.TOPICS_FILE
RANK_FILE = os.path.join(BASE, "douyin_rank.json.gz")

BILLBOARD_API = "https://api.amemv.com/web/api/ent/billboard/info/"
CHART_TELEPLAY = "entertainment_teleplay_v2"
BILLBOARD_REALTIME = 2
COUNT = 50
KEEP_DAYS = monitor.KEEP_DAYS
MIN_GAP = monitor.MIN_GAP
CLOUD_RUN = monitor.CLOUD_RUN


def _norm_name(value):
    """剧名对齐用：去掉空白，避免接口与名单差一个空格就匹配不上。"""
    return re.sub(r"\s+", "", str(value or "")).strip()


def fetch_billboard(chart_key=CHART_TELEPLAY, billboard_type=BILLBOARD_REALTIME,
                    count=COUNT):
    """拉一次影视榜；返回 {active_time, items:[{name, score, rank}]}。失败抛异常。"""
    query = urllib.parse.urlencode({
        "chart_key": chart_key,
        "count": str(count),
        "version": 0,
        "billboard_type": billboard_type,
    })
    raw = monitor._get(BILLBOARD_API + "?" + query, monitor.COOKIE or None,
                       timeout=20, tries=2,
                       extra={"Accept": "application/json"})
    data = json.loads(raw)
    code = data.get("status_code")
    if code not in (0, None):
        raise RuntimeError("影视榜接口返回 status_code=%s" % code)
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


def _append_snapshot(snaps, now, score, rank, active_time, cloud=CLOUD_RUN):
    """沿用主题快照的整点落库规则，再补上第 5 列「榜单数据时间」。

    同一整点的云端重试保留第一条，不覆盖正点；本机手动采集沿用覆盖上一条的规则。
    """
    mark = 1 if cloud else 0
    last = snaps[-1] if snaps else None
    same_src = (last is not None and len(last) > 3 and last[3] is not None
                and bool(last[3]) == bool(mark))
    if last is not None and now - last[0] < MIN_GAP and same_src:
        if cloud and now // 3600 == last[0] // 3600:
            return snaps                          # 同整点云端重试：保留正点第一条
        snaps[-1] = [now, score, rank, mark, active_time]
    else:
        snaps.append([now, score, rank, mark, active_time])
    return snaps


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
    """把一次榜单结果并入 history（纯函数，方便离线自检）。返回命中的 ch_id 列表。"""
    now = int(now if now is not None else time.time())
    names = _topic_names(topics)
    by_name = {}
    for item in board.get("items") or []:
        by_name.setdefault(_norm_name(item.get("name")), item)
    matched = []
    active_time = int(board.get("active_time") or 0)
    for ch, name in names.items():
        item = by_name.get(name)
        if not item:
            continue
        snaps = history.setdefault(ch, [])
        _append_snapshot(snaps, now, item["score"], item["rank"], active_time,
                         cloud=cloud)
        if not snaps:
            history.pop(ch, None)
        else:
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


def update(now=None):
    """抓取一轮实时榜并落盘；返回进程退出码（0 成功，1 接口失败）。"""
    now = int(now if now is not None else time.time())
    topics = common.load_json(TOPICS_FILE, []) or []
    history = load_rank_history()
    try:
        board = fetch_billboard()
    except Exception as e:                            # noqa: BLE001
        print("!! 抖音影视榜抓取失败：%s" % str(e)[:200])
        return 1
    matched = apply_board(history, topics, board, now=now)
    prune(history, topics, now)
    save_rank_history(history)
    by_ch = {str(t.get("ch_id")): t.get("name") for t in topics}
    print("抖音影视榜实时榜 %s：返回 %d 条，命中监控主题 %d 条"
          % (time.strftime("%Y-%m-%d %H:%M", time.localtime(now)),
             len(board.get("items") or []), len(matched)))
    for ch in matched[:60]:
        snaps = history.get(ch) or []
        if snaps:
            s = snaps[-1]
            print("  %-12s %12d  TOP%-2s  active=%s"
                  % (by_ch.get(ch) or ch, s[1], s[2],
                     time.strftime("%m-%d %H:%M",
                                   time.localtime(s[4] if len(s) > 4 else 0))))
    if not matched:
        print("  （本轮没有匹配到监控名单中的剧集；保留已有历史，仅更新榜单接口）")
    return 0


if __name__ == "__main__":
    sys.exit(update())
