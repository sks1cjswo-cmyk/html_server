#!/usr/bin/env python3
"""
HTML Share - resources 폴더에 모아둔 HTML·PDF·이미지·영상 등을 메뉴로 보여주고, 같은 네트워크의 다른 사람이
http://<내 IP>:<포트> 로 접속해서 볼 수 있게 해주는 서버.

- 표준 라이브러리만 사용 (pip 설치 불필요, Python 3.8+)
- resources 폴더(하위 폴더 포함)의 HTML/PDF/이미지/영상/음성/텍스트를 자동 감지 → 메뉴에 목록 표시
- "_"로 시작하는 폴더(예: _assets)는 메뉴에 안 나오고 서빙만 됨 → 페이지용 css/js/이미지 보관용
- 파일을 추가/삭제하면 메뉴가 자동 갱신 (10초 주기)
- HTML이 참조하는 css/js/이미지도 상대경로로 함께 서빙
- 선택: 비밀번호 보호 (--password)

사용법:
    python server.py                      # 기본: 포트 8000, ./resources 폴더
    python server.py --port 9000
    python server.py --dir "D:\\my_pages"
    python server.py --password 1234      # 접속 시 비밀번호 요구 (아이디는 아무거나)
"""
import argparse
import base64
import hmac
import html
import json
import mimetypes
import posixpath
import re
import shutil
import socket
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HTML_EXTS = {".html", ".htm"}
KINDS = {
    "html": HTML_EXTS,
    "pdf": {".pdf"},
    "image": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico"},
    "video": {".mp4", ".webm", ".mov"},
    "audio": {".mp3", ".wav", ".ogg", ".m4a"},
    "text": {".txt", ".md", ".csv", ".json", ".log"},
}
EXT_KIND = {e: k for k, exts in KINDS.items() for e in exts}
TITLE_RE = re.compile(rb"<title[^>]*>(.*?)</title>", re.I | re.S)

# Windows 레지스트리 때문에 MIME 타입이 틀리게 나오는 경우 방지
for ext, mt in {
    ".js": "application/javascript", ".mjs": "application/javascript",
    ".css": "text/css", ".json": "application/json", ".svg": "image/svg+xml",
    ".wasm": "application/wasm", ".webp": "image/webp", ".woff2": "font/woff2",
    ".md": "text/plain", ".log": "text/plain", ".csv": "text/plain", ".mov": "video/mp4", ".m4a": "audio/mp4",
}.items():
    mimetypes.add_type(mt, ext)

CONFIG = {"root": None, "user": "", "password": ""}


def scan_files():
    root = CONFIG["root"]
    items = []
    for p in root.rglob("*"):
        try:
            rel_parts = p.relative_to(root).parts
        except ValueError:
            continue
        if any(part.startswith(".") for part in rel_parts):
            continue  # 숨김 파일/폴더 제외
        if any(part.startswith("_") for part in rel_parts[:-1]):
            continue  # _assets 같은 리소스 폴더는 메뉴에서 제외
        kind = EXT_KIND.get(p.suffix.lower())
        if not (kind and p.is_file()):
            continue
        rel = p.relative_to(root).as_posix()
        title = ""
        try:
            m = None
            if kind == "html":
                with open(p, "rb") as f:
                    m = TITLE_RE.search(f.read(65536))
            if m:
                raw = m.group(1)
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    text = raw.decode("cp949", "replace")
                title = " ".join(html.unescape(text).split())
            st = p.stat()
        except OSError:
            continue
        items.append({
            "path": rel,
            "title": title or p.name,
            "kind": kind,
            "folder": posixpath.dirname(rel),
            "mtime": int(st.st_mtime),
            "size": st.st_size,
        })
    items.sort(key=lambda x: (x["folder"].lower(), x["title"].lower()))
    return items


class Handler(BaseHTTPRequestHandler):
    server_version = "HtmlShare/1.0"

    def log_message(self, fmt, *args):
        sys.stdout.write("[%s] %s - %s\n" % (self.log_date_time_string(), self.client_address[0], fmt % args))

    # ---------- 공통 ----------
    def _send(self, code, body, ctype, nocache=False):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if nocache:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _text(self, code, msg):
        self._send(code, msg.encode("utf-8"), "text/plain; charset=utf-8")

    def _auth_ok(self):
        if not CONFIG["password"]:
            return True
        h = self.headers.get("Authorization", "")
        if h.startswith("Basic "):
            try:
                user, _, pw = base64.b64decode(h[6:]).decode("utf-8").partition(":")
                user_ok = (not CONFIG["user"]) or hmac.compare_digest(user, CONFIG["user"])
                if user_ok and hmac.compare_digest(pw, CONFIG["password"]):
                    return True
            except Exception:
                pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="HTML Share", charset="UTF-8"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    # ---------- 라우팅 ----------
    def do_GET(self):
        if not self._auth_ok():
            return
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)

        if path in ("/", "/index.html"):
            return self._send(200, INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8", nocache=True)
        if path == "/api/list":
            body = json.dumps({"items": scan_files()}, ensure_ascii=False).encode("utf-8")
            return self._send(200, body, "application/json; charset=utf-8", nocache=True)
        if path.startswith("/files/"):
            return self._serve_file(path[len("/files/"):])
        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        self._text(404, "Not found")

    do_HEAD = do_GET

    def _serve_file(self, rel):
        root = CONFIG["root"]
        if any(part.startswith(".") for part in Path(rel).parts):
            return self._text(404, "Not found")
        target = (root / rel).resolve()
        try:
            target.relative_to(root)  # 폴더 밖 접근(../) 차단
        except ValueError:
            return self._text(403, "Forbidden")
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            return self._text(404, "Not found")

        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if target.suffix.lower() in HTML_EXTS:
            # UTF-8 파일이면 charset 명시 (한글 깨짐 방지), 아니면 파일 내 meta charset에 맡김
            try:
                with open(target, "rb") as f:
                    f.read().decode("utf-8")
                ctype = "text/html; charset=utf-8"
            except UnicodeDecodeError:
                ctype = "text/html"
        elif ctype in ("text/css", "application/javascript", "application/json", "text/plain", "text/csv"):
            ctype += "; charset=utf-8"

        try:
            size = target.stat().st_size
            with open(target, "rb") as f:
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                if self.command != "HEAD":
                    shutil.copyfileobj(f, self.wfile)
        except (ConnectionError, BrokenPipeError):
            pass
        except OSError:
            self._text(500, "Read error")


def lan_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # 실제로 패킷을 보내지 않음, 기본 인터페이스 IP 확인용
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith("127."))


def main():
    here = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description="HTML 파일 공유 서버")
    ap.add_argument("--port", type=int, default=8000, help="포트 (기본 8000)")
    ap.add_argument("--dir", default=str(here / "resources"), help="공유할 파일을 모아둘 폴더 (기본 ./resources)")
    ap.add_argument("--bind", default="0.0.0.0", help="바인드 주소 (기본 0.0.0.0 = 외부 접속 허용)")
    ap.add_argument("--password", default="", help="설정 시 접속할 때 비밀번호 요구")
    ap.add_argument("--user", default="", help="아이디 (비우면 아무 아이디나 허용)")
    args = ap.parse_args()

    root = Path(args.dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    CONFIG.update(root=root, user=args.user, password=args.password)

    try:
        httpd = ThreadingHTTPServer((args.bind, args.port), Handler)
    except OSError as e:
        print(f"[오류] 포트 {args.port}을(를) 열 수 없어요: {e}\n  → --port 9000 처럼 다른 포트로 실행해 보세요.")
        sys.exit(1)

    n = len(scan_files())
    print("=" * 56)
    print("  HTML Share 서버 실행 중")
    print(f"  폴더 : {root}  (파일 {n}개)")
    print(f"  내 PC : http://localhost:{args.port}")
    for ip in lan_ips():
        print(f"  공유 주소 : http://{ip}:{args.port}")
    print(f"  비밀번호 : {'설정됨' if args.password else '없음 (누구나 접속 가능)'}")
    print("  종료 : Ctrl + C")
    print("=" * 56)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n서버를 종료합니다.")
        httpd.server_close()


INDEX_HTML = r"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>HTML Share</title>
<style>
  :root{--bg:#f6f6f4;--panel:#fff;--line:#e4e4e0;--text:#1f1f1d;--muted:#777570;--accent:#2f5bd3;--accent-bg:#e9eefb}
  @media (prefers-color-scheme:dark){:root{--bg:#18181a;--panel:#1f1f22;--line:#2e2e33;--text:#ececec;--muted:#9a9aa0;--accent:#8aa8ff;--accent-bg:#26304a}}
  *{box-sizing:border-box}
  body{margin:0;font-family:-apple-system,"Segoe UI","Malgun Gothic","Apple SD Gothic Neo",sans-serif;background:var(--bg);color:var(--text)}
  .wrap{max-width:960px;margin:0 auto;padding:40px 20px 60px}
  header{display:flex;align-items:baseline;gap:10px;margin-bottom:18px}
  h1{font-size:24px;margin:0}
  #count{color:var(--muted);font-size:14px}
  .tools{display:flex;gap:8px;margin-bottom:24px}
  #q{flex:1;padding:12px 14px;border:1px solid var(--line);border-radius:10px;background:var(--panel);color:var(--text);font-size:15px;outline:none}
  #q:focus{border-color:var(--accent)}
  select{padding:0 10px;border:1px solid var(--line);border-radius:10px;background:var(--panel);color:var(--text);font-size:14px}
  h2{font-size:13px;color:var(--muted);font-weight:600;margin:28px 2px 10px}
  .grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:10px}
  .card{display:flex;gap:12px;align-items:center;padding:14px;background:var(--panel);border:1px solid var(--line);border-radius:12px;text-decoration:none;color:inherit;transition:border-color .12s,transform .12s}
  .card:hover{border-color:var(--accent);transform:translateY(-1px)}
  .ic{font-size:26px;width:40px;height:40px;display:flex;align-items:center;justify-content:center;background:var(--accent-bg);border-radius:10px;flex-shrink:0}
  .tx{min-width:0}
  .t{font-size:15px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .m{font-size:12px;color:var(--muted);margin-top:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .empty{color:var(--muted);text-align:center;padding:60px 0;line-height:1.7}
</style>
</head>
<body>
<div class="wrap">
  <header><h1>📄 HTML Share</h1><span id="count"></span></header>
  <div class="tools">
    <input id="q" type="search" placeholder="제목·파일명 검색" autocomplete="off">
    <select id="sort"><option value="name">이름순</option><option value="new">최신순</option></select>
  </div>
  <div id="list"></div>
</div>
<script>
const $ = s => document.querySelector(s);
const ICON = {html:"🌐", pdf:"📕", image:"🖼️", video:"🎬", audio:"🎵", text:"📝"};
const fileUrl = p => "/files/" + p.split("/").map(encodeURIComponent).join("/");
const fmt = t => new Date(t*1000).toLocaleString("ko-KR",{year:"2-digit",month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"});
let items = [], lastSig = "";
try { $("#sort").value = localStorage.getItem("hs-sort") || "name"; } catch(e) {}

async function load(){
  try{
    const r = await fetch("/api/list",{cache:"no-store"});
    const d = await r.json();
    const sig = JSON.stringify(d.items);
    if(sig !== lastSig){ lastSig = sig; items = d.items; render(); }
  }catch(e){ $("#count").textContent = "· 서버 연결 끊김"; }
}

function render(){
  const q = $("#q").value.trim().toLowerCase();
  const byNew = $("#sort").value === "new";
  const list = $("#list"); list.innerHTML = "";
  let shown = items.filter(it => !q || it.title.toLowerCase().includes(q) || it.path.toLowerCase().includes(q));
  $("#count").textContent = shown.length + "개";
  if(!items.length){ list.innerHTML = '<p class="empty">아직 파일이 없어요.<br>서버의 resources 폴더에 파일을 넣으면 자동으로 나타나요.</p>'; return; }
  if(!shown.length){ list.innerHTML = '<p class="empty">검색 결과가 없어요.</p>'; return; }
  if(byNew){ shown = [...shown].sort((a,b) => b.mtime - a.mtime); }
  const groups = new Map();
  for(const it of shown){ const k = byNew ? "" : (it.folder || ""); if(!groups.has(k)) groups.set(k, []); groups.get(k).push(it); }
  for(const [folder, arr] of groups){
    if(folder){ const h = document.createElement("h2"); h.textContent = "📁 " + folder; list.appendChild(h); }
    const grid = document.createElement("div"); grid.className = "grid";
    for(const it of arr){
      const a = document.createElement("a"); a.className = "card"; a.href = fileUrl(it.path); a.title = it.path;
      const ic = document.createElement("div"); ic.className = "ic"; ic.textContent = ICON[it.kind] || "📄";
      const tx = document.createElement("div"); tx.className = "tx";
      const t = document.createElement("div"); t.className = "t"; t.textContent = it.title;
      const m = document.createElement("div"); m.className = "m"; m.textContent = (byNew && it.folder ? it.folder + "/" : "") + it.path.split("/").pop() + " · " + fmt(it.mtime);
      tx.append(t, m); a.append(ic, tx); grid.appendChild(a);
    }
    list.appendChild(grid);
  }
}

$("#q").oninput = render;
$("#sort").onchange = () => { try { localStorage.setItem("hs-sort", $("#sort").value); } catch(e) {} render(); };
load();
setInterval(load, 10000);
</script>
</body>
</html>
"""

if __name__ == "__main__":
    main()
