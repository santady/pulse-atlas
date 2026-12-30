#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""《美顺与长生》抖音播放量 / 小红书浏览量 / 小红书讨论量 / 抖音影视榜热度 · 2 小时分时增长表。

用户 2026-12-30 定稿：方案 B（共表头紧凑版）
  · 2400px 宽、纯白底，顶部大标题用 76px 宋体，右上角显示数据日期范围；
  · 四指标共用一个时段表头，分区展示：抖音播放量（万）、小红书浏览量（万）、
    小红书讨论量（次）、抖音影视榜热度（万，2 小时增量）；
  · 日期做行、12 个 2 小时时段做列，最右为当日合计；日期列水平居中；
  · 表头行上下两条横线贴紧日期/时段文字；数据字号 44px；
  · 从 12-28 开始，只展示已有数据的日期；每 2 小时更新一次（偶数北京整点）；
  · 只填已完整结束的 2 小时时段；若新时段数据还没显示，右上角时间戳显示本次
    更新图片的北京时间整点。

数据口径：
  · 抖音播放量：抖音话题页播放量（history.json.gz / archive/history_full.json.gz）；
  · 小红书浏览量：小红书话题浏览量（xhs_history.json.gz / archive/xhs_history_full.json.gz）；
  · 小红书讨论量：xhs_topic_discuss.json.gz 中的 discuss 字段（累计讨论量）；
  · 抖音影视榜热度：douyin_rank.json.gz / archive/douyin_rank_full.json.gz 中的
    原始整数 score，按版本时间 active_time 对齐；表中显示各 2 小时时段末的绝对值（万），
    不做当日合计（热点热度为波动值，不是累计量）。
两小时边界按相邻快照线性插值取整点值，与美顺与长生其它分时图一致。
"""
import argparse
import gzip
import json
import time as time_module
from bisect import bisect_right
from datetime import datetime, timedelta, timezone, time as dtime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

import chart_fonts

HERE = Path(__file__).resolve().parent
HIST = HERE / "history.json.gz"
ARCHIVE = HERE / "archive" / "history_full.json.gz"
TOPICS = HERE / "topics.json"
XHS_HIST = HERE / "xhs_history.json.gz"
XHS_ARCHIVE = HERE / "archive" / "xhs_history_full.json.gz"
XHS_TOPICS = HERE / "xhs_topics.json"
XHS_DISCUSS = HERE / "xhs_topic_discuss.json.gz"
RANK_HIST = HERE / "douyin_rank.json.gz"
RANK_ARCHIVE = HERE / "archive" / "douyin_rank_full.json.gz"
TITLE_FONT = HERE / "assets" / "fonts" / "NotoSerifSC-Black-Meishun.ttf"
OUT_NAME = "week_美顺与长生.png"
CST = timezone(timedelta(hours=8))

C_BG = (255, 255, 255)
C_INK = (0, 0, 0)
C_MUTED = (118, 118, 118)
C_SECTION_LINE = (205, 205, 198)
SLOT_LABELS = ["00-02", "02-04", "04-06", "06-08", "08-10", "10-12",
               "12-14", "14-16", "16-18", "18-20", "20-22", "22-24"]
SCALE = 2


def load_history(archive=ARCHIVE, hist=HIST):
    merged = {}
    for path in (archive, hist):
        if not path.exists():
            continue
        with gzip.open(path, "rt", encoding="utf-8") as f:
            data = json.load(f)
        for ch_id, rows in data.items():
            target = merged.setdefault(str(ch_id), {})
            for row in rows:
                if len(row) > 1 and row[1] is not None:
                    target[int(row[0])] = int(row[1])
    return {k: sorted(v.items()) for k, v in merged.items()}


def load_rank_history(ch_id, archive=RANK_ARCHIVE, hist=RANK_HIST):
    """读取抖音影视榜热度：按版本时间 active_time 去重后的 (时间, score, rank)。"""
    merged = {}
    for path in (archive, hist):
        if not path.exists():
            continue
        try:
            with gzip.open(path, "rt", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            continue
        rows = data.get(str(ch_id)) or data.get(int(ch_id)) if str(ch_id).isdigit() else data.get(str(ch_id))
        for row in rows or []:
            if len(row) > 1 and row[1] is not None:
                t = int(row[4]) if len(row) > 4 and row[4] else int(row[0])
                rank = int(row[2]) if len(row) > 2 and row[2] is not None else None
                merged[t] = (int(row[1]), rank)
    return sorted((t, v[0], v[1]) for t, v in merged.items())


def load_xhs_discuss(page_id):
    """读取小红书话题讨论量历史：{timestamp_str: [record, ...]} 的 discuss 字段。"""
    last_err = None
    for _ in range(3):
        try:
            with gzip.open(XHS_DISCUSS, "rt", encoding="utf-8") as f:
                data = json.load(f)
            merged = {}
            for k, rows in data.items():
                try:
                    ts = int(k)
                except (TypeError, ValueError):
                    continue
                for it in rows or []:
                    if str(it.get("page_id")) != str(page_id):
                        continue
                    val = it.get("discuss")
                    if val is not None:
                        merged[ts] = int(val)
            return sorted(merged.items())
        except Exception as exc:  # 文件可能正在被后台重写，短暂重试
            last_err = exc
            time_module.sleep(0.2)
    raise SystemExit("美顺分时图：读取 xhs_topic_discuss.json.gz 失败：%s" % last_err)


def find_ch_id(name):
    with open(TOPICS, "r", encoding="utf-8") as f:
        topics = json.load(f)
    for t in topics:
        if str(t.get("name") or "").strip() == name:
            return str(t.get("ch_id"))
    raise SystemExit("topics.json 里没有主题：%s" % name)


def find_xhs_page_id(name):
    with open(XHS_TOPICS, "r", encoding="utf-8") as f:
        topics = json.load(f)
    for t in topics:
        if str(t.get("name") or "").strip() == name:
            return str(t.get("page_id"))
    raise SystemExit("xhs_topics.json 里没有主题：%s" % name)


class Curve:
    def __init__(self, pts):
        self.ts = [p[0] for p in pts]
        self.vs = [p[1] for p in pts]

    def at(self, t):
        if t <= self.ts[0]:
            return self.vs[0]
        if t >= self.ts[-1]:
            return self.vs[-1]
        i = bisect_right(self.ts, t) - 1
        t0, t1 = self.ts[i], self.ts[i + 1]
        v0, v1 = self.vs[i], self.vs[i + 1]
        span = (t1 - t0).total_seconds()
        if span <= 0:
            return v1
        return v0 + (v1 - v0) * (t - t0).total_seconds() / span


def build_grid(latest_dt, pts, days, clamp_nonneg=True):
    curve = Curve(pts)
    grid, totals = {}, {}
    for day in days:
        vals, tot, has = [], 0.0, False
        for idx in range(12):
            ws = datetime.combine(day, dtime(idx * 2, 0), tzinfo=CST)
            we = ws + timedelta(hours=2)
            if we > latest_dt:
                vals.append(None)
                continue
            inc = curve.at(we) - curve.at(ws)
            if clamp_nonneg:
                inc = max(inc, 0.0)
            vals.append(inc)
            tot += inc
            has = True
        grid[day] = vals
        totals[day] = tot if has else None
    return grid, totals


def build_abs_grid(latest_dt, pts, days):
    """2 小时时段末的绝对热度（不做差、不做合计）；未结束的时段留空。"""
    curve = Curve(pts)
    grid, totals = {}, {}
    for day in days:
        vals = []
        for idx in range(12):
            we = datetime.combine(day, dtime(idx * 2, 0), tzinfo=CST) + timedelta(hours=2)
            if we > latest_dt:
                vals.append(None)
                continue
            vals.append(curve.at(we))
        grid[day] = vals
        totals[day] = None
    return grid, totals


def round_int(v):
    return int(v / 10000.0 + 0.5) if v >= 0 else -int(-v / 10000.0 + 0.5)


def fmt_wan(v):
    return str(round_int(v))


def fmt_raw(v):
    return str(int(round(v)))


def render_table(dates, metrics, header_end, start_day, heat_info=None):
    """方案 B：共表头紧凑版，2400px 宽、纯白底、日期列居中。"""
    base_w = 1300
    L, R = 32, 1268
    top_rule_top = 112
    header_baseline = 137
    header_line_top = 149
    sec_h = 39
    row_h = 36
    base_h = header_line_top + 2 + len(metrics) * (sec_h + len(dates) * row_h) + 16

    im = Image.new("RGB", (base_w * SCALE, base_h * SCALE), C_BG)
    d = ImageDraw.Draw(im)
    F = chart_fonts.pick_font_factory()
    f_title = ImageFont.truetype(str(TITLE_FONT), 38 * SCALE)
    f_range = F(20 * SCALE, True)
    f_sec = F(23 * SCALE, True)
    f_unit = F(16 * SCALE, False)
    f_hdr = F(16 * SCALE, False)
    f_time = F(17 * SCALE, True)
    f_date = F(19 * SCALE, True)
    f_value = F(22 * SCALE, True)

    def rect(x0, y0, x1, y1, color=C_INK):
        d.rectangle([x0 * SCALE, y0 * SCALE, x1 * SCALE - 1, y1 * SCALE - 1], fill=color)

    def text(x, y, s, font, fill=C_INK, anchor="ls"):
        d.text((x * SCALE, y * SCALE), s, font=font, fill=fill, anchor=anchor)

    text(L, 94, "美顺与长生", f_title, anchor="ls")
    date_range = "%s 00:00 - %s" % (start_day.strftime("%m-%d"), header_end.strftime("%m-%d %H:00"))
    text(R, 36, date_range, f_range, anchor="rs")
    if heat_info and heat_info.get("score") is not None:
        heat_text = "抖音影视榜热度 %s" % format(int(heat_info["score"]), ",")
        if heat_info.get("rank") is not None:
            heat_text += " · TOP%s" % heat_info["rank"]
        if heat_info.get("ts") is not None:
            heat_text += "（%s）" % heat_info["ts"].strftime("%m-%d %H:%M")
        text(R, 74, heat_text, f_unit, fill=C_MUTED, anchor="rs")
    rect(L, top_rule_top, R + 1, top_rule_top + 3)

    x0, x1 = L, R
    label_w, total_w = 92, 110
    t0 = x0 + label_w
    t1 = x1 - total_w
    tw = (t1 - t0) / 12.0
    date_cx = (x0 + t0) / 2
    time_cxs = [t0 + tw * (i + 0.5) for i in range(12)]
    total_cx = (t1 + x1) / 2

    text(date_cx, header_baseline, "日期", f_hdr, fill=C_MUTED, anchor="ms")
    for i, lab in enumerate(SLOT_LABELS):
        text(time_cxs[i], header_baseline, lab, f_time, anchor="ms")
    text(total_cx, header_baseline, "当日合计", f_hdr, fill=C_MUTED, anchor="ms")
    rect(x0, header_line_top, x1 + 1, header_line_top + 2)

    y = header_line_top + 2
    for metric in metrics:
        text(x0 + 8, y + 27, metric["label"], f_sec, anchor="ls")
        text(x1 - 8, y + 26, metric["unit"], f_unit, fill=C_MUTED, anchor="rs")
        y += sec_h
        grid, totals, fmt = metric["grid"], metric["totals"], metric["fmt"]
        for day in dates:
            rb = y + 26
            text(date_cx, rb, day.strftime("%m-%d"), f_date, anchor="ms")
            vals = grid.get(day) or [None] * 12
            for ci in range(12):
                val = vals[ci]
                if val is not None:
                    text(time_cxs[ci], rb, fmt(val), f_value, anchor="ms")
            tot = totals.get(day)
            if tot is not None:
                text(total_cx, rb, fmt(tot), f_value, anchor="ms")
            y += row_h
        rect(x0, y, x1 + 1, y + 1, C_SECTION_LINE)
    rect(x0, y, x1 + 1, y + 2)

    return im


def even_hour_gate(now_bjt):
    return now_bjt.hour % 2 == 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="美顺与长生")
    ap.add_argument("--from", dest="from_day", default="12-28", help="起始日期 MM-DD")
    ap.add_argument("--even-only", action="store_true", help="只在北京时间偶数整点出图（每 2 小时一次）")
    ap.add_argument("--now", default=None, help="调试用：覆盖当前北京时间（ISO8601）")
    ap.add_argument("--out", default=str(HERE))
    args = ap.parse_args()

    now_bjt = (datetime.fromisoformat(args.now) if args.now else datetime.now(CST))
    if now_bjt.tzinfo is None:
        now_bjt = now_bjt.replace(tzinfo=CST)
    now_bjt = now_bjt.astimezone(CST)
    if args.even_only and not even_hour_gate(now_bjt):
        print("美顺分时图：北京 %02d:%02d 是奇数整点，跳过（等下一个偶数整点）"
              % (now_bjt.hour, now_bjt.minute))
        return

    hist = load_history(ARCHIVE, HIST)
    ch_id = find_ch_id(args.name)
    rows = hist.get(ch_id) or []
    if not rows:
        print("美顺分时图：历史里没有 %s（抖音 %s）的数据" % (args.name, ch_id))
        return
    pts = [(datetime.fromtimestamp(ts, CST), val) for ts, val in rows]
    latest_dt = pts[-1][0]

    xhs_hist = load_history(XHS_ARCHIVE, XHS_HIST)
    xhs_page_id = find_xhs_page_id(args.name)
    xhs_rows = xhs_hist.get(xhs_page_id) or []
    if not xhs_rows:
        print("美顺分时图：历史里没有 %s（小红书 %s）的数据" % (args.name, xhs_page_id))
        return
    xhs_pts = [(datetime.fromtimestamp(ts, CST), val) for ts, val in xhs_rows]
    xhs_latest_dt = xhs_pts[-1][0]

    disc_rows = load_xhs_discuss(xhs_page_id)
    if not disc_rows:
        print("美顺分时图：xhs_topic_discuss.json.gz 里没有 %s 的讨论量数据" % xhs_page_id)
        return
    disc_pts = [(datetime.fromtimestamp(ts, CST), val) for ts, val in disc_rows]
    disc_latest_dt = disc_pts[-1][0]

    rank_rows = load_rank_history(ch_id)
    if not rank_rows:
        print("美顺分时图：douyin_rank.json.gz 里没有 %s（抖音 %s）的影视榜热度数据" % (args.name, ch_id))
        return
    rank_pts = [(datetime.fromtimestamp(ts, CST), score) for ts, score, _rank in rank_rows]
    rank_latest_dt = rank_pts[-1][0]
    rank_latest = rank_rows[-1]

    mm, dd = map(int, args.from_day.split("-"))
    start_day = datetime(latest_dt.year, mm, dd).date()
    if start_day > latest_dt.date():
        start_day = datetime(latest_dt.year - 1, mm, dd).date()

    latest_day = max(latest_dt.date(), xhs_latest_dt.date(), disc_latest_dt.date(),
                     rank_latest_dt.date())
    dates = [start_day + timedelta(days=i) for i in range(max((latest_day - start_day).days + 1, 1))]
    dy_grid, dy_totals = build_grid(latest_dt, pts, dates)
    xhs_grid, xhs_totals = build_grid(xhs_latest_dt, xhs_pts, dates)
    disc_grid, disc_totals = build_grid(disc_latest_dt, disc_pts, dates)
    rank_grid, rank_totals = build_abs_grid(rank_latest_dt, rank_pts, dates)

    # 右上角时间戳：正常取数据覆盖到的整点；若定时出图时新 2 小时数据还没显示，
    # 用本次更新图片的时间（北京时间整点），避免时间戳停在旧时刻。
    data_end_hour = max(
        latest_dt.replace(minute=0, second=0, microsecond=0),
        xhs_latest_dt.replace(minute=0, second=0, microsecond=0),
        disc_latest_dt.replace(minute=0, second=0, microsecond=0),
        rank_latest_dt.replace(minute=0, second=0, microsecond=0),
    )
    now_hour = now_bjt.replace(minute=0, second=0, microsecond=0)
    header_end = max(data_end_hour, now_hour)

    metrics = [
        {"label": "抖音播放量", "unit": "单位：万", "grid": dy_grid, "totals": dy_totals, "fmt": fmt_wan},
        {"label": "小红书浏览量", "unit": "单位：万", "grid": xhs_grid, "totals": xhs_totals, "fmt": fmt_wan},
        {"label": "小红书讨论量", "unit": "单位：次", "grid": disc_grid, "totals": disc_totals, "fmt": fmt_raw},
        {"label": "抖音影视榜热度", "unit": "单位：万（绝对值）", "grid": rank_grid, "totals": rank_totals, "fmt": fmt_wan},
    ]
    heat_info = {"score": rank_latest[1], "rank": rank_latest[2],
                 "ts": datetime.fromtimestamp(rank_latest[0], CST)}
    img = render_table(dates, metrics, header_end, start_day, heat_info=heat_info)
    out_path = Path(args.out) / OUT_NAME
    img.save(out_path)

    filled_dy = sum(1 for day in dates for v in dy_grid[day] if v is not None)
    filled_xhs = sum(1 for day in dates for v in xhs_grid[day] if v is not None)
    filled_disc = sum(1 for day in dates for v in disc_grid[day] if v is not None)
    filled_rank = sum(1 for day in dates for v in rank_grid[day] if v is not None)
    print("已生成 %s（%d 天 × 12 时段，共表头四分区：抖音播放、小红书浏览、小红书讨论、影视榜热度绝对值；"
          "有效时段 抖音 %d / 小红书 %d / 讨论 %d / 热度 %d，数据至 抖音 %s、小红书 %s、讨论 %s、热度 %s，右上角至 %s）"
          % (out_path, len(dates), filled_dy, filled_xhs, filled_disc, filled_rank,
             latest_dt.strftime("%m-%d %H:%M"), xhs_latest_dt.strftime("%m-%d %H:%M"),
             disc_latest_dt.strftime("%m-%d %H:%M"), rank_latest_dt.strftime("%m-%d %H:%M"),
             header_end.strftime("%m-%d %H:00")))


if __name__ == "__main__":
    main()
