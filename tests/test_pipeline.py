# -*- coding: utf-8 -*-
"""Wechat-Memoir 离线回归测试（基于合成数据库与临时目录，不触碰真实微信数据或 ~/.wxcache）。"""
import hashlib
import json
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(REPO_ROOT, "scripts")
sys.path.insert(0, SCRIPTS_DIR)


def _run_script(script_name, args, cwd=None, env=None):
    return subprocess.run(
        [sys.executable, os.path.join(SCRIPTS_DIR, script_name)] + args,
        cwd=cwd or REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


class TestWechatMemoirPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wm_test_")
        self.dec = os.path.join(self.tmp, "dec")
        self.out = os.path.join(self.tmp, "out")
        os.makedirs(os.path.join(self.dec, "contact"), exist_ok=True)
        os.makedirs(os.path.join(self.dec, "message"), exist_ok=True)
        os.makedirs(os.path.join(self.dec, "hardlink"), exist_ok=True)
        os.makedirs(self.out, exist_ok=True)

        self.room = "123456@chatroom"
        self.gname = "测试拾光群 | Demo"
        md5 = hashlib.md5(self.room.encode()).hexdigest()
        tbl = f"Msg_{md5}"

        # contact.db
        cdb = sqlite3.connect(os.path.join(self.dec, "contact", "contact.db"))
        cdb.executescript("""
            CREATE TABLE contact(username TEXT, nick_name TEXT, remark TEXT);
            CREATE TABLE name2id(username TEXT);
            CREATE TABLE chatroom_member(room_id INTEGER, member_id INTEGER);
        """)
        users = [
            ("wxid_me", "我自己", ""),
            ("wxid_alice", "张三丰", ""),
            ("wxid_bob", "测试Bot(客服)", ""),
            ("legacy_user01", "花名阿明", ""),
            ("wxid_remarked", "花名小星", "罕某"),
            (self.room, self.gname, ""),
        ]
        for u, n, r in users:
            cdb.execute("INSERT INTO contact VALUES(?,?,?)", (u, n, r))
            cdb.execute("INSERT INTO name2id VALUES(?)", (u,))
        room_rid = cdb.execute("SELECT rowid FROM name2id WHERE username=?", (self.room,)).fetchone()[0]
        for u, _, _ in users[:5]:
            mid = cdb.execute("SELECT rowid FROM name2id WHERE username=?", (u,)).fetchone()[0]
            cdb.execute("INSERT INTO chatroom_member VALUES(?,?)", (room_rid, mid))
        cdb.commit()
        cdb.close()

        # hardlink.db
        hdb = sqlite3.connect(os.path.join(self.dec, "hardlink", "hardlink.db"))
        hdb.executescript("""
            CREATE TABLE image_hardlink_info_v4(file_name TEXT, md5 TEXT, file_size INTEGER);
            CREATE TABLE video_hardlink_info_v4(file_name TEXT, md5 TEXT, file_size INTEGER);
            CREATE TABLE file_hardlink_info_v4(file_name TEXT, md5 TEXT, file_size INTEGER);
            INSERT INTO file_hardlink_info_v4 VALUES('测试报告.pdf', 'abc123', 2048000);
        """)
        hdb.commit()
        hdb.close()

        # message_0.db + message_1.db
        import zstandard
        zctx = zstandard.ZstdCompressor()
        base_ts = int(time.time()) - 86400 * 5

        m0 = sqlite3.connect(os.path.join(self.dec, "message", "message_0.db"))
        m0.executescript(f"""
            CREATE TABLE Name2Id(user_name TEXT, is_session INTEGER);
            CREATE TABLE {tbl}(local_type INTEGER, real_sender_id INTEGER, create_time INTEGER, sort_seq INTEGER, message_content BLOB);
        """)
        for u, s in [("wxid_me", 1), ("wxid_alice", 0), ("wxid_bob", 0), ("legacy_user01", 0), ("wxid_remarked", 0)]:
            m0.execute("INSERT INTO Name2Id VALUES(?,?)", (u, s))
        m0.executemany(f"INSERT INTO {tbl} VALUES(?,?,?,?,?)", [
            (1, 1, base_ts, 1, b"Hello everyone, let's test 600519 and \xe8\xb4\xb5\xe5\xb7\x9e\xe8\x8c\x85\xe5\x8f\xb0 today!"),
            (1, 2, base_ts + 60, 2, b"wxid_alice:\n" + ("这是一段超过一百字的长消息用于测试百字长文统计以及人物切片和主题提炼的准确性，包含参数 config.json。" * 2).encode("utf-8")),
            (49, 2, base_ts + 120, 3, zctx.compress(b"wxid_alice:\n<msg><appmsg><title>\xe6\xb5\x8b\xe8\xaf\x95\xe6\x8a\xa5\xe5\x91\x8a.pdf</title><type>6</type><totallen>2048000</totallen></appmsg></msg>")),
            (47, 3, base_ts + 180, 4, zctx.compress(b'wxid_bob:\n<msg><emoji md5="0123456789abcdef0123456789abcdef" len="12345" /></msg>')),
            (43, 4, base_ts + 240, 5, b'legacy_user01:\n<msg><videomsg aeskey="fedcba9876543210fedcba9876543210" playlength="45" length="1048576" /></msg>'),
            (1, 5, base_ts + 260, 6, b"wxid_remarked:\n\xe6\x88\x91\xe6\x98\xaf\xe8\x8a\xb1\xe5\x90\x8d\xe5\xb0\x8f\xe6\x98\x9f"),
            (10000, 1, base_ts + 300, 7, b"system notice"),
        ])
        m0.commit()
        m0.close()

        m1 = sqlite3.connect(os.path.join(self.dec, "message", "message_1.db"))
        m1.executescript(f"""
            CREATE TABLE Name2Id(user_name TEXT, is_session INTEGER);
            CREATE TABLE {tbl}(local_type INTEGER, real_sender_id INTEGER, create_time INTEGER, sort_seq INTEGER, message_content BLOB);
        """)
        for u, s in [("legacy_user01", 0), ("wxid_me", 1)]:
            m1.execute("INSERT INTO Name2Id VALUES(?,?)", (u, s))
        m1.executemany(f"INSERT INTO {tbl} VALUES(?,?,?,?,?)", [
            (1, 2, base_ts + 86400, 1, b"Second day check-in, Thanks:\nthis line starts with Thanks: colon newline!"),
            (1, 1, base_ts + 86500, 2, b"legacy_user01:\n\xe6\x88\x91\xe7\x9c\x8b 000001 \xe5\xb9\xb3\xe5\xae\x89\xe9\x93\xb6\xe8\xa1\x8c\xe4\xb8\x8d\xe9\x94\x99"),
            (3, 1, base_ts + 86600, 3, b'legacy_user01:\n<msg><img aeskey="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" cdnthumbwidth="100" cdnthumbheight="200" /></msg>'),
        ])
        m1.commit()
        m1.close()

        self.db_path = os.path.join(self.out, "wechat_stats.db")
        self.md_path = os.path.join(self.out, "demo.md")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _export_stats_db(self):
        r = _run_script("export_group_md.py", [
            "--dec", self.dec, "--group", "测试拾光群", "--out", self.md_path,
            "--with-zstd", "--sqlite", self.db_path, "--media-index",
        ])
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_01_export_media_and_clean_slices(self):
        self._export_stats_db()
        con = sqlite3.connect(self.db_path)
        media_types = {r[0] for r in con.execute("SELECT media_type FROM media")}
        file_row = con.execute("SELECT file_name, file_size, local_path FROM media WHERE media_type='file'").fetchone()
        con.close()
        self.assertEqual(media_types, {"file", "emoji", "video", "image"})
        self.assertEqual(file_row, ("测试报告.pdf", 2048000, "file:测试报告.pdf"))

        with open(self.md_path, encoding="utf-8") as f:
            md = f.read()
        self.assertIn("Thanks:\nthis line starts with Thanks: colon newline!", md)
        self.assertNotIn("<msg><emoji", md)
        self.assertNotIn("<msg><img", md)

        r2 = _run_script("export_digest_src.py", ["--group", "测试拾光群", "--db", self.db_path])
        self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
        slice_dir = os.path.join(self.out, ".workbuddy", "digest_src", "测试拾光群_Demo")
        files = [f for f in os.listdir(slice_dir) if f.endswith(".txt")]
        self.assertTrue(files)
        with open(os.path.join(slice_dir, files[0]), encoding="utf-8") as f:
            txt = f.read()
        self.assertNotIn("[卡片][链接/文件]", txt)
        self.assertNotIn("[图片][图片]", txt)
        self.assertNotIn("<msg>", txt)

    def test_02_persona_relative_db_and_empty_text(self):
        self._export_stats_db()
        r = _run_script("make_persona_src.py", ["测试拾光群", "--db", "wechat_stats.db"], cwd=self.out)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        anchors = os.path.join(self.out, ".workbuddy", "digest_src", "测试拾光群_Demo", "personas", "_anchors.md")
        self.assertTrue(os.path.isfile(anchors))

        # Empty pure-text messages edge case
        con = sqlite3.connect(self.db_path)
        con.execute("DELETE FROM messages WHERE local_type=1")
        con.commit()
        con.close()
        r_empty = _run_script("make_persona_src.py", ["--group", "测试拾光群", "--db", "wechat_stats.db"], cwd=self.out)
        self.assertEqual(r_empty.returncode, 0, r_empty.stderr + r_empty.stdout)

    def test_03_render_privacy_toc_and_gallery(self):
        self._export_stats_db()
        gal_dir = os.path.join(self.tmp, "gallery")
        os.makedirs(gal_dir, exist_ok=True)
        with open(os.path.join(gal_dir, "2026-12_good.jpg"), "wb") as f:
            f.write(b"\xff\xd8\xff\xe0" + b"X" * 20 + b"\xff\xd9")
        with open(os.path.join(gal_dir, "2026-12_bad.jpg"), "wb") as f:
            f.write(b"wxgf" + b"X" * 20)

        insights = os.path.join(self.out, ".workbuddy", "insights")
        os.makedirs(insights, exist_ok=True)
        digest = {
            "group": self.gname,
            "rename": {"张三丰": "张大侠"},
            "exclude": ["测试Bot(客服)"],
            "themes": [{
                "id": "t1",
                "title": "张三丰的专题",
                "items": [{"no": 1, "title": "条目", "body_html": "<p>张三丰分享</p>"}],
            }],
            "quotes": [{"text": "张三丰说过一句金句", "who": "张三丰", "date": "12-25"}],
            "personas": [{"nick": "张三丰", "msgs": 2, "tag": "骨干", "verdict": "张三丰很热心"}],
            "gallery": {"dir": gal_dir, "count": 5},
            "epilogue_html": "<p>张三丰总结完毕</p>",
        }
        with open(os.path.join(insights, "测试拾光群_Demo_digest.json"), "w", encoding="utf-8") as f:
            json.dump(digest, f, ensure_ascii=False)

        out_html = os.path.join(self.tmp, "page.html")
        r = _run_script("render_group_page.py", ["--group", "测试拾光群", "--db", self.db_path, "--out", out_html])
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        with open(out_html, encoding="utf-8") as f:
            html = f.read()
        self.assertNotIn("张三丰", html)
        self.assertIn("张大侠", html)
        self.assertNotIn("罕某", html)
        self.assertIn("花名小星", html)
        self.assertNotIn('href="#graph"', html)
        self.assertIn('href="#gallery"', html)
        self.assertIn("（1 张 ·", html)

    def test_08_private_remark_audit_catches_rare_surname(self):
        import render_group_page as rgp
        hits = rgp.privacy_audit("<div>发言人：罕某</div>", {
            "_all_nicknames": ["罕某", "花名小星"],
            "_private_remarks": ["罕某"],
            "_privacy_whitelist": set(),
        })
        self.assertEqual(hits, ["罕某"])
        no_hits = rgp.privacy_audit('<img src="data:image/jpeg;base64,ABCdoraXYZ">', {
            "_all_nicknames": [],
            "_private_remarks": ["dora"],
            "_privacy_whitelist": set(),
        })
        self.assertEqual(no_hits, [])

    def test_04_extract_stocks_and_missing_group(self):
        self._export_stats_db()
        cache = os.path.join(self.out, ".workbuddy", "astock_names.json")
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        with open(cache, "w", encoding="utf-8") as f:
            json.dump({"600519": "贵州茅台", "000001": "平安银行"}, f, ensure_ascii=False)

        r_ok = _run_script("extract_stocks.py", ["--group", "测试拾光群", "--db", self.db_path, "--names-cache", cache])
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr + r_ok.stdout)
        self.assertIn("提取完成：2 条提及 / 2 只股票", r_ok.stdout)

        r_miss = _run_script("extract_stocks.py", ["--group", "不存在的群", "--db", self.db_path, "--names-cache", cache])
        self.assertNotEqual(r_miss.returncode, 0)
        self.assertNotIn("NameError", r_miss.stderr)
        self.assertIn("命中 0 个", r_miss.stderr)

    def test_05_decode_image_no_cache_and_v2(self):
        from Crypto.Cipher import AES
        fake_home = os.path.join(self.tmp, "home")
        cache_file = os.path.join(fake_home, ".wxcache", "image_key.json")
        os.makedirs(os.path.dirname(cache_file), exist_ok=True)
        with open(cache_file, "w", encoding="utf-8") as f:
            json.dump({"aes_key": "0000000000000000", "xor_key": 0}, f)

        code = 123456
        wxid = "wxid_test_0001"
        aes_key = hashlib.md5(f"{code}wxid_test".encode()).hexdigest()[:16].encode()
        xor_key = code & 0xFF
        fake_jpg = b"\xff\xd8\xff\xe0" + b"A" * 60 + b"\xff\xd9"
        aes_part = AES.new(aes_key, AES.MODE_ECB).encrypt(fake_jpg[:32])
        xor_part = bytes(b ^ xor_key for b in fake_jpg[32:])
        v2_dat = b"\x07\x08V2\x08\x07" + struct.pack("<II", 32, len(xor_part)) + b"\x00" + aes_part + b"\x00" * 16 + xor_part
        dat_path = os.path.join(self.tmp, "img.dat")
        out_jpg = os.path.join(self.tmp, "out.jpg")
        with open(dat_path, "wb") as f:
            f.write(v2_dat)

        env = os.environ.copy()
        env["USERPROFILE"] = fake_home
        env["HOME"] = fake_home
        r = _run_script("decode_image.py", [
            "decrypt", "--dat", dat_path, "--out", out_jpg,
            "--code", str(code), "--wxid", wxid, "--no-cache",
        ], env=env)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        with open(out_jpg, "rb") as f:
            self.assertEqual(f.read(), fake_jpg)

    @unittest.skipUnless(sys.platform == "win32", "Windows CNG bcrypt only")
    def test_06_bcrypt_session_roundtrip(self):
        from Crypto.Cipher import AES
        import wcdb_key_tool_windows as wkt
        key = b"K" * 32
        iv = b"I" * 16
        plain = b"SQLiteTestBlock!" * 250  # 4000 bytes
        cipher = AES.new(key, AES.MODE_CBC, iv=iv).encrypt(plain)
        with wkt._AesCbcSession(key) as sess:
            self.assertEqual(sess.decrypt(iv, cipher), plain)
            self.assertEqual(sess.decrypt(iv, cipher), plain)

    def test_07_render_annual_report(self):
        self._export_stats_db()
        insights = os.path.join(self.out, ".workbuddy", "insights")
        os.makedirs(insights, exist_ok=True)
        with open(os.path.join(insights, "测试拾光群_Demo_digest.json"), "w", encoding="utf-8") as f:
            json.dump({
                "group": self.gname,
                "rename": {"张三丰": "张大侠"},
                "exclude": ["测试Bot(客服)"],
                "quotes": [{"text": "张三丰的金句", "who": "张三丰", "date": "12-25"}],
            }, f, ensure_ascii=False)
        out_html = os.path.join(self.tmp, "annual.html")
        r = _run_script("render_annual_report.py", [
            "--group", "测试拾光群", "--db", self.db_path, "--out", out_html,
        ])
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        with open(out_html, encoding="utf-8") as f:
            html = f.read()
        self.assertNotIn("张三丰", html)
        self.assertIn("张大侠", html)
        self.assertNotIn("罕某", html)
        self.assertIn("花名小星", html)
        self.assertIn("btn-save-poster", html)

    def test_09_photo_filter_and_cross_year_print_lite(self):
        import common
        import io
        from PIL import Image
        # 白底截图应被过滤
        shot = Image.new("RGB", (600, 800), (255, 255, 255))
        buf1 = io.BytesIO()
        shot.save(buf1, format="JPEG")
        self.assertFalse(common.is_photo_like(buf1.getvalue()))
        # 渐变丰富照片应放行
        photo = Image.new("RGB", (400, 300))
        photo.putdata([((x * 3) % 200, (y * 5) % 200, ((x + y) * 2) % 200)
                       for y in range(300) for x in range(400)])
        buf2 = io.BytesIO()
        photo.save(buf2, format="JPEG")
        self.assertTrue(common.is_photo_like(buf2.getvalue()))

        # 验证跨年对比板块与 --print-lite
        self._export_stats_db()
        con = sqlite3.connect(self.db_path)
        prev_ts = int(time.time()) - 86400 * 370
        prev_rows = [
            (self.room, prev_ts + i * 60, "wxid_alice", 1, 0, "深圳 上班 加油 爬山")
            for i in range(110)
        ]
        con.executemany("INSERT INTO messages VALUES(?,?,?,?,?,?)", prev_rows)
        con.commit()
        con.close()
        out_html = os.path.join(self.tmp, "annual_yoy.html")
        r = _run_script("render_annual_report.py", [
            "--group", "测试拾光群", "--db", self.db_path, "--out", out_html, "--print-lite",
        ])
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        with open(out_html, encoding="utf-8") as f:
            html = f.read()
        self.assertIn('class="print-lite"', html)
        self.assertIn("CROSS-YEAR", html)
        self.assertEqual(html.count("CROSS-YEAR"), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
