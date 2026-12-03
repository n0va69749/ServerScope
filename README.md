# ServerScope

한국어 중심의 Discord 서버 설정 진단 서비스. 검사 점수는 설정 상태를 요약하는 참고 지표이며 보안 보증이나 완전한 보안 감사가 아닙니다.

## 현재 구현 범위

### Phase 1 — 결정론적 검사 엔진

- 일반 역할 및 @everyone의 주요 고위험 권한 검사
- 채널별 역할 권한 덮어쓰기 검사
- @everyone의 채널 보기 권한 명시적 허용 탐지
- 서버 인증 수준 및 명시적 미디어 필터 설정 검사
- 중복 채널 이름 정보성 탐지
- 검사 범위가 불완전하면 점수 산출을 중단하고 제한 사항 표시
- 심각도 및 규칙 ID 기반의 결정론적 결과 정렬
- 버전이 명시된 휴리스틱 점수 산출

### Phase 2 — Discord 봇 어댑터

봇은 서버 메타데이터를 정규화된 검사 스냅샷으로 변환하고 /serverscope-audit 명령어를 제공합니다. 명령어는 **서버 관리(Manage Server)** 권한을 가진 사용자만 사용할 수 있으며 결과는 본인에게만 표시됩니다.

## 요구 사항

- Python 3.11+
- Discord 애플리케이션 및 봇 토큰
- bot, applications.commands OAuth2 스코프
- 최소 권한: View Channels, Send Messages, Embed Links
- Administrator 권한은 부여하지 마세요.
- 검사 대상 채널에만 봇의 접근 권한을 부여하세요.

## 로컬 실행

    python -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt

Windows PowerShell:

    .venv\Scripts\Activate.ps1
    $env:DISCORD_TOKEN = "YOUR_BOT_TOKEN"
    python bot.py

macOS/Linux:

    export DISCORD_TOKEN="YOUR_BOT_TOKEN"
    python bot.py

토큰을 소스 코드나 Git 저장소에 커밋하지 마세요.

## 개인정보 및 검사 범위

- 메시지 내용, 첨부파일, DM은 읽지 않습니다.
- 서버 메타데이터 및 권한 설정만 검사합니다.
- 봇이 볼 수 없는 채널은 검사에서 제외하고 검사 범위를 불완전한 것으로 표시합니다.
- 검사 범위가 불완전하면 오해를 막기 위해 점수를 표시하지 않습니다.
- 이 서비스는 서버 설정을 변경하지 않습니다.

## 알려진 제한 사항

- 역할 조합, 멤버별 예외 및 모든 상속 규칙의 유효 권한 계산은 아직 완전하지 않습니다.
- 스레드 및 모든 Discord 보안 설정을 검사하지 않습니다.
- 채널의 공개 여부는 명시적인 권한 설정을 기준으로 한 신호이며 실제 멤버별 접근 결과를 보증하지 않습니다.
- 점수는 휴리스틱 지표이며 보안 보증이 아닙니다.
- 웹 대시보드, 데이터베이스, 구독 결제 및 호스팅 서비스는 아직 포함되지 않았습니다.

## 테스트

    python -m unittest discover -s tests -v
