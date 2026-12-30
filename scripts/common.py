# -*- coding: utf-8 -*-
"""Wechat-Memoir 跨脚本公共工具（群名清洗、群定位、微信数据目录探测）。"""
import glob
import os
import re
import subprocess
import sys

PREFIX_RE = re.compile(r"^\[类型\d+\]\s*")


def safe_group_name(name: str) -> str:
    """将群名转为安全目录/文件片段（剥去首尾下划线，兼容 emoji 群名）。"""
    return re.sub(r"[^\w\u4e00-\u9fff-]+", "_", name or "").strip("_") or "group"


def fetch_unique_group(conn, frag: str):
    """在 stats.db groups 表按片段唯一匹配群，返回 (room_id, name)。"""
    rows = conn.execute("SELECT room_id, name FROM groups").fetchall()
    hits = [r for r in rows if frag in (r["name"] or "")] if frag else rows
    if len(hits) != 1:
        names = " / ".join(r["name"] for r in rows)
        sys.exit(f"[x] 群名片段『{frag}』命中 {len(hits)} 个，需唯一。可选: {names}")
    return hits[0]["room_id"], hits[0]["name"]


def _read_text_auto(path: str) -> str:
    with open(path, "rb") as f:
        b = f.read()
    for enc in ("utf-8", "utf-16-le", "gbk"):
        try:
            return b.decode(enc)
        except Exception:
            continue
    return b.decode("utf-8", errors="replace")


def find_wechat_install_dirs() -> list[str]:
    """返回运行中 Weixin.exe 的安装目录列表。"""
    dirs = []
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-Process -Name Weixin -ErrorAction SilentlyContinue | "
             "Select-Object -First 1 -ExpandProperty Path)"],
            capture_output=True, text=True, timeout=30).stdout.strip()
        if out and os.path.isfile(out):
            dirs.append(os.path.dirname(out))
    except Exception:
        pass
    return dirs


def html_to_pdf(html_path: str, pdf_path: str | None = None) -> str:
    """调用本地 Edge/Chrome 无头打印将单文件 HTML 导出为 PDF。"""
    abs_html = os.path.abspath(html_path)
    if not pdf_path:
        pdf_path = os.path.splitext(abs_html)[0] + ".pdf"
    abs_pdf = os.path.abspath(pdf_path)
    os.makedirs(os.path.dirname(abs_pdf), exist_ok=True)
    browser = None
    for cand in (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ):
        if os.path.isfile(cand):
            browser = cand
            break
    if not browser:
        raise RuntimeError("未找到 Edge 或 Chrome 浏览器，无法自动导出 PDF")
    from pathlib import Path
    import tempfile
    uri = Path(abs_html).as_uri()
    with tempfile.TemporaryDirectory(prefix="wm_pdf_") as profile_dir:
        r = subprocess.run(
            [
                browser,
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--no-pdf-header-footer",
                f"--user-data-dir={profile_dir}",
                f"--print-to-pdf={abs_pdf}",
                uri,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
    if r.returncode != 0 or not os.path.isfile(abs_pdf):
        raise RuntimeError(f"PDF 导出失败 (exit={r.returncode}): {r.stderr or r.stdout}")
    return abs_pdf


def is_photo_like(raw_bytes: bytes) -> bool:
    """启发式区分真实摄影/日常照片与白底文字截图/长条通知图（需 Pillow，缺省时放行）。"""
    try:
        from collections import Counter
        import io
        from PIL import Image
    except ImportError:
        return True
    try:
        im = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
    except Exception:
        return False
    w, h = im.size
    if min(w, h) < 120 or max(w / max(h, 1), h / max(w, 1)) > 2.4:
        return False
    sm = im.resize((64, 64))
    px = list(sm.get_flattened_data() if hasattr(sm, "get_flattened_data") else sm.getdata())
    n = len(px) or 1
    white_ratio = sum(1 for r, g, b in px if r >= 235 and g >= 235 and b >= 235) / n
    if white_ratio > 0.34:
        return False
    top1 = Counter((r >> 4, g >> 4, b >> 4) for r, g, b in px).most_common(1)[0][1] / n
    return not (white_ratio > 0.20 and top1 > 0.35)


def detect_wechat_db_dir(log_fn=None) -> tuple[str | None, str | None]:
    """自动探测 db_storage：ini -> 数据根目录 -> xwechat_files/<wxid>/db_storage。"""
    ini_dirs = [os.path.join(d, "xwechat", "config") for d in find_wechat_install_dirs()]
    for env in ("APPDATA", "LOCALAPPDATA"):
        v = os.environ.get(env)
        if v:
            ini_dirs.append(os.path.join(v, "Tencent", "xwechat", "config"))

    roots = []
    seen_roots = set()
    for idir in ini_dirs:
        for ini in glob.glob(os.path.join(idir, "*.ini")):
            try:
                t = _read_text_auto(ini)
            except Exception:
                continue
            for ln in t.splitlines():
                s = ln.strip()
                if "=" in s:
                    s = s.split("=", 1)[1].strip()
                s = s.strip('"').strip("'").rstrip("\\")
                if len(s) == 2 and s[1] == ":":
                    s = s + os.sep
                if len(s) >= 3 and s[1] == ":" and os.path.isdir(s) \
                        and os.path.isdir(os.path.join(s, "xwechat_files")):
                    norm = os.path.normcase(os.path.abspath(s))
                    if norm not in seen_roots:
                        seen_roots.add(norm)
                        roots.append((s, ini))
    if not roots:
        return None, f"未在 ini 中找到数据根目录（已查: {ini_dirs}）"

    cands = []
    chosen_root = None
    chosen_ini = None
    for root, ini in roots:
        found = sorted(glob.glob(os.path.join(root, "xwechat_files", "*", "db_storage")))
        found = [c for c in found if os.path.isdir(c)]
        if found:
            cands = found
            chosen_root, chosen_ini = root, ini
            break
    if not cands:
        return None, f"{roots[0][0]} 下没有 xwechat_files/*/db_storage"
    if log_fn:
        log_fn(f"  [i] 数据根目录: {chosen_root}   (来源 {os.path.basename(chosen_ini)})")
    if len(cands) > 1:
        cands.sort(key=lambda c: -len(glob.glob(os.path.join(c, "**", "*.db"), recursive=True)))
        if log_fn:
            log_fn(f"  [i] 发现 {len(cands)} 个账号目录，取消息库最多的: {os.path.basename(os.path.dirname(cands[0]))}")
    return cands[0], None
