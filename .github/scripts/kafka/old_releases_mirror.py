#!/usr/bin/env python3
"""把 image 裡先抓好的舊版 Kafka 當成 KAFKA_MIRROR 給 ducker 的 Dockerfile 下載。

用法: old_releases_mirror.py <目錄> [port]
目錄裡有的檔案直接給，沒有的 (例如剛發行的新版) 轉去原本的 S3 拿，所以 image 舊了也只是變慢，不會壞。
只聽 127.0.0.1。
"""
import http.server
import os
import re
import shutil
import sys
import urllib.error
import urllib.request

UPSTREAM = "https://s3-us-west-2.amazonaws.com/kafka-packages/"
root = sys.argv[1]
port = int(sys.argv[2]) if len(sys.argv) > 2 else 8099


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        name = self.path.lstrip("/")
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", name):
            return self.send_error(404)
        try:
            path = os.path.join(root, name)
            if os.path.isfile(path):
                src, size = open(path, "rb"), os.path.getsize(path)
            else:
                print(f"image 裡沒有 {name}，改從 S3 下載", flush=True)
                src = urllib.request.urlopen(UPSTREAM + name, timeout=60)
                size = src.headers["Content-Length"]
        except urllib.error.HTTPError as e:
            return self.send_error(e.code)
        except OSError as e:
            return self.send_error(502, str(e))
        with src:
            self.send_response(200)
            if size:
                self.send_header("Content-Length", str(size))
            self.end_headers()
            shutil.copyfileobj(src, self.wfile, 1 << 20)

    def log_message(self, *args):
        pass


http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
