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
| 기본 가족 PIN | `0000` (첫 로그인 후 설정 ⚙️ → 가족 PIN 바꾸기에서 꼭 바꿔 주세요) |
| 데이터 파일 | `./data/hanja_dict.db` (컨테이너 안 `/data/hanja_dict.db`) |
| 타임존 | `TZ=Asia/Seoul` |

처음 열면 가족 PIN 입력 → 아이 프로필 만들기/선택 순서로 진행합니다.
PIN은 해시로만 저장되고, 로그인 시도가 반복 실패하면 잠시 막힙니다.
프로필 삭제와 PIN 변경은 PIN 재확인이 필요합니다.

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
