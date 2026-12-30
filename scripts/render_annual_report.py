# -*- coding: utf-8 -*-
r"""
render_annual_report.py — 大厂风格年度群报告生成器（新年暖红金礼盒风 · 竖屏翻页 H5 + 离线海报导出）
数据源: wechat_stats.db（来自 Wechat-Memoir 第一阶段）
可选增强: <workdir>\<群名安全化>_digest.json（自动复用 rename 匿名、exclude 过滤、金句、图集与群像标签）

用法:
  python scripts/render_annual_report.py --group "群名片段" --db "D:\微信群导出\wechat_stats.db" [--year 2026]
"""
import argparse
import base64
import datetime as _dt
import glob
import io
import json
import math
import os
import re
import sqlite3
import sys
import time as _t
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import PREFIX_RE, fetch_unique_group, html_to_pdf, is_photo_like, safe_group_name
from render_group_page import _SURNAMES, esc, privacy_audit

DEFAULT_TOPIC_WORDS = (
    "深圳", "湖北", "武汉", "珠海", "广州", "香港", "东莞", "惠州",
    "爬山", "徒步", "露营", "自驾", "羽毛球", "麻将", "跑步", "健身", "电影", "旅游",
    "相亲", "结婚", "对象", "脱单", "彩礼", "三金", "恋爱", "孩子",
    "买房", "租房", "房租", "泊寓", "公租房", "公积金", "社保", "落户", "补贴",
    "工作", "上班", "加班", "下班", "工资", "裁员", "跳槽", "面试", "副业", "创业",
    "股票", "A股", "基金", "黄金", "理财", "存款", "赚钱", "亏钱",
    "热干面", "小龙虾", "潜江", "锅盔", "火锅", "烧烤", "吃饭", "奶茶", "咖啡",
    "过年", "回家", "老家", "顺风车", "高铁", "抢票", "周末", "医院", "体检", "红包",
)

_NAME_PAT = re.compile(rf"^[{_SURNAMES}][\u4e00-\u9fa5]{{1,2}}$")
_EMOJI_ICON = {
    "破涕为笑": "😂", "捂脸": "🤦", "旺柴": "🐶", "偷笑": "🤭",
    "呲牙": "😁", "强": "👍", "裂开": "🤯", "憨笑": "😄",
    "笑哭": "😭", "吃瓜": "🍉", "苦涩": "🥲", "机智": "🧐",
    "玫瑰": "🌹", "发抖": "🥶", "害羞": "😊", "微笑": "🙂",
    "加油": "💪", "握手": "🤝", "抱拳": "🙏", "鼓掌": "👏",
}


def _year_bounds(year: int) -> tuple[int, int]:
    t0 = int(_dt.datetime(year, 1, 1, 0, 0, 0).timestamp())
    t1 = int(_dt.datetime(year + 1, 1, 1, 0, 0, 0).timestamp())
    return t0, t1


def _detect_default_year(conn, room_id: str) -> int:
    row = conn.execute(
        "SELECT MAX(ts) FROM messages WHERE room_id=? AND is_system=0", (room_id,)
    ).fetchone()
    if not row or not row[0]:
        sys.exit("[x] 该群在统计库里没有有效消息，无法生成年报。")
    return _dt.datetime.fromtimestamp(row[0]).year


def _make_anon(rename_map: dict, whitelist: set):
    sorted_rename = sorted(
        [(k, v) for k, v in (rename_map or {}).items() if k],
        key=lambda kv: -len(kv[0]),
    )

    def anon(nm: str) -> str:
        if not nm:
            return nm
        out = nm
        if rename_map:
            if out in rename_map:
                return rename_map[out]
            for k, v in sorted_rename:
                if len(k) >= 2 and k in out:
                    return v
        # 若裸名字本身撞真实姓名正则且未配置 rename/白名单，做末字脱敏防止泄露
        stripped = re.split(r"[-—·\s]+", out)[-1]
        if stripped and _NAME_PAT.match(stripped) and stripped not in whitelist:
            masked = stripped[0] + "*" * (len(stripped) - 1)
            return out.replace(stripped, masked) if stripped != out else masked
        return out

    def anon_text(s: str) -> str:
        if not s or not rename_map:
            return s
        for k, v in sorted_rename:
            if len(k) >= 2:
                s = s.replace(k, v)
        return s

    return anon, anon_text


def compute_annual_stats(conn, room_id: str, gname: str, year: int, digest: dict):
    t0, t1 = _year_bounds(year)
    pt0, pt1 = _year_bounds(year - 1)

    cols = {r[1] for r in conn.execute("PRAGMA table_info(members)")}
    has_ext = {"wx_nick", "remark"} <= cols
    nick = {}
    private_remarks = {}
    all_nicks_set = set()
    if has_ext:
        for r in conn.execute("SELECT username, nickname, wx_nick, remark FROM members WHERE room_id=?", (room_id,)):
            nick[r["username"]] = r["nickname"]
        for r in conn.execute("SELECT nickname, wx_nick, remark FROM members"):
            for col in ("nickname", "wx_nick", "remark"):
                v = (r[col] or "").strip()
                if v:
                    all_nicks_set.add(v)
            rm = (r["remark"] or "").strip()
            wn = (r["wx_nick"] or "").strip()
            if rm and wn and rm != wn:
                private_remarks[rm] = wn
    else:
        nick = {
            r["username"]: r["nickname"]
            for r in conn.execute("SELECT username, nickname FROM members WHERE room_id=?", (room_id,))
        }
        all_nicks_set = {
            r[0] for r in conn.execute("SELECT DISTINCT nickname FROM members WHERE nickname IS NOT NULL")
        }
    all_nicks = sorted(all_nicks_set)
    prev_rows = conn.execute(
        "SELECT ts, sender, local_type, content FROM messages "
        "WHERE room_id=? AND is_system=0 AND ts>=? AND ts<? ORDER BY ts",
        (room_id, pt0, pt1),
    ).fetchall()
    total_sys = conn.execute(
        "SELECT COUNT(*) FROM messages WHERE room_id=? AND is_system=1 AND ts>=? AND ts<?",
        (room_id, t0, t1),
    ).fetchone()[0]

    rows = conn.execute(
        "SELECT ts, sender, local_type, content FROM messages "
        "WHERE room_id=? AND is_system=0 AND ts>=? AND ts<? ORDER BY ts",
        (room_id, t0, t1),
    ).fetchall()
    prev_valid = len(prev_rows)
    if not rows:
        sys.exit(f"[x] 群「{gname}」在 {year} 年没有有效消息。")

    excl = set(digest.get("exclude") or [])
    rename_map = dict(private_remarks)
    rename_map.update(digest.get("rename") or {})
    whitelist = set(digest.get("privacy_whitelist") or [])
    anon, anon_text = _make_anon(rename_map, whitelist)

    def is_excluded(u: str) -> bool:
        return bool(excl and (nick.get(u) or u) in excl)

    def show_name(u: str) -> str:
        return anon(nick.get(u) or u or "群友")

    # 构建 @ 提及归一化索引：将 "坂田-晴朗"、"龙华-番薯-找对象" 归并到统一的成员展示名
    at_aliases = []
    seen_alias_keys = set()
    for u in nick:
        sname = show_name(u)
        candidates = []
        raw = nick.get(u) or ""
        if raw:
            candidates.append(raw)
        if sname and len(sname) >= 2:
            candidates.append(sname)
        for k, v in rename_map.items():
            if v == sname and len(k) >= 2:
                candidates.append(k)
        for cand in candidates:
            cand = cand.strip()
            if len(cand) >= 2 and cand not in seen_alias_keys:
                seen_alias_keys.add(cand)
                at_aliases.append((cand, sname))
    at_aliases.sort(key=lambda kv: -len(kv[0]))

    def normalize_at(raw_tgt: str) -> str:
        cleaned = raw_tgt.strip().strip("-—·")
        if not cleaned:
            return raw_tgt
        for alias, target_name in at_aliases:
            if alias in cleaned:
                return target_name
        return anon(cleaned)

    # 候选热词库：内置生活/工作/地域词 + digest 主题图谱关键词
    topic_pool = list(DEFAULT_TOPIC_WORDS)
    for nd in (digest.get("graph") or {}).get("nodes") or []:
        lb = (nd.get("label") or "").strip()
        if 2 <= len(lb) <= 6 and lb not in topic_pool:
            topic_pool.append(lb)

    hours = [0] * 24
    months = [0] * 12
    daily = Counter()
    by_sender = Counter()
    night_sender = Counter()
    morning_sender = Counter()
    long_sender = Counter()
    emoji_sender = Counter()
    emoji_tokens = Counter()
    topic_hits = Counter()
    at_pairs = Counter()
    at_received = Counter()
    reply_pairs = Counter()

    total_chars = 0
    longest_msg = (0, "", "", "")
    workday_cnt = 0
    weekend_cnt = 0
    speakers_set = set()
    prev_ts, prev_u = 0, ""

    # 仅保留非结构性微信表情词
    skip_tags = {"图片", "视频", "语音", "表情", "位置", "名片", "链接/文件", "应用消息", "富文本", "复合", "卡片", "引用"}

    for r in rows:
        ts = r["ts"]
        u = r["sender"] or ""
        lt = r["local_type"]
        raw_c = r["content"] or ""
        dt = _dt.datetime.fromtimestamp(ts)

        hours[dt.hour] += 1
        months[dt.month - 1] += 1
        day_str = dt.strftime("%Y-%m-%d")
        daily[day_str] += 1
        if dt.weekday() < 5:
            workday_cnt += 1
        else:
            weekend_cnt += 1

        if u:
            speakers_set.add(u)
            if not is_excluded(u):
                by_sender[u] += 1
                if 0 <= dt.hour < 5:
                    night_sender[u] += 1
                elif 6 <= dt.hour < 9:
                    morning_sender[u] += 1
                if lt == 47:
                    emoji_sender[u] += 1
                if prev_u and u != prev_u and 0 <= ts - prev_ts <= 90 and not is_excluded(prev_u):
                    reply_pairs[tuple(sorted((prev_u, u)))] += 1
            prev_ts, prev_u = ts, u

        if lt == 1 and raw_c:
            body = PREFIX_RE.sub("", raw_c).strip()
            total_chars += len(body)
            if len(body) >= 100 and u and not is_excluded(u):
                long_sender[u] += 1
            if 100 <= len(body) <= 2500 and len(body) > longest_msg[0] and u and not is_excluded(u) and "http" not in body:
                longest_msg = (len(body), show_name(u), dt.strftime("%m-%d"), anon_text(body[:120]))

            for em in re.findall(r"\[([^\[\]\n]{1,6})\]", body):
                if em not in skip_tags and not em.startswith("类型"):
                    emoji_tokens[em] += 1
                    if u and not is_excluded(u):
                        emoji_sender[u] += 1

            if "@" in body and u and not is_excluded(u):
                for m in re.finditer(r"@([^\u2005\s@]{1,24})", body):
                    tgt = m.group(1)
                    if tgt == "所有人":
                        continue
                    tgt_clean = normalize_at(tgt)
                    at_received[tgt_clean] += 1
                    at_pairs[(u, tgt_clean)] += 1

            if "http" not in body and len(body) <= 400:
                for kw in topic_pool:
                    if kw in body:
                        topic_hits[kw] += 1

    # 媒体统计（年度）
    media_counts = Counter()
    try:
        for mr in conn.execute(
            "SELECT media_type, COUNT(*) c FROM media WHERE room_id=? AND ts>=? AND ts<? GROUP BY media_type",
            (room_id, t0, t1),
        ):
            media_counts[mr["media_type"]] = mr["c"]
    except sqlite3.OperationalError:
        pass

    peak_day, peak_day_cnt = daily.most_common(1)[0]
    peak_hour = max(range(24), key=lambda h: hours[h])
    peak_month = max(range(12), key=lambda m: months[m]) + 1

    # 奖项汇总
    persona_tags = {}
    for pz in digest.get("personas") or []:
        persona_tags[anon(pz.get("nick", ""))] = pz.get("tag", "")

    top_speakers = [
        {
            "name": show_name(u),
            "count": cnt,
            "tag": persona_tags.get(show_name(u), ""),
        }
        for u, cnt in by_sender.most_common(10)
    ]

    awards = []
    if night_sender:
        u, c = night_sender.most_common(1)[0]
        awards.append(("凌晨守夜人", show_name(u), f"{c:,} 条深夜消息", "00:00-05:00 依然在线陪聊"))
    if morning_sender:
        u, c = morning_sender.most_common(1)[0]
        awards.append(("早起打卡王", show_name(u), f"{c:,} 条早班消息", "06:00-09:00 准时唤醒群聊"))
    if long_sender:
        u, c = long_sender.most_common(1)[0]
        awards.append(("年度笔杆子", show_name(u), f"{c:,} 篇百字长文", "最爱认真输出长思考的分享家"))
    if emoji_sender:
        u, c = emoji_sender.most_common(1)[0]
        awards.append(("最佳气氛表情帝", show_name(u), f"{c:,} 个表情包", "用表情承包了大半群聊笑点"))
    if len(awards) < 4 and at_received:
        tgt, c = at_received.most_common(1)[0]
        awards.append(("年度焦点人物", tgt, f"被 @ {c:,} 次", "有事没事总被群友点名呼叫"))
    elif len(awards) == 4 and at_received:
        # 若早起与守夜均齐备，用 @ 人气王替换重复度更高的表情奖或保持 2x2 对称
        tgt, c = at_received.most_common(1)[0]
        awards[3] = ("年度人气焦点", tgt, f"被 @ {c:,} 次", "有事没事总被群友点名呼叫")

    social_replies = [
        {"a": show_name(a), "b": show_name(b), "count": cnt}
        for (a, b), cnt in reply_pairs.most_common(6)
    ]
    social_ats = [
        {"from": show_name(u), "to": tgt, "count": cnt}
        for (u, tgt), cnt in at_pairs.most_common(6)
    ]

    # 金句（优先复用 digest.quotes 并做匿名替换）
    quotes = []
    for q in (digest.get("quotes") or [])[:8]:
        quotes.append({
            "text": anon_text(q.get("text", "")),
            "who": anon(q.get("who", "")),
            "date": q.get("date", ""),
        })

    # 年度签文称号生成（纯数据驱动）
    night_cnt = sum(hours[:5])
    if weekend_cnt / max(len(rows), 1) > 0.30:
        persona_badge = "周末行动派大院"
    elif night_cnt / max(len(rows), 1) >= 0.025:
        persona_badge = "深夜烟火不打烊"
    else:
        persona_badge = "打工人早九晚六电台"

    # 跨年对比指标（year - 1）
    prev_stats = None
    if prev_valid >= 100:
        p_speakers = set()
        p_night = 0
        p_long = 0
        p_chars = 0
        p_topics = Counter()
        for pr in prev_rows:
            pu = pr["sender"] or ""
            if pu:
                p_speakers.add(pu)
            pdt = _dt.datetime.fromtimestamp(pr["ts"])
            if 0 <= pdt.hour < 5:
                p_night += 1
            if pr["local_type"] == 1 and pr["content"]:
                pb = PREFIX_RE.sub("", pr["content"]).strip()
                p_chars += len(pb)
                if len(pb) >= 100 and pu and not is_excluded(pu):
                    p_long += 1
                if "http" not in pb and len(pb) <= 400:
                    for kw in topic_pool:
                        if kw in pb:
                            p_topics[kw] += 1
        cur_long_total = sum(long_sender.values())
        rising = []
        for kw, c_cnt in topic_hits.items():
            if c_cnt < 20:
                continue
            p_cnt = p_topics.get(kw, 0)
            c_rate = c_cnt / max(len(rows), 1)
            p_rate = p_cnt / max(prev_valid, 1)
            if c_rate > p_rate * 1.15:
                lift = (c_rate - p_rate) / max(p_rate, 0.0003)
                rising.append((lift, kw, p_cnt, c_cnt))
        rising.sort(reverse=True)
        prev_stats = {
            "prev_year": year - 1,
            "prev_valid": prev_valid,
            "prev_speakers": len(p_speakers),
            "prev_night": p_night,
            "prev_long": p_long,
            "cur_long": cur_long_total,
            "prev_chars": p_chars,
            "prev_top_topics": p_topics.most_common(5),
            "rising_topics": [(kw, p_cnt, c_cnt) for _, kw, p_cnt, c_cnt in rising[:4]],
        }

    return {
        "group_name": gname,
        "year": year,
        "total_valid": len(rows),
        "total_sys": total_sys,
        "prev_valid": prev_valid,
        "prev_stats": prev_stats,
        "total_chars": total_chars,
        "active_days": len(daily),
        "speakers": len(speakers_set),
        "avg_per_day": round(len(rows) / max(len(daily), 1)),
        "hours": hours,
        "months": months,
        "peak_day": peak_day,
        "peak_day_cnt": peak_day_cnt,
        "peak_hour": peak_hour,
        "peak_hour_cnt": hours[peak_hour],
        "peak_month": peak_month,
        "peak_month_cnt": months[peak_month - 1],
        "night_cnt": night_cnt,
        "workday_pct": round(workday_cnt * 100 / max(len(rows), 1)),
        "media_counts": dict(media_counts),
        "top_emojis": emoji_tokens.most_common(8),
        "top_topics": topic_hits.most_common(12),
        "top_speakers": top_speakers,
        "awards": awards,
        "social_replies": social_replies,
        "social_ats": social_ats,
        "longest_msg": longest_msg,
        "quotes": quotes,
        "persona_badge": persona_badge,
        "gallery_dir": (digest.get("gallery") or {}).get("dir"),
        "_all_nicknames": all_nicks,
        "_private_remarks": sorted(private_remarks.keys()),
        "_privacy_whitelist": whitelist,
    }


def _svg_clock_24h(hours: list[int], peak_hour: int) -> str:
    """24 小时昼夜环形节律图（新年红金配色）。"""
    W, H = 420, 420
    cx, cy = W / 2, H / 2
    r_in, r_max = 72, 162
    mx = max(hours) or 1
    bars = []
    for h, val in enumerate(hours):
        ang = math.radians(h * 15 - 90)
        ln = r_in + (val / mx) * (r_max - r_in)
        x1 = cx + r_in * math.cos(ang)
        y1 = cy + r_in * math.sin(ang)
        x2 = cx + ln * math.cos(ang)
        y2 = cy + ln * math.sin(ang)
        is_peak = h == peak_hour
        col = "#D4AF37" if is_peak else ("#C84B31" if val >= mx * 0.65 else "#E6B89C")
        sw = "9" if is_peak else "6.5"
        bars.append(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="{col}" stroke-width="{sw}" stroke-linecap="round">'
            f'<title>{h:02d}:00 · {val:,} 条</title></line>'
        )
        if h % 3 == 0:
            lx = cx + (r_max + 22) * math.cos(ang)
            ly = cy + (r_max + 22) * math.sin(ang) + 4
            bars.append(
                f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="middle" '
                f'fill="#6B4C3B" font-size="11" font-weight="600">{h:02d}</text>'
            )
    center = (
        f'<circle cx="{cx}" cy="{cy}" r="{r_in - 8}" fill="#8C1D18" opacity=".1"/>'
        f'<text x="{cx}" y="{cy - 6}" text-anchor="middle" fill="#8C1D18" font-size="22" font-weight="900">{peak_hour:02d}:00</text>'
        f'<text x="{cx}" y="{cy + 16}" text-anchor="middle" fill="#7D5A44" font-size="11">年度最热闹整点</text>'
    )
    return f'<svg viewBox="0 0 {W} {H}" class="clock-svg">{"".join(bars)}{center}</svg>'


def _svg_months(months: list[int], peak_month: int) -> str:
    W, H = 640, 180
    mx = max(months) or 1
    bw = W / 12
    parts = []
    for i, val in enumerate(months):
        h = (val / mx) * (H - 48)
        col = "#A63D24" if (i + 1) == peak_month else "#C99A49"
        x = i * bw + bw * 0.2
        w = bw * 0.6
        y = H - 24 - h
        parts.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{max(h, 2):.1f}" rx="4" fill="{col}">'
            f'<title>{i + 1}月 · {val:,} 条</title></rect>'
        )
        if val > 0:
            parts.append(
                f'<text x="{x + w / 2:.1f}" y="{y - 5:.1f}" text-anchor="middle" '
                f'fill="#6B4C3B" font-size="10">{val // 1000}k</text>'
                if val >= 1000 else
                f'<text x="{x + w / 2:.1f}" y="{y - 5:.1f}" text-anchor="middle" '
                f'fill="#6B4C3B" font-size="10">{val}</text>'
            )
        parts.append(
            f'<text x="{x + w / 2:.1f}" y="{H - 6}" text-anchor="middle" fill="#7D5A44" font-size="11">{i + 1}月</text>'
        )
    return f'<svg viewBox="0 0 {W} {H}" class="month-svg">{"".join(parts)}</svg>'


def _load_gallery_thumbs(gallery_dir: str, limit: int = 8) -> tuple[str, int]:
    if not gallery_dir or not os.path.isdir(gallery_dir):
        return "", 0
    files = []
    for pat in ("*.jpg", "*.png", "*.gif"):
        files += glob.glob(os.path.join(gallery_dir, pat))
    files = sorted(files)
    if not files:
        return "", 0

    try:
        from PIL import Image
        has_pil = True
    except ImportError:
        has_pil = False

    photo_tiles = []
    fallback_tiles = []
    for f in files:
        with open(f, "rb") as fp:
            raw = fp.read()
        mime = None
        if raw[:3] == b"\xff\xd8\xff" and raw[-2:] == b"\xff\xd9":
            mime = "jpeg"
        elif raw[:4] == b"\x89PNG" and raw[-2:] == b"\x60\x82":
            mime = "png"
        elif raw[:4] == b"GIF8" and raw[-1:] == b";":
            mime = "gif"
        if not mime:
            continue
        is_photo = is_photo_like(raw)
        if has_pil and mime in ("jpeg", "png"):
            try:
                im = Image.open(io.BytesIO(raw)).convert("RGB")
                im.thumbnail((420, 420))
                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=82, optimize=True)
                raw = buf.getvalue()
                mime = "jpeg"
            except Exception:
                pass
        b64 = base64.b64encode(raw).decode("ascii")
        cap = esc(os.path.basename(f)[:7])
        tile = f'<figure class="gal-item"><img src="data:image/{mime};base64,{b64}" loading="lazy"><figcaption>{cap}</figcaption></figure>'
        if is_photo:
            photo_tiles.append(tile)
            if len(photo_tiles) >= limit:
                break
        elif len(fallback_tiles) < limit:
            fallback_tiles.append(tile)
    chosen = photo_tiles if photo_tiles else fallback_tiles
    return "".join(chosen[:limit]), len(chosen[:limit])


CSS = """
:root{
  --crimson-deep:#4B0D0D;--crimson:#7D1717;--crimson-bright:#A63D24;
  --gold:#D4AF37;--gold-light:#F6E2A3;--paper:#FCF6E8;--paper-card:#FFFDF7;
  --ink:#2B1B17;--muted:#7A5C4D;--hair:#EBDDC4;
  --serif:"Noto Serif SC","Songti SC","SimSun",serif;
  --sans:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
}
*{box-sizing:border-box;margin:0;padding:0}
html,body{height:100%;overflow:hidden;background:var(--crimson-deep);color:var(--ink);font-family:var(--sans);-webkit-font-smoothing:antialiased}
.progress{position:fixed;top:14px;left:50%;transform:translateX(-50%);z-index:100;display:flex;gap:6px;width:min(520px,88vw)}
.progress i{flex:1;height:4px;border-radius:99px;background:rgba(255,255,255,.24);cursor:pointer;transition:background .3s,transform .3s}
.progress i.on{background:var(--gold-light);transform:scaleY(1.3)}
.dots{position:fixed;right:18px;top:50%;transform:translateY(-50%);z-index:100;display:flex;flex-direction:column;gap:10px}
.dots button{width:9px;height:9px;border-radius:50%;border:1px solid rgba(246,226,163,.7);background:transparent;cursor:pointer;transition:all .25s}
.dots button.on{background:var(--gold-light);transform:scale(1.35)}
.deck{height:100dvh;overflow-y:auto;scroll-snap-type:y mandatory;scroll-behavior:smooth}
.deck::-webkit-scrollbar{width:0;height:0}
.slide{min-height:100dvh;scroll-snap-align:start;scroll-snap-stop:always;display:flex;align-items:center;justify-content:center;padding:42px 20px 56px;position:relative;
  background:radial-gradient(900px 520px at 15% 10%,rgba(212,175,55,.16),transparent 60%),
             radial-gradient(700px 480px at 85% 90%,rgba(180,55,35,.35),transparent 60%),
             linear-gradient(160deg,#681212 0%,#460A0A 100%)}
.card{width:min(860px,96vw);background:var(--paper);border-radius:20px;padding:34px 36px;border:1.5px solid rgba(212,175,55,.55);
  box-shadow:0 24px 64px rgba(15,2,2,.45),inset 0 0 0 4px rgba(212,175,55,.14);position:relative;opacity:0;transform:translateY(22px);transition:opacity .65s ease,transform .65s ease}
.slide.active .card{opacity:1;transform:none}
.kicker{font-size:12px;letter-spacing:.28em;color:var(--crimson-bright);font-weight:700;text-transform:uppercase;display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid var(--hair);padding-bottom:10px;margin-bottom:20px}
.kicker span.yr{background:var(--crimson-bright);color:#fff;padding:2px 10px;border-radius:99px;letter-spacing:.12em}
h1,h2{font-family:var(--serif);color:var(--ink)}
.cover-card{text-align:center;padding:48px 34px;background:linear-gradient(180deg,#FFFBF2 0%,#FAF0DA 100%)}
.seal-box{width:88px;height:88px;margin:0 auto 20px;border-radius:14px;background:linear-gradient(145deg,#B83222,#821610);color:#FBEAC2;
  display:flex;flex-direction:column;align-items:center;justify-content:center;font-family:var(--serif);font-size:28px;font-weight:900;
  box-shadow:0 12px 28px rgba(130,22,16,.35),inset 0 0 0 2px rgba(246,226,163,.55);transform:rotate(-5deg)}
.seal-box small{font-size:11px;letter-spacing:.3em;font-weight:400;margin-top:2px}
.cover-card h1{font-size:clamp(28px,4.5vw,44px);font-weight:900;line-height:1.25;margin-bottom:12px}
.cover-sub{font-size:15px;color:var(--muted);line-height:1.9;max-width:560px;margin:0 auto 26px}
.badge-pill{display:inline-block;padding:6px 18px;border-radius:99px;background:#F3E3BE;color:#7A2315;font-weight:700;font-size:13px;border:1px solid rgba(212,175,55,.65);margin-bottom:26px}
.start-btn{border:none;background:linear-gradient(135deg,#A63D24,#7D1717);color:#FFF8E8;padding:12px 28px;border-radius:99px;font-size:14px;font-weight:700;cursor:pointer;letter-spacing:.08em;box-shadow:0 8px 20px rgba(125,23,23,.3)}
.start-btn:hover{transform:translateY(-1px)}
.slide h2{font-size:clamp(22px,3vw,30px);font-weight:900;margin-bottom:8px}
.sub-lead{font-size:14px;color:var(--muted);margin-bottom:20px;line-height:1.7}
.grid-4{display:grid;grid-template-columns:repeat(2,1fr);gap:14px}
.stat-box{background:var(--paper-card);border:1px solid var(--hair);border-radius:14px;padding:18px 20px}
.stat-val{font-size:clamp(26px,3.6vw,36px);font-weight:800;color:var(--crimson-bright);font-variant-numeric:tabular-nums;line-height:1.15}
.stat-lbl{font-size:13px;color:var(--ink);font-weight:600;margin-top:6px}
.stat-note{font-size:12px;color:var(--muted);margin-top:4px}
.two-col{display:grid;grid-template-columns:1fr 1.15fr;gap:20px;align-items:center}
.clock-svg{width:100%;max-width:300px;display:block;margin:0 auto}
.month-svg{width:100%;display:block}
.pill-row{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
.pill{background:#F7ECD5;border:1px solid #E5CFA0;color:#5D3422;padding:5px 12px;border-radius:99px;font-size:12.5px}
.pill b{color:var(--crimson-bright)}
.bar-list{display:flex;flex-direction:column;gap:9px}
.bar-row{display:grid;grid-template-columns:116px 1fr 58px;align-items:center;gap:10px;font-size:13px}
.bar-track{height:10px;background:#EFE4CE;border-radius:99px;overflow:hidden}
.bar-fill{height:100%;background:linear-gradient(90deg,#C84B31,#D4AF37);border-radius:99px}
.tag-cloud{display:flex;flex-wrap:wrap;gap:9px;margin-top:8px}
.tword{background:var(--paper-card);border:1px solid var(--hair);padding:6px 13px;border-radius:99px;font-weight:600;color:var(--ink)}
.tword.hot{background:#A63D24;color:#FFF8E8;border-color:#A63D24}
.tword small{opacity:.75;font-weight:400;margin-left:4px;font-size:11px}
.podium{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-bottom:16px}
.pod{background:var(--paper-card);border:1px solid var(--hair);border-radius:14px;padding:14px 14px;text-align:center}
.pod.p1{border-color:#D4AF37;background:linear-gradient(180deg,#FFFDF3,#FBF0CE)}
.pod .rk{font-size:11px;font-weight:800;letter-spacing:.12em;color:var(--crimson-bright)}
.pod .nm{font-family:var(--serif);font-size:18px;font-weight:900;margin:5px 0}
.pod .cnt{font-size:13px;color:var(--muted);font-variant-numeric:tabular-nums}
.awards-grid{display:grid;grid-template-columns:repeat(2,1fr);gap:10px}
.aw{background:var(--paper-card);border:1px solid var(--hair);border-radius:12px;padding:12px 15px}
.aw .at{font-size:11.5px;color:var(--crimson-bright);font-weight:700;letter-spacing:.08em}
.aw .an{font-size:16px;font-weight:800;margin:3px 0}
.aw .ad{font-size:12px;color:var(--muted)}
.pair-item{display:flex;justify-content:space-between;align-items:center;padding:9px 12px;background:var(--paper-card);border:1px solid var(--hair);border-radius:10px;font-size:13px;margin-bottom:8px}
.pair-item b{color:var(--crimson-bright)}
.quotes-grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.qcard{background:var(--paper-card);border:1px solid var(--hair);border-radius:12px;padding:14px 16px}
.qcard p{font-family:var(--serif);font-size:13.5px;line-height:1.7;color:var(--ink)}
.qcard span{display:block;margin-top:6px;font-size:11.5px;color:var(--muted)}
.gal-mini{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-top:14px}
.gal-item{margin:0}
.gal-item img{width:100%;height:78px;object-fit:cover;border-radius:8px;border:1px solid var(--hair)}
.gal-item figcaption{font-size:10px;color:var(--muted);text-align:center;margin-top:2px}
.poster-box{background:linear-gradient(155deg,#8F1D19,#570E0D);color:#FDF4DF;border-radius:16px;padding:26px 28px;border:1.5px solid rgba(246,226,163,.6)}
.poster-box h3{font-family:var(--serif);font-size:24px;color:#F8E1A0;margin-bottom:6px}
.poster-stats{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:18px 0}
.poster-stats div{background:rgba(255,255,255,.08);padding:12px;border-radius:10px;text-align:center}
.poster-stats b{display:block;font-size:20px;color:#FBE6A2}
.poster-stats span{font-size:11.5px;opacity:.85}
.btn-row{display:flex;gap:12px;flex-wrap:wrap;margin-top:18px;align-items:center}
.btn-gold{border:none;background:linear-gradient(135deg,#F3D58D,#D4AF37);color:#3B140C;padding:11px 22px;border-radius:99px;font-weight:800;font-size:13.5px;cursor:pointer}
.btn-ghost{background:transparent;border:1px solid rgba(246,226,163,.6);color:#FBEAC2;padding:10px 18px;border-radius:99px;font-size:13px;cursor:pointer}
.nav-hint{position:fixed;bottom:14px;left:50%;transform:translateX(-50%);z-index:100;color:rgba(246,226,163,.82);font-size:12px;letter-spacing:.1em;display:flex;gap:14px;align-items:center}
.nav-hint button{background:rgba(255,255,255,.14);border:none;color:#FBEAC2;width:28px;height:28px;border-radius:50%;cursor:pointer;font-size:14px}
@media (max-width:740px){
  .card{padding:22px 18px;max-height:86dvh;overflow-y:auto}
  .grid-4,.two-col,.podium,.awards-grid,.quotes-grid{grid-template-columns:1fr}
  .gal-mini{grid-template-columns:repeat(2,1fr)}
  .dots{display:none}
}
@media (prefers-reduced-motion:reduce){.card{opacity:1;transform:none;transition:none}.deck{scroll-behavior:auto}}
@page{size:A4 landscape;margin:0}
@media print{
  *{-webkit-print-color-adjust:exact!important;print-color-adjust:exact!important}
  html,body,.deck{height:auto!important;overflow:visible!important;scroll-snap-type:none!important;background:#460A0A!important}
  .progress,.dots,.nav-hint,.btn-row,.start-btn{display:none!important}
  .slide{min-height:0!important;height:210mm!important;padding:12mm 14mm!important;break-after:page;page-break-after:always;break-inside:avoid}
  .slide:last-child{break-after:auto;page-break-after:auto}
  .card{opacity:1!important;transform:none!important;max-height:none!important;overflow:visible!important;width:100%!important;padding:24px 28px!important}
  .poster-box{padding:36px 40px!important}
  body.print-lite,body.print-lite .deck,body.print-lite .slide{background:#FCF6E8!important;background-image:none!important}
  body.print-lite .card{box-shadow:none!important;border:2px solid #A63D24!important;background:#FFFDF7!important}
  body.print-lite .poster-box{background:#7D1717!important;background-image:none!important}
}
.yoy-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:14px}
.yoy-card{background:var(--paper-card);border:1px solid var(--hair);border-radius:12px;padding:12px 15px}
.yoy-card .yt{font-size:12px;color:var(--muted);margin-bottom:4px}
.yoy-card .yv{font-size:18px;font-weight:800;color:var(--ink);display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}
.yoy-delta{font-size:12px;padding:1px 8px;border-radius:99px;background:#F3E3BE;color:#7A2315;font-weight:700}
@media (max-width:740px){.yoy-grid{grid-template-columns:1fr}}
"""

JS = """
(function(){
  "use strict";
  var deck=document.getElementById("deck");
  var slides=[].slice.call(document.querySelectorAll(".slide"));
  var prog=document.getElementById("progress");
  var dots=document.getElementById("dots");
  var cur=0;
  slides.forEach(function(_,i){
    var p=document.createElement("i");
    p.onclick=function(){go(i);};
    prog.appendChild(p);
    var d=document.createElement("button");
    d.setAttribute("aria-label","第"+(i+1)+"屏");
    d.onclick=function(){go(i);};
    dots.appendChild(d);
  });
  var pBars=[].slice.call(prog.children);
  var dBtns=[].slice.call(dots.children);
  function animateNums(slide){
    [].slice.call(slide.querySelectorAll("[data-num]")).forEach(function(el){
      if(el.dataset.done)return;
      el.dataset.done="1";
      var target=parseInt(el.dataset.num,10);
      if(isNaN(target)||target<=0)return;
      var start=performance.now(),dur=650;
      function step(now){
        var k=Math.min(1,(now-start)/dur);
        var ease=1-Math.pow(1-k,3);
        el.textContent=Math.round(target*ease).toLocaleString("en-US");
        if(k<1)requestAnimationFrame(step);
      }
      requestAnimationFrame(step);
    });
  }
  function setActive(idx){
    cur=idx;
    slides.forEach(function(s,i){s.classList.toggle("active",i===idx);});
    pBars.forEach(function(b,i){b.classList.toggle("on",i<=idx);});
    dBtns.forEach(function(b,i){b.classList.toggle("on",i===idx);});
    var lb=document.getElementById("slide-idx");
    if(lb)lb.textContent=(idx+1)+" / "+slides.length;
    animateNums(slides[idx]);
  }
  function go(idx){
    idx=Math.max(0,Math.min(slides.length-1,idx));
    slides[idx].scrollIntoView({behavior:"smooth"});
  }
  window.goSlide=go;
  if("IntersectionObserver" in window){
    var io=new IntersectionObserver(function(es){
      es.forEach(function(en){
        if(en.isIntersecting&&en.intersectionRatio>=0.55){
          setActive(slides.indexOf(en.target));
        }
      });
    },{root:deck,threshold:0.55});
    slides.forEach(function(s){io.observe(s);});
  }else{setActive(0);}
  setActive(0);
  document.addEventListener("keydown",function(e){
    if(e.key==="ArrowDown"||e.key==="PageDown"||e.key===" "){e.preventDefault();go(cur+1);}
    else if(e.key==="ArrowUp"||e.key==="PageUp"){e.preventDefault();go(cur-1);}
  });
  var prevBtn=document.getElementById("btn-prev"),nextBtn=document.getElementById("btn-next");
  if(prevBtn)prevBtn.onclick=function(){go(cur-1);};
  if(nextBtn)nextBtn.onclick=function(){go(cur+1);};

  var saveBtn=document.getElementById("btn-save-poster");
  if(saveBtn){
    saveBtn.onclick=function(){
      var dataEl=document.getElementById("poster-meta");
      if(!dataEl)return;
      var M=JSON.parse(dataEl.textContent);
      var cv=document.createElement("canvas");
      cv.width=1080;cv.height=1620;
      var ctx=cv.getContext("2d");
      var grd=ctx.createLinearGradient(0,0,1080,1620);
      grd.addColorStop(0,"#8F1D19");grd.addColorStop(1,"#420A0A");
      ctx.fillStyle=grd;ctx.fillRect(0,0,1080,1620);
      ctx.strokeStyle="rgba(246,226,163,0.6)";ctx.lineWidth=6;
      ctx.strokeRect(42,42,996,1536);
      ctx.fillStyle="#FCF6E8";
      ctx.fillRect(76,76,928,1468);
      ctx.fillStyle="#A63D24";ctx.font="bold 30px sans-serif";
      ctx.fillText("WECHAT MEMOIR · "+M.year+" ANNUAL REPORT",130,170);
      ctx.fillStyle="#2B1B17";ctx.font="bold 64px serif";
      ctx.fillText(M.group_name,130,265);
      ctx.fillStyle="#8C1D18";ctx.fillRect(130,305,160,6);
      ctx.fillStyle="#7A5C4D";ctx.font="32px sans-serif";
      ctx.fillText("年度群格："+M.badge,130,380);
      var cards=[
        ["全年有效消息",M.total_valid.toLocaleString()+" 条"],
        ["累计纯文本",Math.round(M.total_chars/10000)+" 万字"],
        ["活跃天数",M.active_days+" 天"],
        ["参与群友",M.speakers+" 位"],
        ["最热闹整点",String(M.peak_hour).padStart(2,"0")+":00"],
        ["年度巅峰日",M.peak_day+" ("+M.peak_day_cnt+"条)"]
      ];
      cards.forEach(function(it,idx){
        var col=idx%2,row=Math.floor(idx/2);
        var x=130+col*420,y=450+row*200;
        ctx.fillStyle="#F6EBD4";ctx.fillRect(x,y,390,165);
        ctx.fillStyle="#7A5C4D";ctx.font="26px sans-serif";ctx.fillText(it[0],x+28,y+55);
        ctx.fillStyle="#A63D24";ctx.font="bold 42px sans-serif";ctx.fillText(it[1],x+28,y+122);
      });
      ctx.fillStyle="#2B1B17";ctx.font="bold 32px serif";
      ctx.fillText("2026 年度热词："+M.topics.join(" · "),130,1130);
      ctx.fillStyle="#7A5C4D";ctx.font="30px sans-serif";
      ctx.fillText("嘴替表情："+M.emojis.join("  "),130,1200);
      ctx.fillStyle="#8F1D19";ctx.fillRect(130,1265,820,140);
      ctx.fillStyle="#FFF8E8";ctx.font="bold 34px serif";
      ctx.fillText("新年寄语：新岁常相聚，事事皆顺意",170,1345);
      ctx.fillStyle="#7A5C4D";ctx.font="24px sans-serif";
      ctx.fillText("Generated by Wechat-Memoir · 本地离线隐私脱敏生成",130,1485);
      var a=document.createElement("a");
      a.download=M.group_name+"_"+M.year+"年度海报.png";
      a.href=cv.toDataURL("image/png");
      a.click();
    };
  }
})();
"""


def build_annual_html(st: dict, print_lite: bool = False) -> str:
    yr = st["year"]
    yoy = ""
    if st["prev_valid"] > 0:
        diff = (st["total_valid"] - st["prev_valid"]) * 100 / st["prev_valid"]
        sign = "+" if diff >= 0 else ""
        yoy = f"较 {yr - 1} 年 {sign}{diff:.0f}%"
    books = max(st["total_chars"] / 880000, 0.1)

    clock_svg = _svg_clock_24h(st["hours"], st["peak_hour"])
    month_svg = _svg_months(st["months"], st["peak_month"])

    mx_emoji = st["top_emojis"][0][1] if st["top_emojis"] else 1
    emoji_bars = "".join(
        f'<div class="bar-row"><span>{_EMOJI_ICON.get(em, "💬")} [{esc(em)}]</span>'
        f'<div class="bar-track"><div class="bar-fill" style="width:{cnt * 100 // mx_emoji}%"></div></div>'
        f'<span>{cnt:,}</span></div>'
        for em, cnt in st["top_emojis"]
    ) or '<p class="sub-lead">当年暂无内建表情统计</p>'

    topic_pills = "".join(
        f'<span class="tword{" hot" if i < 4 else ""}">{esc(w)}<small>{cnt}</small></span>'
        for i, (w, cnt) in enumerate(st["top_topics"])
    ) or '<span class="tword">日常畅聊</span>'

    podium_html = "".join(
        f'<div class="pod{" p1" if i == 1 else ""}">'
        f'<div class="rk">TOP {i}</div>'
        f'<div class="nm">{esc(sp["name"])}</div>'
        f'<div class="cnt">{sp["count"]:,} 条'
        + (f' · {esc(sp["tag"])}' if sp["tag"] else "")
        + "</div></div>"
        for i, sp in enumerate(st["top_speakers"][:3], 1)
    )
    awards_html = "".join(
        f'<div class="aw"><div class="at">{esc(t)}</div>'
        f'<div class="an">{esc(who)}</div>'
        f'<div class="ad">{esc(val)} · {esc(desc)}</div></div>'
        for t, who, val, desc in st["awards"]
    )

    reply_html = "".join(
        f'<div class="pair-item"><span>{esc(p["a"])} ↔ {esc(p["b"])}</span><b>{p["count"]:,} 次接话</b></div>'
        for p in st["social_replies"]
    ) or '<p class="sub-lead">样本量较少</p>'
    at_html = "".join(
        f'<div class="pair-item"><span>{esc(p["from"])} @ {esc(p["to"])}</span><b>{p["count"]:,} 次</b></div>'
        for p in st["social_ats"]
    ) or '<p class="sub-lead">当年 @ 提及较少</p>'

    quotes_html = "".join(
        f'<div class="qcard"><p>“{esc(q["text"])}”</p><span>—— {esc(q["who"])} · {esc(q["date"])}</span></div>'
        for q in st["quotes"][:4]
    )
    gal_html, gal_cnt = _load_gallery_thumbs(st.get("gallery_dir"), limit=8)
    gal_block = f'<div class="gal-mini">{gal_html}</div>' if gal_cnt else ""
    slides_q_gal = ""
    if quotes_html or gal_block:
        slides_q_gal = f"""
  <section class="slide">
    <div class="card">
      <div class="kicker"><span>ANNUAL MOMENTS · 记忆切片</span><span class="yr">{yr}</span></div>
      <h2>留住这一年的声音与瞬间</h2>
      <p class="sub-lead">挑了几句留在群史里的原话{('，还有 %d 帧抽样记忆画面' % gal_cnt) if gal_cnt else ''}。</p>
      <div class="quotes-grid">{quotes_html}</div>
      {gal_block}
    </div>
  </section>"""

    mc = st["media_counts"]
    media_line = (
        f"图片 {mc.get('image', 0):,} · 表情 {mc.get('emoji', 0):,} · 视频 {mc.get('video', 0):,}"
        if mc else "纯文本热聊的一年"
    )
    poster_meta = json.dumps({
        "group_name": st["group_name"],
        "year": yr,
        "badge": st["persona_badge"],
        "total_valid": st["total_valid"],
        "total_chars": st["total_chars"],
        "active_days": st["active_days"],
        "speakers": st["speakers"],
        "peak_hour": st["peak_hour"],
        "peak_day": st["peak_day"],
        "peak_day_cnt": st["peak_day_cnt"],
        "topics": [w for w, _ in st["top_topics"][:5]],
        "emojis": [f"[{em}]" for em, _ in st["top_emojis"][:3]],
    }, ensure_ascii=False).replace("<", "\\u003c")

    slide_cross_year = ""
    ps = st.get("prev_stats")
    if ps:
        def _delta_badge(cur_v, prev_v):
            if prev_v <= 0:
                return ""
            pct = (cur_v - prev_v) * 100 / prev_v
            s = "+" if pct >= 0 else ""
            return f'<span class="yoy-delta">{s}{pct:.0f}%</span>'

        yoy_cards = "".join([
            f'<div class="yoy-card"><div class="yt">有效消息 ({ps["prev_year"]} → {yr})</div>'
            f'<div class="yv">{ps["prev_valid"]:,} → {st["total_valid"]:,} {_delta_badge(st["total_valid"], ps["prev_valid"])}</div></div>',
            f'<div class="yoy-card"><div class="yt">参与群友 ({ps["prev_year"]} → {yr})</div>'
            f'<div class="yv">{ps["prev_speakers"]} → {st["speakers"]} 位 {_delta_badge(st["speakers"], ps["prev_speakers"])}</div></div>',
            f'<div class="yoy-card"><div class="yt">深夜倾诉 0~5 点 ({ps["prev_year"]} → {yr})</div>'
            f'<div class="yv">{ps["prev_night"]:,} → {st["night_cnt"]:,} {_delta_badge(st["night_cnt"], ps["prev_night"])}</div></div>',
            f'<div class="yoy-card"><div class="yt">百字长文 ({ps["prev_year"]} → {yr})</div>'
            f'<div class="yv">{ps["prev_long"]:,} → {ps["cur_long"]:,} {_delta_badge(ps["cur_long"], ps["prev_long"])}</div></div>',
        ])
        prev_top_str = " · ".join(f"{esc(w)}({c})" for w, c in ps["prev_top_topics"]) or "—"
        cur_top_str = " · ".join(f"{esc(w)}({c})" for w, c in st["top_topics"][:5]) or "—"
        rising_html = "".join(
            f'<span class="tword hot">{esc(w)}<small>{pc}→{cc}</small></span>'
            for w, pc, cc in ps["rising_topics"]
        ) or '<span class="tword">话题结构保持稳定</span>'
        slide_cross_year = f"""
  <section class="slide">
    <div class="card">
      <div class="kicker"><span>CROSS-YEAR · {ps["prev_year"]} vs {yr} 双年对比</span><span class="yr">{yr}</span></div>
      <h2>两年之间，群聊发生了什么变化？</h2>
      <p class="sub-lead">{ps["prev_year"]} 年 Top5 热词：{prev_top_str} → {yr} 年 Top5：{cur_top_str}</p>
      <div class="yoy-grid">{yoy_cards}</div>
      <div class="sub-lead" style="margin-bottom:8px;font-weight:700;color:var(--ink)">{yr} 年升温最快黑马热词</div>
      <div class="tag-cloud">{rising_html}</div>
    </div>
  </section>"""

    body_cls = ' class="print-lite"' if print_lite else ""
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(st["group_name"])} · {yr} 年终群报告</title>
<style>{CSS}</style></head><body{body_cls}>
<div class="progress" id="progress"></div>
<div class="dots" id="dots"></div>
<main class="deck" id="deck">
  <section class="slide active">
    <div class="card cover-card">
      <div class="seal-box">{yr}<small>拾光</small></div>
      <div class="badge-pill">微信拾光 · {yr} 年度记忆特刊</div>
      <h1>{esc(st["group_name"])}</h1>
      <p class="cover-sub">这一年，{st["speakers"]} 位群友在这里留下了 {st["total_valid"]:,} 次回应与陪伴。下滑翻开属于你们的 {yr} 年度群报告。</p>
      <button class="start-btn" onclick="goSlide(1)">开启 {yr} 年度回忆 ↓</button>
    </div>
  </section>

  <section class="slide">
    <div class="card">
      <div class="kicker"><span>CHAPTER 01 · 年度总账</span><span class="yr">{yr}</span></div>
      <h2>这一年，你们在群里聊了多少？</h2>
      <p class="sub-lead">{esc(yoy or f"{yr} 全年活跃记录")} · 媒体记忆：{esc(media_line)}</p>
      <div class="grid-4">
        <div class="stat-box"><div class="stat-val" data-num="{st["total_valid"]}">{st["total_valid"]:,}</div><div class="stat-lbl">年度有效消息（条）</div><div class="stat-note">日均约 {st["avg_per_day"]:,} 条 · 另有系统/拍一拍 {st["total_sys"]:,} 条</div></div>
        <div class="stat-box"><div class="stat-val" data-num="{st["total_chars"]}">{st["total_chars"]:,}</div><div class="stat-lbl">累计输出字数（字）</div><div class="stat-note">约等于 {books:.1f} 套《三体》三部曲总字数</div></div>
        <div class="stat-box"><div class="stat-val" data-num="{st["active_days"]}">{st["active_days"]}</div><div class="stat-lbl">全年活跃天数（天）</div><div class="stat-note">几乎每天都有人在这里接住你的话</div></div>
        <div class="stat-box"><div class="stat-val" data-num="{st["speakers"]}">{st["speakers"]}</div><div class="stat-lbl">年度发言群友（位）</div><div class="stat-note">群年度画像：{esc(st["persona_badge"])}</div></div>
      </div>
    </div>
  </section>
  {slide_cross_year}
  <section class="slide">
    <div class="card">
      <div class="kicker"><span>CHAPTER 02 · 时间节律</span><span class="yr">{yr}</span></div>
      <h2>几点最热闹？哪一天刷屏最猛？</h2>
      <p class="sub-lead">工作日发言占 {st["workday_pct"]}% · 周末占 {100 - st["workday_pct"]}% · 凌晨 00:00~05:00 累计 {st["night_cnt"]:,} 条深夜消息。</p>
      <div class="two-col">
        <div>{clock_svg}</div>
        <div>
          {month_svg}
          <div class="pill-row">
            <span class="pill">最忙月份：<b>{st["peak_month"]} 月</b>（{st["peak_month_cnt"]:,} 条）</span>
            <span class="pill">年度巅峰日：<b>{esc(st["peak_day"])}</b>（{st["peak_day_cnt"]:,} 条）</span>
            <span class="pill">最火整点：<b>{st["peak_hour"]:02d}:00</b>（{st["peak_hour_cnt"]:,} 条）</span>
          </div>
        </div>
      </div>
    </div>
  </section>

  <section class="slide">
    <div class="card">
      <div class="kicker"><span>CHAPTER 03 · 嘴替与热词</span><span class="yr">{yr}</span></div>
      <h2>{yr} 年度表情包与高频热词</h2>
      <p class="sub-lead">打字说不清的情绪交给表情包，聊得最多的话题写进热词榜。</p>
      <div class="two-col">
        <div><div class="bar-list">{emoji_bars}</div></div>
        <div><div class="tag-cloud">{topic_pills}</div></div>
      </div>
    </div>
  </section>

  <section class="slide">
    <div class="card">
      <div class="kicker"><span>CHAPTER 04 · 年度颁奖台</span><span class="yr">{yr}</span></div>
      <h2>是谁撑起了 {yr} 年的群聊温度？</h2>
      <p class="sub-lead">已自动过滤系统/机器人账号并对真名做匿名保护。</p>
      <div class="podium">{podium_html}</div>
      <div class="awards-grid">{awards_html}</div>
    </div>
  </section>

  <section class="slide">
    <div class="card">
      <div class="kicker"><span>CHAPTER 05 · 社交连线</span><span class="yr">{yr}</span></div>
      <h2>年度默契搭子与点名榜</h2>
      <p class="sub-lead">左侧为 90 秒内高频接话组合，右侧为群内真实 @ 呼叫互动次数。</p>
      <div class="two-col">
        <div>{reply_html}</div>
        <div>{at_html}</div>
      </div>
    </div>
  </section>
  {slides_q_gal}
  <section class="slide">
    <div class="card">
      <div class="kicker"><span>FINALE · {yr} 年度群签文</span><span class="yr">{yr}</span></div>
      <div class="poster-box">
        <h3>{esc(st["group_name"])} · {yr} 年度签文</h3>
        <p style="font-size:13.5px;opacity:.92">年度群格：{esc(st["persona_badge"])} · 峰值日 {esc(st["peak_day"])}（{st["peak_day_cnt"]:,} 条）</p>
        <div class="poster-stats">
          <div><b>{st["total_valid"]:,}</b><span>全年有效消息</span></div>
          <div><b>{st["total_chars"] // 10000:,} 万字</b><span>纯文本总量</span></div>
          <div><b>{st["peak_hour"]:02d}:00</b><span>最热闹整点</span></div>
        </div>
        <p style="font-size:14px;line-height:1.85">新岁将至，愿在深圳与四方奔波的每一位老乡：工作顺遂、腰包鼓鼓、周末有山可爬、深夜有人可聊。</p>
        <div class="btn-row">
          <button class="btn-gold" id="btn-save-poster">保存 {yr} 年度海报 (PNG)</button>
          <button class="btn-ghost" onclick="goSlide(0)">回到第一屏 ↑</button>
        </div>
      </div>
    </div>
  </section>
</main>
<div class="nav-hint"><button id="btn-prev" title="上一屏">↑</button><span id="slide-idx">1 / 8</span><button id="btn-next" title="下一屏">↓</button><span>滚轮 / 上下键翻页</span></div>
<script type="application/json" id="poster-meta">{poster_meta}</script>
<script>{JS}</script>
</body></html>"""


def main():
    ap = argparse.ArgumentParser(description="生成大厂风格年度群报告（新年暖红金翻页 H5）")
    ap.add_argument("--group", required=True, help="群名片段（需唯一命中）")
    ap.add_argument("--db", required=True, help="wechat_stats.db 路径")
    ap.add_argument("--year", type=int, default=None, help="统计年份（默认取该群最新消息所在年份）")
    ap.add_argument("--workdir", default=None, help="insights 目录（可选读取 digest.json 的 rename/exclude/quotes）")
    ap.add_argument("--out", default=None, help="输出 HTML 路径，默认 <db目录>/outputs/rendered/<群名>_<年份>年终报告.html")
    ap.add_argument("--pdf", action="store_true", help="同时调用本地 Edge/Chrome 无头导出 PDF 文件")
    ap.add_argument("--print-lite", action="store_true", help="打印轻量模式（纯色纸底、无渐变栅格化，显著减小 PDF 体积）")
    a = ap.parse_args()

    if not os.path.isfile(a.db):
        sys.exit(f"[x] 找不到数据库文件: {a.db}")

    db_dir = os.path.dirname(os.path.abspath(a.db))
    workdir = a.workdir or os.path.join(db_dir, ".workbuddy", "insights")
    conn = sqlite3.connect(a.db)
    conn.row_factory = sqlite3.Row
    room_id, gname = fetch_unique_group(conn, a.group)
    year = a.year or _detect_default_year(conn, room_id)
    safe = safe_group_name(gname)

    digest = {}
    digest_path = os.path.join(workdir, f"{safe}_digest.json")
    if os.path.isfile(digest_path):
        try:
            with open(digest_path, encoding="utf-8") as f:
                digest = json.load(f)
        except Exception as e:
            print(f"[!] 忽略无效 digest.json ({e})，改用纯统计库渲染")

    st = compute_annual_stats(conn, room_id, gname, year, digest)
    conn.close()
    doc = build_annual_html(st, print_lite=a.print_lite)

    out = a.out or os.path.join(db_dir, "outputs", "rendered", f"{safe}_{year}年终报告.html")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)

    hits = privacy_audit(doc, st)
    if hits:
        warn = (
            '<div style="position:fixed;top:0;left:0;right:0;z-index:999;background:#fff3cd;border-bottom:2px solid #A63D24;'
            'color:#7a2e12;padding:10px 16px;font-size:13px">'
            f'<b>⚠️ 隐私审计：检测到 {len(hits)} 个疑似真名未匿名：</b>' + "、".join(hits[:10]) +
            "</div>"
        )
        with open(out, "w", encoding="utf-8") as f:
            f.write(doc.replace("<body>", "<body>" + warn, 1))
        print(f"[!] 隐私审计告警：{len(hits)} 个疑似真名命中（{', '.join(hits[:8])}）")
        sys.exit(1)

    with open(out, "w", encoding="utf-8") as f:
        f.write(doc)
    print(f"OK {out} ({os.path.getsize(out) // 1024} KB, {year}年 {st['total_valid']:,} 条消息, 隐私审计通过 ✅)")
    if a.pdf:
        pdf_out = html_to_pdf(out)
        print(f"OK PDF {pdf_out} ({os.path.getsize(pdf_out) // 1024} KB)")


if __name__ == "__main__":
    main()
