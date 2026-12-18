#!/usr/bin/env python3
"""
HTML Share - resources 폴더에 모아둔 HTML·PDF·이미지·영상 등을 메뉴로 보여주고, 같은 네트워크의 다른 사람이
http://<내 IP>:<포트> 로 접속해서 볼 수 있게 해주는 서버.

- 표준 라이브러리만 사용 (pip 설치 불필요, Python 3.8+)
- resources 폴더(하위 폴더 포함)의 HTML/PDF/이미지/영상/음성/텍스트를 자동 감지 → 메뉴에 목록 표시
- "_"로 시작하는 폴더(예: _assets)는 메뉴에 안 나오고 서빙만 됨 → 페이지용 css/js/이미지 보관용
- 파일을 추가/삭제하면 메뉴가 자동 갱신 (10초 주기)
- HTML이 참조하는 css/js/이미지도 상대경로로 함께 서빙
- 마크다운(.md)은 보기 좋게 렌더링해서 표시 (원문은 주소 뒤 ?raw=1)
- 선택: 비밀번호 보호 (--password) — 접속하면 비밀번호 입력 화면이 뜸

사용법:
    python server.py                      # 기본: 포트 8000, ./resources 폴더
    python server.py --port 9000
    python server.py --dir "D:\\my_pages"
    python server.py --password 1234      # 접속 시 비밀번호 화면 표시
"""
import argparse
import hashlib
import hmac
import html
import json
import mimetypes
import posixpath
import re
import shutil
import socket
import sys
import time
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

CONFIG = {"root": None, "password": ""}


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


# ---------------------------------------------------------------------------
# 마크다운 → HTML (외부 패키지 없이 동작하는 간단한 렌더러)
# 지원: 제목, 굵게/기울임/취소선, 인라인 코드, 코드 블록(```), 링크, 이미지,
#       글머리/번호 목록(중첩), 체크리스트, 인용문, 표(정렬 포함), 구분선
# ---------------------------------------------------------------------------
MD_LIST_RE = re.compile(r"^( *)([-*+]|\d{1,9}[.)])[ \t]+(.*)$")
MD_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*([\w+#.-]*)")
MD_HEAD_RE = re.compile(r"^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
MD_HR_RE = re.compile(r"^ {0,3}([-*_])(\s*\1){2,}\s*$")
MD_TSEP_RE = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$")
MD_CODE_SPAN = re.compile(r"(`+)(.+?)\1")


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _safe_url(url):
    url = url.strip()
    if re.match(r"^\s*(javascript|vbscript|data):", url, re.I) and not url.lower().startswith("data:image/"):
        return "#"
    return url.replace('"', "%22")


def md_inline(s):
    keep = []

    def stash(html_piece):
        keep.append(html_piece)
        return "\x00%d\x00" % (len(keep) - 1)

    s = MD_CODE_SPAN.sub(lambda m: stash("<code>" + html.escape(m.group(2).strip()) + "</code>"), s)
    s = re.sub(r"\\([\\`*_{}\[\]()#+\-.!|~>])", lambda m: stash(html.escape(m.group(1))), s)
    s = html.escape(s, quote=False)
    s = re.sub(r'!\[([^\]]*)\]\(\s*([^)\s]+)(?:\s+"([^"]*)")?\s*\)',
               lambda m: stash('<img src="%s" alt="%s">' % (_safe_url(m.group(2)), m.group(1).replace('"', "&quot;"))), s)
    s = re.sub(r'\[([^\]]+)\]\(\s*([^)\s]+)(?:\s+"([^"]*)")?\s*\)',
               lambda m: stash('<a href="%s">' % _safe_url(m.group(2))) + m.group(1) + stash("</a>"), s)
    s = re.sub(r"&lt;(https?://[^\s&]+)&gt;", lambda m: stash('<a href="%s">%s</a>' % (_safe_url(m.group(1)), m.group(1))), s)
    s = re.sub(r"\*\*(?!\s)(.+?)(?<!\s)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<!\w)__(?!\s)(.+?)(?<!\s)__(?!\w)", r"<strong>\1</strong>", s)
    s = re.sub(r"\*(?!\s)(.+?)(?<!\s)\*", r"<em>\1</em>", s)
    s = re.sub(r"(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)", r"<em>\1</em>", s)
    s = re.sub(r"~~(?!\s)(.+?)(?<!\s)~~", r"<del>\1</del>", s)
    for _ in range(3):  # 중첩된 stash 복원
        s = re.sub(r"\x00(\d+)\x00", lambda m: keep[int(m.group(1))], s)
    return s


def _md_block_start(line, nxt=""):
    return bool(MD_FENCE_RE.match(line) or MD_HEAD_RE.match(line) or MD_HR_RE.match(line)
                or line.lstrip().startswith(">") or MD_LIST_RE.match(line)
                or ("|" in line and MD_TSEP_RE.match(nxt or "")))


def _split_row(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line)]


def _slug(text, used):
    base = re.sub(r"<[^>]+>", "", text)
    base = re.sub(r"[^\w\- ]", "", html.unescape(base)).strip().lower().replace(" ", "-") or "section"
    slug, n = base, 1
    while slug in used:
        n += 1
        slug = "%s-%d" % (base, n)
    used.add(slug)
    return slug


def md_blocks(lines, used):
    out = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        nxt = lines[i + 1] if i + 1 < n else ""
        if not line.strip():
            i += 1
            continue

        m = MD_FENCE_RE.match(line)
        if m:
            fence, lang = m.group(1), m.group(2)
            i += 1
            code = []
            while i < n and not lines[i].strip().startswith(fence[0] * len(fence)):
                code.append(lines[i])
                i += 1
            i += 1
            cls = ' class="language-%s"' % html.escape(lang) if lang else ""
            label = '<span class="lang">%s</span>' % html.escape(lang) if lang else ""
            out.append("<pre>%s<code%s>%s</code></pre>" % (label, cls, html.escape("\n".join(code))))
            continue

        m = MD_HEAD_RE.match(line)
        if m:
            lv = len(m.group(1))
            inner = md_inline(m.group(2))
            out.append('<h%d id="%s">%s</h%d>' % (lv, _slug(inner, used), inner, lv))
            i += 1
            continue

        if MD_HR_RE.match(line):
            out.append("<hr>")
            i += 1
            continue

        if line.lstrip().startswith(">"):
            quote = []
            while i < n and lines[i].strip() and (lines[i].lstrip().startswith(">") or quote):
                q = lines[i].lstrip()
                if q.startswith(">"):
                    q = q[1:]
                    if q.startswith(" "):
                        q = q[1:]
                elif _md_block_start(lines[i]):
                    break
                quote.append(q)
                i += 1
            out.append("<blockquote>%s</blockquote>" % md_blocks(quote, used))
            continue

        if "|" in line and MD_TSEP_RE.match(nxt):
            head = _split_row(line)
            aligns = []
            for c in _split_row(nxt):
                left, right = c.startswith(":"), c.endswith(":")
                aligns.append("center" if left and right else "right" if right else "left" if left else "")
            i += 2
            rows = []
            while i < n and lines[i].strip() and "|" in lines[i]:
                rows.append(_split_row(lines[i]))
                i += 1

            def cell(tag, txt, k):
                al = aligns[k] if k < len(aligns) and aligns[k] else ""
                st = ' style="text-align:%s"' % al if al else ""
                return "<%s%s>%s</%s>" % (tag, st, md_inline(txt), tag)

            h = "".join(cell("th", c, k) for k, c in enumerate(head))
            b = "".join("<tr>%s</tr>" % "".join(cell("td", (r[k] if k < len(r) else ""), k) for k in range(len(head))) for r in rows)
            out.append('<div class="table"><table><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>' % (h, b))
            continue

        m = MD_LIST_RE.match(line)
        if m:
            html_list, i = md_list(lines, i, used)
            out.append(html_list)
            continue

        para = []
        while i < n and lines[i].strip():
            if para and _md_block_start(lines[i], lines[i + 1] if i + 1 < n else ""):
                break
            para.append(lines[i])
            i += 1
        parts = []
        for k, p in enumerate(para):
            br = p.endswith("  ") or p.endswith("\\")
            p = p.strip().rstrip("\\")
            parts.append(md_inline(p) + ("<br>" if br and k < len(para) - 1 else ""))
        out.append("<p>%s</p>" % "\n".join(parts))
    return "\n".join(out)


def md_list(lines, i, used):
    n = len(lines)
    m = MD_LIST_RE.match(lines[i])
    base = len(m.group(1))
    ordered = m.group(2)[0].isdigit()
    start = int(m.group(2)[:-1]) if ordered else 1
    items = []
    while i < n:
        m = MD_LIST_RE.match(lines[i])
        if not m or len(m.group(1)) != base or m.group(2)[0].isdigit() != ordered:
            break
        content_indent = len(m.group(1)) + len(m.group(2)) + 1
        body = [m.group(3)]
        i += 1
        while i < n:
            ln = lines[i]
            if not ln.strip():
                j = i
                while j < n and not lines[j].strip():
                    j += 1
                if j < n and _indent(lines[j]) > base:
                    body.append("")
                    i = j
                    continue
                break
            if _indent(ln) > base:
                body.append(ln[min(_indent(ln), content_indent):])
                i += 1
                continue
            if not _md_block_start(ln) and body[-1].strip():
                body.append(ln.strip())  # 이어지는 줄
                i += 1
                continue
            break
        items.append(body)
        # 같은 목록이 빈 줄 뒤에 이어지면 계속
        j = i
        while j < n and not lines[j].strip():
            j += 1
        if j < n and j != i:
            m2 = MD_LIST_RE.match(lines[j])
            if m2 and len(m2.group(1)) == base and m2.group(2)[0].isdigit() == ordered:
                i = j

    lis = []
    is_task = False
    for body in items:
        first = body[0]
        tm = re.match(r"^\[([ xX])\]\s+(.*)$", first)
        prefix = ""
        if tm:
            is_task = True
            checked = " checked" if tm.group(1) in "xX" else ""
            prefix = '<input type="checkbox" disabled%s> ' % checked
            body = [tm.group(2)] + body[1:]
        inner = md_blocks(body, used)
        if inner.startswith("<p>"):  # 짧은 목록은 <p> 없이
            end = inner.index("</p>")
            inner = inner[3:end] + inner[end + 4:]
        lis.append('<li%s>%s%s</li>' % (' class="task"' if tm else "", prefix, inner))
    tag = "ol" if ordered else "ul"
    attrs = ' start="%d"' % start if ordered and start != 1 else ""
    if is_task:
        attrs += ' class="tasks"'
    return "<%s%s>\n%s\n</%s>" % (tag, attrs, "\n".join(lis), tag), i


def md_to_html(text):
    lines = text.replace("\r\n", "\n").replace("\r", "\n").expandtabs(4).split("\n")
    return md_blocks(lines, set())


def md_page(title, text, filename):
    body = md_to_html(text)
    m = re.search(r"<h1[^>]*>(.*?)</h1>", body)
    page_title = re.sub(r"<[^>]+>", "", m.group(1)) if m else title
    return MD_TEMPLATE.replace("{{TITLE}}", html.escape(html.unescape(page_title))) \
        .replace("{{RAW}}", urllib.parse.quote(filename) + "?raw=1") \
        .replace("{{BODY}}", body)


MD_TEMPLATE = r"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{TITLE}}</title>
<style>
  :root{--bg:#fff;--text:#1f2328;--muted:#656d76;--line:#d1d9e0;--soft:#f6f8fa;--accent:#0969da;--quote:#d0d7de}
  @media (prefers-color-scheme:dark){:root{--bg:#0d1117;--text:#e6edf3;--muted:#9198a1;--line:#30363d;--soft:#161b22;--accent:#4493f8;--quote:#3d444d}}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--text);font:16px/1.7 -apple-system,"Segoe UI","Malgun Gothic","Apple SD Gothic Neo",sans-serif}
  .top{position:sticky;top:0;display:flex;justify-content:space-between;padding:10px 20px;background:var(--bg);border-bottom:1px solid var(--line);font-size:13px;z-index:1}
  .top a{color:var(--muted);text-decoration:none}.top a:hover{color:var(--accent)}
  article{max-width:860px;margin:0 auto;padding:32px 24px 80px;word-wrap:break-word}
  h1,h2,h3,h4,h5,h6{line-height:1.3;margin:1.6em 0 .6em;font-weight:650}
  h1{font-size:2em;padding-bottom:.3em;border-bottom:1px solid var(--line);margin-top:.2em}
  h2{font-size:1.5em;padding-bottom:.3em;border-bottom:1px solid var(--line)}
  h3{font-size:1.25em} h4{font-size:1.05em} h5,h6{font-size:.95em;color:var(--muted)}
  p,ul,ol,blockquote,pre,.table{margin:0 0 1em}
  a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
  ul,ol{padding-left:1.8em} li+li{margin-top:.25em} li>ul,li>ol{margin:.25em 0 0}
  ul.tasks{list-style:none;padding-left:.4em} ul.tasks ul.tasks{padding-left:1.6em}
  li.task input{margin:0 .4em 0 0;vertical-align:-1px}
  code{font:.88em/1.5 ui-monospace,SFMono-Regular,Consolas,"D2Coding",monospace;background:var(--soft);padding:.15em .4em;border-radius:6px}
  pre{position:relative;background:var(--soft);border:1px solid var(--line);border-radius:8px;padding:14px 16px;overflow:auto}
  pre code{background:none;padding:0;font-size:.85em}
  pre .lang{position:absolute;top:6px;right:10px;font-size:11px;color:var(--muted)}
  blockquote{margin-left:0;padding:.1em 1em;color:var(--muted);border-left:4px solid var(--quote)}
  blockquote>:last-child{margin-bottom:0}
  hr{border:0;height:2px;background:var(--line);margin:2em 0}
  img{max-width:100%;border-radius:6px}
  .table{overflow-x:auto}
  table{border-collapse:collapse;min-width:50%}
  th,td{border:1px solid var(--line);padding:7px 13px}
  th{background:var(--soft);font-weight:600}
  tbody tr:nth-child(even){background:var(--soft)}
  del{color:var(--muted)}
</style>
</head>
<body>
<div class="top"><a href="/">← 목록</a><a href="{{RAW}}">원문 보기</a></div>
<article>
{{BODY}}
</article>
</body>
</html>
"""

COOKIE_NAME = "hs_session"


def session_token():
    # 비밀번호에서 만든 토큰 → 서버를 재시작해도 로그인 유지, 비밀번호를 바꾸면 모두 다시 로그인
    return hmac.new(CONFIG["password"].encode("utf-8"), b"html-share-session-v1", hashlib.sha256).hexdigest()


def safe_next(url):
    # 로그인 후 이동할 주소는 이 서버 안의 경로만 허용
    if not url.startswith("/") or url.startswith("//") or url.startswith("/\\"):
        return "/"
    return url


LOGIN_HTML = r"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>HTML Share · 로그인</title>
<style>
  :root{--bg:#f6f6f4;--panel:#fff;--line:#e4e4e0;--text:#1f1f1d;--muted:#777570;--accent:#2f5bd3}
  @media (prefers-color-scheme:dark){:root{--bg:#18181a;--panel:#1f1f22;--line:#2e2e33;--text:#ececec;--muted:#9a9aa0;--accent:#8aa8ff}}
  *{box-sizing:border-box}
  body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:var(--bg);color:var(--text);font-family:-apple-system,"Segoe UI","Malgun Gothic","Apple SD Gothic Neo",sans-serif;padding:20px}
  form{width:100%;max-width:340px;background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:32px 28px}
  h1{font-size:20px;margin:0 0 6px}
  p.sub{color:var(--muted);font-size:14px;margin:0 0 22px}
  input{width:100%;padding:13px 14px;border:1px solid var(--line);border-radius:10px;background:var(--bg);color:var(--text);font-size:16px;outline:none}
  input:focus{border-color:var(--accent)}
  button{width:100%;margin-top:12px;padding:13px;border:0;border-radius:10px;background:var(--accent);color:#fff;font-size:15px;font-weight:600;cursor:pointer}
  .err{color:#d93025;font-size:13px;margin:10px 0 0}
</style>
</head>
<body>
<form method="post" action="/login">
  <h1>📄 HTML Share</h1>
  <p class="sub">비밀번호를 입력하세요</p>
  <input type="hidden" name="next" value="{{NEXT}}">
  <input type="password" name="password" placeholder="비밀번호" autocomplete="current-password" autofocus required>
  {{ERROR}}
  <button type="submit">들어가기</button>
</form>
</body>
</html>
"""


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

    def _redirect(self, location, cookie=None):
        self.send_response(303)
        self.send_header("Location", location)
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    # ---------- 비밀번호 (로그인 화면 + 쿠키) ----------
    def _logged_in(self):
        if not CONFIG["password"]:
            return True
        cookies = {}
        for part in self.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            cookies[k] = v
        return hmac.compare_digest(cookies.get(COOKIE_NAME, ""), session_token())

    def _login_page(self, next_url="/", error=False):
        page = LOGIN_HTML.replace("{{NEXT}}", html.escape(next_url, quote=True)) \
            .replace("{{ERROR}}", '<p class="err">비밀번호가 맞지 않아요.</p>' if error else "")
        self._send(401 if error else 200, page.encode("utf-8"), "text/html; charset=utf-8", nocache=True)

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if path != "/login":
            return self._text(404, "Not found")
        length = min(int(self.headers.get("Content-Length") or 0), 10000)
        form = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
        pw = form.get("password", [""])[0]
        nxt = safe_next(form.get("next", ["/"])[0])
        if CONFIG["password"] and hmac.compare_digest(pw.encode("utf-8"), CONFIG["password"].encode("utf-8")):
            cookie = "%s=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Lax" % (COOKIE_NAME, session_token(), 60 * 60 * 24 * 30)
            return self._redirect(nxt, cookie)
        time.sleep(1)  # 무차별 대입 속도 늦추기
        self._login_page(nxt, error=True)

    # ---------- 라우팅 ----------
    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(url.path)
        query = urllib.parse.parse_qs(url.query)

        if path == "/login":
            if self._logged_in():
                return self._redirect(safe_next(query.get("next", ["/"])[0]))
            return self._login_page(safe_next(query.get("next", ["/"])[0]))
        if path == "/logout":
            return self._redirect("/login", "%s=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax" % COOKIE_NAME)
        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        if not self._logged_in():
            if path.startswith("/api/"):
                return self._send(401, b'{"error":"login"}', "application/json")
            return self._redirect("/login?next=" + urllib.parse.quote(self.path, safe=""))

        if path in ("/", "/index.html"):
            return self._send(200, INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8", nocache=True)
        if path == "/api/list":
            body = json.dumps({"items": scan_files(), "auth": bool(CONFIG["password"])}, ensure_ascii=False).encode("utf-8")
            return self._send(200, body, "application/json; charset=utf-8", nocache=True)
        if path.startswith("/files/"):
            return self._serve_file(path[len("/files/"):], query)
        self._text(404, "Not found")

    do_HEAD = do_GET

    def _serve_file(self, rel, query=None):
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

        # 마크다운은 보기 좋게 렌더링 (원문은 ?raw=1)
        if target.suffix.lower() == ".md" and not (query or {}).get("raw"):
            try:
                data = target.read_bytes()
            except OSError:
                return self._text(500, "Read error")
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = data.decode("cp949", "replace")
            page = md_page(target.stem, text, target.name)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8", nocache=True)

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
    args = ap.parse_args()

    root = Path(args.dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    CONFIG.update(root=root, password=args.password)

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
  #logout{margin-left:auto;font-size:13px;color:var(--muted);text-decoration:none}
  #logout:hover{color:var(--accent)}
  .hidden{display:none}
</style>
</head>
<body>
<div class="wrap">
  <header><h1>📄 HTML Share</h1><span id="count"></span><a id="logout" href="/logout" class="hidden">로그아웃</a></header>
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
    if(r.status === 401){ location.href = "/login"; return; }
    const d = await r.json();
    $("#logout").classList.toggle("hidden", !d.auth);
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
