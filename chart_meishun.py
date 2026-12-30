#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""《美顺与长生》抖音话题播放量 · 2 小时分时增长表。

用户 2026-12-30 定：
  · 严格照美顺与长生分时图的「7 天 × 2 小时时段」表格版式（2000×1794，标题/单位/合计行）；
  · 从 12-28 开始按 7 天一块，最新一块在上；
  · 每 2 小时更新一次（外部 cron 每小时触发，--even-only 只在北京偶数整点出图）；
  · 只填已完整结束的 2 小时时段；新时段的数据还没显示时，右上角时间戳显示本次
    更新图片的时间（即出图所在的北京时间整点），而不是让时间戳停在旧数据时刻。

数据口径：抖音（dsp平台）话题页播放量、小红书话题浏览量各一张 7 天 × 2 小时表，
上下合并输出为一张图片（上：抖音，下：小红书）。
两小时边界按相邻快照线性插值取整点值，与美顺与长生其它分时图一致。
"""
import argparse
import gzip
import json
import os
import sys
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
TITLE_FONT = HERE / "assets" / "fonts" / "NotoSerifSC-Black-Meishun.ttf"
OUT_NAME = "week_美顺与长生.png"
CST = timezone(timedelta(hours=8))

C_BG = (255, 255, 255)
C_INK = (0, 0, 0)
C_MUTED = (118, 118, 118)
C_ROW_LINE = (228, 228, 228)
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


def build_grid(latest_dt, pts, days):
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
            inc = max(curve.at(we) - curve.at(ws), 0.0)
            vals.append(inc)
            tot += inc
            has = True
        grid[day] = vals
        totals[day] = tot if has else None
    return grid, totals


def round_int(v):
    return int(v / 10000.0 + 0.5) if v >= 0 else -int(-v / 10000.0 + 0.5)


def render_platform(days, grid, totals, header_end, start_day, platform_label):
    blocks = [days[i:i + 7] for i in range(0, len(days), 7)]
    blocks = list(reversed(blocks))

    base_w = 1000
    top_rule_top = 205
    header_baseline = 236
    header_line_top = 252
    row_h = 46
    total_top = header_line_top + 12 * row_h
    total_baseline = total_top + 31
    total_bottom = total_top + row_h
    block_pitch = 644
    last_total_bottom = total_bottom + (len(blocks) - 1) * block_pitch
    base_h = last_total_bottom + 2 + 45
    w, h = base_w * SCALE, base_h * SCALE

    im = Image.new("RGB", (w, h), C_BG)
    d = ImageDraw.Draw(im)

    F = chart_fonts.pick_font_factory()
    f_title = ImageFont.truetype(str(TITLE_FONT), 54 * SCALE)
    f_range = F(22 * SCALE, True)
    f_unit = F(17 * SCALE, False)
    f_header_cn = F(18 * SCALE, False)
    f_date = F(21 * SCALE, True)
    f_label = F(19 * SCALE, False)
    f_value = F(23 * SCALE, True)
    f_total_cn = F(20 * SCALE, True)
    f_total = F(24 * SCALE, True)

    L, R = 60, 940
    col_bounds = [60, 158, 270, 382, 493, 604, 716, 827, 940]
    col_centers = [(a + b) / 2 for a, b in zip(col_bounds, col_bounds[1:])]
    label_cx, date_cx = col_centers[0], col_centers[1:]

    def rect(x0, y0, x1, y1, color=C_INK):
        d.rectangle([x0 * SCALE, y0 * SCALE, x1 * SCALE - 1, y1 * SCALE - 1], fill=color)

    def text(x, y, s, font, fill=C_INK, anchor="ls"):
        d.text((x * SCALE, y * SCALE), s, font=font, fill=fill, anchor=anchor)

    text(L, 188, "美顺与长生", f_title, anchor="ls")
    title_w = d.textlength("美顺与长生", font=f_title) / SCALE
    text(L + title_w + 22, 188, platform_label, F(28 * SCALE, True), anchor="ls")
    date_range = "%s 00:00 - %s" % (start_day.strftime("%m-%d"), header_end.strftime("%m-%d %H:00"))
    text(R, 100, date_range, f_range, anchor="rs")
    text(R, 190, "单位：万", f_unit, fill=C_MUTED, anchor="rs")
    rect(L, top_rule_top, R + 1, top_rule_top + 3)

    for bi, block_days in enumerate(blocks):
        shift = bi * block_pitch
        hlt = header_line_top + shift
        hb = header_baseline + shift
        text(label_cx, hb, "时段", f_header_cn, fill=C_MUTED, anchor="ms")
        for i, day in enumerate(block_days):
            text(date_cx[i], hb, day.strftime("%m-%d"), f_date, anchor="ms")
        rect(L, hlt, R + 1, hlt + 2)

        for ri, label in enumerate(SLOT_LABELS):
            baseline = hlt + 30 + ri * row_h
            text(label_cx, baseline, label, f_label, fill=C_MUTED, anchor="ms")
            for ci, day in enumerate(block_days):
                val = grid[day][ri]
                if val is None:
                    continue
                text(date_cx[ci], baseline, str(round_int(val)), f_value, anchor="ms")
            if ri < len(SLOT_LABELS) - 1:
                y = hlt + (ri + 1) * row_h
                rect(L, y, R + 1, y + 1, C_ROW_LINE)

        tot_top, tot_base, tot_bottom = total_top + shift, total_baseline + shift, total_bottom + shift
        rect(L, tot_top, R + 1, tot_top + 2)
        text(label_cx, tot_base, "合计", f_total_cn, anchor="ms")
        for ci, day in enumerate(block_days):
            tot = totals[day]
            if tot is not None:
                text(date_cx[ci], tot_base, str(round_int(tot)), f_total, anchor="ms")
        rect(L, tot_bottom, R + 1, tot_bottom + 2)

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

    mm, dd = map(int, args.from_day.split("-"))
    start_day = datetime(latest_dt.year, mm, dd).date()
    if start_day > latest_dt.date():
        start_day = datetime(latest_dt.year - 1, mm, dd).date()

    latest_day = max(latest_dt.date(), xhs_latest_dt.date())
    last_day = max(latest_day, now_bjt.date())
    total_days = max((last_day - start_day).days + 1, 1)
    span_days = ((total_days + 6) // 7) * 7
    days = [start_day + timedelta(days=i) for i in range(span_days)]
    dy_grid, dy_totals = build_grid(latest_dt, pts, days)
    xhs_grid, xhs_totals = build_grid(xhs_latest_dt, xhs_pts, days)

    # 右上角时间戳：正常取数据覆盖到的整点；若定时出图时新 2 小时数据还没显示，
    # 用本次更新图片的时间（北京时间整点），避免时间戳停在旧时刻。
    data_end_hour = max(
        latest_dt.replace(minute=0, second=0, microsecond=0),
        xhs_latest_dt.replace(minute=0, second=0, microsecond=0),
    )
    now_hour = now_bjt.replace(minute=0, second=0, microsecond=0)
    header_end = max(data_end_hour, now_hour)

    img_dy = render_platform(days, dy_grid, dy_totals, header_end, start_day, "抖音")
    img_xhs = render_platform(days, xhs_grid, xhs_totals, header_end, start_day, "小红书")
    combined = Image.new("RGB", (img_dy.width, img_dy.height + img_xhs.height), C_BG)
    combined.paste(img_dy, (0, 0))
    combined.paste(img_xhs, (0, img_dy.height))
    out_path = Path(args.out) / OUT_NAME
    combined.save(out_path)

    filled_dy = sum(1 for day in days for v in dy_grid[day] if v is not None)
    filled_xhs = sum(1 for day in days for v in xhs_grid[day] if v is not None)
    print("已生成 %s（抖音、小红书各一张 7 天 × 2 小时表上下合并，%d/%d 个有数据时段，抖音至 %s、小红书至 %s，右上角至 %s）"
          % (out_path, filled_dy, filled_xhs, latest_dt.strftime("%m-%d %H:%M"),
             xhs_latest_dt.strftime("%m-%d %H:%M"), header_end.strftime("%m-%d %H:00")))


if __name__ == "__main__":
    main()
