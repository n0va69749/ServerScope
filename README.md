# ServerScope

한국어 중심의 디스코드 서버 설정 진단 서비스입니다. 검사 점수는 설정 상태를 요약하는 참고 지표이며 보안 보증이나 완전한 보안 감사가 아닙니다.

## 현재 구현 범위

### Phase 1 — 검사 엔진
- 역할 및 채널의 주요 권한 설정 검사
- 서버 인증 수준과 미디어 필터 확인
- 검사 범위가 불완전하면 점수 산출 중단
- 결정론적 결과 정렬 및 버전이 명시된 점수 산출

### Phase 2 — 웹 대시보드
- 디스코드 OAuth2 로그인 (identify, guilds)
- 소유자 또는 서버 관리 권한이 있는 서버 목록
- CoreLab 봇 연결 상태 표시
- 웹에서 읽기 전용 서버 검사 실행
- 검사 결과 및 최근 기록 표시
- 사용자별 검사 기록 분리
- CSRF 토큰 검증 및 서명 세션 쿠키
- SQLite 기본 지원, PostgreSQL URL 사용 가능

### Phase 3 — 웹사이트와 CoreLab 봇 연결
- 웹사이트가 검사 작업을 데이터베이스 큐에 등록
- CoreLab 봇이 HTTPS로 작업을 가져와 검사
- 검사 결과를 웹사이트에 반환하고 기록으로 저장
- 작업자 인증에는 Render와 CoreLab에 동일하게 설정한 BOT_API_SECRET 사용
- CoreLab에 외부 인바운드 포트를 열 필요 없이 봇의 아웃바운드 요청으로 통신

## 웹 서비스 실행

Python 3.11 이상을 사용합니다.

    python -m venv .venv
    source .venv/bin/activate
    pip install -r requirements-web.txt

Windows PowerShell:

    .venv\Scripts\Activate.ps1
    pip install -r requirements-web.txt

웹 서비스 환경변수:

    DISCORD_CLIENT_ID=디스코드 애플리케이션 클라이언트 ID
    DISCORD_CLIENT_SECRET=디스코드 OAuth2 클라이언트 시크릿
    DISCORD_REDIRECT_URI=https://서비스도메인/auth/callback
    SESSION_SECRET=최소 32자 이상의 임의 비밀값
    DATABASE_URL=sqlite:///./serverscope.db
    COOKIE_SECURE=true
    BOT_API_SECRET=CoreLab과 공유하는 임의 비밀값

로컬 HTTP 개발 환경에서는 COOKIE_SECURE=false로 설정합니다. 운영 환경에서는 HTTPS를 사용하고 true로 유지하세요.

실행:

    uvicorn serverscope.web.main:app --host 0.0.0.0 --port 8000

디스코드 개발자 포털의 OAuth2 Redirects에 DISCORD_REDIRECT_URI와 정확히 같은 주소를 등록해야 합니다. OAuth2 scope는 identify와 guilds입니다. 봇 초대에는 bot과 applications.commands scope를 사용하고, Administrator 권한은 부여하지 마세요.

## CoreLab 봇 실행

    pip install -r requirements.txt
    python bot.py

CoreLab의 환경변수 또는 .env 파일에 다음 값을 설정합니다.

    DISCORD_TOKEN=ServerScope 봇 토큰
    BOT_API_SECRET=Render 웹 서비스와 동일한 비밀값

선택 사항:

    SERVERSCOPE_API_URL=https://serverscope.onrender.com

SERVERSCOPE_API_URL을 생략하면 위 기본 주소를 사용합니다. 실제 봇 토큰과 BOT_API_SECRET은 저장소에 커밋하지 마세요. .env.example은 변수 이름과 설정 위치를 안내하는 예시 파일입니다.

Render와 CoreLab의 BOT_API_SECRET 값은 반드시 동일해야 합니다. 값이 다르면 작업자 인증이 실패하고 웹사이트에서 봇 연결이 확인되지 않습니다.

## 검사 및 테스트

    python -m unittest discover -s tests -v

## 보안 및 개인정보

- OAuth access token은 데이터베이스나 브라우저 쿠키에 저장하지 않습니다.
- 브라우저 세션에는 사용자 식별자와 CSRF/OAuth state만 서명하여 저장합니다.
- 서버 목록은 디스코드 OAuth 결과 중 소유자 또는 Manage Server 권한이 확인된 서버만 저장합니다.
- 검사 시 역할, 채널, 권한 덮어쓰기 등 서버 설정 메타데이터만 읽습니다. 메시지 내용, DM, 첨부파일은 수집하지 않습니다.
- 검사 기록은 해당 디스코드 사용자 계정에 귀속됩니다.
- 봇이 볼 수 없는 채널이 있으면 검사 범위가 불완전하다고 표시하고 점수를 산출하지 않습니다.
- 검사 기능은 서버 설정을 변경하지 않습니다.
- 작업자 API는 BOT_API_SECRET을 통한 Bearer 인증을 요구합니다.

## 운영 전 확인

- SESSION_SECRET과 BOT_API_SECRET은 안전한 임의 값으로 설정합니다.
- 운영 환경에서 HTTPS와 COOKIE_SECURE=true를 사용합니다.
- SQLite는 소규모 초기 배포용입니다. 다중 인스턴스 운영 전 PostgreSQL을 권장합니다.
- 백업, 데이터 보존 기간, 사용자 데이터 삭제 정책을 확정해야 합니다.
- 디스코드 API 권한과 접근 거부 상황을 실제 테스트 서버에서 검증해야 합니다.

## 현재 제한 사항

- 디스코드 권한 검사는 봇의 역할과 채널 덮어쓰기를 기준으로 한 유효 접근 추정입니다. 디스코드의 모든 권한 예외와 향후 API 변경을 완전히 대체하지 않습니다.
- 스레드 및 모든 서버 보안 설정은 아직 검사하지 않습니다.
- 점수는 휴리스틱 지표이며 보안 인증이나 보증이 아닙니다.
- 구독 결제, 요금제 제한, 관리자용 운영 도구는 후속 단계에서 구현합니다.
