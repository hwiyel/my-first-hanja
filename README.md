# 나의 첫 그림 한자 사전 (My First Hanja)

DK My First Dictionary를 모티브로 만든 어린이 한자 학습 웹앱입니다.

- 한국어문회 한자능력검정 **7급 누적 150자** (8급 50 + 7급Ⅱ 50 + 7급 50) + 보너스 7자
- 그림 카드 사전: 테마·급수·초성 필터, 검색, 상세 보기(그림, 훈음, 단어 예시, 따라쓰기)
- 듣기(TTS), 말하기 도전, 퀴즈(오답 복습 포함)
- 간격 반복 복습, 숙련도 단계, 연속 학습일·오늘 목표
- 디자인 테마 5종 (설정에서 선택)
- **아이 프로필 + 서버 동기화**: 가족 PIN으로 로그인하고 아이 프로필을 고르면, 진도(외운 글자·별표·오답·복습 일정·연속 학습일·테마)가 서버 SQLite에 프로필별로 저장되어 어느 기기에서든 이어서 공부할 수 있습니다.

## 서버로 실행하기 (Docker, 권장)

개인 서버(NAS·홈서버·VPS)에 띄워 태블릿·휴대폰·PC에서 함께 쓰는 방식입니다.
[kids-study-chart](https://github.com/hwiyel/kids-study-chart)와 같은 구조이며, 포트는 겹치지 않게 **18091**을 씁니다.

```bash
git clone https://github.com/hwiyel/my-first-hanja.git
cd my-first-hanja
docker compose up -d
```

브라우저에서 `http://<서버 IP>:18091` 을 엽니다.

| 항목 | 값 |
| --- | --- |
| 접속 주소 | `http://<서버 IP>:18091` |
| 기본 가족 PIN | `0000` (첫 로그인 후 PIN을 바꾸기 전에는 프로필 화면에 들어갈 수 없습니다) |
| 데이터 파일 | `./data/hanja_dict.db` (컨테이너 안 `/data/hanja_dict.db`) |
| 타임존 | `TZ=Asia/Seoul` |

처음 열면 가족 PIN 입력 → 새 PIN 설정 → 아이 프로필 만들기/선택 순서로 진행합니다.
기본 PIN(`0000`) 상태에서는 PIN 변경과 로그아웃 외의 기능을 서버에서도 막습니다.
PIN은 해시로만 저장되고, 로그인 실패 기록은 SQLite에 남아 반복 실패하면 잠시 막힙니다.
프로필 삭제와 PIN 변경은 PIN 재확인이 필요하고, 재확인 실패도 로그인처럼
IP·용도별로 횟수 제한이 걸립니다.

### 외부에서 접속할 때 (HTTPS 권장)

집 내부망에서 `http://<서버 IP>:18091`로 쓰는 것을 기본으로 합니다. 이 경우
세션 쿠키에 `Secure`를 붙이지 않아 HTTP 로그인이 깨지지 않습니다. 인터넷에서
접속할 수 있게 열 때는 리버스 프록시(Caddy, Nginx, Cloudflare Tunnel 등)로
HTTPS를 적용하세요. 리버스 프록시 뒤에서는 실제 클라이언트 IP로 로그인
실패 제한을 나누고 `X-Forwarded-Proto`를 신뢰하기 위해 프록시 단계 수를
명시해야 합니다(프록시 1단계 예: `TRUSTED_PROXY_HOPS=1 docker compose up -d`,
`.env`에 `TRUSTED_PROXY_HOPS=1`로 넣어도 됩니다). 이 값을 켜면 HTTPS 요청에서
세션 쿠키에 `Secure`가 자동으로 붙습니다. 직접 접속 환경에서는 켜지 마세요.
`X-Forwarded-For` 위조로 로그인 제한을 우회할 수 있습니다. 프록시 뒤에서
강제하려면 `COOKIE_SECURE=1` 환경변수도 설정할 수 있습니다.
단, `COOKIE_SECURE=1`인 상태에서는 HTTP 주소로 로그인할 수 없습니다.

### 백업

진도는 SQLite 파일 하나에 들어 있습니다. 컨테이너를 잠시 멈추고 파일을 복사하면 됩니다.

```bash
docker compose stop
cp data/hanja_dict.db ~/backup/hanja_dict-$(date +%F).db
docker compose start
```

복원할 때는 같은 위치에 파일을 되돌려 놓고 컨테이너를 다시 시작하세요.

### Docker 없이 실행

```bash
pip install -r requirements.txt
DB_PATH=./data/hanja_dict.db gunicorn -w 2 -b 0.0.0.0:8090 server:app
```

## 파일로만 열기

`index.html` 하나만 브라우저에서 열어도 동작합니다. 이 경우 로그인·프로필 없이
그 브라우저의 localStorage에만 진도가 저장됩니다. 서버에서 열었을 때만
프로필 동기화가 켜집니다.

---

🤖 author by muse
