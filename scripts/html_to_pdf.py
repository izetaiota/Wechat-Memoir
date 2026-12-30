# -*- coding: utf-8 -*-
r"""html_to_pdf.py — 将已生成的群刊或年终报告 HTML 批量转换为 PDF（调用本地 Edge/Chrome 无头打印）。

用法:
  python scripts/html_to_pdf.py "D:\微信群导出\outputs\rendered\*.html"
  python scripts/html_to_pdf.py "D:\微信群导出\outputs\rendered\群名_2026年终报告.html" --out "D:\导出\年报.pdf"
"""
import argparse
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import html_to_pdf


def main():
    ap = argparse.ArgumentParser(description="将群刊 / 年终报告 HTML 转为 PDF")
    ap.add_argument("inputs", nargs="+", help="HTML 文件路径或通配符（如 outputs/rendered/*.html）")
    ap.add_argument("--out", default=None, help="指定单个输出 PDF 路径（仅输入 1 个文件时有效）")
    args = ap.parse_args()

    files = []
    for pat in args.inputs:
        matched = sorted(glob.glob(pat))
        if matched:
            files.extend(matched)
        elif os.path.isfile(pat):
            files.append(pat)
    files = [f for f in dict.fromkeys(files) if f.lower().endswith((".html", ".htm"))]
    if not files:
        sys.exit("[x] 未找到匹配的 HTML 文件")
    if args.out and len(files) != 1:
        sys.exit("[x] 指定 --out 时只能输入 1 个 HTML 文件")

    for src in files:
        out_pdf = html_to_pdf(src, args.out)
        print(f"OK {out_pdf} ({os.path.getsize(out_pdf) // 1024} KB)")


if __name__ == "__main__":
    main()
