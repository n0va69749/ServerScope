# ServerScope

한국어 중심의 Discord 서버 설정 진단 서비스입니다. 검사 점수는 설정 상태를 요약하는 참고 지표이며 보안 보증이나 완전한 보안 감사가 아닙니다.

## 현재 구현 범위

### Phase 1 — 검사 엔진
- 역할 및 채널의 주요 권한 설정 검사
- 서버 인증 수준과 미디어 필터 확인
- 검사 범위가 불완전하면 점수 산출 중단
- 결정론적 결과 정렬 및 버전이 명시된 점수 산출

### Phase 2 — 웹 대시보드
- Discord OAuth2 로그인 (identify, guilds)
- 소유자 또는 서버 관리 권한이 있는 서버 목록
- 봇 연결 상태 확인
- 웹에서 읽기 전용 서버 검사 실행
- 검사 결과 및 최근 기록 표시
- 사용자별 검사 기록 분리
- CSRF 토큰 검증 및 서명 세션 쿠키
- SQLite 기본 지원, PostgreSQL URL 사용 가능

## 웹 서비스 실행

Python 3.11 이상을 사용합니다.

    python -m venv .venv
    source .venv/bin/activate
    pip install -r requirements-web.txt

Windows PowerShell:

    .venv\Scripts\Activate.ps1
    pip install -r requirements-web.txt

환경변수:

    DISCORD_CLIENT_ID=Discord 애플리케이션 클라이언트 ID
    DISCORD_CLIENT_SECRET=Discord OAuth2 클라이언트 시크릿
    DISCORD_REDIRECT_URI=https://서비스도메인/auth/callback
    DISCORD_BOT_TOKEN=Discord 봇 토큰
    SESSION_SECRET=최소 32자 이상의 임의 비밀값
    DATABASE_URL=sqlite:///./serverscope.db
    COOKIE_SECURE=true

로컬 HTTP 개발 환경에서는 COOKIE_SECURE=false로 설정합니다. 운영 환경에서는 HTTPS를 사용하고 true로 유지하세요.

실행:

    uvicorn serverscope.web.main:app --host 0.0.0.0 --port 8000

Discord Developer Portal의 OAuth2 Redirects에 DISCORD_REDIRECT_URI와 정확히 같은 주소를 등록해야 합니다. OAuth2 scope는 identify와 guilds입니다. 봇 초대에는 bot과 applications.commands scope를 사용하고, Administrator 권한은 부여하지 마세요.

봇 권한은 서버 설정과 역할/채널 정보를 읽는 데 필요한 최소 권한으로 제한하세요. 검사 실행에는 서버에 봇이 설치되어 있어야 합니다.

## 기존 Discord 봇 실행

    pip install -r requirements.txt
    DISCORD_TOKEN=봇토큰 python bot.py

웹 서비스의 DISCORD_BOT_TOKEN과 기존 봇 프로세스의 DISCORD_TOKEN은 같은 봇 애플리케이션의 토큰을 사용합니다. 토큰을 저장소에 커밋하지 마세요.

## 검사 및 테스트

    python -m unittest discover -s tests -v

## 보안 및 개인정보

- OAuth access token은 데이터베이스나 브라우저 쿠키에 저장하지 않습니다.
- 브라우저 세션에는 사용자 식별자와 CSRF/OAuth state만 서명하여 저장합니다.
- 서버 목록은 Discord OAuth 결과 중 소유자 또는 Manage Server 권한이 확인된 서버만 저장합니다.
- 검사 시 Discord 서버 설정 메타데이터와 권한 덮어쓰기만 읽습니다. 메시지 내용, DM, 첨부파일은 수집하지 않습니다.
- 검사 기록은 해당 Discord 사용자 계정에 귀속됩니다.
- 봇이 볼 수 없는 채널이 있으면 검사 범위가 불완전하다고 표시하고 점수를 산출하지 않습니다.
- 검사 기능은 서버 설정을 변경하지 않습니다.

## 운영 전 확인

- SESSION_SECRET은 반드시 안전한 임의 값으로 교체합니다.
- 운영 환경에서 HTTPS와 COOKIE_SECURE=true를 사용합니다.
- SQLite는 소규모 초기 배포용입니다. 다중 인스턴스 운영 전 PostgreSQL을 권장합니다.
- 백업, 데이터 보존 기간, 사용자 데이터 삭제 정책을 확정해야 합니다.
- Discord API 권한과 접근 거부 상황을 실제 테스트 서버에서 검증해야 합니다.

## 현재 제한 사항

- Discord 권한 검사는 봇의 역할과 채널 덮어쓰기를 기준으로 한 유효 접근 추정입니다. Discord의 모든 권한 예외와 향후 API 변경을 완전히 대체하지 않습니다.
- 스레드 및 모든 서버 보안 설정은 아직 검사하지 않습니다.
- 점수는 휴리스틱 지표이며 보안 인증이나 보증이 아닙니다.
- 구독 결제, 요금제 제한, 관리자용 운영 도구는 후속 단계에서 구현합니다.
