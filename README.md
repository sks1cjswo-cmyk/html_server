# HTML Share

PC의 `resources` 폴더에 모아둔 파일을 메뉴로 보여주고, 같은 네트워크의 다른 사람이 `http://<내 IP>:8000` 으로 접속해 볼 수 있게 해 주는 서버.

## 실행
1. Python 3.8 이상 설치 (추가 패키지 없음)
2. `resources` 폴더에 파일 넣기 (하위 폴더는 메뉴에서 그룹으로 표시)
3. Windows: `start.bat` 더블클릭 / Mac·Linux: `python3 server.py`
4. 콘솔에 표시된 `공유 주소`를 상대에게 전달

## 메뉴에 나오는 파일
| 종류 | 확장자 |
|---|---|
| 🌐 웹페이지 | .html .htm |
| 📕 PDF | .pdf |
| 🖼️ 이미지 | .png .jpg .jpeg .gif .webp .svg .bmp .ico |
| 🎬 영상 | .mp4 .webm .mov(H.264만) |
| 🎵 음성 | .mp3 .wav .ogg .m4a |
| 📝 텍스트 | .txt .md .csv .json .log |

마크다운(.md)은 제목·표·목록·체크리스트·코드 블록 등을 보기 좋게 렌더링해서 보여줌. 원문은 페이지 오른쪽 위 **원문 보기** (주소 뒤 `?raw=1`). 예시는 `resources/마크다운 예시.md` 참고.

그 외 파일(css, js, 폰트, zip 등)은 메뉴에는 안 나오지만 주소로 접근·다운로드 가능.

## 페이지용 리소스 정리 팁
HTML이 쓰는 이미지·css·js는 `_assets`처럼 **`_`로 시작하는 폴더**에 넣으면 메뉴에 안 나와서 깔끔함.
```
resources/
├─ 보고서/
│  ├─ index.html        ← 메뉴에 표시
│  └─ _assets/          ← 메뉴에 안 나옴 (index.html이 참조)
│     ├─ style.css
│     └─ chart.png
└─ 매뉴얼.pdf
```

## 옵션
| 옵션 | 설명 |
|---|---|
| `--port 9000` | 포트 변경 (기본 8000) |
| `--dir "D:\pages"` | 공유 폴더 지정 (기본 ./resources) |
| `--password 1234` | 접속 시 비밀번호 요구 |
| `--user kim` | 아이디까지 지정 (없으면 아무 아이디나 허용) |

## 참고
- HTML 메뉴 제목은 `<title>`, 없으면 파일명
- 파일 추가·삭제는 10초 안에 메뉴에 반영
- 메인 화면에서 자료를 누르면 브라우저 전체 화면으로 열림 (뒤로가기로 목록 복귀), 열린 주소를 그대로 공유 가능
- `.`으로 시작하는 숨김 파일·폴더는 노출·접근 불가
- HTML 안에서는 `/style.css` 같은 절대경로 대신 `style.css` 같은 상대경로 사용
- 다른 PC에서 접속이 안 되면 Windows 방화벽에서 해당 포트 허용
- 외부 인터넷에서 접속하려면 포트포워딩이나 Tailscale·Cloudflare Tunnel 필요
